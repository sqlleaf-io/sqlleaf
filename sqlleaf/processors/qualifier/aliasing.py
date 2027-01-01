from __future__ import annotations

from enum import Enum
from itertools import chain, count

from sqlglot import exp


class AliasKind(Enum):
    TABLE = "t"  # derived tables, subqueries, inlined UDF tables
    ROW = "r"  # single ROW(...) column produced by an inlined routine


def find_all_identifier_names(statement: exp.Expr) -> set[str]:
    """
    All identifiers in statement (table aliases, table and CTE names, column names and qualifiers), lowercased.
    Example: `SELECT t.a FROM x AS t` -> {"t", "x", "a"}
    """
    return {identifier.name.lower() for identifier in statement.find_all(exp.Identifier) if identifier.name}


def build_alias(kind: AliasKind, taken: set[str], name: str = "") -> str:
    """
    Builds a unique alias for a specific expression.
    Matching against `taken` is case-insensitive. Aliases are added to `taken`.

    Examples:
        taken={"_t"} -> "_t_0";
        taken={"t"} -> "t_0";
        taken={"s"}, name="s" -> "s_0";
        taken={"get_pairs"}, name="GET_PAIRS" -> "GET_PAIRS_0";
        taken={}, name="get_pairs" -> "get_pairs"
    """
    lowered = {n.lower() for n in taken}
    if name:
        candidates = chain([name], (f"{name}_{i}" for i in count(0)))
    else:
        stem = kind.value if kind.value in lowered else f"_{kind.value}"
        prefix = f"{stem}_"
        numbered = (f"{prefix}{i}" for i in count(0))
        has_numbered = any(n.startswith(prefix) and n.removeprefix(prefix).isdigit() for n in lowered)
        candidates = numbered if has_numbered else chain([stem], numbered)

    alias = next(candidate for candidate in candidates if candidate.lower() not in lowered)
    taken.add(alias.lower())
    return alias
