from __future__ import annotations

import typing as t

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.util import expression


def validate_query_is_not_recursive(expr: exp.Create, inner_statements: t.Iterable[exp.Expr]) -> None:
    """
    Raise an InvalidQueryError if a routine's body re-creates the routine itself.

    Example: `CREATE PROCEDURE x() AS $$ CREATE PROCEDURE x() AS $$ ... $$ $$` raises.
    """
    table = expression.get_table(expr)
    kind = str(expr.args.get("kind") or "").upper()

    for stmt in inner_statements:
        for inner in stmt.find_all(exp.Create):
            inner_kind = str(inner.args.get("kind") or "").upper()
            inner_table = inner.find(exp.Table)

            if inner_kind != kind or inner_table is None or inner_table.name.lower() != table.name.lower():
                continue

            if inner_table.db and table.db and inner_table.db.lower() != table.db.lower():
                continue

            exception.raise_error(
                exception.InvalidQueryError,
                message=f"The {kind.lower()} '{table.name}' must not recursively define itself.",
            )
