from __future__ import annotations

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.models.query.base_query import Query
from sqlleaf.util import column, iterators
from sqlleaf.util import expression as ex
from sqlleaf.util.log import transformation

# The alias sqlglot's qualify() gives to an unaliased VALUES
VALUES_ALIAS = "_values"

# Parent nodes that directly own alias column names for table-position VALUES.
# Example: `FROM VALUES (1) AS v(a)` resolves the explicit output name `a`.
_DIRECT_VALUES_SOURCE_PARENTS = (exp.From, exp.Join, exp.Delete, exp.Merge)


@transformation
def unnest_values_inside_select(statement: exp.Expr) -> None:
    """
    Remove direct `SELECT * FROM (VALUES (...))` wrappers, including nested ones.

    Example:
        `SELECT 1 UNION SELECT * FROM (VALUES (2)) AS _values` becomes `SELECT 1 UNION VALUES (2)`.
    """
    for values_expr in list(statement.find_all(exp.Values)):
        alias = values_expr.args.get("alias")
        if alias and alias.name != VALUES_ALIAS:
            continue

        wrapper: exp.Expr = values_expr
        while isinstance(wrapper.parent, exp.From):
            select = wrapper.parent.parent
            if not (isinstance(select, exp.Select) and select.parent and select.is_star):
                break

            if select.args.get("joins") or select.args.get("laterals"):
                break

            wrapper = select
            if isinstance(select.parent, exp.Subquery) and isinstance(select.parent.parent, exp.From):
                if select.parent.alias_column_names:
                    break
                wrapper = select.parent

        if wrapper is not values_expr:
            if isinstance(wrapper, exp.Subquery):
                wrapper = wrapper.this
            if alias:
                alias.pop()
            wrapper.replace(values_expr)


@transformation
def normalize_values(query: Query, expr: exp.Expr) -> exp.Expr:
    """
    Convert a VALUES() statement into a SELECT .. UNION statement.
    This handles two cases:
    - When it is a top-level query (e.g. INSERT .. VALUES, CTAS .. VALUES)
    - When it is inside another query, e.g. nested in an expression
    """
    if isinstance(expr, exp.Values):
        return _rewrite_values_expression(query, expr=expr, statement=expr)

    # Rewrite every Values occurrence, innermost first, since rewriting an outer one copies the values inside it
    for values in reversed(list(expr.find_all(exp.Values))):
        _dispatch_values(query, values)
    return expr


def _dispatch_values(query: Query, values: exp.Values) -> None:
    """
    Rewrite a single exp.Values node according to its surrounding context, if it is in a supported position.

    Example:
        `INSERT INTO t VALUES (1)` -> `INSERT INTO t SELECT 1 AS column1`
        `SELECT * FROM (VALUES (1)) AS v(a)` -> `SELECT * FROM (SELECT 1 AS a) AS v`
    """
    parent = values.parent

    # The source of an INSERT or CREATE ... AS, an operand of a set operation, or a CTE body
    if isinstance(parent, (exp.Insert, exp.Create, exp.SetOperation, exp.CTE)):
        _rewrite_values_expression(query, values, parent)
        return

    # Otherwise it is in a table position, or it is left alone
    _rewrite_values_in_table_position(values, query.dialect)


