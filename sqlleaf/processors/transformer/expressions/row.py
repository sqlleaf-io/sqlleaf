import logging

from sqlglot import exp
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import Scope

from sqlleaf import exception
from sqlleaf.models.query import Query, UserDefinedFunctionQuery
from sqlleaf.models.row_constructor import RowConstructor
from sqlleaf.processors.transformer.expressions.source_columns import SourceColumnsCache, resolve_source_columns
from sqlleaf.processors.typing.type_annotator import CompositeTypeAnnotator
from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.util import expression as ex
from sqlleaf.util.expression import (
    build_row_field_access,
    find_enclosing,
    get_row_alias,
    get_unnest,
    is_ambiguous_column,
    is_inside_unnest_or_array,
)
from sqlleaf.util.log import transformation
from sqlleaf.util.scope import build_row_scopes

logger = logging.getLogger("sqlleaf")


@transformation
def convert_tuples_to_rows(statement: exp.Expr, dialect: str) -> None:
    """
    Convert row-valued tuples into the `ROW(..)` function so later passes only handle one form.

    Tuples that are structural rather than values are kept: VALUES rows, the INSERT target/source tuple and the
    `UPDATE .. SET (a, b) = (..)` assignment, the `DISTINCT ON (..)` list and the operands of `OVERLAPS`.

    Example:
        `SELECT (1, 2), (a, b) IN ((1, 2))` -> `SELECT ROW(1, 2), ROW(a, b) IN (ROW(1, 2))`
    """
    if dialect != "postgres":
        return

    for node in list(statement.find_all(exp.Tuple)):
        parent = node.parent
        if isinstance(parent, (exp.Values, exp.Insert, exp.Schema, exp.Distinct, exp.Overlaps)):
            continue
        if isinstance(parent, exp.EQ) and isinstance(parent.parent, (exp.Update, exp.OnConflict)):
            continue

        node.replace(exp.Anonymous(this="ROW", expressions=node.expressions))


@transformation
def simplify_row(statement: exp.Expr, query: Query) -> None:
    """
    Simplify field access patterns on ROW casts.

    Examples:
        1. `(ROW(a, b, c)::my_type).a` -> `a`
        2. `(CASE WHEN x THEN ROW(a, b)::t ELSE ROW(0, 0)::t END).a` -> `CASE WHEN x THEN a ELSE 0 END`
        3. `(u).a` -> `u.a`
    """
    for dot in statement.find_all(exp.Dot):
        if dot.parent is None and dot is not statement:
            continue

        left = dot.this.unnest()
        right = dot.expression

        row = RowConstructor.from_expression(left, query.object_mapping)
        # Example 1
        if row is not None and row.is_complete:
            index = row.get_field_index(right.name)
            dot.replace(row.extract_field(index))

        # Example 2
        elif isinstance(left, exp.Case) and isinstance(right, exp.Identifier):
            _unnest_row_fields_inside_case_statement(dot, left, right, query.object_mapping)

        # Example 3
        elif _is_unwrappable_column_access(left, right, query.dialect):
            _unwrap_column_field_access(dot, left, right)


@transformation
def expand_whole_item_stars(statement: exp.Expr, mapping: ObjectMapping) -> None:
    """Expand PostgreSQL relation stars inside rows and VALUES before assigning output names.

    Example:
        `SELECT ROW(1, (p.*), 2) FROM items p` becomes `SELECT ROW(1, p.a, p.b, 2) FROM items p`.
    """
    if mapping.dialect != "postgres":
        return

    rows = [
        row
        for node in statement.find_all(exp.Tuple, exp.Anonymous)
        if (row := RowConstructor.from_expression(node, mapping))
        and any(_get_relation_star(item) is not None for item in row.items)
    ]
    if not rows:
        return

    scopes = build_row_scopes(statement)
    for scope in scopes.values():
        cache: SourceColumnsCache = {}
        for row in rows:
            if find_enclosing(row.node.parent, scopes) is not scope:
                continue

            items = _expand_row_items(row, scope, cache, mapping)
            if items != row.items:
                row.items = items


