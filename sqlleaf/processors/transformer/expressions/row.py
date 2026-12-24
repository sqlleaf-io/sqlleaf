import logging
from collections import defaultdict

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from sqlleaf.util.log import transformation
from sqlleaf import exception
from sqlleaf.util import expression as ex
from sqlleaf.mappings import ObjectMapping
from sqlleaf.models.query import Query, UserDefinedFunctionQuery
from sqlleaf.models.row_constructor import RowConstructor
from sqlleaf.util.expression import (
    build_row_field_access,
    find_enclosing_scope,
    get_unnest,
)
from sqlleaf.processors.binder import RelationBinder, RelationSymbol
from sqlleaf.processors.typing.type_annotator import CompositeTypeAnnotator

logger = logging.getLogger("sqlleaf")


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
        is_postgres_access = (
            dialect == "postgres"
            and isinstance(dot.expression, (exp.Identifier, exp.Star))
            and not isinstance(left, (exp.Identifier, exp.Paren, exp.Subquery, exp.Bracket))
            and not (isinstance(left, exp.Dot) and all(isinstance(part, exp.Identifier) for part in left.parts))
        )
        if is_row_cast or is_postgres_access:
            dot.set("this", exp.Paren(this=left.copy()))


@transformation
def convert_tuples_to_rows(statement: exp.Expr, dialect: str) -> None:
    """
    Rewrite row-valued tuples into the `ROW(..)` function so later passes only handle one form.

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
        if isinstance(parent, exp.EQ) and isinstance(parent.parent, exp.Update):
            continue
        node.replace(exp.Anonymous(this="ROW", expressions=node.expressions))


@transformation
def simplify_row(statement: exp.Expr, query: Query) -> None:
    """
    Simplify occurrences of the ROW() function.

    ROW() is used to group multiple values into a single composite value. Its default output is an anonymous record.
    It can often be simplified depending on where it appears in a query. We focus on:
    - field access: `(ROW(e1, e2, e3)::my_type).field_n` -> `en AS field_n`
    - star access: `(ROW(e1, e2, e3)::my_type).*` -> `e1 AS a, e2 AS b, e3 AS c`

    Transformation is skipped when the ROW() cast is inside functions like UNNEST/ARRAY.
    """
    if rows := _collect_row_functions(statement, query.object_mapping):
        _expand_row_cast_aliases(rows, statement, RelationBinder(statement, query.object_mapping))
        _simplify_field_access(statement, query)


@transformation
def expand_whole_item_stars(statement: exp.Expr, mapping: ObjectMapping, binder: RelationBinder | None = None) -> None:
    """Expand PostgreSQL relation stars inside rows and VALUES before assigning output names.

    Return whether any row changed, so callers can finish simplifying its field access.

    Example:
        `SELECT ROW(1, (p.*), 2) FROM items p` becomes `SELECT ROW(1, p.a, p.b, 2) FROM items p`.
    """
    if mapping.dialect != "postgres":
        return

    rows = [
        row for node in statement.find_all(exp.Tuple, exp.Anonymous)
        if (row := RowConstructor.from_expression(node, mapping))
        and any(_get_relation_star(item) is not None for item in row.items)
    ]
    if not rows:
        return

    binder = binder or RelationBinder(statement, mapping)
    scopes = binder.scopes
    rows_by_scope = defaultdict(list)
    for row in rows:
        scope = find_enclosing_scope(row.node.parent, scopes)
        if scope is not None:
            rows_by_scope[id(scope)].append(row)

    for scope in scopes.values():
        columns_by_source = {}
        for row in rows_by_scope[id(scope)]:
            items = []
            for item in row.items:
                star = _get_relation_star(item)
                if star is None:
                    items.append(item)
                    continue
                if star.table not in columns_by_source:
                    symbol = binder.symbol_for_alias(star.table, scope)
                    names = None if symbol is None else symbol.columns
                    columns_by_source[star.table] = names
                    if names:
                        _preserve_unnest_columns(symbol, names)
                columns = columns_by_source[star.table]
                if columns is None:
                    items.append(item)
                    continue
                for name in columns:
                    column = star.copy()
                    column.set("this", exp.to_identifier(name, quoted=True if name != name.lower() else None))
                    column.type = None  # the copied star's type is not the column's type
                    items.append(column)

            if items != row.items:
                row.items = items
                binder.invalidate()


@transformation
def expand_expression_stars(statement: exp.Expr, mapping: ObjectMapping, binder: RelationBinder | None = None) -> None:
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
    binder = binder or RelationBinder(statement, mapping)
    annotator = CompositeTypeAnnotator(statement, mapping, binder)
    for dot in reversed(dots):
        left = dot.this.unnest()
        right = dot.expression
        if isinstance(left, exp.Identifier) or not isinstance(right, (exp.Star, exp.Identifier)):
            continue
        item = dot
        while isinstance(item.parent, exp.Paren):
            item = item.parent
        host = item.parent
        is_projection = isinstance(host, (exp.Select, exp.Returning)) and item.arg_key == "expressions"
        is_row_item = RowConstructor.is_row(host) and item.arg_key == "expressions"
        is_whole_item = is_projection or is_row_item
        if isinstance(right, exp.Star) and not is_whole_item:
            continue

        resolver = find_enclosing_scope(dot, annotator.resolvers)
        # The annotator's scopes are used, because `binder.refresh()` below makes the binder build new ones
        row_source = binder.find_whole_row_reference(left, resolver.scope) if resolver is not None else None
        row_alias = None
        if row_source is not None:
            row_alias, symbol = row_source
            names = symbol.columns
            if names is None:
                continue
            _preserve_unnest_columns(symbol, names)
            fields = [exp.to_identifier(name, quoted=True if name != name.lower() else None) for name in names]
        elif (row := RowConstructor.from_expression(left, mapping)) and row.cast is None:
            if row.has_star:
                continue
            fields = [exp.to_identifier(name) for name in row.field_names]
        else:
            field_defs = annotator.fields_of(left, resolver)
            if field_defs is not None:
                fields = [field.this for field in field_defs]
            elif (
                isinstance(left, exp.Column)
                and (projected := find_row_projection(binder, left))
                and (row := RowConstructor.from_expression(projected, mapping))
                and not row.has_star
            ):
                fields = [exp.to_identifier(name) for name in row.field_names]
            else:
                continue
            if isinstance(left, exp.Column) and not left.table and resolver and (table := resolver.get_table(left)):
                left = left.copy()
                left.set("table", table.copy())

        row = RowConstructor.from_expression(left, mapping)
        if isinstance(right, exp.Identifier):
            _expand_dot_identifier(dot, left, right, fields, row_alias, row, host, is_whole_item)
        else:
            _expand_dot_star(item, host, left, fields, row_alias, row, is_projection, mapping)
        binder.invalidate()


def _expand_dot_identifier(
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
    if not any(field.name == right.name for field in fields):
        return
    if isinstance(left, exp.Cast) and row and row.is_typed and not (is_whole_item or isinstance(host, exp.Dot)):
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
    items = host.expressions[:index] + values + host.expressions[index + 1 :]
    if host_row := RowConstructor.from_expression(host, mapping):
        host_row.items = items
    else:
        host.set("expressions", items)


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


def _preserve_unnest_columns(symbol: RelationSymbol, columns: list[str]) -> None:
    """Retain inferred UNNEST names after the star that triggered inference is removed.

    Example:
        `UNNEST(ARRAY[p]) WITH ORDINALITY AS f` retains `f(a, b, ordinality)` after `ROW(f.*)` expands.
    """
    if not isinstance(symbol.relation, Scope):
        return
    relation = symbol.relation.expression
    unnest = get_unnest(relation)
    if unnest is None:
        return

    identifiers = [exp.to_identifier(col, quoted=True if col != col.lower() else None) for col in columns]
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


def _collect_row_functions(statement: exp.Expr, mapping: ObjectMapping) -> list[RowConstructor]:
    """
    Collect all ROW() expressions from the statement, along with the cast applied to each, if any.

    Example: `SELECT ROW(a)::t, ROW(b)` -> `[RowConstructor(ROW(a), cast=..), RowConstructor(ROW(b))]`
    """
    return [
        RowConstructor.from_expression(node.parent if isinstance(node.parent, exp.Cast) else node, mapping)
        for node in statement.find_all(exp.Anonymous)
        if ex.is_row_function(node)
    ]


@transformation
def _expand_row_cast_aliases(rows: list[RowConstructor], statement: exp.Expr, binder: RelationBinder) -> None:
    """
    Expand ROWs with casts into lists of columns, as well as expressions of the form '(alias_name).field'.

    The expansion is only valid when the alias is a column of a derived table (CTE, subquery or lateral) and every
    use of the alias is a field access. Whole-record uses keep the cast, as does a query that writes the record
    directly to a target (e.g. a composite column).

    Examples:
        `SELECT (r).a FROM (SELECT ROW(a, b)::my_type AS r) AS sub` -> `SELECT sub.a AS a FROM (SELECT a AS a, b AS b) AS sub`
        `SELECT r FROM (SELECT ROW(a, b)::my_type AS r) AS sub` -> unchanged
        `INSERT INTO dr SELECT ROW(a, b)::my_type AS r` -> unchanged
    """
    for row in rows:
        if row.has_star or row.cast is None:
            continue

        alias_node = row.cast.parent
        if not isinstance(alias_node, exp.Alias):
            continue

        if _is_inside_unnest(alias_node):
            continue

        if not _is_direct_select_expression(alias_node) or _is_inside_set_operation(alias_node):
            continue

        fields = row.field_names
        if not fields:
            continue

        owner = binder.find_enclosing_relation(alias_node)
        if owner is None:
            continue

        if not _is_only_used_for_field_access(alias_node, fields, statement, binder, owner):
            continue

        items = row.extract_fields()
        _rewrite_field_references(alias_node, items, fields, statement, binder, owner)
        _expand_owner_alias_columns(alias_node, fields, owner)
        _expand_to_select_list(alias_node, items, fields)
        # The relation now exposes the fields instead of the record column
        binder.invalidate()


@transformation
def _simplify_field_access(statement: exp.Expr, query: Query) -> None:
    """
    Simplify field access patterns on ROW casts.

    Examples:
        `(ROW(a, b, c)::my_type).a` -> `a`
        `(ROW(a, b, c)::my_type).*` -> `a AS a, b AS b, c AS c`
        `(CASE WHEN x THEN ROW(a, b)::t ELSE ROW(0, 0)::t END).a` -> `CASE WHEN x THEN a ELSE 0 END`
    """
    for dot in statement.find_all(exp.Dot):
        if dot.parent is None and dot is not statement:
            continue

        left = dot.this.unnest()
        right = dot.expression

        row = RowConstructor.from_expression(left, query.object_mapping)
        if row is not None and row.is_expandable:
            _simplify_field_of_row(dot, row, right)
        elif (
            row is not None
            and row.cast is None
            and row.is_function
            and isinstance(right, exp.Star)
            and not row.has_star
        ):
            _simplify_star_of_uncast_row(dot, row)
        elif isinstance(left, exp.Case) and isinstance(right, exp.Identifier):
            _simplify_field_of_case_row(dot, left, right, query.object_mapping)
        elif isinstance(left, exp.Column) and isinstance(right, exp.Identifier) and (
            query.dialect != "postgres" or not left.table
        ):
            _simplify_column_field_access(dot, left, right)


def _simplify_star_of_uncast_row(dot: exp.Dot, row: RowConstructor) -> None:
    """
    Handle (ROW(e1, e2, e3)).* pattern without a typecast.

    In Postgres, the default aliases for ROW() fields accessed via .* are f1, f2, f3, ...

    Examples:
        `(ROW('Alice'::text, 25, 10.0)).*` -> `'Alice'::text AS f1, 25 AS f2, 10.0 AS f3`
    """
    _expand_to_select_list(dot, row.items, row.field_names)


def _simplify_column_field_access(dot: exp.Dot, column: exp.Column, field: exp.Identifier) -> None:
    """
    Rewrite `(col).field` into a plain `col.field` Column expression.

    In Postgres, `(u).a` is composite field access on a column alias; the parentheses
    are syntactic and should be removed before qualification so that the optimizer
    does not double-qualify the table name (e.g. `u.u.a`).

    Examples:
        `(u).a` -> `u.a`
        `(sub.r).b` -> `sub.r.b` (handled by sqlglot as Dot)
    """
    table = column.args.get("table")
    if table is not None:
        # col already has a table qualifier: keep as Dot(column, field)
        new_col = exp.Dot(this=column.copy(), expression=field.copy())
    else:
        new_col = exp.column(field.name, table=column.name)
    dot.replace(new_col)


def _simplify_field_of_row(dot: exp.Dot, row: RowConstructor, right: exp.Expr) -> None:
    """
    Handle (ROW(...)::my_type).field or (ROW(...)::my_type).* patterns.

    Examples:
        `(ROW(a, b, c)::my_type).b` -> `b`
        `(ROW(a, b, c)::my_type).*` -> `a AS a, b AS b, c AS c`
    """
    if isinstance(right, exp.Star):
        if row.field_defs:
            _expand_to_select_list(dot, row.extract_fields(), row.field_names)
    elif (index := row.get_field_index(right.name)) is not None:
        dot.replace(row.extract_field(index))


def _simplify_field_of_case_row(
    dot: exp.Dot,
    case_node: exp.Case,
    right: exp.Identifier,
    mapping: ObjectMapping,
) -> None:
    """Simplify CASE statements when a field selector is used on its result.

    Examples:
        `(CASE WHEN x > 1 THEN ROW(a, b)::t ELSE ROW(0, '')::t END).a` -> `CASE WHEN x > 1 THEN a ELSE 0 END`
    """
    branch_rows: list[RowConstructor] = []
    for if_node in case_node.args.get("ifs", []):
        row = _get_expandable_row(if_node.args.get("true"), mapping)
        if row is None:
            return
        branch_rows.append(row)

    default_row = _get_expandable_row(case_node.args.get("default"), mapping)
    if not branch_rows or default_row is None:
        return

    if _is_inside_unnest(dot):
        return

    if (field_index := branch_rows[0].get_field_index(right.name)) is not None:
        dot.replace(_replace_row_casts_in_case(case_node, field_index, mapping))


def _expand_owner_alias_columns(alias_node: exp.Alias, fields: list[str], owner: RelationSymbol) -> None:
    """
    Replace the alias column that names an expanded ROW() cast with the field names, keeping the list positional.

    Example:
        `SELECT (q.r).a FROM (SELECT ROW(a, b)::t AS r FROM t1) AS q(r)` -> the alias list becomes `q(a, b)`
    """
    table_alias = owner.definition.args.get("alias")
    if not isinstance(table_alias, exp.TableAlias) or not table_alias.columns:
        return

    idx = alias_node.index
    columns = table_alias.columns
    if idx >= len(columns):
        return
    table_alias.set("columns", columns[:idx] + [exp.to_identifier(field) for field in fields] + columns[idx + 1 :])


def _get_output_name(alias_node: exp.Alias, owner: RelationSymbol) -> str:
    """
    The name the enclosing query sees for an aliased projection: the owner's alias column list renames it.

    Example: `r` for `x` in `(SELECT ROW(a, b)::t AS x) AS q(r)`, and `x` in `(SELECT ROW(a, b)::t AS x) AS q`.
    """
    table_alias = owner.definition.args.get("alias")
    columns = table_alias.columns if isinstance(table_alias, exp.TableAlias) else []
    return columns[alias_node.index].name if alias_node.index < len(columns) else alias_node.alias


def _is_reference_to_alias(column: exp.Column, alias_node: exp.Alias, binder: RelationBinder) -> bool:
    """Check that a column may read the output of `alias_node`, i.e. it is not bound to another relation.

    An unknown binding counts as a reference, which keeps the caller conservative.

    Example: given `(SELECT ROW(a, b)::t AS r) s, (SELECT 5 AS r) u`, `s.r` is a reference to the alias, `u.r` is not.
    """
    symbol = binder.find_defining_relation(column)
    if symbol is None:
        return True
    return isinstance(symbol.relation, Scope) and symbol.relation.expression is alias_node.parent


def _is_only_used_for_field_access(
    alias_node: exp.Alias, fields: list[str], statement: exp.Expr, binder: RelationBinder, owner: RelationSymbol
) -> bool:
    """Check that every reference to the alias is a field access, i.e. `(r).field` or `(r).*`.

    Examples:
        `SELECT (r).a, (r).* FROM cte` -> True
        `SELECT r FROM cte` -> False
        `SELECT to_jsonb(r) FROM cte` -> False
    """
    output_name = _get_output_name(alias_node, owner)
    for column in statement.find_all(exp.Column):
        if column.name != output_name or not _is_reference_to_alias(column, alias_node, binder):
            continue

        parent = column.parent
        while isinstance(parent, exp.Paren):
            parent = parent.parent
        if not (isinstance(parent, exp.Dot) and parent.this.unnest() is column):
            return False
        if not (
            isinstance(parent.expression, exp.Star)
            or (isinstance(parent.expression, exp.Identifier) and parent.expression.name in fields)
        ):
            return False
    return True


def _is_direct_select_expression(node: exp.Expr) -> bool:
    """Check if a node is a direct child of a SELECT expressions list.

    `SELECT <node>, ...` -> True
    `SELECT func(<node>)` -> False
    """
    return isinstance(node.parent, exp.Select) and node.arg_key == "expressions"


def _is_inside_set_operation(node: exp.Expr) -> bool:
    """Check if a node belongs to a branch of UNION, INTERSECT or EXCEPT.

    `SELECT <node> FROM t UNION ALL SELECT ...` -> True
    `SELECT <node> FROM t` -> False
    """
    select = node.find_ancestor(exp.Select)
    return select is not None and isinstance(select.parent, exp.SetOperation)


def _find_subquery_table_alias(owner: RelationSymbol) -> str | None:
    """
    Get the alias of the derived table or LATERAL that owns a projection, or None for a CTE or an unaliased one.

    Example: `s` for a projection of `FROM (SELECT ..) AS s`, and None for one of `WITH c AS (SELECT ..)`.
    """
    definition = owner.definition
    return definition.alias or None if isinstance(definition, (exp.Subquery, exp.Lateral)) else None


@transformation
def _rewrite_field_references(
    alias_node: exp.Alias,
    row_exprs: list[exp.Expr],
    fields: list[str],
    statement: exp.Expr,
    binder: RelationBinder,
    owner: RelationSymbol,
) -> None:
    """Rewrite (alias_name).field references to the associated column or expression.

    There are several cases to consider:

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

    3. When the ROW cast alias lives in a CTE, dot references outside it cannot use the CTE's inner expressions,
    so they are rewritten to the CTE's exposed columns.
    Given type `t` with fields (x, y):
        `WITH c AS (SELECT ROW(g.a, g.b)::t AS r FROM t1 g) SELECT (c.r).x FROM c`
        -> `WITH c AS (SELECT g.a AS x, g.b AS y FROM t1 g) SELECT c.x AS x FROM c`
    """
    subquery_table_alias = _find_subquery_table_alias(owner)
    cte = alias_node.find_ancestor(exp.CTE)
    output_name = _get_output_name(alias_node, owner)

    # Collect first: replacing a dot invalidates the binder's view of the tree
    for dot in list(statement.find_all(exp.Dot)):
        inner_col = dot.this.unnest()
        dot_right = dot.expression
        if not (
            isinstance(inner_col, exp.Column)
            and inner_col.name == output_name
            and isinstance(dot_right, exp.Identifier)
            and dot_right.name in fields
            and _is_reference_to_alias(inner_col, alias_node, binder)
        ):
            continue

        field_name = dot_right.name
        if subquery_table_alias:
            replacement = exp.column(field_name, table=subquery_table_alias)
        elif cte is not None and dot.find_ancestor(exp.CTE) is not cte:
            replacement = exp.column(field_name, table=inner_col.table or cte.alias)
        else:
            field_idx = fields.index(field_name)
            replacement = row_exprs[field_idx].copy()
        if _is_direct_select_expression(dot):
            replacement = exp.alias_(replacement, field_name)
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
    idx = node.index
    new_exprs = [exp.alias_(expressions[i].copy(), aliases[i]) for i in range(len(aliases))]
    select_node.set(
        "expressions",
        select_node.expressions[:idx] + new_exprs + select_node.expressions[idx + 1 :],
    )


def _get_expandable_row(expr: exp.Expr | None, mapping: ObjectMapping) -> RowConstructor | None:
    """
    Wrap `ROW(..)::user_type` without star items, or return None for anything else.

    Examples:
        `(ROW(a, b)::my_type)` -> RowConstructor, `ROW(a, b)` -> None
    """
    row = RowConstructor.from_expression(expr, mapping) if expr is not None else None
    return row if row is not None and row.is_expandable else None


def _is_inside_unnest(node: exp.Expr) -> bool:
    """
    Check if a node is nested inside an UNNEST or ARRAY expression.

    Examples:
        `UNNEST(ARRAY(SELECT ROW(a)::t FROM t1))` -> True
    """
    return node.find_ancestor(exp.Unnest, exp.Array) is not None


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
        row_expr = cast_node.this
        if ex.is_row_function(row_expr):
            # Don't replace if it's being used for field access, as it's likely
            # already been handled or needs to be preserved.
            if not (isinstance(cast_node.parent, exp.Paren) and isinstance(cast_node.parent.parent, exp.Dot)):
                if cast_node is not replacement_expr:
                    new_expr = transform_row_to_subquery(cast_node, replacement_expr, query)
                    if new_expr:
                        transformed = True
                        replacement_expr = new_expr
    if transformed:
        logger.debug(f"Replaced ROW() to subquery: {replacement_expr.sql(dialect='postgres')}")
    return replacement_expr


def transform_row_to_subquery(
    node: exp.Cast, replacement_expr: exp.Expr, query: UserDefinedFunctionQuery
) -> exp.Expr | None:
    """
    Transforms the ROW(...)::table_name pattern into a SELECT subquery.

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

    # Ensure column count matches
    if len(row.items) != len(row.field_defs):
        return None

    # 2. Convert to SELECT
    new_node = exp.select(*(val.copy() for val in row.items))

    # 3. Apply replacement, lifting if inside a single-expression SELECT
    parent = node.parent
    if not parent:
        return new_node if node is replacement_expr else None

    if isinstance(parent, exp.Select) and len(parent.expressions) == 1:
        if parent is replacement_expr:
            return new_node
        parent.replace(new_node)
    else:
        node.replace(exp.Paren(this=new_node))

    return None


