import logging
from collections import defaultdict

from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import Scope, build_scope, traverse_scope

from sqlleaf import exception, util
from sqlleaf.mappings import ObjectMapping
from sqlleaf.models.query import Query, UserDefinedFunctionQuery
from sqlleaf.util.expression import build_row_field_access, find_enclosing, get_row_alias, is_ambiguous_column
from sqlleaf.processors.transformer.expressions.source_columns import resolve_source_columns
from sqlleaf.util import type_resolver as ts

logger = logging.getLogger("sqlleaf")


def add_parens_for_composite_field_access(statement: exp.Expr, dialect: str) -> None:
    """
    Ensure parentheses surround composite field dereference on expressions used with dot notation.

    Example:
        CAST(ROW(2) AS people).age -> (CAST(ROW(2) AS people)).age
        PostgreSQL's `(p).*` stays distinguishable from the relation star `p.*`.
    """
    for dot in statement.find_all(exp.Dot):
        left = dot.this
        is_row_cast = isinstance(left, exp.Cast) and util.is_row_function(left.this)
        is_postgres_access = (
            dialect == "postgres"
            and isinstance(dot.expression, (exp.Identifier, exp.Star))
            and not isinstance(left, (exp.Identifier, exp.Paren, exp.Subquery, exp.Bracket))
            and not (isinstance(left, exp.Dot) and all(isinstance(part, exp.Identifier) for part in left.parts))
        )
        if is_row_cast or is_postgres_access:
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
        _simplify_field_access(row_nodes, statement, query)


def expand_whole_item_stars(statement: exp.Expr, mapping: ObjectMapping) -> bool:
    """Expand PostgreSQL relation stars inside rows and VALUES before assigning output names.

    Return whether any row changed, so callers can finish simplifying its field access.

    Example:
        `SELECT ROW(1, (p.*), 2) FROM items p` becomes `SELECT ROW(1, p.a, p.b, 2) FROM items p`.
    """
    if mapping.dialect != "postgres":
        return False

    rows = [
        row for row in statement.find_all(exp.Tuple, exp.Anonymous)
        if (isinstance(row, exp.Tuple) or util.is_row_function(row))
        and any(_get_relation_star(item) is not None for item in row.expressions)
    ]
    if not rows:
        return False

    scopes = _get_row_scopes(statement)
    rows_by_scope = defaultdict(list)
    for row in rows:
        scope = find_enclosing(row.parent, scopes)
        if scope is not None:
            rows_by_scope[id(scope)].append(row)

    changed = False
    for scope in scopes.values():
        columns_by_source = {}
        for row in rows_by_scope[id(scope)]:
            items = []
            for item in row.expressions:
                star = _get_relation_star(item)
                if star is None:
                    items.append(item)
                    continue
                if star.table not in columns_by_source:
                    names = resolve_source_columns(star.table, scope, mapping)
                    columns_by_source[star.table] = names
                    if names:
                        _preserve_unnest_columns(scope, star.table, names)
                columns = columns_by_source[star.table]
                if columns is None:
                    items.append(item)
                    continue
                for name in columns:
                    column = star.copy()
                    column.set("this", exp.to_identifier(name, quoted=True if name != name.lower() else None))
                    items.append(column)

            if items != row.expressions:
                _set_row_items(row, items)
                changed = True
    return changed


def _get_row_scopes(statement: exp.Expr) -> dict[int, Scope]:
    """Resolve SELECT scopes and build a probe for DML row expressions.

    Example: `UPDATE t SET (a, b) = ROW((p).*) FROM items p` sees both `t` and `p`.
    """
    scopes = {id(scope.expression): scope for scope in traverse_scope(statement)}
    merge = statement if isinstance(statement, exp.Merge) else statement.find_ancestor(exp.Merge)
    if merge is not None:
        dml, source = merge, merge.args["using"]
    elif isinstance(statement, exp.Update):
        dml, source = statement, statement.this
    else:
        dml = source = None

    if dml is not None:
        # SQLGlot only scopes the FROM/USING relation, not the assignment or action.
        probe = exp.select().from_(source.copy(), copy=False)
        if isinstance(dml, exp.Update) and (from_ := dml.args.get("from_")):
            probe.set("joins", [exp.Join(this=from_.this.copy())])
        if with_ := dml.args.get("with_"):
            probe.set("with_", with_.copy())
        scopes[id(dml)] = build_scope(probe)

    return scopes


