from __future__ import annotations

import logging

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf import exception
from sqlleaf.util import column, expression as ex, iterators
from sqlleaf.models.query.base_query import Query
from sqlleaf.typing import E

logger = logging.getLogger("sqlleaf")


@transformation
def unnest_values_inside_select(statement: E, dialect: str) -> None:
    """
    Remove direct `SELECT * FROM (VALUES (...))` wrappers, including nested ones.

    Example:
        `SELECT 1 UNION SELECT * FROM (VALUES (2)) AS _values` becomes `SELECT 1 UNION VALUES (2)`.
    """
    for values_expr in statement.find_all(exp.Values):
        simplify_row_in_values(values_expr, dialect)
        alias = values_expr.args.get("alias")
        if alias and alias.name != "_values":
            continue

        wrapper = values_expr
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
        return rewrite_values_statement(query, expression=expr, statement=expr)

    # Walk the subtree and rewrite all Values occurrences
    unresolved: set[int] = set()
    while (values := _pick_next_values_node(expr, unresolved)) is not None:
        handled, expr = _dispatch_values(query, values, expr)
        if not handled:
            unresolved.add(id(values))
    return expr


def _dispatch_values(query: Query, values: exp.Values, expr: exp.Expr) -> tuple[bool, exp.Expr]:
    """
    Handle a single exp.Values node in its surrounding context.
    """
    # Determine if there is a CTE ancestor within the current statement scope
    cte = _cte_ancestor_in_scope(expr, values)
    if cte is not None:
        if cte.this is values:
            rewrite_values_statement(query, values, cte)
            return True, expr
        return False, expr

    parent = values.parent

    # VALUES is directly the expression of an INSERT
    if isinstance(parent, exp.Insert) and parent.expression is values:
        converted = rewrite_values_statement(query, values, parent)
        if isinstance(converted, exp.Insert) and (parent is expr):
            expr = converted
        return True, expr

    # VALUES is directly the expression of a CREATE ... AS
    if isinstance(parent, exp.Create) and parent.expression is values:
        rewrite_values_statement(query, values, parent)
        return True, expr

    # VALUES is one of the sides of a UNION
    if isinstance(parent, exp.SetOperation):
        rewrite_values_statement(query, values, parent)
        return True, expr

    # CTE body of a WITH that is not the statement's own (e.g. nested inside a subquery)
    if isinstance(parent, exp.CTE) and parent.this is values:
        rewrite_values_statement(query, values, parent)
        return True, expr

    # VALUES in a table position (wrapped by Subquery or direct FROM on SELECT/UPDATE)
    from_ancestor = values.find_ancestor(exp.From)
    if (
        values.find_ancestor(exp.Subquery) is not None
        or values.parent_select
        or (from_ancestor is not None and from_ancestor.this is values)
    ):
        return _rewrite_values_in_table_position(values, query.dialect), expr

    # Nothing matched: defer.
    return False, expr


def _pick_next_values_node(statement: exp.Expr, unresolved: set[int]) -> exp.Values | None:
    """
    Return the next exp.Values node in the statement not present in `unresolved`.
    """
    for candidate in statement.find_all(exp.Values):
        if id(candidate) not in unresolved:
            return candidate
    return None


def _cte_ancestor_in_scope(statement: exp.Expr, values: exp.Values) -> exp.CTE | None:
    """
    Return the enclosing CTE only if it belongs to the current statement's WITH clause.
    """
    cte = values.find_ancestor(exp.CTE)
    if not cte:
        return None

    # The WITH node that owns this CTE
    cte_with = cte.find_ancestor(exp.With)
    if not cte_with:
        return None

    # The CTE is in scope only if both WITHs are the same object
    statement_with = statement.args.get("with_")
    return cte if cte_with is statement_with else None


def _ensure_subquery(node: exp.Expr) -> exp.Subquery:
    """
    Ensure the given expression is wrapped in a Subquery.
    """
    return node if isinstance(node, exp.Subquery) else node.subquery()


def _unwrap_if_subquery(node: exp.Expr) -> exp.Expr:
    """
    If the given expression is a Subquery, return its inner expression; otherwise return as-is.
    """
    return node.this if isinstance(node, exp.Subquery) else node


def _preserve_alias(dst: exp.Expr, src: exp.Expr) -> None:
    """
    Copy alias from src to dst if src has one and dst doesn't.
    """
    alias = src.args.get("alias")
    if alias and not dst.args.get("alias"):
        dst.set("alias", alias)