def _expand_row_items(
    row: RowConstructor,
    scope: Scope,
    cache: SourceColumnsCache,
    mapping: ObjectMapping,
) -> list[exp.Expr]:
    """
    Replace each relation star item of a row with one column per known field of its source.

    Items whose source columns are unknown are kept as they are; the source columns are cached per scope.

    Example:
        `ROW(1, p.*)` with `p(a, b)` -> `[1, p.a, p.b]`
    """
    items = []
    for item in row.items:
        star = _get_relation_star(item)
        if star is None:
            items.append(item)
            continue

        columns = resolve_source_columns(star.table, scope, mapping, cache)
        if columns is None:
            items.append(item)
            continue

        if columns:
            _add_columns_to_unnest(scope, star.table, columns)

        for name in columns:
            column = star.copy()
            column.set("this", _to_field_identifier(name))
            column.type = None  # the copied star's type is not the column's type
            items.append(column)
    return items


@transformation
def expand_expression_stars(statement: exp.Expr, mapping: ObjectMapping) -> None:
    """Expand known PostgreSQL composite expressions only in whole-item positions.

    Example:
        `SELECT (p.payload).* FROM items p` becomes `SELECT (p.payload).x, (p.payload).y`
        if the declared type of `payload` has fields `x` and `y`.
    """
    if mapping.dialect != "postgres":
        return

    dots = list(statement.find_all(exp.Dot))
    if not dots:
        return

    annotator = CompositeTypeAnnotator(statement, mapping)
    for dot in reversed(dots):
        left = dot.this.unnest()
        right = dot.expression
        if isinstance(left, exp.Identifier) or not isinstance(right, (exp.Star, exp.Identifier)):
            continue

        item, host, is_projection, is_whole_item = _is_whole_item(dot)
        if isinstance(right, exp.Star) and not is_whole_item:
            continue

        resolved = _resolve_dot_fields(dot, left, statement, annotator, mapping)
        if resolved is None:
            continue

        fields, row_alias, left = resolved
        row = RowConstructor.from_expression(left, mapping)
        if isinstance(right, exp.Identifier):
            _rewrite_dot_identifier(dot, left, right, fields, row_alias, row, host, is_whole_item)
        else:
            _expand_dot_star(item, host, left, fields, row_alias, row, is_projection, mapping)


def _is_whole_item(dot: exp.Dot) -> tuple[exp.Expr, exp.Expr, bool, bool]:
    """
    Locate the item a dot access occupies in its host, and whether that item is a whole projection or ROW field.

    Example: `SELECT ((p.payload).x) FROM items p` -> the item is the outer parentheses, hosted by the SELECT
    """
    item: exp.Expr = dot
    while isinstance(item.parent, exp.Paren):
        item = item.parent

    host = item.parent
    assert host is not None
    is_projection = isinstance(host, (exp.Select, exp.Returning)) and item.arg_key == "expressions"
    is_row_item = RowConstructor.is_row(host) and item.arg_key == "expressions"
    return item, host, is_projection, is_projection or is_row_item


