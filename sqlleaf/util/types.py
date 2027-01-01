from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.optimizer.resolver import Resolver


def is_composite_type(data_type: exp.Expr | None) -> t.TypeGuard[exp.DataType]:
    """Return whether a type is a user-defined composite, which is how PostgreSQL names record-like types.

    Example: a user-defined `pair` type gives True, while `INT` gives False.
    """
    return isinstance(data_type, exp.DataType) and data_type.this == exp.DType.USERDEFINED


def same_composite_name(left: exp.DataType, right: exp.DataType) -> bool:
    """Compare two composite types by name, since a composite's kind may be stored as a str or an Identifier.

    Example: `public.Pair` and `PUBLIC.pair` are the same composite name.
    """
    return left.sql().lower() == right.sql().lower()


def get_composite_table(data_type: exp.DataType | None) -> exp.Table | None:
    """Return the table representing a user-defined composite type, or `None` for any other type.

    Example: a user-defined `pair` type gives the table `pair`, while `INT` gives `None`.
    """
    if is_composite_type(data_type) and data_type.args.get("kind"):
        kind = data_type.args["kind"]
        parts: list[exp.Expr]

        if isinstance(kind, str):
            parts = [exp.to_identifier(name) for name in kind.split(".")]
        elif isinstance(kind, exp.Dot):
            parts = [part.copy() for part in kind.flatten()]
        else:
            parts = [kind.copy()]

        return exp.table_(
            parts[-1].name,
            db=parts[-2].name if len(parts) > 1 else None,
            catalog=parts[-3].name if len(parts) > 2 else None,
        )

    return None


def build_composite_type(table: exp.Table) -> exp.DataType:
    """Build a user-defined composite type from a table's name, keeping any schema qualifier.

    Example: the table `public.items` gives the user-defined type `public.items`.
    """
    parts = [part.copy() for part in table.parts]
    kind = exp.Dot.build(parts) if len(parts) > 1 else parts[0]
    return exp.DataType(this=exp.DType.USERDEFINED, kind=kind)


def is_record_type(data_type: exp.DataType | None) -> bool:
    """Return whether a cast target can hold a record (a user-defined or unknown type). A scalar or JSON type cannot.

    Example: `val` (user-defined) -> True, `text` -> False, `jsonb` -> False
    """
    return isinstance(data_type, exp.DataType) and data_type.this in (exp.DType.USERDEFINED, exp.DType.UNKNOWN)


def get_user_defined_data_type(dialect: str, kind: str | exp.Identifier | exp.Dot | None = None) -> exp.DataType:
    """Returns a user-defined DataType for `kind` (e.g. "s.mytype"), or a generic USER-DEFINED type if None."""
    if kind:
        if isinstance(kind, str):
            if "." in kind:
                parts = kind.split(".")
                kind = exp.Dot.build([exp.Identifier(this=p, quoted=False) for p in parts])
            else:
                kind = exp.Identifier(this=kind, quoted=False)
        return exp.DataType.build(kind, udt=True, dialect=dialect)
    return exp.DataType.build("USER-DEFINED", dialect=dialect)


def get_row_type(alias: str, resolver: Resolver) -> exp.DataType | None:
    """Return the composite row type of a table source bound to an alias in the resolver's scope.

    Example: `FROM items p` with alias `p` gives the composite type `items`, while a subquery source gives `None`.
    """
    _, source = resolver.scope.selected_sources[alias]
    if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
        return build_composite_type(source)
    return None