def _rewrite_values_in_table_position(values: exp.Values, dialect: str) -> bool:
    """
    Rewrite VALUES used in FROM/JOIN/LATERAL positions.

    Supports both:
    - Subquery(Values), which updates the inner expression and preserves the outer alias/columns.
    - Direct 'From(Values)', which converts and transfers aliases.
    """
    outer_subquery = values.find_ancestor(exp.Subquery)
    column_names = None
    if outer_subquery is not None and outer_subquery.this is values and isinstance(outer_subquery.parent, exp.Lateral):
        column_names = outer_subquery.parent.alias_column_names
        if dialect == "postgres" and column_names:
            defaults = list(iterators.default_column_index_iterator(dialect, values.expressions[0].expressions))
            column_names = column_names + defaults[len(column_names):]

    converted = _values_to_select_expr(
        values=values,
        dialect=dialect,
        column_names=column_names,
    )

    # SELECT (VALUES ...)
    if outer_subquery is not None and outer_subquery.this is values:
        converted = _unwrap_if_subquery(converted)
        outer_subquery.set("this", converted)
        return True

    # SELECT/UPDATE/DELETE FROM (VALUES ...)
    # Case A: VALUES appears in a SELECT's FROM
    parent_select = values.parent_select
    from_ = parent_select and parent_select.args.get("from_")
    if from_ and from_.this is values:
        # Ensure we have a Subquery in FROM and preserve the alias/column names
        _preserve_alias(converted, values)
        from_.set("this", converted)
        return True

    # Case B: VALUES appears directly under a FROM of non-SELECT (e.g., UPDATE ... FROM (VALUES ...))
    from_ancestor = values.find_ancestor(exp.From)
    if from_ancestor is not None and from_ancestor.this is values:
        converted = _ensure_subquery(converted)
        _preserve_alias(converted, values)
        from_ancestor.set("this", converted)
        return True

    return False


def _resolve_values_column_names(parent: exp.Expr) -> list[str]:
    """
    Resolve column names for the expressions inside VALUES() based on its surrounding expressions.
    """
    columns = []
    if isinstance(parent, exp.CTE):
        columns = parent.alias_column_names
    elif not isinstance(parent, exp.Values):
        columns = [e.name for e in parent.this.expressions]

    # Returning empty will populate dialect defaults
    return list(columns)


def _substitute_default_column_references(query: Query, values: exp.Values, target_table: exp.Table | None) -> None:
    """
    Replace the column names used inside `INSERT ... VALUES (...)` statements
    with the referenced column's DEFAULT expression (or NULL), per MySQL's semantics for
    VALUES(column_name).

    This also applies when the column reference is nested inside another expression,
    e.g. VALUES(UPPER(name), age * 2).

    Example [given name's default is 5]:
        INSERT INTO (name) VALUES (name)
    ->
        INSERT INTO (name) SELECT 5 AS name
    """
    if target_table is None:
        return

    table_query = query.object_mapping.lookup_table_query(table=target_table, raise_on_missing=False)
    if not table_query:
        return

    table_columns = table_query.get_column_defs()
    table_column_names = {col.name for col in table_columns}

    for value_expr in values.expressions:
        if not isinstance(value_expr, exp.Tuple):
            continue

        # Replace each column with its default/generated expression
        for tuple_expr in value_expr.expressions:
            for column_ref in list(tuple_expr.find_all(exp.Column)):
                if column_ref.name in table_column_names:
                    col_def = next(c for c in table_columns if c.name == column_ref.name)
                    if default_constraint := column.get_column_constraint_expression(col_def):
                        column_ref.replace(default_constraint.this.copy())
                    else:
                        column_ref.replace(exp.Null())


def _rewrite_empty_values_or_values_with_column_names(
    query: Query, expression: exp.Values, statement: exp.Expr, columns: list[str]
) -> list[str]:
    """
    MySQL-only handling for INSERT ... VALUES lists:
    - Expand empty VALUES() to refer to all target columns so DEFAULTs can be applied.
    - Replace target column-name references in VALUES(...) with that column's DEFAULT (or NULL).

    Example:
      CREATE TABLE t(a INT DEFAULT 5, b INT);
      INSERT INTO t () VALUES();            -> SELECT 5 AS a, NULL AS b
      INSERT INTO t (a,b) VALUES(a, UPPER(b)) -> SELECT 5 AS a, UPPER(NULL) AS b
    """
    if isinstance(statement, exp.Insert) and query.dialect == "mysql":
        into_table = statement.find(exp.Table)

        # Expand an empty tuple to reference all target columns so substitution can occur
        if (
            expression.expressions
            and isinstance(expression.expressions[0], exp.Tuple)
            and len(expression.expressions[0].expressions) == 0
        ):
            table_query = (
                query.object_mapping.lookup_table_query(table=into_table, raise_on_missing=False)
                if into_table is not None
                else None
            )
            if table_query:
                # Replace the empty tuple values with references to each column name
                columns = [c.name for c in table_query.get_column_defs()]
                expression.expressions[0].set("expressions", [exp.column(c) for c in columns])

        _substitute_default_column_references(query, expression, into_table)

    return columns