def _resolve_dot_fields(
    dot: exp.Dot,
    left: exp.Expr,
    statement: exp.Expr,
    annotator: CompositeTypeAnnotator,
    mapping: ObjectMapping,
) -> tuple[list[exp.Identifier], exp.Identifier | None, exp.Expr] | None:
    """
    Resolve the declared fields of a dot operand, along with its row alias and the operand to access them on.

    Returns None when the operand's fields are unknown, so the dot access is left untouched.

    Examples:
        `(p).x` where `p` is a relation alias -> fields of `p`'s row, alias `p`, operand `p`
        `(make_pair()).x` with a declared return type -> the declared fields, no alias, operand unchanged
    """
    resolver = find_enclosing(dot, annotator.resolvers)
    row_source = _resolve_row_alias(left, resolver)

    if row_source is not None:
        row_alias, row_scope = row_source
        names = resolve_source_columns(row_alias.name, row_scope, mapping)
        if names is None:
            return None

        _add_columns_to_unnest(row_scope, row_alias.name, names)
        return [_to_field_identifier(name) for name in names], row_alias, left

    if (row := RowConstructor.from_expression(left, mapping)) and row.cast is None:
        return [_to_field_identifier(name) for name in row.field_names], None, left

    field_defs = annotator.fields_of(left, resolver)
    if field_defs is not None:
        fields = [field.this for field in field_defs]
    elif (
        isinstance(left, exp.Column)
        and (projected := _find_row_projection(statement, left))
        and (row := RowConstructor.from_expression(projected, mapping))
        and not row.has_star
    ):
        fields = [_to_field_identifier(name) for name in row.field_names]
    else:
        return None

    if isinstance(left, exp.Column) and not left.table and resolver and (table := resolver.get_table(left)):
        left = left.copy()
        left.set("table", table.copy())

    return fields, None, left


def _rewrite_dot_identifier(
    dot: exp.Dot,
    left: exp.Expr,
    right: exp.Identifier,
    fields: list[exp.Identifier],
    row_alias: exp.Identifier | None,
    row: RowConstructor | None,
    host: exp.Expr,
    is_whole_item: bool,
) -> None:
    """Replace `(row).field` with a direct field access when the field is declared, otherwise keep it.

    Example:
        `SELECT (p.payload).x FROM items p` keeps the access `(p.payload).x` when `x` is declared on `payload`.
    """
    is_typed_row_cast = isinstance(left, exp.Cast) and row is not None and row.is_typed
    if is_typed_row_cast and not (is_whole_item or isinstance(host, exp.Dot)):
        return

    value = _build_field_access(left, right, fields, row_alias, row)
    if not isinstance(value, exp.Dot) or isinstance(left, (exp.Column, exp.TableColumn)):
        if value != dot:
            dot.replace(value)


def _expand_dot_star(
    item: exp.Expr,
    host: exp.Expr,
    left: exp.Expr,
    fields: list[exp.Identifier],
    row_alias: exp.Identifier | None,
    row: RowConstructor | None,
    is_projection: bool,
    mapping: ObjectMapping,
) -> None:
    """Replace a `(row).*` item in its host list with one access per declared field.

    Example:
        `SELECT (p.payload).* FROM items p` becomes `SELECT (p.payload).x AS x, (p.payload).y AS y`
        when `payload` declares fields `x` and `y`.
    """
    values = [_build_field_access(left, field, fields, row_alias, row) for field in fields]
    if is_projection:
        values = [exp.Alias(this=value, alias=field.copy()) for value, field in zip(values, fields)]

    index = item.index
    if index is None:
        return

    items = host.expressions[:index] + values + host.expressions[index + 1 :]

    if host_row := RowConstructor.from_expression(host, mapping):
        host_row.items = items
    else:
        host.set("expressions", items)


def _resolve_row_alias(expr: exp.Expr, resolver: Resolver | None) -> tuple[exp.Identifier, Scope] | None:
    """Resolve a whole-row alias, including outer aliases visible to a scalar subquery.

    Example: `p` in `(SELECT p)` can refer to the outer `FROM items p`.
    """
    if resolver is None or not isinstance(expr, (exp.Column, exp.TableColumn)):
        return None

    for candidate in (resolver, *resolver.outer_resolvers()):
        if alias := get_row_alias(expr, candidate):
            return alias, candidate.scope

        if expr.args.get("table") or is_ambiguous_column(expr.name, candidate):
            break

    return None


