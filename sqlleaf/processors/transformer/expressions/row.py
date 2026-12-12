from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from sqlglot import exp
from sqlglot.helper import ensure_list

from sqlleaf import exception, util
from sqlleaf.models.query import Query, UserDefinedFunctionQuery

if TYPE_CHECKING:
    from sqlleaf import mappings

logger = logging.getLogger("sqlleaf")


def add_parens_for_composite_field_access(statement: exp.Expr) -> None:
    """
    Ensure parentheses surround composite field dereference on expressions used with dot notation.

    Example:
        CAST(ROW(2) AS people).age -> (CAST(ROW(2) AS people)).age
    """
    for dot in statement.find_all(exp.Dot):
        left = dot.this
        if isinstance(left, exp.Cast) and util.is_row_function(left.this):
            dot.set("this", exp.Paren(this=left.copy()))


def simplify_row(statement: exp.Expr, query: Query) -> None:
    """
    Simplify occurrences of the ROW() function.

    ROW() is used to group multiple values into a single composite value. Its default output is an anonymous record.
    It can often be simplified depending on where it appears in a query. We focus on:
    - field access: `(ROW(e1, e2, e3)::my_type).field_n` -> `en AS field_n`
    - star access: `(ROW(e1, e2, e3)::my_type).*` -> `e1 AS a, e2 AS b, e3 AS c`

    Transformation is skipped when the ROW() cast is inside functions like UNNEST/ARRAY.
    """
    if row_nodes := _collect_row_functions(statement):
        _expand_row_cast_aliases(row_nodes, statement, query)
        _simplify_field_access(statement, query)


def _collect_row_functions(statement: exp.Expr) -> set[exp.Anonymous]:
    """
    Collect all ROW() expressions from the statement.
    """
    return {node for node in statement.find_all(exp.Anonymous) if node.name.upper() == "ROW"}


def _expand_row_cast_aliases(row_nodes: set[exp.Anonymous], statement: exp.Expr, query: Query) -> None:
    """
    Expand ROWs with casts into lists of columns, as well as expressions of the form '(alias_name).field'.

    Examples:
        `SELECT ROW(a, b)::my_type AS r` -> `SELECT a AS a, b AS b`
        `SELECT (r).a FROM (SELECT ROW(a, b)::my_type AS r) AS sub` -> `SELECT sub.a AS a FROM (SELECT a AS a, b AS b) AS sub`
    """
    for row_node in row_nodes:
        cast_node = row_node.parent
        if not isinstance(cast_node, exp.Cast):
            continue

        alias_node = cast_node.parent
        if not isinstance(alias_node, exp.Alias):
            continue

        if _is_inside_unnest(alias_node):
            continue

        if not _is_direct_select_expression(alias_node):
            continue

        to_type = cast_node.to.find(exp.Identifier)
        if to_type is None:
            continue

        fields = _lookup_type_fields(to_type.name, query)
        if not fields:
            continue

        row_exprs = cast_node.this.expressions

        _rewrite_field_references(alias_node, row_exprs, fields, statement)
        _expand_to_select_list(alias_node, row_exprs, fields)


def _simplify_field_access(statement: exp.Expr, query: Query) -> None:
    """
    Simplify field access patterns on ROW casts.

    Examples:
        `(ROW(a, b, c)::my_type).a` -> `a`
        `(ROW(a, b, c)::my_type).*` -> `a AS a, b AS b, c AS c`
        `(CASE WHEN x THEN ROW(a, b)::t ELSE ROW(0, 0)::t END).a` -> `CASE WHEN x THEN a ELSE 0 END`
    """
    for dot in list(statement.find_all(exp.Dot)):
        if dot.parent is None and dot is not statement:
            continue

        left = dot.this.unnest()
        right = dot.expression

        if util.is_row_function(left) and isinstance(right, exp.Star):
            _simplify_star_of_uncast_row(dot, left)
        else:
            _simplify_field_of_row_container(dot, left, right, query)