def _set_row_items(row: exp.Expr, items: list[exp.Expr]) -> None:
    """Set the expanded items, using `ROW(7)` rather than `(7)` for a one-field record."""
    if isinstance(row, exp.Tuple) and len(items) < 2 and not isinstance(row.parent, (exp.Values, exp.Insert)):
        row.replace(exp.Anonymous(this="ROW", expressions=items))
    else:
        row.set("expressions", items)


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
    resolvers = {key: Resolver(scope, mapping) for key, scope in _get_row_scopes(statement).items()}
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
        is_row_item = (isinstance(host, exp.Tuple) or util.is_row_function(host)) and item.arg_key == "expressions"
        is_whole_item = is_projection or is_row_item
        if isinstance(right, exp.Star) and not is_whole_item:
            continue

        resolver = find_enclosing(dot, resolvers)
        row_source = _resolve_row_alias(left, resolver)
        row_alias = None
        field_defs = None
        if row_source is not None:
            row_alias, row_scope = row_source
            names = resolve_source_columns(row_alias.name, row_scope, mapping)
            if names is None:
                continue
            _preserve_unnest_columns(row_scope, row_alias.name, names)
            fields = [exp.to_identifier(name, quoted=True if name != name.lower() else None) for name in names]
        elif isinstance(left, exp.Tuple) or util.is_row_function(left):
            if any(value.unnest().is_star for value in left.expressions):
                continue
            fields = [exp.to_identifier(f"f{i + 1}") for i in range(len(left.expressions))]
        else:
            field_defs = ts.resolve_composite_fields(left, resolver, resolvers, mapping)
            if field_defs is None:
                continue
            fields = [field.this for field in field_defs]
            if isinstance(left, exp.Column) and not left.table and resolver and (table := resolver.get_table(left)):
                left = left.copy()
                left.set("table", table.copy())

        if isinstance(right, exp.Identifier):
            _expand_dot_identifier(dot, left, right, fields, row_alias, host, is_whole_item, field_defs)
        else:
            _expand_dot_star(item, host, left, fields, row_alias, is_projection, field_defs)


def _expand_dot_identifier(
    dot: exp.Dot,
    left: exp.Expr,
    right: exp.Identifier,
    fields: list[exp.Identifier],
    row_alias: exp.Identifier | None,
    host: exp.Expr,
    is_whole_item: bool,
    field_defs: list[exp.ColumnDef] | None = None,
) -> None:
    """Replace `(row).field` with a direct field access when the field is declared, otherwise keep it.

    Example:
        `SELECT (p.payload).x FROM items p` keeps the access `(p.payload).x` when `x` is declared on `payload`.
    """
    if not any(field.name == right.name for field in fields):
        return
    if _is_row_cast(left) and not (is_whole_item or isinstance(host, exp.Dot)):
        return
    value = _build_field_access(left, right, fields, row_alias, field_defs)
    if not isinstance(value, exp.Dot) or isinstance(left, (exp.Column, exp.TableColumn)):
        if value != dot:
            dot.replace(value)


def _expand_dot_star(
    item: exp.Expr,
    host: exp.Expr,
    left: exp.Expr,
    fields: list[exp.Identifier],
    row_alias: exp.Identifier | None,
    is_projection: bool,
    field_defs: list[exp.ColumnDef] | None = None,
) -> None:
    """Replace a `(row).*` item in its host list with one access per declared field.

    Example:
        `SELECT (p.payload).* FROM items p` becomes `SELECT (p.payload).x AS x, (p.payload).y AS y`
        when `payload` declares fields `x` and `y`.
    """
    values = [_build_field_access(left, field, fields, row_alias, field_defs) for field in fields]
    if is_projection:
        values = [exp.Alias(this=value, alias=field.copy()) for value, field in zip(values, fields)]
    index = item.index
    items = host.expressions[:index] + values + host.expressions[index + 1 :]
    _set_row_items(host, items)


