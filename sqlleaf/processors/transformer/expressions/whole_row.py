from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.scope import Scope, ScopeType, traverse_scope

from sqlleaf.processors.transformer.expressions.source_columns import SourceColumnsCache, resolve_source_columns
from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.util.expression import find_enclosing, is_whole_row_argument
from sqlleaf.util.log import transformation
from sqlleaf.util.scope import is_null_extended


@transformation
def rewrite_whole_row_arguments(statement: exp.Expr, mapping: ObjectMapping) -> None:
    """Use a bare PostgreSQL row alias only where it keeps the original binding.

    Example:
        `COUNT(p.*)` becomes `COUNT(p)` on an inner join with no column named `p`.
    """
    if mapping.dialect != "postgres":
        return

    stars = [column for column in statement.find_all(exp.Column) if is_whole_row_argument(column)]
    if not stars:
        return

    system_columns = {column.name for column in mapping.dialect_config.SYSTEM_COLUMNS}
    scopes = {id(scope.expression): scope for scope in traverse_scope(statement)}
    cache: SourceColumnsCache = {}
    rewritable = [star for star in stars if _is_rewritable_whole_row(star, scopes, system_columns, mapping, cache)]

    for star in rewritable:
        star.replace(exp.Column(this=star.args["table"].copy()))


def _is_rewritable_whole_row(
    star: exp.Column,
    scopes: dict[int, Scope],
    system_columns: set[str],
    mapping: ObjectMapping,
    cache: SourceColumnsCache,
) -> bool:
    """Check whether a qualified star can become a bare row alias without changing its binding.

    Example:
        `COUNT(p.*)` over an inner join with no column named `p` is rewritable; a null-extended `p` is not.
    """
    if star.table in system_columns:
        return False

    scope = find_enclosing(star.parent, scopes)
    if scope is None or scope.scope_type not in (ScopeType.ROOT, ScopeType.SUBQUERY):
        return False

    _, relation = scope.selected_sources.get(star.table, (None, None))
    if not isinstance(relation, exp.Table) or not isinstance(relation.this, exp.Identifier):
        return False

    if is_null_extended(star.table, scope):
        return False

    source_columns = [resolve_source_columns(alias, scope, mapping, cache) for alias in scope.selected_sources]
    return all(columns is not None and star.table not in columns for columns in source_columns)


@transformation
def rewrite_whole_row_field_access(statement: exp.Expr) -> None:
    """Lower a normalized `(p.*).b` field selection to `p.b` for qualification.

    Example:
        `SELECT (p.*).b FROM p` becomes `SELECT p.b FROM p`; `SELECT (p.*).b` with a db or catalog keeps them.
    """
    for dot in list(statement.find_all(exp.Dot)):
        row = dot.this.unnest()
        if isinstance(row, exp.Column) and row.is_star and row.table and isinstance(dot.expression, exp.Identifier):
            column = row.copy()
            column.set("this", dot.expression.copy())
            dot.replace(column)
