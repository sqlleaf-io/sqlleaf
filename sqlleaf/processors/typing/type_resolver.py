from __future__ import annotations

import re

from sqlglot import exp
from sqlglot.optimizer.resolver import Resolver

from sqlleaf import exception
from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.registry.overloading import match_callable_arguments
from sqlleaf.models.query import UserDefinedFunctionQuery


def try_lookup_udf_call(call: exp.Expr, mapping: ObjectMapping) -> UserDefinedFunctionQuery | None:
    """Look up a user-defined function call, swallowing an unknown-function lookup error.

    Example: `make_pair(1, 2)` resolves to the matching UDF, or `None` if `make_pair` isn't declared.
    """
    if not isinstance(call, exp.Anonymous):
        return None
    try:
        return mapping.lookup_udf_call(call)
    except exception.MappingError:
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


def get_source_column_type(source: exp.Table, node: exp.Expr, name: str, mapping: ObjectMapping) -> exp.DataType | None:
    """Resolve a column's declared type from a table source, honouring column renames in its alias.

    Uses the table's declared column definitions, or else the mapping's known columns.

    Example: `p.items` resolves against the `items` table bound to alias `p`; with `FROM items p(a, b)`, `p.a` resolves to the first column.
    """
    query = mapping.lookup_table_query(source, raise_on_missing=False)
    if query is not None:
        columns = {column.name: column.kind for column in query.get_column_defs()}
    else:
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
        udf = try_lookup_udf_call(probe, mapping)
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