def _rebuild_insert_with_expression(statement: exp.Insert, new_statement: exp.Expr) -> exp.Insert:
    """
    Rebuild an Insert node with a new source expression, preserving metadata.
    """
    into_table = statement.find(exp.Table)
    insert_columns = statement.this.expressions

    insert_expr = exp.insert(
        expression=new_statement,
        columns=insert_columns,
        into=into_table or statement.this,
        returning=statement.args.get("returning"),
    )
    insert_expr.set("conflict", statement.args.get("conflict"))
    insert_expr.set("with_", statement.args.get("with_"))
    statement.replace(insert_expr)
    return insert_expr


@transformation
def rewrite_values_statement(query: Query, expression: exp.Values, statement: E) -> E:
    """
    Convert a `VALUES(...)` statement into a `SELECT ... UNION ALL SELECT ...` statement
    and rewrite the parent statement in-place.
    """
    if not isinstance(expression, exp.Values):
        return statement

    columns = _resolve_values_column_names(statement)
    columns = _rewrite_empty_values_or_values_with_column_names(query, expression, statement, columns)

    # Build the 'SELECT ... UNION ALL SELECT ...'
    new_statement = _values_to_select_expr(
        values=expression,
        dialect=query.dialect,
        column_names=columns,
    )

    # Rewrite the parent statement with the existing column list
    if isinstance(statement, exp.Insert):
        statement = _rebuild_insert_with_expression(statement, new_statement)
    elif isinstance(statement, exp.Values):
        statement = new_statement
    elif isinstance(statement, (exp.Create, exp.CTE, exp.SetOperation)):
        if isinstance(statement, exp.CTE):
            new_statement = _unwrap_if_subquery(new_statement)
        expression.replace(new_statement)
    else:
        raise exception.InvalidQueryError(message=f"Unknown statement type: {statement.__class__}")

    return statement


def _values_to_select_expr(
    values: exp.Values,
    dialect: str,
    column_names: list[str] | None = None,
) -> exp.Select | exp.Union | exp.Subquery:
    """
    Convert an exp.Values into an exp.Select or exp.Union.

    PostgreSQL whole-item stars are expanded in preprocess(), before this step assigns column names.
    """
    values_lists: list[exp.Tuple] = values.expressions
    if not column_names:
        column_names = list(iterators.default_column_index_iterator(dialect, values_lists[0].expressions))

    selects = []
    for val_list in values_lists:
        row_vals = val_list.expressions
        cols = [exp.alias_(val, str(col)) for col, val in zip(column_names, row_vals)]
        selects.append(cols)

    if len(selects) > 1:
        new_selects = [exp.select(*select) for select in selects]
        return_expr = exp.union(*new_selects, distinct=False)
    else:
        return_expr = exp.select(*selects[0])

    # Wrap the query in a subquery if it's not a top-level statement
    return return_expr.subquery() if values.parent_select else return_expr


def simplify_row_in_values(values_expr: exp.Values, dialect: str) -> None:
    """
    Simplify MySQL's `VALUES ROW(...)` table value constructor, where each ROW(...) is a row of
    the table rather than the ROW() function. sqlglot parses each such row as a one-element tuple
    wrapping a ROW call, so it is flattened into a plain tuple of columns.

    This only applies to MySQL. In PostgreSQL, ROW() is a function that produces a single record column.

    Example:
        VALUES ROW(1, 2), ROW(3, 4) -> VALUES (1, 2), (3, 4)
    """
    if dialect == "mysql":
        for tuple_node in values_expr.expressions:
            if isinstance(tuple_node, exp.Tuple) and len(tuple_node.expressions) == 1:
                inner = tuple_node.expressions[0]
                if ex.is_row_function(inner):
                    tuple_node.set("expressions", [e.copy() for e in inner.expressions])
