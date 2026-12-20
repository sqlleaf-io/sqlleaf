from __future__ import annotations

import re

from sqlglot import exp
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import Scope

from sqlleaf import exception
from sqlleaf.dialects.config import POPULATE_RECORD_FUNCTIONS
from sqlleaf.mappings import ObjectMapping, match_callable_arguments
from sqlleaf.models.query import UserDefinedFunctionQuery
from sqlleaf.util.expression import find_enclosing, get_row_alias, is_ambiguous_column


def resolve_composite_fields(
    expression: exp.Expr, resolver: Resolver | None, resolvers: dict[int, Resolver], mapping: ObjectMapping
) -> list[exp.ColumnDef] | None:
    """Find fields of a named composite or a direct function call with declared OUT fields.

    Example: `(get_pairs()).*` can use the two fields of a `RETURNS TABLE` signature.
    """
    call = expression.expression if isinstance(expression, exp.Dot) else expression
    udf = _try_lookup_udf_call(call, mapping)
    if udf and udf.return_columns:
        return udf.return_columns
    return lookup_composite_fields(resolve_expression_type(expression, resolver, resolvers, mapping), mapping)


_UNRESOLVED = object()
"""Sentinel returned by a composite-type resolution step that found no conclusive answer,
so the caller should fall back to SQLGlot's own inferred type instead of treating it as `None`."""


def resolve_expression_type(
    expression: exp.Expr, resolver: Resolver | None, resolvers: dict[int, Resolver], mapping: ObjectMapping
) -> exp.DataType | None:
    """Resolve PostgreSQL's composite types when SQLGlot cannot annotate them.

    Dispatches to a dedicated helper per expression shape, falling back to SQLGlot's own
    annotation (`expression.type`) once every helper has had a chance to resolve the type.

    Example: for `p.items pair[]`, both `p.items[1]` and `unnest(p.items)` return `pair`.
    """
    expression = expression.unnest()

    if isinstance(expression, exp.Cast):
        return expression.to

    if isinstance(expression, (exp.Subquery, exp.Select)):
        return _resolve_subquery_type(expression, resolvers, mapping)

    if isinstance(expression, (exp.Column, exp.TableColumn)) and resolver is not None:
        result = _resolve_column_type(expression, resolver, resolvers, mapping)
        if result is not _UNRESOLVED:
            return result

    if isinstance(expression, exp.Dot) and isinstance(expression.expression, exp.Identifier):
        return _resolve_dot_field_type(expression, resolver, resolvers, mapping)

    if isinstance(expression, (exp.Array, exp.ArrayAgg)):
        result = _resolve_array_type(expression, resolver, resolvers, mapping)
        if result is not _UNRESOLVED:
            return result

    if isinstance(expression, (exp.Bracket, exp.Explode, exp.Unnest)):
        result = _resolve_unnest_element_type(expression, resolver, resolvers, mapping)
        if result is not _UNRESOLVED:
            return result

    if isinstance(expression, exp.Window) and isinstance(expression.this, (exp.FirstValue, exp.LastValue, exp.NthValue)):
        return resolve_expression_type(expression.this.this, resolver, resolvers, mapping)

    result = _resolve_call_type(expression, resolver, resolvers, mapping)
    if result is not _UNRESOLVED:
        return result

    return expression.type


def _resolve_subquery_type(
    expression: exp.Subquery | exp.Select, resolvers: dict[int, Resolver], mapping: ObjectMapping
) -> exp.DataType | None:
    """Resolve a single-column subquery's output type.

    Example: `(SELECT p.items FROM items p)` resolves to the type of `p.items`.
    """
    projections = expression.selects
    if len(projections) != 1 or projections[0].unalias().is_star:
        return None
    source = expression.unwrap() if isinstance(expression, exp.Subquery) else expression
    return resolve_expression_type(projections[0].unalias(), resolvers.get(id(source)), resolvers, mapping)