def _resolve_row_alias(expression: exp.Expr, resolver: Resolver | None) -> tuple[exp.Identifier, Scope] | None:
    """Resolve a whole-row alias, including outer aliases visible to a scalar subquery.

    Example: `p` in `(SELECT p)` can refer to the outer `FROM items p`.
    """
    if resolver is None or not isinstance(expression, (exp.Column, exp.TableColumn)):
        return None
    for candidate in (resolver, *resolver.outer_resolvers()):
        if alias := get_row_alias(expression, candidate):
            return alias, candidate.scope
        if expression.table or is_ambiguous_column(expression.name, candidate):
            break
    return None


def _build_field_access(
    left: exp.Expr,
    field: exp.Identifier,
    fields: list[exp.Identifier],
    row_alias: exp.Identifier | None,
    field_defs: list[exp.ColumnDef] | None = None,
) -> exp.Expr:
    """Select a field without losing the operand's scope, e.g. `(make_pair()).x`.

    A relation alias instead becomes `p.x`; a literal row can provide its field directly, cast to the field's
    declared type when the row itself is cast (`(ROW(1.5)::t).x` -> `CAST(1.5 AS INT)` if `x` is an INT).
    """
    if row_alias is not None:
        return build_row_field_access(left, field, row_alias)
    row = left.this.unnest() if isinstance(left, exp.Cast) else left
    if (isinstance(row, exp.Tuple) or util.is_row_function(row)) and len(row.expressions) == len(fields):
        index = next(i for i, name in enumerate(fields) if name.name == field.name)
        item = row.expressions[index].copy()
        if isinstance(left, exp.Cast) and field_defs:
            item = _cast_to_field_type(item, field_defs[index])
        return item
    operand = left.copy()
    if not isinstance(operand, (exp.Subquery, exp.Bracket)):
        operand = exp.Paren(this=operand)
    return build_row_field_access(operand, field, None)


def _preserve_unnest_columns(scope: Scope | None, name: str, columns: list[str]) -> None:
    """Retain inferred UNNEST names after the star that triggered inference is removed.

    Example:
        `UNNEST(ARRAY[p]) WITH ORDINALITY AS f` retains `f(a, b, ordinality)` after `ROW(f.*)` expands.
    """
    while scope is not None and name not in scope.sources:
        scope = scope.parent
    source = scope.sources.get(name) if scope else None
    if not isinstance(source, Scope):
        return
    relation = source.expression
    unnest = relation.this if isinstance(relation, exp.Lateral) else relation
    if not isinstance(unnest, exp.Unnest):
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


def _collect_row_functions(statement: exp.Expr) -> set[exp.Anonymous]:
    """
    Collect all ROW() expressions from the statement.
    """
    return {node for node in statement.find_all(exp.Anonymous) if util.is_row_function(node)}


def _expand_row_cast_aliases(row_nodes: set[exp.Anonymous], statement: exp.Expr, query: Query) -> None:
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
    for row_node in row_nodes:
        if any(item.unnest().is_star for item in row_node.expressions):
            continue
        cast_node = row_node.parent
        if not isinstance(cast_node, exp.Cast):
            continue

        alias_node = cast_node.parent
        if not isinstance(alias_node, exp.Alias):
            continue

        if _is_inside_unnest(alias_node):
            continue

        if not _is_direct_select_expression(alias_node) or _is_inside_set_operation(alias_node):
            continue

        to_type = cast_node.to.find(exp.Identifier)
        if to_type is None:
            continue

        fields = _lookup_named_type_fields(to_type.name, query)
        if not fields:
            continue

        if not _is_inside_derived_table(alias_node):
            continue

        if not _is_only_used_for_field_access(alias_node, fields, statement):
            continue

        row_exprs = cast_node.this.expressions

        _rewrite_field_references(alias_node, row_exprs, fields, statement)
        _expand_owner_alias_columns(alias_node, fields)
        _expand_to_select_list(alias_node, row_exprs, fields)