def _build_field_access(
    left: exp.Expr,
    field: exp.Identifier,
    fields: list[exp.Identifier],
    row_alias: exp.Identifier | None,
    row: RowConstructor | None = None,
) -> exp.Expr:
    """Select a field without losing the operand's scope, e.g. `(make_pair()).x`.

    A relation alias instead becomes `p.x`; a literal row can provide its field directly, cast to the field's
    declared type when the row itself is cast (`(ROW(1.5)::t).x` -> `CAST(1.5 AS INT)` if `x` is an INT).
    """
    if row_alias is not None:
        return build_row_field_access(left, field, row_alias)

    if row is not None and len(row.items) == len(fields):
        return row.extract_field(next(i for i, name in enumerate(fields) if name.name == field.name))

    operand = left.copy()

    if not isinstance(operand, (exp.Subquery, exp.Bracket)):
        operand = exp.Paren(this=operand)
    return build_row_field_access(operand, field, None)


def _to_field_identifier(name: str) -> exp.Identifier:
    """
    Build an identifier for a field name, quoted only when it is mixed case so its case is preserved.

    Example: `a` -> `a`, `MixedCase` -> `"MixedCase"`
    """
    return exp.to_identifier(name, quoted=True if name != name.lower() else None)


def _add_columns_to_unnest(scope: Scope | None, name: str, columns: list[str]) -> None:
    """
    Retain inferred UNNEST names after the star that triggered inference is removed.

    Example:
        `UNNEST(ARRAY[p]) WITH ORDINALITY AS f` retains `f(a, b, ordinality)` after `ROW(f.*)` expands.
    """
    while scope is not None and name not in scope.sources:
        scope = scope.parent

    source = scope.sources.get(name) if scope else None
    if not isinstance(source, Scope):
        return

    relation = source.expression
    unnest = get_unnest(relation)
    if unnest is None:
        return

    identifiers = [_to_field_identifier(col) for col in columns]
    if unnest.args.get("offset"):
        unnest.set("offset", identifiers.pop())

    if alias := relation.args.get("alias"):
        alias.set("columns", identifiers)


def _get_relation_star(item: exp.Expr) -> exp.Column | None:
    """Find a relation star under optional parentheses, but not an expression star.

    Example:
        `((p.*))` yields `p.*`, while `(p).*` yields no relation star.
    """
    item = item.unnest()
    return item if isinstance(item, exp.Column) and item.is_star and item.table else None


def _is_unwrappable_column_access(left: exp.Expr, right: exp.Expr, dialect: str) -> bool:
    """
    Check if `(col).field` can be rewritten to `col.field`; Postgres only allows it for unqualified columns.

    Examples:
        `(u).a` -> True
        `(sub.r).b` in Postgres -> False
    """
    if not (isinstance(left, exp.Column) and isinstance(right, exp.Identifier)):
        return False
    return dialect != "postgres" or not left.table


def _unwrap_column_field_access(dot: exp.Dot, column: exp.Column, field: exp.Identifier) -> None:
    """
    Unwrap a `(col).field` into a plain `col.field` Column expression.

    In Postgres, `(u).a` is composite field access on a column alias; the parentheses
    are syntactic and should be removed before qualification so that the optimizer
    does not double-qualify the table name (e.g. `u.u.a`).

    Examples:
        `(u).a` -> `u.a`
        `(sub.r).b` -> `sub.r.b`
    """
    table = column.args.get("table")
    if table is not None:
        # col already has a table qualifier: keep as Dot(column, field)
        new_col: exp.Expr = exp.Dot(this=column.copy(), expression=field.copy())
    else:
        new_col = exp.column(field.name, table=column.name)
    dot.replace(new_col)