def find_row_projection(binder: RelationBinder, operand: exp.Expr) -> exp.Expr | None:
    """
    Find the `ROW(...)` behind an operand: an inlined subquery, or a column of a CTE or derived table
    that is visible from the operand's scope (unwrapping a scalar subquery).

    Example:
        Given `WITH c AS (SELECT (SELECT ROW('a', 'b')) AS p) SELECT ...`:
            `find_row_projection(binder, c.p)` -> `ROW('a', 'b')`
        Given `(SELECT ROW('a', 'b') FROM items) .a`:
            `find_row_projection(binder, SELECT ROW('a', 'b') FROM items)` -> `ROW('a', 'b')`
    """
    while isinstance(operand, (exp.Paren, exp.Subquery)):
        operand = operand.this

    if isinstance(operand, exp.Select):
        value = operand.expressions[0].unalias()
        return value if ex.is_row_function(value) else None

    if not isinstance(operand, exp.Column):
        return None

    scope = find_enclosing_scope(operand, binder.scopes)
    symbol = binder.symbol_for_alias(operand.table, scope) if scope is not None else None
    if symbol is None or symbol.projections is None:
        return None

    for projection in symbol.projections:
        if projection.alias_or_name == operand.name:
            value = projection.unalias().unnest()
            if isinstance(value, exp.Select):
                value = value.expressions[0]
            return value if ex.is_row_function(value) else None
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
    binder = RelationBinder(statement, query.object_mapping)
    for dot in list(statement.find_all(exp.Dot)):
        row = find_row_projection(binder, dot.this)
        if row is None or len(row.expressions) != len(names):
            continue
        if dot.arg_key == "expressions" and isinstance(dot.expression, exp.Star):
            _expand_row_star(dot, names)
        elif dot.expression.name in names:
            field = dot.expression.name
            dot.set("expression", exp.to_identifier(f"f{names.index(field) + 1}"))
            if dot.arg_key == "expressions":
                dot.replace(exp.alias_(dot.copy(), field))


def _expand_row_star(dot: exp.Dot, names: list[str]) -> None:
    """
    Expands a `(x.p).*` projection over an inlined anonymous `ROW(...)` into one aliased positional field per
    output column, because the optimizer cannot expand a star over an anonymous record.

    Example:
        Given `get_pairs()` declared as `RETURNS TABLE(first_name TEXT, last_name TEXT)`:
            Before: SELECT (s.p).* FROM (SELECT ROW('a', 'b') AS p) s
            After:  SELECT (s.p).f1 AS first_name, (s.p).f2 AS last_name FROM (SELECT ROW('a', 'b') AS p) s
    """
    fields = [
        exp.alias_(exp.Dot(this=dot.this.copy(), expression=exp.to_identifier(f"f{index}")), name)
        for index, name in enumerate(names, start=1)
    ]
    select = dot.parent
    select.set("expressions", select.expressions[: dot.index] + fields + select.expressions[dot.index + 1 :])