def _simplify_field_access(row_nodes: set[exp.Anonymous], statement: exp.Expr, query: Query) -> None:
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

        cast_node = _get_row_cast(left, row_nodes)
        if cast_node is not None:
            _simplify_field_of_row(dot, cast_node, right, query)
        elif left in row_nodes and isinstance(right, exp.Star) and not any(
            item.unnest().is_star for item in left.expressions
        ):
            _simplify_star_of_uncast_row(dot, left)
        elif isinstance(left, exp.Case) and isinstance(right, exp.Identifier):
            _simplify_field_of_case_row(dot, left, right, query, row_nodes)
        elif isinstance(left, exp.Column) and isinstance(right, exp.Identifier) and (
            query.dialect != "postgres" or not left.table
        ):
            _simplify_column_field_access(dot, left, right)


def _simplify_star_of_uncast_row(dot: exp.Dot, row_node: exp.Anonymous) -> None:
    """
    Handle (ROW(e1, e2, e3)).* pattern without a typecast.

    In Postgres, the default aliases for ROW() fields accessed via .* are f1, f2, f3, ...

    Examples:
        `(ROW('Alice'::text, 25, 10.0)).*` -> `'Alice'::text AS f1, 25 AS f2, 10.0 AS f3`
    """
    aliases = [f"f{i + 1}" for i in range(len(row_node.expressions))]
    _expand_to_select_list(dot, row_node.expressions, aliases)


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


def _resolve_field_index(cast_node: exp.Cast, field_name: str, query: Query) -> tuple[list[str], int] | None:
    """
    Look up the field index for `field_name` in the composite type of `cast_node`.
    Returns (fields, index) or None if the type or field is unknown.

    Examples:
        Given `ROW(a, b)::my_type` where `my_type` has fields `(x, y)`:
        `_resolve_field_index(cast_node, "y", query)` -> `(["x", "y"], 1)`
        `_resolve_field_index(cast_node, "z", query)` -> `None`
    """
    type_id = cast_node.to.find(exp.Identifier)
    if type_id is None:
        return None
    fields = _lookup_named_type_fields(type_id.name, query)
    if not fields or field_name not in fields:
        return None
    return fields, fields.index(field_name)


def _simplify_field_of_row(dot: exp.Dot, cast_node: exp.Cast, right: exp.Expr, query: Query) -> None:
    """
    Handle (ROW(...)::my_type).field or (ROW(...)::my_type).* patterns.

    Examples:
        `(ROW(a, b, c)::my_type).b` -> `b`
        `(ROW(a, b, c)::my_type).*` -> `a AS a, b AS b, c AS c`
    """
    if isinstance(right, exp.Star):
        type_id = cast_node.to.find(exp.Identifier)
        if type_id is None:
            return
        field_defs = _lookup_named_type_field_defs(type_id.name, query)
        if field_defs:
            items = [
                _cast_to_field_type(item.copy(), field_def)
                for item, field_def in zip(cast_node.this.expressions, field_defs)
            ]
            _expand_to_select_list(dot, items, [field_def.name for field_def in field_defs])
    else:
        if resolved := _resolve_field_index(cast_node, right.name, query):
            _, idx = resolved
            dot.replace(_extract_field(cast_node, idx, query))


def _simplify_field_of_case_row(
    dot: exp.Dot,
    case_node: exp.Case,
    right: exp.Identifier,
    query: Query,
    row_node_set: set[exp.Anonymous],
) -> None:
    """Simplify CASE statements when a field selector is used on its result.

    Examples:
        `(CASE WHEN x > 1 THEN ROW(a, b)::t ELSE ROW(0, '')::t END).a` -> `CASE WHEN x > 1 THEN a ELSE 0 END`
    """
    branch_casts: list[exp.Cast] = []
    for if_node in case_node.args.get("ifs", []):
        c = _get_row_cast(if_node.args.get("true").unnest(), row_node_set)
        if c is None:
            return
        branch_casts.append(c)

    default_cast = _get_row_cast(case_node.args.get("default").unnest(), row_node_set)
    if not branch_casts or default_cast is None:
        return

    if _is_inside_unnest(dot):
        return

    if resolved := _resolve_field_index(branch_casts[0], right.name, query):
        _, field_index = resolved
        dot.replace(_replace_row_casts_in_case(case_node, field_index, query))