def _resolve_column_type(
    expression: exp.Column | exp.TableColumn,
    resolver: Resolver,
    resolvers: dict[int, Resolver],
    mapping: ObjectMapping,
) -> exp.DataType | None | object:
    """Resolve a column's composite type, trying each enclosing resolver in turn.

    Returns `_UNRESOLVED` when no candidate resolver can answer, so the caller falls back to
    SQLGlot's own inferred type.

    Example: `p.items` inside a scalar subquery can resolve against an outer `FROM items p`.
    """
    for candidate in (resolver, *resolver.outer_resolvers()):
        table = expression.table or (
            identifier.name if (identifier := candidate.get_table(expression)) is not None else ""
        )

        if not expression.table and _is_inside_source(expression, candidate, table):
            if expression.name in candidate.scope.selected_sources:
                return get_row_type(expression.name, candidate)
            continue

        alias = None if table else get_row_alias(expression, candidate)

        if alias is not None:
            return get_row_type(alias.name, candidate) or _resolve_unnest_row_type(
                alias.name, candidate, resolvers, mapping
            )

        if table in candidate.scope.selected_sources:
            node, source = candidate.scope.selected_sources[table]

            if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
                query = mapping.lookup_table_query(source, raise_on_missing=False)
                if query is not None:
                    columns = {column.name: column.kind for column in query.get_column_defs()}
                    renamed = dict(zip(node.alias_column_names, columns))
                    return columns.get(renamed.get(expression.name, expression.name))
                return _lookup_table_column_type(source, node, expression.name, mapping)

            if isinstance(source, Scope):
                names = candidate.get_source_columns(table)
                projection = _find_scope_projection(source, names, expression.name)
                if projection is not None and not projection.is_star:
                    return resolve_expression_type(projection, resolvers.get(id(source.expression)), resolvers, mapping)
            return None

        if not expression.table and is_ambiguous_column(expression.name, candidate):
            return None

    return _UNRESOLVED


def _resolve_unnest_row_type(
    alias: str, resolver: Resolver, resolvers: dict[int, Resolver], mapping: ObjectMapping
) -> exp.DataType | None:
    """Resolve the element type of an UNNEST bound to an alias in the resolver's scope.

    Example: `p` in `FROM unnest(ARRAY[ROW(1, 'a')::pair]) AS p` resolves to `pair`.
    """
    node, source = resolver.scope.selected_sources[alias]
    relation = source.expression if isinstance(source, Scope) else node
    unnest = relation.this if isinstance(relation, exp.Lateral) else relation
    if isinstance(unnest, exp.Table):
        rows_from = unnest.args.get("rows_from") or []
        unnest = rows_from[0] if len(rows_from) == 1 else None
    if not isinstance(unnest, exp.Unnest):
        return None
    return resolve_expression_type(unnest, resolver, resolvers, mapping)


def _is_inside_source(expression: exp.Expr, resolver: Resolver, table: str) -> bool:
    """Whether the expression sits inside the derived table or lateral subquery bound to `table`, which cannot see its own alias.

    Example: `u` in `FROM users u, LATERAL (SELECT u) s` is inside `s`, so it can't mean `s.u`.
    """
    source = resolver.scope.selected_sources.get(table, (None, None))[1]
    return isinstance(source, Scope) and find_enclosing(expression, {id(source.expression): source}) is not None


def _resolve_dot_field_type(
    expression: exp.Dot, resolver: Resolver | None, resolvers: dict[int, Resolver], mapping: ObjectMapping
) -> exp.DataType | None:
    """Resolve a composite field's type from a dot access.

    Example: `(p.address).city` resolves to the type of the `city` field.
    """
    fields = resolve_composite_fields(expression.this.unnest(), resolver, resolvers, mapping)
    return next((field.kind for field in fields or [] if field.name == expression.expression.name), None)


def _resolve_array_type(
    expression: exp.Array | exp.ArrayAgg,
    resolver: Resolver | None,
    resolvers: dict[int, Resolver],
    mapping: ObjectMapping,
) -> exp.DataType | None | object:
    """Resolve an array's element type from its first element.

    Returns `_UNRESOLVED` when the element's type can't be determined.

    Example: `ARRAY[p.items]` resolves to an array of `p.items`'s type.
    """
    element = expression.this if isinstance(expression, exp.ArrayAgg) else next(iter(expression.expressions), None)
    element_type = resolve_expression_type(element, resolver, resolvers, mapping) if element is not None else None
    if element_type is None:
        return _UNRESOLVED
    return exp.DataType(this=exp.DType.ARRAY, expressions=[element_type.copy()], nested=True)


def _resolve_unnest_element_type(
    expression: exp.Bracket | exp.Explode | exp.Unnest,
    resolver: Resolver | None,
    resolvers: dict[int, Resolver],
    mapping: ObjectMapping,
) -> exp.DataType | None | object:
    """Resolve an array element's type from an indexing, EXPLODE, or UNNEST operation.

    Returns `_UNRESOLVED` when the array's own type can't be determined, so the caller falls back
    to SQLGlot's own inferred type.

    Example: `UNNEST(p.items)` resolves to the element type of `p.items`.
    """
    if isinstance(expression, exp.Bracket) and any(isinstance(index, exp.Slice) for index in expression.expressions):
        return None

    array = expression.expressions[0] if isinstance(expression, exp.Unnest) else expression.this
    array_type = resolve_expression_type(array, resolver, resolvers, mapping)
    if array_type is not None and array_type.is_type(exp.DType.ARRAY) and array_type.expressions:
        return array_type.expressions[0]
    return _UNRESOLVED