def _simplify_field_of_row_container(dot: exp.Dot, container: exp.Expr, right: exp.Expr, query: Query) -> None:
    """
    Handle field access of an expression built from rows of a known composite type, such as the element of an array of rows
    [(ARRAY_AGG(ROW(...)::my_type)[1]).field] or the value of a window function. Postgres only allows a field access on an
    expression that produces a row, so the access is applied to the field of every row inside the expression.

    Examples:
        `((ARRAY_AGG(ROW(a, b)::my_type))[1]).y` -> `(ARRAY_AGG(b))[1]`
        `(FIRST_VALUE(ROW(a, b)::my_type) OVER (ORDER BY c)).*` -> `FIRST_VALUE(a) OVER (ORDER BY c) AS x, FIRST_VALUE(b) OVER (ORDER BY c) AS y`
    """
    fields = _find_row_type_fields(container, query)
    if not fields:
        return

    if isinstance(right, exp.Star):
        projections = [_project_row_field(container, index) for index in range(len(fields))]
        if any(projection is None for projection in projections):
            return
        position = dot.parent if isinstance(dot.parent, exp.Alias) else dot
        _expand_to_select_list(position, projections, fields)
    elif (index := next((i for i, field in enumerate(fields) if field.lower() == right.name.lower()), None)) is not None:
        if (projection := _project_row_field(container, index)) is not None:
            dot.replace(projection)


def _find_row_type_fields(expr: exp.Expr, query: Query) -> list[str]:
    """
    The field names of the first composite type that a ROW() inside the expression is cast to, either directly [ROW(..)::t]
    or as the element of an array [ARRAY[ROW(..)]::t[]]. Empty if the type is not known.
    """
    for cast in expr.find_all(exp.Cast):
        if _is_row_cast(cast):
            row_type = cast.to
        elif is_composite_array_type(cast.to):
            row_type = cast.to.expressions[0]
        else:
            continue
        if (type_id := row_type.find(exp.Identifier)) and (fields := _lookup_type_fields(type_id.name, query)):
            return fields
    return []


def _project_row_field(expr: exp.Expr, index: int) -> exp.Expr | None:
    """
    The expression that results from accessing the field at `index` of the row(s) produced by `expr`. Every ROW() inside
    is replaced by its field, as the rows of the result are the rows that were passed in. Returns None for a function that
    can produce a different row (a UDF) and for any other expression that cannot be projected. `expr` is not modified.

    Examples:
        `ARRAY_AGG(ROW(a, b)::t)`, index=1 -> `ARRAY_AGG(b)`
        `COALESCE(ROW(a, b)::t, ROW(c, d)::t)`, index=0 -> `COALESCE(a, c)`
    """
    if _is_row_cast(expr):
        return _extract_field(expr, index)
    if util.is_row_function(expr):
        return expr.expressions[index].copy()

    if not any(util.is_row_function(node) for node in expr.find_all(exp.Anonymous)):
        return expr.copy()

    if isinstance(expr, exp.Anonymous):
        return None
    if isinstance(expr, exp.Cast):
        return _project_row_field(expr.this, index) if is_composite_array_type(expr.to) else None

    if isinstance(expr, exp.Subquery):
        inner = expr.unnest()
        if not isinstance(inner, exp.Select) or len(inner.expressions) != 1:
            return None
        if (projection := _project_row_field(inner.expressions[0].unalias(), index)) is None:
            return None
        new_subquery = expr.copy()
        new_subquery.unnest().set("expressions", [projection])
        return new_subquery

    projected = expr.copy()
    if isinstance(projected, exp.Case):
        # Only the results are rows. The conditions are not.
        children = [if_node.args["true"] for if_node in projected.args.get("ifs", [])] + ensure_list(projected.args.get("default"))
    else:
        children = [child for value in projected.args.values() for child in ensure_list(value) if isinstance(child, exp.Expr)]

    for child in children:
        if (projection := _project_row_field(child, index)) is None:
            return None
        child.replace(projection)
    return projected


def _simplify_star_of_uncast_row(dot: exp.Dot, row_node: exp.Anonymous) -> None:
    """
    Handle (ROW(e1, e2, e3)).* pattern without a typecast.

    In Postgres, the default aliases for ROW() fields accessed via .* are f1, f2, f3, ...

    Examples:
        `(ROW('Alice'::text, 25, 10.0)).*` -> `'Alice'::text AS f1, 25 AS f2, 10.0 AS f3`
    """
    aliases = [f"f{i + 1}" for i in range(len(row_node.expressions))]
    _expand_to_select_list(dot, row_node.expressions, aliases)


def _is_direct_select_expression(node: exp.Expr) -> bool:
    """Check if a node is a direct child of a SELECT expressions list.

    `SELECT <node>, ...` -> True
    `SELECT func(<node>)` -> False
    """
    return isinstance(node.parent, exp.Select) and node in node.parent.expressions


