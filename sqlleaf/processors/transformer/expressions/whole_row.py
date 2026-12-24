from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.scope import ScopeType

from sqlleaf.util.log import transformation
from sqlleaf.mappings import ObjectMapping
from sqlleaf.processors.binder import RelationBinder
from sqlleaf.util.expression import find_enclosing_scope, is_row_function


@transformation
def rewrite_whole_row_arguments(statement: exp.Expr, mapping: ObjectMapping, binder: RelationBinder | None = None) -> None:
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
    binder = binder or RelationBinder(statement, mapping)
    scopes = binder.scopes
    source_columns: dict[int, list[list[str] | None]] = {}
    for star in stars:
        if star.table in system_columns:
            continue
        scope = find_enclosing_scope(star.parent, scopes)
        if scope is None:
            continue
        if scope.scope_type not in (ScopeType.ROOT, ScopeType.SUBQUERY):
            continue
        symbol = binder.lookup(star.table, scope)
        relation = None if symbol is None else symbol.relation
        if not isinstance(relation, exp.Table) or not isinstance(relation.this, exp.Identifier):
            continue
        if binder.is_null_extended(star.table, scope):
            continue

        if id(scope) not in source_columns:
            source_columns[id(scope)] = [binder.lookup(alias, scope).columns for alias in scope.selected_sources]
        if all(columns is not None and star.table not in columns for columns in source_columns[id(scope)]):
            star.replace(exp.Column(this=star.args["table"].copy()))


def is_whole_row_argument(column: exp.Column) -> bool:
    """Distinguish qualified scalar stars from projection, row-item, and array stars.

    Example:
        `COUNT(DISTINCT p.*)` has a whole-row argument; `COUNT(*)` and `ROW(p.*)` do not.
    """
    if not (isinstance(column.this, exp.Star) and column.table) or column.db or column.catalog:
        return False
    if isinstance(column.find_ancestor(exp.Array, exp.Query), exp.Array):
        return False

    parent = column.parent
    while parent is not None:
        if isinstance(parent, (exp.Query, exp.Tuple, exp.Values, exp.Dot, exp.Join)):
            return False
        if isinstance(parent, exp.Func):
            return not is_row_function(parent)
        if isinstance(parent, (exp.Filter, exp.WithinGroup)):
            return True
        parent = parent.parent
    return False


def is_array_element_star(column: exp.Column) -> bool:
    """Check whether a qualified star is one whole-row element of an `ARRAY[...]` constructor.

    PostgreSQL keeps `p.*` inside `ARRAY[...]` as a single element, so it must stay one node.
    Unlike a `SELECT` list, where `p.*` expands to one output per column, here it is the whole row of `p`
    as one composite value; a bare `*` has no such value meaning.

    Example:
        `ARRAY[p.*]` matches; `ARRAY[s.p.*]` and `ARRAY[*]` do not.
    """
    return (
        isinstance(column.this, exp.Star)
        and bool(column.table)
        and not (column.db or column.catalog)
        and isinstance(column.parent, exp.Array)
    )


@transformation
def rewrite_whole_row_field_access(statement: exp.Expr) -> None:
    """Lower a normalized `(p.*).b` field selection to `p.b` for qualification."""
    for dot in list(statement.find_all(exp.Dot)):
        row = dot.this.unnest()
        if isinstance(row, exp.Column) and row.is_star and row.table and isinstance(dot.expression, exp.Identifier):
            column = row.copy()
            column.set("this", dot.expression.copy())
            dot.replace(column)
