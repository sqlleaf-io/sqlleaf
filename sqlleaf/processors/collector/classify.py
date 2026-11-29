import logging

import sqlglot
from sqlglot import TokenType, exp

from sqlleaf import exception
from sqlleaf.util import restore_temporary_prefix

logger = logging.getLogger("sqlleaf")


def _determine_query_kind(statement: exp.Expr, dialect: str) -> tuple[exp.Expr, str]:
    """
    Determine a query's "kind" from the expression, which maps to how it will be processed.
    """
    if isinstance(statement, exp.Subquery):
        # A parenthesised top-level query, e.g. '(SELECT ...)', '(TABLE t)' or '(VALUES ...)'
        statement = statement.unnest()

    if statement.key == "create" and isinstance(statement, exp.Create):
        if statement.kind == "TABLE":
            if is_ctas_expression(statement.expression) or statement.find(exp.ExecuteAsProperty):
                kind = "ctas"
            else:
                kind = "table"
        else:
            kind = (statement.kind or "").lower()
    elif statement.key == "select" and "into" in statement.args:
        # 'SELECT ... INTO ...'
        if dialect in ["postgres", "mysql"]:
            kind = "select_into" if is_select_into(statement) else "select"
        elif dialect in ["redshift", "tsql"]:
            # Convert the statement into a CTAS for simplicity TODO: should be done in transformer
            if dialect == "tsql":
                statement = restore_temporary_prefix(statement.copy())
            select = statement.copy()
            into = select.args["into"]
            temporary = "TEMPORARY " if into.args.get("temporary") else ""
            target = into.this.copy()
            select.set("into", None)
            statement = sqlglot.parse_one(f"CREATE {temporary}TABLE {target.sql()} AS {select.sql()}", dialect=dialect)
            # TODO: rely on the temporary property rather than the hashes
            # if dialect == "tsql" and (temporary_property := statement.find(exp.TemporaryProperty)):
            #     # The '#' prefix already marks the table as temporary; keeping the property doubles it to '##'
            #     temporary_property.pop()
            kind = "ctas"
        else:
            message = f"Expression 'SELECT INTO' has not been implemented yet for dialect: {dialect}"
            raise exception.UnsupportedFeatureError(message=message)
    else:
        kind = statement.key.lower()

    return statement, kind


def _classify_command(stmt: exp.Command, dialect: str) -> tuple[str, bool]:
    """
    Classify an exp.Command node into a (kind, is_supported) pair.
    kind='' means the command is not recognised and should be treated as unsupported.
    """
    if dialect in ["athena", "redshift"] and stmt.name == "UNLOAD":
        return "unload", True
    if dialect == "postgres" and stmt.name == "PREPARE":
        return "prepare", _is_postgres_prepare_supported(stmt)
    if dialect == "mysql" and stmt.name == "PREPARE":
        return "prepare", _is_mysql_prepare_supported(stmt)
    if dialect == "postgres" and stmt.name == "EXECUTE":
        return "execute", _is_postgres_execute_supported(stmt)
    if dialect == "mysql" and stmt.name == "EXECUTE":
        return "execute", _is_mysql_execute_supported(stmt)
    if dialect == "postgres" and stmt.this.upper() == "SET" and _is_search_path_command(stmt):
        return "set", True
    if dialect == "postgres" and stmt.this.upper() == "RESET" and _is_reset_search_path_command(stmt):
        return "reset", True
    if dialect == "mysql" and stmt.name == "REPLACE":
        return "replace", _is_replace_supported(stmt, dialect)
    if stmt.this.upper() == "CALL":
        return "call", True
    if stmt.this.upper() == "DO" or stmt.name.upper() == "DO":
        return "do", True
    return "", False


def is_ctas_expression(expression: exp.Expr | None) -> bool:
    """
    Check if the expression of a 'CREATE TABLE' is a query, either 'AS SELECT ...' or 'AS (SELECT ...)'.
    """
    if isinstance(expression, exp.Subquery):
        expression = expression.unnest()
    return isinstance(expression, (exp.Select, exp.Values))


def is_select_into(expr: exp.Select) -> bool:
    """
    Return the table of a 'SELECT .. INTO <table>'. A MySQL 'INTO @var' assigns a variable, not a table.
    """
    into = expr.args.get("into")
    return into and isinstance(into.this, exp.Table) and not isinstance(into.this.this, exp.Parameter)


