import logging

from sqlglot import exp

from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import Query
from sqlleaf.util.log import transformation

logger = logging.getLogger("sqlleaf")


def _replace_session_parameter(
    node: exp.Expr,
    session_variables: dict[str, exp.Expr],
) -> exp.Expr:
    """
    Replaces a single `$var` Parameter node with a copy of its session variable value.

    Example:
        Node: `$min`, session_variables={'min': 10}
        Result: `10`
    """
    if isinstance(node, exp.Parameter) and isinstance(node.this, exp.Var):
        var_name = node.this.name.lower()
        value = next((v for k, v in session_variables.items() if k.lower() == var_name), None)
        if value is not None:
            logger.debug(f"Substituting session variable: ${var_name}")
            return value.copy()
    return node


def _transform_dynamic_identifier(node: exp.Expr) -> exp.Expr:
    """
    Resolves an `IDENTIFIER('<name>')` node that wraps a string literal into a concrete identifier.

    Example:
        `SELECT IDENTIFIER('col') FROM IDENTIFIER('my_table')`
        ->
        `SELECT COL FROM MY_TABLE`
    """
    if isinstance(node, exp.DynamicIdentifier):
        inner = node.this
        if isinstance(inner, exp.Literal) and inner.is_string:
            resolved_name = inner.this

            if isinstance(node.parent, exp.Table):
                # FROM IDENTIFIER($b) → FROM my_table
                # Here we modify the parent Table node's 'this' arg
                node.parent.set("this", exp.to_identifier(resolved_name.upper()))
                return node  # It's already disconnected or about to be ignored
            else:
                # SELECT IDENTIFIER($col) → SELECT col_name
                return exp.column(resolved_name.upper())
    return node


def substitute_session_variables(
    stmt: exp.Expr,
    session_variables: dict[str, exp.Expr],
) -> exp.Expr:
    """
    Replaces $var Parameter nodes with their stored session variable values,
    and resolves IDENTIFIER($var) DynamicIdentifier nodes to concrete identifiers.

    Example:
        Statement: `SELECT $a + 1`, session_variables={'a': 1}
        Result: `SELECT 1 + 1`
    """
    # Replace exp.Parameter nodes recursively.
    # This ensures nested variables are fully resolved, e.g., $b where b = $a + 1
    # and a = 1 should become 1 + 1 after two passes.
    replace_parameter = lambda node: _replace_session_parameter(node, session_variables)

    # Guard against cycles (e.g. SET a = $b; SET b = $a) by tracking seen AST states.
    seen_states: set[str] = set()
    while True:
        state = repr(stmt.dump())
        if state in seen_states:
            break
        seen_states.add(state)

        stmt = stmt.transform(replace_parameter, copy=False)
        if repr(stmt.dump()) == state:
            break

    # Resolve any remaining DynamicIdentifier nodes that wrap a resolved Literal
    # (e.g. IDENTIFIER('my_table') or IDENTIFIER($var)
    stmt.transform(_transform_dynamic_identifier, copy=False)

    return stmt


@transformation
def replace_variables_in_expression(statement: exp.Expr, query: Query) -> None:
    """
    Replace columns that reference variables in the variable stack.
    Two cases:
      1. a single variable, e.g. `my_name` -> variable value
      2. a field access, e.g. `src.name` -> (variable-query).name

    Example:
        Variables: `my_name = 'abc'`
        Statement: `SELECT my_name`
        Result: `SELECT 'abc'`
    """

    def _as_subquery(expression: exp.Query) -> exp.Subquery:
        if isinstance(expression, exp.Subquery):
            return expression
        return expression.subquery(copy=False)

    # Skip replacement of variables *inside* inner block statements; these are done for each individual statement later.
    if isinstance(
        statement, (pgexp.PGBlock, pgexp.PGCase, pgexp.PGException, pgexp.PGIf, pgexp.PGLoop, exp.WhileBlock)
    ):
        return

    if isinstance(statement, pgexp.PGForIn):
        for key in ("start", "end", "step", "query"):
            child = statement.args.get(key)
            if isinstance(child, exp.Expr):
                replace_variables_in_expression(child, query)
        return

    # Skip replacement of variables inside cursor declarations; cursors are instantiated when OPEN is executed.
    # e.g. if 'key' is an existing variable in `curs CURSOR (key VARCHAR) FOR SELECT UPPER(key) as name;`
    if isinstance(statement, pgexp.PGDeclareItem) and (
        statement.args.get("cursor") or statement.args.get("cursor_args")
    ):
        return

    for column in list(statement.find_all(exp.Column)):
        if column.parent is None:
            continue

        # If the column is on the LHS of an assignment or declaration, skip it.
        if isinstance(statement, (exp.PropertyEQ, pgexp.PGDeclareItem)):
            if column is statement.this or (
                isinstance(statement.this, exp.Expr) and column in statement.this.find_all(exp.Column)
            ):
                continue

        # If the column is after 'INTO', skip it.
        if isinstance(statement, pgexp.PGFetch):
            if column in statement.args.get("expressions", []):
                continue

        table_name = column.table

        if table_name:
            table_query = query.object_mapping.lookup_table_query(
                table=exp.to_table(table_name), raise_on_missing=False
            )
            if not table_query:
                variable = query.object_mapping.variables.get_variable(table_name, raise_on_missing=False)
                if variable is not None and isinstance(variable, exp.Query):
                    replacement = exp.Dot(this=_as_subquery(variable), expression=exp.to_identifier(column.name))
                    logger.debug(
                        f"Replacing field access '{column.sql(query.dialect)}' with '{replacement.sql(query.dialect)}'"
                    )
                    column.replace(replacement)
                    continue

        if not table_name:
            variable = query.object_mapping.variables.get_variable(column.name, raise_on_missing=False)
            if variable is not None:
                logger.debug(f"Replacing column '{column.name}' with variable '{str(variable)}'")
                column.replace(variable.copy())