def _resolve_call_type(
    expression: exp.Expr, resolver: Resolver | None, resolvers: dict[int, Resolver], mapping: ObjectMapping
) -> exp.DataType | None | object:
    """Resolve a function call's return type, covering record-populating and user-defined functions.

    Returns `_UNRESOLVED` when the call has no known return type.

    Example: `make_pair(1, 2)` resolves to the user-defined function's declared return type.
    """
    call = expression.expression if isinstance(expression, exp.Dot) else expression
    if not isinstance(call, exp.Anonymous):
        return _UNRESOLVED

    if call.name.lower() in POPULATE_RECORD_FUNCTIONS and call.expressions:
        result = resolve_expression_type(call.expressions[0], resolver, resolvers, mapping)
        return _UNRESOLVED if result is None else result

    udf = _try_lookup_udf_call(call, mapping)
    return udf.return_type if udf and udf.return_type is not None else _UNRESOLVED


def _try_lookup_udf_call(call: exp.Expr, mapping: ObjectMapping) -> UserDefinedFunctionQuery | None:
    """Look up a user-defined function call, swallowing an unknown-function lookup error.

    Example: `make_pair(1, 2)` resolves to the matching UDF, or `None` if `make_pair` isn't declared.
    """
    if not isinstance(call, exp.Anonymous):
        return None
    try:
        return mapping.lookup_udf_call(call)
    except exception.MappingError:
        return None


def _find_scope_projection(source: Scope, outputs: list[str], name: str) -> exp.Expr | None:
    """Find a scope's unaliased projection matching an unambiguous output name.

    Example: `p.total` resolves to the unaliased `SUM(amount)` projection aliased as `total`.
    """
    relation = source.expression.this if isinstance(source.expression, exp.Lateral) else source.expression
    selects = relation.unnest().selects
    if outputs.count(name) == 1:
        index = outputs.index(name)
        if index < len(selects):
            return selects[index].unalias()
    return None


def lookup_composite_fields(data_type: exp.DataType | None, mapping: ObjectMapping) -> list[exp.ColumnDef] | None:
    """Return a named composite's ordered field definitions.

    Example: `pair` gives `x INT, y TEXT`.
    """
    table = get_composite_table(data_type)
    if table is None:
        return None
    query = mapping.lookup_type_query(table, raise_on_missing=False) or mapping.lookup_table_query(
        table, raise_on_missing=False
    )
    return query.get_column_defs() if query is not None else None


def get_composite_table(data_type: exp.DataType | None) -> exp.Table | None:
    """Return the table representing a user-defined composite type, or `None` for any other type.

    Example: a user-defined `pair` type gives the table `pair`, while `INT` gives `None`.
    """
    if isinstance(data_type, exp.DataType) and data_type.this == exp.DType.USERDEFINED and data_type.args.get("kind"):
        kind = data_type.args["kind"]
        if isinstance(kind, str):
            parts = [exp.to_identifier(name) for name in kind.split(".")]
        elif isinstance(kind, exp.Dot):
            parts = [part.copy() for part in kind.flatten()]
        else:
            parts = [kind.copy()]
        return exp.table_(parts[-1].name, db=parts[-2].name if len(parts) > 1 else None, catalog=parts[-3].name if len(parts) > 2 else None)
    return None


def _lookup_table_column_type(source: exp.Table, node: exp.Expr, name: str, mapping: ObjectMapping) -> exp.DataType | None:
    """Resolve a column's declared type from a table source's column mapping.

    Example: `p.items` resolves against the `items` table bound to alias `p`.
    """
    columns = mapping.find_columns_for_table(source, raise_on_missing=False, ensure_data_types=True) or {}
    renamed = dict(zip(node.alias_column_names, columns))
    return columns.get(renamed.get(name, name))


def get_row_type(alias: str, resolver: Resolver) -> exp.DataType | None:
    """Return the composite row type of a table source bound to an alias in the resolver's scope.

    Example: `FROM items p` with alias `p` gives the composite type `items`, while a subquery source gives `None`.
    """
    _, source = resolver.scope.selected_sources[alias]
    if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
        return build_composite_type(source)
    return None


def build_composite_type(table: exp.Table) -> exp.DataType:
    """Build a user-defined composite type from a table's name, keeping any schema qualifier.

    Example: the table `public.items` gives the user-defined type `public.items`.
    """
    parts = [part.copy() for part in table.parts]
    kind = exp.Dot.build(parts) if len(parts) > 1 else parts[0]
    return exp.DataType.build(kind, udt=True)