def _find_subquery_table_alias(select_parent: exp.Expr) -> str | None:
    """
    Walk up from a SELECT to find a Subquery or Lateral with an alias.
    """
    p = select_parent.parent
    while p is not None:
        if isinstance(p, (exp.Subquery, exp.Lateral)) and p.alias:
            return p.alias
        if isinstance(p, exp.CTE):
            break
        p = p.parent
    return None


def _rewrite_field_references(
    alias_node: exp.Alias, row_exprs: list[exp.Expr], fields: list[str], statement: exp.Expr
) -> None:
    """Rewrite (alias_name).field references to the associated column or expression.

    There are two cases to consider:
    1. When the ROW cast alias lives inside a subquery, dot references in the outer query
    are rewritten to qualified column references using the subquery's table alias.
    Given type `t` with fields (x, y):
        `SELECT (r).x FROM (SELECT ROW(a, b)::t AS r FROM t1) AS sub`
        -> `SELECT sub.x AS x FROM (SELECT a AS x, b AS y FROM t1) AS sub`

    2. When the ROW cast alias lives in a CTE or top-level query (no subquery alias),
    dot references are inlined with the original ROW expressions.
    Given type `t` with fields (x, y):
        `SELECT (r).x FROM (SELECT ROW(a + 1, b)::t AS r FROM t1)`
        -> `SELECT a + 1 AS x FROM (SELECT a + 1 AS x, b AS y FROM t1)`
    """
    subquery_table_alias = _find_subquery_table_alias(alias_node)

    for dot in statement.find_all(exp.Dot):
        inner_col = dot.this.unnest()
        dot_right = dot.expression
        if not (
            isinstance(inner_col, exp.Column)
            and inner_col.name == alias_node.alias
            and isinstance(dot_right, exp.Identifier)
            and dot_right.name in fields
        ):
            continue

        field_name = dot_right.name
        if subquery_table_alias:
            replacement = exp.alias_(exp.column(field_name, table=subquery_table_alias), field_name)
        else:
            field_idx = fields.index(field_name)
            replacement = exp.alias_(row_exprs[field_idx].copy(), field_name)
        dot.replace(replacement)


def _expand_to_select_list(node: exp.Expr, expressions: list[exp.Expr], aliases: list[str]) -> None:
    """
    Expand a node into multiple aliased expressions in its parent SELECT list.

    Example:
        `SELECT ROW(a, b)::my_type AS r` with expressions=[a, b] and aliases=["x", "y"]:
        `node` (the alias `r`) is replaced in-place -> `SELECT a AS x, b AS y`
    """
    if not _is_direct_select_expression(node):
        return

    select_node = node.parent
    idx = select_node.expressions.index(node)
    new_exprs = [exp.alias_(expressions[i].copy(), aliases[i]) for i in range(len(aliases))]
    select_node.set(
        "expressions",
        select_node.expressions[:idx] + new_exprs + select_node.expressions[idx + 1 :],
    )


def _is_row_cast(node: exp.Expr) -> bool:
    """
    Check if a node is a Cast of a ROW() to a USERDEFINED type.
    """
    return (
        isinstance(node, exp.Cast) and util.is_row_function(node.this) and node.to.this == exp.DataType.Type.USERDEFINED
    )


def is_row_cast_to_table(node: exp.Expr, object_mapping: mappings.ObjectMapping) -> bool:
    """
    Whether the expression is a ROW() cast to the row type of a known table.

    Examples:
        `ROW(1, 'a')::users` where `users` is a table -> True
        `ROW(1, 'a')::my_type` where `my_type` is a `CREATE TYPE` -> False
    """
    if not _is_row_cast(node):
        return False
    row_type = node.to.args.get("kind")
    return isinstance(row_type, exp.Identifier) and bool(
        object_mapping.lookup_table_query(table=exp.table_(row_type.name), raise_on_missing=False)
    )


def _is_inside_unnest(node: exp.Expr) -> bool:
    """
    Check if a node is nested inside an UNNEST or ARRAY expression.

    Examples:
        `UNNEST(ARRAY(SELECT ROW(a)::t FROM t1))` -> True
    """
    return node.find_ancestor(exp.Unnest, exp.Array) is not None