def _is_inside_derived_table(node: exp.Expr) -> bool:
    """Check if a node is inside a CTE, a lateral or a subquery in a FROM/JOIN clause.

    `WITH cte AS (SELECT <node>) ...` -> True
    `INSERT INTO t SELECT <node>` -> False
    """
    parent = node.parent
    while parent is not None:
        if isinstance(parent, (exp.CTE, exp.Lateral)):
            return True
        if isinstance(parent, exp.Subquery) and isinstance(parent.parent, (exp.From, exp.Join)):
            return True
        parent = parent.parent
    return False


def _expand_owner_alias_columns(alias_node: exp.Alias, fields: list[str]) -> None:
    """
    Replace the alias column that names an expanded ROW() cast with the field names, keeping the list positional.

    Example:
        `SELECT (q.r).a FROM (SELECT ROW(a, b)::t AS r FROM t1) AS q(r)` -> the alias list becomes `q(a, b)`
    """
    owner = alias_node.find_ancestor(exp.Subquery, exp.Lateral, exp.CTE)
    table_alias = owner.args.get("alias") if owner is not None else None
    if not isinstance(table_alias, exp.TableAlias) or not table_alias.columns:
        return

    idx = alias_node.parent.expressions.index(alias_node)
    columns = table_alias.columns
    if idx >= len(columns):
        return
    table_alias.set("columns", columns[:idx] + [exp.to_identifier(field) for field in fields] + columns[idx + 1 :])


def _is_only_used_for_field_access(alias_node: exp.Alias, fields: list[str], statement: exp.Expr) -> bool:
    """Check that every reference to the alias is a field access, i.e. `(r).field` or `(r).*`.

    Examples:
        `SELECT (r).a, (r).* FROM cte` -> True
        `SELECT r FROM cte` -> False
        `SELECT to_jsonb(r) FROM cte` -> False
    """
    for column in statement.find_all(exp.Column):
        if column.name != alias_node.alias:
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
    return isinstance(node.parent, exp.Select) and node in node.parent.expressions