def _unnest_row_fields_inside_case_statement(
    dot: exp.Dot,
    case_node: exp.Case,
    right: exp.Identifier,
    mapping: ObjectMapping,
) -> None:
    """Unnest a row's fields when the rows are inside a CASE statements along with an outer field selector.

    Examples:
        `(CASE WHEN x > 1 THEN ROW(a, b)::t ELSE ROW(0, '')::t END).a` -> `CASE WHEN x > 1 THEN a ELSE 0 END`
    """
    if is_inside_unnest_or_array(dot):
        return

    branch_rows: list[RowConstructor] = []
    for if_node in case_node.args.get("ifs", []):
        row = _get_complete_row(if_node.args.get("true"), mapping)
        if row is None:
            return

        branch_rows.append(row)

    default_row = _get_complete_row(case_node.args.get("default"), mapping)
    if not branch_rows or default_row is None:
        return

    field_index = branch_rows[0].get_field_index(right.name)
    dot.replace(_replace_row_casts_in_case(case_node, field_index, mapping))


def _get_complete_row(expr: exp.Expr | None, mapping: ObjectMapping) -> RowConstructor | None:
    """
    Wrap `ROW(..)::user_type` without star items, or return None for anything else.

    Examples:
        `(ROW(a, b)::my_type)` -> RowConstructor, `ROW(a, b)` -> None
    """
    row = RowConstructor.from_expression(expr, mapping) if expr is not None else None
    return row if row is not None and row.is_complete else None


def _replace_row_casts_in_case(case_node: exp.Case, field_index: int, mapping: ObjectMapping) -> exp.Case:
    """
    Replace every Cast(ROW(...), my_type) inside a Case expression with
    the field_index-th ROW argument.

    Examples:
        `CASE WHEN x THEN ROW(a, b)::t ELSE ROW(0, '')::t END, field_index=0` -> `CASE WHEN x THEN a ELSE 0 END`
    """
    new_case = case_node.copy()
    for cast in new_case.find_all(exp.Cast):
        row = RowConstructor.from_expression(cast, mapping)
        if row is not None and row.is_typed:
            cast.replace(row.extract_field(field_index))
    return new_case


def convert_row_function_to_subquery(replacement_expr: exp.Expr, query: UserDefinedFunctionQuery) -> exp.Expr:
    """
    Transform a ROW() function into a subquery.

    Examples:
        Given a table `my_table` with two columns:
        `CASE WHEN flag THEN ROW(1, 'abc')::my_table END` -> `CASE WHEN flag THEN (SELECT 1, 'abc') END`
        `SELECT ROW(1, 'abc')::my_table` -> `SELECT 1, 'abc'`
    """
    transformed = False

    for cast_node in list(replacement_expr.find_all(exp.Cast)):
        row_expr = cast_node.this
        if not ex.is_row_function(row_expr):
            continue

        # Don't replace if it's being used for field access, as it's likely
        # already been handled or needs to be preserved.
        if not _is_field_access_operand(cast_node) and cast_node is not replacement_expr:
            new_expr = _convert_row_to_subquery(cast_node, replacement_expr, query)
            if new_expr:
                transformed = True
                replacement_expr = new_expr

    if transformed:
        logger.debug(f"Replaced ROW() with subquery: {replacement_expr.sql(dialect='postgres')}")
    return replacement_expr


def _is_field_access_operand(node: exp.Expr) -> bool:
    """
    Check if a node is the parenthesized operand of a field access.

    Examples:
        `(ROW(1, 2)::t).a` -> True for the cast
        `SELECT ROW(1, 2)::t` -> False
    """
    return isinstance(node.parent, exp.Paren) and isinstance(node.parent.parent, exp.Dot)


