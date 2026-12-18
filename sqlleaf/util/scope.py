from sqlglot import exp
from sqlglot.optimizer import Scope


def get_lateral_scope(scope: Scope, table: str) -> Scope | None:
    """
    Find the Scope of a derived table that a LATERAL query references from its outer query.

    For example, in `FROM (SELECT 1 AS a) AS x, LATERAL (SELECT x.a) AS s`, the scope of the
    inner `SELECT x.a` has no sources, but the enclosing lateral scope has `x` as a lateral source.
    """
    parent = scope
    while parent:
        if isinstance(source := dict(parent.lateral_sources).get(table), Scope):
            return source
        parent = parent.parent
    return None


def get_lateral_source(scope: Scope, name: str) -> exp.Expr | None:
    """
    Get the expression that a lateral scope can reference by alias, resolving derived tables
    (which sqlglot stores as a Scope) to their query, consistent with `scope.references`.

    For example, in `FROM (SELECT 1 AS a) AS x, LATERAL (SELECT x.a) AS s`, looking up 'x'
    in the lateral's scope returns the `SELECT 1 AS a` expression.
    """
    source = dict(scope.lateral_sources).get(name)
    return source.expression if isinstance(source, Scope) else source