def _lookup_type_fields(type_name: str, query: Query) -> list[str]:
    """
    Return ordered field names for a composite type, which is either a `CREATE TYPE` or a table (every table is also a
    composite type in Postgres).

    Examples:
        Given a type `my_type` defined as `CREATE TYPE my_type AS (x INT, y TEXT)`:
        `_lookup_type_fields("my_type", query)` -> `["x", "y"]`
        `_lookup_type_fields("unknown_type", query)` -> `[]`
    """
    type_table = exp.Table(this=exp.to_identifier(type_name))
    type_query = query.object_mapping.lookup_type_query(
        table=type_table, raise_on_missing=False
    ) or query.object_mapping.lookup_table_query(table=type_table, raise_on_missing=False)
    if type_query is None:
        return []
    return [c.name for c in type_query.get_column_defs()]


def _extract_field(cast_node: exp.Cast, field_index: int) -> exp.Expr:
    """
    Return the k-th expression from the ROW() constructor.

    Example:
        `CAST(ROW(a, b, c) AS my_type), field_index=1` -> `b`
    """
    return cast_node.this.expressions[field_index].copy()


def transform_row_function_to_subquery(replacement_expr: exp.Expr, query: UserDefinedFunctionQuery) -> exp.Expr:
    """
    Transform a ROW() function into a subquery.

    Examples:
        Given a table `my_table` with two columns:
        `CASE WHEN flag THEN ROW(1, 'abc')::my_table END` -> `CASE WHEN flag THEN (SELECT 1, 'abc') END`
        `SELECT ROW(1, 'abc')::my_table` -> `SELECT 1, 'abc'`
    """
    transformed = False

    for cast_node in list(replacement_expr.find_all(exp.Cast)):
        # Don't replace if it's being used for field access, as it's likely
        # already been handled or needs to be preserved.
        if (
            util.is_row_function(cast_node.this)
            and cast_node is not replacement_expr
            and not (isinstance(cast_node.parent, exp.Paren) and isinstance(cast_node.parent.parent, exp.Dot))
        ):
            if (new_root := transform_row_to_subquery(cast_node, replacement_expr, query)) is not None:
                transformed = True
                replacement_expr = new_root
    if transformed:
        logger.debug(f"Replaced ROW() to subquery: {replacement_expr.sql(dialect='postgres')}")
    return replacement_expr


def transform_row_to_subquery(
    node: exp.Cast, replacement_expr: exp.Expr, query: UserDefinedFunctionQuery
) -> exp.Expr | None:
    """
    Transforms the ROW(...)::table_name pattern into a SELECT subquery. `node` must be a descendant of `replacement_expr`.

    Returns the root of the expression after the transformation, which is `replacement_expr` unless the root itself was
    replaced. Returns None if nothing was transformed.

    Example:
        Query: `SELECT ROW(1, 'abc')::my_table` where `my_table` has two columns.
        Result: `ROW(1, 'abc')::my_table` -> `(SELECT 1, 'abc')`
    """
    # 1. Check if this is a ROW(...) cast to a known table
    type_name = node.to.sql().lower()
    table = exp.to_table(type_name)
    object_query = query.object_mapping.lookup_table_query(table=table, raise_on_missing=False)
    if not object_query:
        object_query = query.object_mapping.lookup_type_query(table=table, raise_on_missing=False)
        if not object_query:
            raise exception.MappingError(message=f"Unknown table or type in cast to ROW(): {type_name}")

    row_expr = node.this

    # Ensure column count matches
    columns = object_query.get_column_defs()
    if len(row_expr.expressions) != len(columns):
        return None

    # 2. Convert to SELECT
    new_node = exp.select(*(val.copy() for val in row_expr.expressions))

    # 3. Apply replacement, lifting if inside a single-expression SELECT
    parent = node.parent
    if isinstance(parent, exp.Select) and len(parent.expressions) == 1:
        if parent is replacement_expr:
            return new_node
        parent.replace(new_node)
    else:
        node.replace(exp.Paren(this=new_node))

    return replacement_expr


def is_composite_array_type(data_type: exp.DataType) -> bool:
    """
    Returns True if the data type is an array of a user-defined (composite) type, such as `users[]`.
    """
    return (
        data_type.is_type(exp.DataType.Type.ARRAY)
        and bool(data_type.expressions)
        and isinstance(data_type.expressions[0], exp.DataType)
        and data_type.expressions[0].this == exp.DataType.Type.USERDEFINED
    )
