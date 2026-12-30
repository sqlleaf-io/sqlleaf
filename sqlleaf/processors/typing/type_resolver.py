from __future__ import annotations

import re

from sqlglot import exp

from sqlleaf.models.query import UserDefinedFunctionQuery
from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.util.types import build_composite_type, get_composite_table


def lookup_composite_fields(data_type: exp.DataType | None, mapping: ObjectMapping) -> list[exp.ColumnDef] | None:
    """Return a named composite's ordered field definitions.

    Example: `pair` gives `x INT, y TEXT`.
    """
    table = get_composite_table(data_type)
    if table is None:
        return None
    query = mapping.try_lookup_composite_query(table)
    return query.get_column_defs() if query is not None else None


def get_source_column_type(source: exp.Table, node: exp.Expr, name: str, mapping: ObjectMapping) -> exp.DataType | None:
    """Resolve a column's declared type from a table source, honouring column renames in its alias.

    Uses the table's declared column definitions, or else the mapping's known columns.

    Example: `p.items` resolves against the `items` table bound to alias `p`; with `FROM items p(a, b)`, `p.a` resolves to the first column.
    """
    columns = mapping.get_column_types(source)
    renamed = dict(zip(node.alias_column_names, columns))
    return columns.get(renamed.get(name, name))


def lookup_type_fields(data_type: exp.DataType | None, mapping: ObjectMapping) -> set[str]:
    """Return the set of field names of a named composite, or an empty set for any other type.

    Example: `pair` gives `{"x", "y"}`.
    """
    return {column.name for column in lookup_composite_fields(data_type, mapping) or []}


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
    argument_types: list[exp.DataType | None] = [argument_type]
    if table := get_composite_table(argument_type):
        argument_types = list(_build_udt_candidates(table, mapping))

    for data_type in argument_types:
        probe = call.copy()
        probe.expressions[0].type = data_type
        if udf := mapping.lookup_udf_call(probe, raise_on_missing=False, strict=True):
            return udf
    return None


def get_declared_column_type(table: exp.Table, column: str, mapping: ObjectMapping) -> exp.DataType | None:
    """Return the type a table or view declares for a column, or `None` if it is unknown.

    Example: `dest.v` declared as `v val` gives `val`.
    """
    data_type = mapping.get_column_types(table).get(column)
    return data_type if isinstance(data_type, exp.DataType) else None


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
        if nested:
            leaves.extend(nested)
        elif field.kind is not None:
            leaves.append((field_names, field_positions, field.kind))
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