def _is_search_path_command(stmt: exp.Command) -> bool:
    """
    Check if a Postgres SET statement targets search_path, with or without the SESSION keyword.
    """
    tokens = sqlglot.tokenize(stmt.sql(dialect="postgres"), dialect="postgres")[1:]
    if tokens and tokens[0].token_type == TokenType.SESSION:
        tokens = tokens[1:]
    return bool(tokens) and tokens[0].text.lower() == "search_path"


def _is_reset_search_path_command(stmt: exp.Command) -> bool:
    """
    Check if a Postgres RESET statement targets search_path.
    """
    tokens = sqlglot.tokenize(stmt.sql(dialect="postgres"), dialect="postgres")[1:]
    return bool(tokens) and tokens[0].text.lower() == "search_path"


def _is_postgres_prepare_supported(stmt: exp.Command) -> bool:
    """
    Check if a PREPARE statement for Postgres is supported.
    Syntax: PREPARE name AS statement
    The variant where parameters are provided is not yet supported.
    """
    expression_name = stmt.expression.name
    tokens = sqlglot.tokenize(expression_name, dialect="postgres")

    if len(tokens) < 3:
        raise exception.InvalidQueryError(f"Invalid syntax for PREPARE expression: {stmt.sql(dialect='postgres')}")

    # We cannot process arguments yet
    if tokens[1].token_type != TokenType.ALIAS or tokens[1].text.upper() != "AS":
        if tokens[1].token_type == TokenType.L_PAREN:
            logger.warning("PREPARE with arguments is not currently supported.")
        return False

    # Ensure there's an 'AS' token
    if not any(t.token_type == TokenType.ALIAS and t.text.upper() == "AS" for t in tokens):
        raise exception.InvalidQueryError(f"Could not find 'AS' in PREPARE expression: {expression_name}")

    return True


def _is_mysql_prepare_supported(stmt: exp.Command) -> bool:
    """
    Check if a PREPARE statement for MySQL is supported.
    Syntax: PREPARE stmt_name FROM preparable_stmt
    Only a quoted string holding the statement is supported, not a user variable (e.g. @sql).
    """
    tokens = sqlglot.tokenize(stmt.expression.name, dialect="mysql")

    if len(tokens) != 3 or tokens[1].token_type != TokenType.FROM:
        return False

    return tokens[2].token_type == TokenType.STRING


def _is_mysql_execute_supported(stmt: exp.Command) -> bool:
    """
    Check if an EXECUTE statement for MySQL is supported.
    Syntax: EXECUTE stmt_name [USING @var_name [, @var_name] ...]
    The name is a single VAR token, optionally followed by USING and a list of PARAMETER VAR pairs.
    """
    tokens = sqlglot.tokenize(stmt.expression.name, dialect="mysql")

    if len(tokens) == 1:
        return tokens[0].token_type == TokenType.VAR
    if len(tokens) < 3 or tokens[0].token_type != TokenType.VAR or tokens[1].token_type != TokenType.USING:
        return False

    # Arguments repeat as '@', 'name', ',' (the comma is only between arguments)
    argument_types = [token.token_type for token in tokens[2:]]
    pattern = [TokenType.PARAMETER, TokenType.VAR, TokenType.COMMA]
    return len(argument_types) % 3 == 2 and all(
        token_type == pattern[i % 3] for i, token_type in enumerate(argument_types)
    )


def _is_postgres_execute_supported(stmt: exp.Command) -> bool:
    """
    Check if an EXECUTE statement for Postgres is supported.
    Syntax: EXECUTE name [ ( parameter [, ...] ) ]

    Only the bare-name form (exactly one token, no argument parentheses) is supported.
    If the expression contains more than one token it means arguments were supplied
    (e.g. EXECUTE my_plan(arg1, arg2)), which is not yet handled.
    """
    expression_name = stmt.expression.name
    tokens = sqlglot.tokenize(expression_name, dialect="postgres")

    if not tokens or len(tokens) > 1:
        raise exception.InvalidQueryError(f"Invalid syntax for EXECUTE expression: {stmt.sql(dialect='postgres')}")

    return True


def _is_replace_supported(stmt: exp.Command, dialect: str) -> bool:
    """
    Check if a REPLACE statement is supported.
    Transform to INSERT INTO to verify syntax.
    """
    expression = stmt.args.get("expression")
    new_sql = f"INSERT {expression.this}" if expression else "INSERT"
    try:
        sqlglot.parse_one(new_sql, dialect=dialect)
        return True
    except Exception as e:
        logger.warning(f"Invalid REPLACE statement syntax: {e}")
        return False
