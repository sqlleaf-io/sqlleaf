from __future__ import annotations

import logging

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.typing import E

logger = logging.getLogger("sqlleaf")

# Arguments of a SELECT that must be absent for its only projection to be lifted
_OUTER_BLOCKING_ARGS = tuple(
    key for key in exp.Select.arg_types if key not in ("expressions", "with_", "kind")
)


@transformation
def unnest_scalar_subqueries(statement: E) -> None:
    """
    Lift a scalar subquery that is the only projection of a SELECT with no FROM, joins or laterals
    into that SELECT. This does not touch `SELECT .. FROM (SELECT ..)`.

    Example:
        `SELECT (SELECT a * 2 FROM src) AS b` becomes `SELECT a * 2 AS b FROM src`.
        `INSERT INTO tgt SELECT (SELECT 1)` becomes `INSERT INTO tgt SELECT 1`.
    """
    # Innermost first, so that `SELECT (SELECT (SELECT 1))` collapses completely
    for select in reversed(list(statement.find_all(exp.Select))):
        _unnest_scalar_subquery(select)


def _unnest_scalar_subquery(outer: exp.Select) -> None:
    """
    Merge the scalar subquery that is the only projection of `outer` into `outer`, in place.

    Example:
        `SELECT (SELECT a FROM src)` -> `SELECT a FROM src`
    """
    if len(outer.expressions) != 1 or any(outer.args.get(key) for key in _OUTER_BLOCKING_ARGS):
        return

    projection = outer.expressions[0]
    subquery = projection.unalias()
    inner = subquery.unnest() if isinstance(subquery, exp.Subquery) else None
    if not isinstance(inner, exp.Select) or len(inner.expressions) != 1 or subquery.args.get("alias"):
        return
    if outer.args.get("with_") and inner.args.get("with_"):
        return

    inner_projection = inner.expressions[0]
    if isinstance(projection, exp.Alias):
        inner_projection.replace(exp.alias_(inner_projection.unalias().copy(), projection.alias))

    for key, value in list(inner.args.items()):
        if key == "with_" and not value:
            continue
        outer.set(key, value)