@transformation
def _rewrite_values_in_table_position(expr: exp.Values, dialect: str) -> None:
    """
    Rewrite VALUES used in FROM/JOIN/LATERAL positions. Does nothing for any other position.

    Supports both:
    - Subquery(Values), which updates the inner expression and preserves the outer alias/columns.
    - Direct 'From(Values)' or 'Join(Values)' on a SELECT/UPDATE/DELETE, or the USING source of a MERGE, which wraps it in a subquery and moves the alias.
    - 'Table(Values)' in an UPDATE join, which becomes a Subquery while preserving the alias and joins.

    Example:
        `SELECT * FROM (VALUES (1)) AS v(a)` -> `SELECT * FROM (SELECT 1 AS a) AS v(a)`
        `UPDATE t SET x = v.a FROM VALUES (1) AS v(a)` -> `... FROM (SELECT 1 AS a) AS v(a)`
    """
    parent = expr.parent
    if not isinstance(parent, (*_DIRECT_VALUES_SOURCE_PARENTS, exp.Subquery, exp.Table)):
        return

    converted: exp.Select | exp.Union | exp.Subquery = _convert_values_to_select_expr(
        expr, _resolve_column_names(expr, dialect, parent)
    )

    # UPDATE containing with joins store the VALUES alias and joins on a Table wrapper; replace it with a Subquery.
    if isinstance(parent, exp.Table):
        converted = converted.subquery()
        converted.set("alias", parent.args.get("alias"))
        converted.set("joins", parent.args.get("joins"))
        parent.replace(converted)
        return

    # SELECT/UPDATE/DELETE FROM VALUES ... needs a subquery, which takes over the alias
    if isinstance(parent, _DIRECT_VALUES_SOURCE_PARENTS):
        converted = converted.subquery()
        if alias := expr.args.get("alias"):
            converted.set("alias", alias.pop())

    expr.replace(converted)


def _resolve_column_names(values: exp.Values, dialect: str, parent: exp.Expr) -> list[str]:
    """
    Resolve the output column names of a VALUES from the expression holding it, falling back to the dialect's defaults.

    Example:
        `INSERT INTO t (a, b) VALUES (1, 2)` -> `["a", "b"]`
        `WITH c(x) AS (VALUES (1))` -> `["x"]`
        `INSERT INTO t VALUES (1, 2)` -> `["column1", "column2"]` (`["column_0", "column_1"]` in MySQL)
    """
    defaults = list(iterators.default_column_index_iterator(dialect, values.expressions[0].expressions))

    names: list[str] = []
    if isinstance(parent, exp.CTE):
        names = parent.alias_column_names

    elif isinstance(parent, exp.Subquery) and isinstance(parent.parent, exp.Lateral):
        names = parent.parent.alias_column_names
        if dialect == "postgres" and names:
            names = names + defaults[len(names) :]

    elif isinstance(parent, _DIRECT_VALUES_SOURCE_PARENTS):
        names = values.alias_column_names
        if dialect == "postgres" and names:
            names = names + defaults[len(names) :]

    elif isinstance(parent, (exp.Insert, exp.Create, exp.SetOperation)):
        names = [e.name for e in parent.this.expressions]

    return names or defaults


def _substitute_default_column_references(values: exp.Values, table_columns: list[exp.ColumnDef]) -> None:
    """
    Replace the column names used inside `INSERT ... VALUES (...)` statements
    with the referenced column's DEFAULT expression (or NULL), per MySQL's semantics for
    VALUES(column_name).

    This also applies when the column reference is nested inside another expression,
    e.g. VALUES(UPPER(name), age * 2).

    Example [given name's default is 5]:
        INSERT INTO t (name) VALUES (name)
    ->
        INSERT INTO t (name) SELECT 5 AS name
    """
    columns_by_name = {col.name: col for col in table_columns}
    for column_ref in list(values.find_all(exp.Column)):
        if col_def := columns_by_name.get(column_ref.name):
            column_ref.replace(column.get_column_default_expression(col_def))