def _convert_row_to_subquery(
    node: exp.Cast, replacement_expr: exp.Expr, query: UserDefinedFunctionQuery
) -> exp.Select | None:
    """
    Converts the ROW(...)::table_name pattern into a SELECT subquery.

    Example:
        Query: `SELECT ROW(1, 'abc')::my_table` where `my_table` has two columns.
        Result: `ROW(1, 'abc')::my_table` -> `(SELECT 1, 'abc')`
    """
    # 1. Check if this is a ROW(...) cast to a known table
    data_type = node.args.get("to")
    if not isinstance(data_type, exp.DataType):
        return None

    row = RowConstructor.from_expression(node, query.object_mapping)
    if row is None or not row.is_function:
        return None

    if not row.field_defs:
        raise exception.MappingError(message=f"Unknown table or type in cast to ROW(): {data_type.sql().lower()}")

    if len(row.items) != len(row.field_defs):
        return None

    new_node = exp.select(*(val.copy() for val in row.items))

    # 3. Apply replacement, lifting if inside a single-expression SELECT
    parent = node.parent
    if isinstance(parent, exp.Select) and len(parent.expressions) == 1 and parent is replacement_expr:
        return new_node

    return None


def rewrite_anonymous_row_field_access(statement: exp.Expr, query: UserDefinedFunctionQuery) -> None:
    """
    Rewrites named field access on an inlined anonymous `ROW(...)` to its positional name, because Postgres
    only exposes the fields of an anonymous record as `f1`, `f2`, ...

    Example:
        Given `get_pairs()` declared as `RETURNS TABLE(first_name TEXT, last_name TEXT)`:
            Before: WITH c AS (SELECT ROW('a', 'b') AS p) SELECT (c.p).first_name FROM c
            After:  WITH c AS (SELECT ROW('a', 'b') AS p) SELECT (c.p).f1 FROM c
    """
    names = [column.name for column in query.return_columns]

    for dot in list(statement.find_all(exp.Dot)):
        row = _find_row_projection(statement, dot.this)
        if row is None or len(row.expressions) != len(names):
            continue

        if dot.arg_key == "expressions" and isinstance(dot.expression, exp.Star):
            _expand_row_star_alias(dot, names)
        elif dot.expression.name in names:
            field = dot.expression.name
            dot.set("expression", exp.to_identifier(ex.build_field_name(names.index(field) + 1)))

            if dot.arg_key == "expressions":
                dot.replace(exp.alias_(dot.copy(), field))


def _expand_row_star_alias(dot: exp.Dot, names: list[str]) -> None:
    """
    Expands a `(x.p).*` alias to an inlined anonymous `ROW(...)` into one aliased positional field per
    output column, because the optimizer cannot expand a star over an anonymous record.

    Example:
        Given `get_pairs()` declared as `RETURNS TABLE(first_name TEXT, last_name TEXT)`:
            Before: SELECT (s.p).* FROM (SELECT ROW('a', 'b') AS p) s
            After:  SELECT (s.p).f1 AS first_name, (s.p).f2 AS last_name FROM (SELECT ROW('a', 'b') AS p) s
    """
    fields = [
        exp.alias_(exp.Dot(this=dot.this.copy(), expression=exp.to_identifier(ex.build_field_name(index))), name)
        for index, name in enumerate(names, start=1)
    ]
    select = dot.parent
    index = dot.index
    if select is None or index is None:
        return

    select.set("expressions", select.expressions[:index] + fields + select.expressions[index + 1 :])


def _find_row_projection(statement: exp.Expr, operand: exp.Expr) -> exp.Expr | None:
    """
    Returns the `ROW(...)` behind an operand: an inlined subquery, or a column of a CTE or derived table
    (unwrapping a scalar subquery).

    Example:
        Given `WITH c AS (SELECT (SELECT ROW('a', 'b')) AS p) SELECT ...`:
            `_find_row_projection(statement, c.p)` -> `ROW('a', 'b')`
        Given `(SELECT ROW('a', 'b') FROM items) .a`:
            `_find_row_projection(statement, SELECT ROW('a', 'b') FROM items)` -> `ROW('a', 'b')`
    """
    while isinstance(operand, (exp.Paren, exp.Subquery)):
        operand = operand.this

    if not isinstance(operand, exp.Column):
        return None

    for source in statement.find_all(exp.CTE, exp.Subquery):
        if source.alias != operand.table or not isinstance(source.this, exp.Select):
            continue

        for projection in source.this.expressions:
            if projection.alias_or_name == operand.name:
                value = projection.unalias().unnest()
                if isinstance(value, exp.Select):
                    value = value.expressions[0]
                return value if ex.is_row_function(value) else None

    return None