def _is_inside_set_operation(node: exp.Expr) -> bool:
    """Check if a node belongs to a branch of UNION, INTERSECT or EXCEPT.

    `SELECT <node> FROM t UNION ALL SELECT ...` -> True
    `SELECT <node> FROM t` -> False
    """
    select = node.find_ancestor(exp.Select)
    return select is not None and isinstance(select.parent, exp.SetOperation)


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
    3. When the ROW cast alias lives in a CTE, dot references outside it cannot use the CTE's inner expressions,
    so they are rewritten to the CTE's exposed columns.
    Given type `t` with fields (x, y):
        `WITH c AS (SELECT ROW(g.a, g.b)::t AS r FROM t1 g) SELECT (c.r).x FROM c`
        -> `WITH c AS (SELECT g.a AS x, g.b AS y FROM t1 g) SELECT c.x AS x FROM c`
    """
    subquery_table_alias = _find_subquery_table_alias(alias_node)
    cte = alias_node.find_ancestor(exp.CTE)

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


def _get_row_cast(inner: exp.Cast, row_node_set: set[exp.Anonymous]) -> exp.Cast | None:
    """
    Return the Cast node if it wraps a ROW().

    Examples:
        `(ROW(a, b)::my_type)` -> Cast node
    """
    if _is_row_cast(inner) and inner.this in row_node_set and not any(
        item.unnest().is_star for item in inner.this.expressions
    ):
        return inner
    return None


def _is_inside_unnest(node: exp.Expr) -> bool:
    """
    Check if a node is nested inside an UNNEST or ARRAY expression.

    Examples:
        `UNNEST(ARRAY(SELECT ROW(a)::t FROM t1))` -> True
    """
    return node.find_ancestor(exp.Unnest, exp.Array) is not None


def _lookup_named_type_field_defs(type_name: str, query: Query) -> list[exp.ColumnDef]:
    """
    Return ordered field definitions (name and declared type) for a composite type.

    Examples:
        Given a type `my_type` defined as `CREATE TYPE my_type AS (x INT, y TEXT)`:
        `_lookup_named_type_field_defs("my_type", query)` -> `[ColumnDef(x INT), ColumnDef(y TEXT)]`
        `_lookup_named_type_field_defs("unknown_type", query)` -> `[]`
    """
    type_table = exp.Table(this=exp.to_identifier(type_name))
    type_query = query.object_mapping.lookup_type_query(table=type_table, raise_on_missing=False)
    if type_query is None:
        return []
    return type_query.get_column_defs()


def _lookup_named_type_fields(type_name: str, query: Query) -> list[str]:
    """
    Return ordered field names for a composite type.

    Examples:
        Given a type `my_type` defined as `CREATE TYPE my_type AS (x INT, y TEXT)`:
        `_lookup_named_type_fields("my_type", query)` -> `["x", "y"]`
        `_lookup_named_type_fields("unknown_type", query)` -> `[]`
    """
    return [c.name for c in _lookup_named_type_field_defs(type_name, query)]


def _cast_to_field_type(item: exp.Expr, field_def: exp.ColumnDef) -> exp.Expr:
    """
    Wrap a ROW() item in a cast to the declared type of the field it populates.

    `ROW(..)::t` converts every item to its field's type, so `(ROW(1.5)::t).x` is `2` when `x` is an INT. The cast is
    omitted only when the item is NULL or its type is known to already match.

    Examples:
        Given `CREATE TYPE t AS (x INT, y TEXT)`:
        `1.5` for field `x` -> `CAST(1.5 AS INT)`
        `25` for field `x` -> `25`
        `a` (type unknown) for field `x` -> `CAST(a AS INT)`
    """
    kind = field_def.args.get("kind")
    if not isinstance(kind, exp.DataType) or isinstance(item.unnest(), exp.Null):
        return item
    if isinstance(item, exp.Cast) and item.to == kind:
        return item
    item_type = annotate_types(item.copy(), dialect="postgres").type
    if item_type is not None and not item_type.is_type(exp.DType.UNKNOWN):
        both_text = item_type.this in exp.DataType.TEXT_TYPES and kind.this in exp.DataType.TEXT_TYPES
        if both_text or item_type.is_type(kind):
            return item
    return exp.Cast(this=item, to=kind.copy())


def _extract_field(cast_node: exp.Cast, field_index: int, query: Query) -> exp.Expr:
    """
    Return the k-th expression from the ROW() constructor, cast to the type of the k-th field of the row's type.

    Example:
        `CAST(ROW(a, b, c) AS my_type), field_index=1` -> `CAST(b AS TEXT)`
    """
    item = cast_node.this.expressions[field_index].copy()
    type_id = cast_node.to.find(exp.Identifier)
    field_defs = _lookup_named_type_field_defs(type_id.name, query) if type_id else []
    if field_index < len(field_defs):
        item = _cast_to_field_type(item, field_defs[field_index])
    return item


def _replace_row_casts_in_case(case_node: exp.Case, field_index: int, query: Query) -> exp.Case:
    """
    Replace every Cast(ROW(...), my_type) inside a Case expression with
    the field_index-th ROW argument.

    Examples:
        `CASE WHEN x THEN ROW(a, b)::t ELSE ROW(0, '')::t END, field_index=0` -> `CASE WHEN x THEN a ELSE 0 END`
    """
    new_case = case_node.copy()
    for cast in new_case.find_all(exp.Cast):
        if _is_row_cast(cast):
            cast.replace(_extract_field(cast, field_index, query))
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
        if util.is_row_function(row_expr):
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

    type_name = data_type.sql().lower()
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
    if not parent:
        return new_node if node is replacement_expr else None

    if isinstance(parent, exp.Select) and len(parent.expressions) == 1:
        if parent is replacement_expr:
            return new_node
        parent.replace(new_node)
    else:
        node.replace(exp.Paren(this=new_node))

    return None