def lookup_type_fields(data_type: exp.DataType | None, mapping: ObjectMapping) -> set[str]:
    """Return the set of field names of a named composite, or an empty set for any other type.

    Example: `pair` gives `{"x", "y"}`.
    """
    return {column.name for column in lookup_composite_fields(data_type, mapping) or []}


def is_system_function(name: exp.Identifier, mapping: ObjectMapping) -> bool:
    """Whether the dialect has a built-in function with this name taking one argument.

    Example: `lower` is a system function, while `pair` is not.
    """
    return mapping.dialect_config.has_function(name.name, 1)


def _build_udt_candidates(table: exp.Table, mapping: ObjectMapping) -> list[exp.DataType]:
    """Build the composite type variants a table reference may match: as written, without the current user schema, or with it added.

    Example: `public.pair` with current user schema `public` gives `public.pair` and `pair`, while `pair` gives `pair` and `public.pair`.
    """
    if table.db not in ("", mapping.current_user_schema):
        return [build_composite_type(table)]

    without_schema = table.copy()
    without_schema.set("db", None)
    with_schema = table.copy()
    with_schema.set("db", exp.to_identifier(mapping.current_user_schema))
    variants = [table, without_schema, with_schema]
    return list(dict.fromkeys(build_composite_type(variant) for variant in variants))


def lookup_udf(
    call: exp.Anonymous, argument_type: exp.DataType | None, mapping: ObjectMapping
) -> UserDefinedFunctionQuery | None:
    """Find the user-defined function matching a call, trying the argument as a composite type and its schema variants.

    Example: `pair_sum(p)` with `p` of type `pair` finds the UDF `pair_sum(pair)`.
    """
    argument_types = [argument_type]
    if table := get_composite_table(argument_type):
        argument_types = _build_udt_candidates(table, mapping)

    for data_type in argument_types:
        probe = call.copy()
        probe.expressions[0].type = data_type
        udf = _try_lookup_udf_call(probe, mapping)
        if udf and match_callable_arguments(probe.expressions, udf.parameters):
            return udf
    return None


def get_declared_column_type(table: exp.Table, column: str, mapping: ObjectMapping) -> exp.DataType | None:
    """Return the type a table or view declares for a column, or `None` if it is unknown.

    Example: `dest.v` declared as `v val` gives `val`.
    """
    query = mapping.lookup_table_query(table, raise_on_missing=False)
    if query is None:
        return None
    return next((c.kind for c in query.get_column_defs() if c.name == column and isinstance(c.kind, exp.DataType)), None)


def get_composite_leaves(
    data_type: exp.DataType | None,
    mapping: ObjectMapping,
    names: tuple[str, ...] = (),
    positions: tuple[int, ...] = (),
) -> list[tuple[tuple[str, ...], tuple[int, ...], exp.DataType]]:
    """Return the field names, field positions and type of every deepest field of a named composite, or [] for any other type.

    Example: `val(p text, q user(x text, y text))` gives
    `[(('p',), (0,), text), (('q', 'x'), (1, 0), text), (('q', 'y'), (1, 1), text)]`
    """
    leaves = []
    for position, field in enumerate(lookup_composite_fields(data_type, mapping) or []):
        field_names, field_positions = (*names, field.name), (*positions, position)
        nested = get_composite_leaves(field.kind, mapping, field_names, field_positions)
        leaves.extend(nested or [(field_names, field_positions, field.kind)])
    return leaves


def get_field_indexes(
    data_type: exp.DataType | None, field_path: tuple[str, ...], mapping: ObjectMapping
) -> tuple[int | None, ...]:
    """Return the position of each name in `field_path`, level by level, within the composite `data_type`.

    An unknown type or name gives None at that level and below. The fields of an anonymous record are named
    `f1`, `f2`, ... by position.

    Example: `get_field_indexes(val, ('q', 'x'), mapping)` -> `(1, 0)`
    """
    indexes: list[int | None] = []
    current = data_type
    for name in field_path:
        fields = lookup_composite_fields(current, mapping) or []
        names = [f.name for f in fields]
        if name in names:
            position = names.index(name)
            indexes.append(position)
            current = fields[position].kind
        elif not fields and re.fullmatch(r"f[1-9]\d*", name):
            indexes.append(int(name[1:]) - 1)
            current = None
        else:
            indexes.append(None)
            current = None
    return tuple(indexes)


def is_record_type(data_type: exp.DataType | None) -> bool:
    """Return whether a cast target can hold a record (a user-defined or unknown type). A scalar or JSON type cannot.

    Example: `val` (user-defined) -> True, `text` -> False, `jsonb` -> False
    """
    return isinstance(data_type, exp.DataType) and data_type.this in (exp.DType.USERDEFINED, exp.DType.UNKNOWN)
