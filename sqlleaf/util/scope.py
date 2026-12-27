from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer import Scope
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import build_scope, traverse_scope

from sqlleaf.util.types import build_composite_type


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


def get_subquery_scope(scope: Scope, query: exp.Expr) -> Scope:
    """
    Find the Scope of a subquery, which may sit inside a table function such as UNNEST((SELECT ...)).

    For example, in `SELECT p.a FROM UNNEST((SELECT ARRAY_AGG(a) FROM items)) AS p(a)`, the subquery
    `SELECT ARRAY_AGG(a) FROM items` belongs to the UNNEST's scope, not to the outer SELECT's scope.
    """
    candidate_scopes = [*scope.subquery_scopes, *(s for udtf in scope.udtf_scopes for s in udtf.subquery_scopes)]
    return [s for s in candidate_scopes if s.expression == query][0]


def get_select_scopes(scope: Scope) -> list[Scope]:
    """
    Get the SELECT scopes that produce the rows of a query, descending through UNION branches.

    Example: for `SELECT a FROM x UNION ALL SELECT b FROM y`, returns the scopes of `SELECT a FROM x` and `SELECT b FROM y`.
    """
    if isinstance(scope.expression, exp.SetOperation):
        return [select for branch in scope.set_operation_scopes for select in get_select_scopes(branch)]
    return [scope]


def get_lateral_source(scope: Scope, name: str) -> exp.Expr | None:
    """
    Get the expression that a lateral scope can reference by alias, resolving derived tables
    (which sqlglot stores as a Scope) to their query, consistent with `scope.references`.

    For example, in `FROM (SELECT 1 AS a) AS x, LATERAL (SELECT x.a) AS s`, looking up 'x'
    in the lateral's scope returns the `SELECT 1 AS a` expression.
    """
    source = dict(scope.lateral_sources).get(name)
    return source.expression if isinstance(source, Scope) else source


def build_row_scopes(statement: exp.Expr) -> dict[int, Scope]:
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


def find_source_scope(alias: str, scope: Scope) -> Scope | None:
    """Find the scope exposing a FROM source alias, walking out through correlated parent scopes.

    Example: in `SELECT (SELECT p.x) FROM items p`, the alias `p` is found on the outer scope.
    """
    while alias not in scope.selected_sources:
        if not scope.can_be_correlated or scope.parent is None:
            return None
        scope = scope.parent
    return scope


def get_row_type(alias: str, resolver: Resolver) -> exp.DataType | None:
    """Return the composite row type of a table source bound to an alias in the resolver's scope.

    Example: `FROM items p` with alias `p` gives the composite type `items`, while a subquery source gives `None`.
    """
    _, source = resolver.scope.selected_sources[alias]
    if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
        return build_composite_type(source)
    return None