def _apply_mysql_insert_defaults(query: Query, values: exp.Values, statement: exp.Insert) -> list[str]:
    """
    MySQL-only handling for INSERT ... VALUES lists:
    - Expand empty VALUES() to refer to all target columns so DEFAULTs can be applied.
    - Replace target column-name references in VALUES(...) with that column's DEFAULT (or NULL).
    - Drop the empty column list of `INSERT INTO t () VALUES ()`, which names no columns.

    Example:
      CREATE TABLE t(a INT DEFAULT 5, b INT);
      INSERT INTO t () VALUES();            -> INSERT INTO t SELECT 5 AS a, NULL AS b
      INSERT INTO t (a,b) VALUES(a, UPPER(b)) -> INSERT INTO t (a, b) SELECT 5 AS a, UPPER(NULL) AS b

    Returns the target column names when an empty VALUES() was expanded, otherwise an empty list.
    """
    columns: list[str] = []
    target = statement.this.this if isinstance(statement.this, exp.Schema) else statement.this
    table_query = query.object_mapping.lookup_table_query(target)
    if table_query:
        table_columns = table_query.get_column_defs()

        # Expand an empty tuple to reference all target columns so substitution can occur
        first_row = values.expressions[0] if values.expressions else None
        if isinstance(first_row, exp.Tuple) and not first_row.expressions:
            columns = [c.name for c in table_columns]
            first_row.set("expressions", [exp.column(c) for c in columns])

        _substitute_default_column_references(values, table_columns)

    if isinstance(statement.this, exp.Schema) and not statement.this.expressions:
        statement.this.replace(statement.this.this)

    return columns


@transformation
def _rewrite_values_expression(query: Query, expr: exp.Values, statement: exp.Expr) -> exp.Expr:
    """
    Convert a `VALUES(...)` expression inside a statement into a `SELECT ... UNION ALL SELECT ...`
    expression in-place.
    """
    columns = []
    if isinstance(statement, exp.Insert) and query.dialect == "mysql":
        columns = _apply_mysql_insert_defaults(query, expr, statement)

    columns = columns or _resolve_column_names(expr, query.dialect, statement)

    # Build the 'SELECT ... UNION ALL SELECT ...'
    new_statement = _convert_values_to_select_expr(values=expr, column_names=columns)

    # Rewrite the parent statement with the existing column list
    if isinstance(statement, exp.Values):
        statement = new_statement
    elif isinstance(statement, (exp.Insert, exp.Create, exp.CTE, exp.SetOperation)):
        expr.replace(new_statement)
    else:
        raise exception.InvalidQueryError(message=f"Unknown statement type: {statement.__class__}")

    return statement


def _convert_values_to_select_expr(
    values: exp.Values, column_names: list[str]
) -> exp.Select | exp.Union | exp.Subquery:
    """
    Convert an exp.Values into an unwrapped exp.Select or exp.Union, naming its columns with `column_names`.

    PostgreSQL whole-item stars are expanded in preprocess(), before this step assigns column names.

    Example: `VALUES (1, 2), (3, 4)` with `["a", "b"]` -> `SELECT 1 AS a, 2 AS b UNION ALL SELECT 3 AS a, 4 AS b`
    """
    selects = [
        exp.select(*[exp.alias_(val, col) for col, val in zip(column_names, row.expressions)])
        for row in values.expressions
    ]
    return exp.union(*selects, distinct=False) if len(selects) > 1 else selects[0]


@transformation
def simplify_row_in_values(statement: exp.Expr, dialect: str) -> None:
    """
    Simplify MySQL's `VALUES ROW(...)` table value constructor, where each ROW(...) is a row of
    the table rather than the ROW() function. sqlglot parses each such row as a one-element tuple
    wrapping a ROW call, so it is flattened into a plain tuple of columns.

    This only applies to MySQL. In PostgreSQL, ROW() is a function that produces a single record column.

    Example:
        VALUES ROW(1, 2), ROW(3, 4) -> VALUES (1, 2), (3, 4)
    """
    if dialect != "mysql":
        return

    for values_expr in statement.find_all(exp.Values):
        for tuple_node in values_expr.expressions:
            if isinstance(tuple_node, exp.Tuple) and len(tuple_node.expressions) == 1:
                inner = tuple_node.expressions[0]
                if ex.is_row_function(inner):
                    tuple_node.set("expressions", inner.expressions)
