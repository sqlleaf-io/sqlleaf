from __future__ import annotations

import typing as t

from sqlglot import exp
from sqlglot.optimizer import Scope


def get_subquery_scope(scope: Scope, query: exp.Expr) -> Scope:
    """
    Find the Scope of a subquery, which may sit inside a table function such as UNNEST((SELECT ...)).

    For example, in `SELECT p.a FROM UNNEST((SELECT ARRAY_AGG(a) FROM items)) AS p(a)`, the subquery
    `SELECT ARRAY_AGG(a) FROM items` belongs to the UNNEST's scope, not to the outer SELECT's scope.
    """
    candidate_scopes = [*scope.subquery_scopes, *(s for udtf in scope.udtf_scopes for s in udtf.subquery_scopes)]
    return [s for s in candidate_scopes if s.expression is query][0]


def get_select_scopes(scope: Scope) -> list[Scope]:
    """
    Get the SELECT scopes that produce the rows of a query, descending through UNION branches.

    Example: for `SELECT a FROM x UNION ALL SELECT b FROM y`, returns the scopes of `SELECT a FROM x` and `SELECT b FROM y`.
    """
    if isinstance(scope.expression, exp.SetOperation):
        return [select for branch in scope.set_operation_scopes for select in get_select_scopes(branch)]
    return [scope]


def find_source_scope(alias: str, scope: Scope) -> Scope | None:
    """Find the scope exposing a FROM source alias, walking out through correlated parent scopes.

    Example: in `SELECT (SELECT p.x) FROM items p`, the alias `p` is found on the outer scope.
    """
    while alias not in scope.selected_sources:
        if not scope.can_be_correlated or scope.parent is None:
            return None
        scope = scope.parent
    return scope


def _enclosing_scopes(scope: Scope | None) -> t.Iterator[Scope]:
    """
    Yield a scope, then the parent scopes that a column in it can correlate with, nearest first.

    Example: in `SELECT (SELECT p.x) FROM items p`, the inner SELECT yields itself, then the outer SELECT.
    """
    while scope is not None:
        yield scope
        scope = scope.parent if scope.can_be_correlated else None