@transformation
def add_parens_for_composite_field_access(statement: exp.Expr, dialect: str) -> None:
    """
    Ensure parentheses surround composite field dereference on expressions used with dot notation.

    Example:
        CAST(ROW(2) AS people).age -> (CAST(ROW(2) AS people)).age
        PostgreSQL's `(p).*` stays distinguishable from the relation star `p.*`.
    """
    for dot in statement.find_all(exp.Dot):
        left = dot.this
        is_row_cast = isinstance(left, exp.Cast) and ex.is_row_function(left.this)
        if is_row_cast or (dialect == "postgres" and _needs_composite_parens(dot)):
            dot.set("this", exp.Paren(this=left.copy()))


def _needs_composite_parens(dot: exp.Dot) -> bool:
    """
    Check if the left side of a PostgreSQL `<expr>.field` or `<expr>.*` access must be wrapped in parentheses.

    Examples:
        `make_pair().x` -> True
        `p.x` (a plain relation-qualified column) -> False
    """
    left = dot.this
    if not isinstance(dot.expression, (exp.Identifier, exp.Star)):
        return False
    if isinstance(left, (exp.Identifier, exp.Paren, exp.Subquery, exp.Bracket)):
        return False
    return not (isinstance(left, exp.Dot) and all(isinstance(part, exp.Identifier) for part in left.parts))


def wrap_composite_return(replacement_expr: exp.Select, query: UserDefinedFunctionQuery) -> exp.Select:
    """
    Wraps the projections of a scalar UDF body in `ROW(...)` so the call evaluates to a single value:
    `ROW(...)::<return type>` for a named composite type, or an uncast `ROW(...)` (an anonymous record)
    for a function with several `RETURNS TABLE`/`OUT` columns.

    Example:
        Given `get_users()` declared as `RETURNS person` with body `SELECT m.* FROM users m LIMIT 1`:
            -> SELECT ROW(m.*)::person FROM users AS m LIMIT 1
        Given `get_pairs()` declared as `RETURNS TABLE(a TEXT, b TEXT)` with body `SELECT 'x', 'y'`:
            -> SELECT ROW('x', 'y')
    """
    return_type = query.return_type
    if return_type is None or not query.return_columns:
        return replacement_expr

    is_record = not return_type.args.get("kind")
    if is_record and len(query.return_columns) < 2:
        return replacement_expr

    projections = [projection.unalias().copy() for projection in replacement_expr.selects]
    if len(projections) == 1 and isinstance(projections[0], exp.Cast) and projections[0].to == return_type:
        return replacement_expr

    row = exp.func("ROW", *projections, dialect=query.dialect)
    if not is_record:
        row = exp.Cast(this=row, to=return_type.copy())

    replacement_expr = replacement_expr.copy()
    replacement_expr.set("expressions", [row])

    return replacement_expr


def build_row_select(body: exp.Select, query: UserDefinedFunctionQuery) -> exp.Select:
    """
    Builds the select producing the row of a set-returning call, with its projection not yet aliased.

    Example:
        Given `get_pairs()` declared as `RETURNS TABLE(a INT, b TEXT)` with body
        `SELECT p.a, p.b FROM items p`
        ->
        SELECT ROW(p.a, p.b) FROM items AS p
    """
    if len(query.return_columns) == 1:
        row_select = body.copy()
        row_select.set("expressions", [row_select.expressions[0].unalias()])
        return row_select

    row_select = wrap_composite_return(body, query)
    row = row_select.expressions[0]
    row_select.set("expressions", [row.this if isinstance(row, exp.Cast) else row])
    return row_select
