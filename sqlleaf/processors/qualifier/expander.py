from __future__ import annotations

import logging
import typing as t

from sqlglot import exp
from sqlglot.optimizer import Scope, annotate_types, qualify_columns, traverse_scope
from sqlglot.optimizer.resolver import Resolver

from sqlleaf import exception
from sqlleaf.processors.qualifier.qualifier import unnest_whole_row_references
from sqlleaf.registry import mappings
from sqlleaf.util.log import transformation
from sqlleaf.util.scope import find_source_scope

if t.TYPE_CHECKING:
    from sqlleaf.models.query.base_query import Query

logger = logging.getLogger("sqlleaf")


def _align_ctas_columns(stmt: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping) -> None:
    """
    For `CREATE TABLE x (a, b) SELECT ...`, the target columns come first in the SELECT, using the
    matching source column if one exists or NULL otherwise. Source columns not in the target are appended,
    and are also added to the target column definitions.

    Example:
        `CREATE TABLE bar (m INT, n INT) SELECT n, 2 AS k FROM foo`
        ->
        the SELECT is rewritten to `SELECT NULL AS m, n AS n, 2 AS k FROM foo`, and the target becomes `(m INT, n INT, k INT)`.
    """
    # The types of the source columns are needed for the columns appended to the target definition
    annotate_types.annotate_types(stmt.expression, dialect=dialect, schema=object_mapping)

    target_defs = list(stmt.this.expressions)
    selects = list(stmt.selects)
    aligned = []
    for col in target_defs:
        idx = next((i for i, s in enumerate(selects) if s.alias_or_name == col.name), None)
        if idx is None:
            aligned.append(exp.null().as_(col.this))
        else:
            aligned.append(selects.pop(idx).as_(col.this))

    appended = [exp.ColumnDef(this=exp.to_identifier(s.alias), kind=s.type.copy() if s.type else None) for s in selects]
    stmt.expression.set("expressions", aligned + selects)
    stmt.this.set("expressions", target_defs + appended)


def is_ctas_query(stmt: exp.Expr) -> bool:
    """
    Returns True if the statement is a `CREATE TABLE x (a, b) SELECT ...` (i.e. a CTAS with a column list).
    """
    return (
        isinstance(stmt, exp.Create)
        and stmt.kind == "TABLE"
        and isinstance(stmt.this, exp.Schema)
        and isinstance(stmt.expression, exp.Select)
    )


def rename_selects_to_target_columns(stmt: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping) -> None:
    """
    Rename the projections of a qualified `CREATE TABLE/VIEW ... AS SELECT` to the column list of its target,
    as sqlglot may have added its own aliases. For MySQL's `CREATE TABLE x (a, b) SELECT ...`, the SELECT is aligned
    to the target columns instead.

    Example:
        `CREATE VIEW v (a, b) AS SELECT t.x AS c, t.y AS d FROM t`
        ->
        `CREATE VIEW v (a, b) AS SELECT t.x AS a, t.y AS b FROM t`
    """
    if dialect == "mysql" and is_ctas_query(stmt):
        _align_ctas_columns(stmt, dialect, object_mapping)
        return

    for i, target_column in enumerate(stmt.this.expressions):
        if isinstance(target_column, exp.ColumnDef):
            target_column = target_column.this
        stmt.selects[i] = stmt.selects[i].as_(target_column)


@transformation
def expand_output_star(query: Query, statement: exp.Expr) -> None:
    """
    Expand the 'inserted.*' or 'deleted.*' star in a T-SQL 'OUTPUT .. INTO' clause into one column per
    column of the target table, so that the OUTPUT expressions are fully qualified.

    For example, the query:
        UPDATE t1 SET id = 2, val = 1 OUTPUT inserted.* INTO t2 (id, val) WHERE id = 1;

    is rewritten to:
        UPDATE t1 SET id = 2, val = 1 OUTPUT inserted.id, inserted.val INTO t2 (id, val) WHERE id = 1;
    """
    if not isinstance(statement, (exp.Insert, exp.Update, exp.Delete)):
        return

    returning: exp.Returning | None = statement.args.get("returning")
    if not returning or not returning.args.get("into"):
        return

    table_query = query.object_mapping.lookup_table_query(query.get_target_as_table())
    if not table_query:
        return

    column_names = [c.name for c in table_query.get_column_defs()]
    expanded: list[exp.Expr] = []
    for expr in returning.expressions:
        if (
            isinstance(expr, exp.Column)
            and isinstance(expr.this, exp.Star)
            and expr.table.lower() in ("inserted", "deleted")
        ):
            expanded.extend(exp.column(name, table=expr.table) for name in column_names)
        else:
            expanded.append(expr)

    returning.set("expressions", expanded)


@transformation
def expand_returning_stars(statement: exp.Expr, child_table: exp.Table, object_mapping: mappings.ObjectMapping) -> None:
    """
    Expand the stars in the RETURNING clause of an INSERT/UPDATE/DELETE/MERGE in place, into one column per column
    of the table they refer to. sqlglot's qualify() cannot do this, as it does not see a DML statement's RETURNING.

    A star refers to the target table (also when qualified as the OLD/NEW pseudo-tables), and for MERGE
    an unqualified star returns the target columns followed by the USING source's columns.
    A star that cannot be resolved is left as-is.

    For example, the query:
        MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE RETURNING *

    is rewritten to:
        MERGE INTO t USING s ON t.id = s.id WHEN MATCHED THEN DELETE RETURNING t.id, t.val, s.id, s.val
    """
    returning = statement.args.get("returning")
    if not returning:
        return

    target_columns = _get_table_column_names(child_table, object_mapping)
    if target_columns is None:
        return

    target_qualifier = child_table.alias_or_name
    target_names = {target_qualifier.lower(), child_table.name.lower(), "old", "new"}

    source_columns = None
    source_qualifier: str | None = None
    using = statement.args.get("using") if isinstance(statement, exp.Merge) else None
    if using is not None:
        source_columns = _get_table_column_names(using, object_mapping)
        source_qualifier = using.alias_or_name

    expanded = []
    for expr in returning.expressions:
        qualifier = expr.table if isinstance(expr, exp.Column) else ""

        if not expr.is_star:
            expanded.append(expr)
        elif not qualifier:
            expanded.extend(exp.column(name, table=target_qualifier) for name in target_columns)
            if source_columns is not None:
                expanded.extend(exp.column(name, table=source_qualifier) for name in source_columns)
        elif qualifier.lower() in target_names:
            expanded.extend(exp.column(name, table=qualifier) for name in target_columns)
        elif (
            source_columns is not None
            and source_qualifier is not None
            and qualifier.lower() == source_qualifier.lower()
        ):
            expanded.extend(exp.column(name, table=qualifier) for name in source_columns)
        else:
            expanded.append(expr)

    returning.set("expressions", expanded)


def expand_writable_cte_returning_stars(ctes: list[exp.CTE], object_mapping: mappings.ObjectMapping) -> None:
    """
    Expand the RETURNING stars of every writable CTE of a statement, in place and in a single pass.
    This runs before the CTEs are split into child queries, so the parent and each child see the same columns.

    Example: `WITH m AS (INSERT INTO t (a, b) SELECT ... RETURNING *) ...`
    becomes `WITH m AS (INSERT INTO t (a, b) SELECT ... RETURNING t.a, t.b) ...`.
    """
    for cte in ctes:
        dml = cte.this
        if not isinstance(dml, exp.DML):
            continue

        target = dml.this if isinstance(dml, (exp.Update, exp.Delete)) else dml.find(exp.Table)
        if target is not None:
            expand_returning_stars(dml, target.copy(), object_mapping)


@transformation
def rewrite_returning_as_select(cte: exp.CTE, child_table: exp.Table, object_mapping: mappings.ObjectMapping) -> bool:
    """
    Replace the DML statement of a writable CTE, in place, with `SELECT <RETURNING expressions> FROM <target table>`.
    The stars are expanded first, the OLD/NEW pseudo-tables are mapped to the target table, and for a MERGE the
    USING source is joined in. Returns False, leaving the CTE as-is, when the statement has no RETURNING clause.

    Example: `m AS (UPDATE target SET a = 1 RETURNING a, b)` becomes `m AS (SELECT a, b FROM target)`.
    """
    dml = cte.this
    returning = dml.args.get("returning")
    if not returning:
        return False

    for col_expr in returning.expressions:
        if not isinstance(col_expr, (exp.Alias, exp.Column, exp.Star)):
            message = f"Non-column expression ({col_expr}) must have an alias inside RETURNING to prevent ambiguity."
            raise exception.SqlLeafException(message=message)

    # Replace the OLD & NEW aliases with the table alias if it exists. Otherwise, remove it to be valid.
    for col in list(returning.find_all(exp.Column)):
        if col.table.lower() not in ("old", "new"):
            continue

        if child_table.alias:
            col.set("table", exp.to_identifier(child_table.alias, quoted=False))
        else:
            col.args["table"].pop()
            if isinstance(col.this, exp.Star):
                # optimize() needs Star(), not Column(Star())
                col.replace(col.this)

    # Move the (already mutated) RETURNING expressions into the SELECT rather than copying them
    returning_expressions = [col_expr.pop() for col_expr in list(returning.expressions)]
    select = exp.Select(expressions=returning_expressions).from_(child_table)
    if isinstance(dml, exp.Merge):
        select = select.join(dml.args["using"], on=dml.args["on"])

    cte.set("this", select)
    return True


def _get_table_column_names(
    source: exp.Table | exp.Subquery, object_mapping: mappings.ObjectMapping
) -> list[str] | None:
    """
    Get the column names of a table or a subquery, or None if they are not known.

    Example: for table t with columns (id, val), returns ["id", "val"].
    """
    if isinstance(source, exp.Subquery):
        query = source.unnest().copy()
        if not isinstance(query, exp.Query):
            return None
        if "*" in query.named_selects:
            query = qualify_columns.qualify_columns(query, schema=object_mapping, expand_alias_refs=False)

        names = query.named_selects
        return None if "*" in names else names

    table_query = object_mapping.lookup_table_query(source)
    if not table_query:
        return None

    return [c.name for c in table_query.get_column_defs()]


def find_outer_star_owner(projection: exp.Expr, scope: Scope) -> Scope | None:
    """
    Find the scope of the enclosing query that owns the table of a `table.*` projection, when the star belongs to
    an outer table rather than to a source of its own scope.

    Example: in `FROM users u, LATERAL (SELECT v.* FROM (SELECT u.*) v) s`, the projection `u.*` of the inner
    `SELECT u.*` is owned by the outer scope that has `u` as a source, while `v.*` is owned by its own scope.
    """
    if not (isinstance(projection, exp.Column) and isinstance(projection.this, exp.Star) and projection.table):
        return None

    if projection.table in scope.sources or scope.parent is None:
        return None

    return find_source_scope(projection.table, scope.parent)


@transformation
def expand_outer_table_stars_inside_lateral_subquery(
    statement: exp.Expr, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Expand `u.*` when `u` is a table of an enclosing query. sqlglot gives up on these when a scope in between has
    a source with unexpanded stars, such as `v` below, so the star would reach the optimizer unexpanded.

    Example: `FROM users u, LATERAL (SELECT v.* FROM (SELECT u.*) v) s` becomes
    `FROM users u, LATERAL (SELECT v.* FROM (SELECT u.first_name, u.last_name) v) s`.
    """
    unnest_whole_row_references(statement, dialect=object_mapping.dialect_name)
    system_columns = {column.name for column in object_mapping.dialect_config.SYSTEM_COLUMNS}

    for scope in traverse_scope(statement):
        if not isinstance(scope.expression, exp.Select):
            continue

        projections: list[exp.Expr] = []
        for projection in scope.expression.selects:
            if isinstance(projection, exp.Column) and (owner := find_outer_star_owner(projection, scope)):
                columns = Resolver(owner, object_mapping).get_source_columns(projection.table, only_visible=True)
                cols = [name for name in columns if name not in system_columns]

                if columns and "*" not in cols:
                    projections.extend(exp.column(name, table=projection.table) for name in cols)
                    continue

            projections.append(projection)

        scope.expression.set("expressions", projections)


def replace_output_pseudocolumns(
    expressions: list[exp.Expr],
    statement: exp.Insert | exp.Update | exp.Delete,
    target_alias: str,
    columns: list[exp.Expr],
) -> list[exp.Expr]:
    """
    Replace the 'inserted'/'deleted' pseudocolumns in OUTPUT expressions with the target table's columns,
    aliasing each expression to the corresponding INTO column when given.

    For example, 'OUTPUT inserted.name INTO audit (n)' on target 't' gives: [t.name AS n]
    """
    values = []
    for i, expr in enumerate(expressions):
        expr = expr.transform(_replace_output_pseudocolumn, statement=statement, target_alias=target_alias)
        if columns:
            expr = exp.alias_(expr, columns[i].name)
        values.append(expr)

    return values


def _replace_output_pseudocolumn(
    node: exp.Column,
    statement: exp.Insert | exp.Update | exp.Delete,
    target_alias: str,
) -> exp.Column | exp.Null:
    """
    Replace an 'inserted' or 'deleted' pseudocolumn in an OUTPUT clause with an expression on the target table.
    """
    if not isinstance(node, exp.Column) or node.table.lower() not in ("inserted", "deleted"):
        return node

    if node.table.lower() == "inserted" and isinstance(statement, exp.Delete):
        return exp.null()
    if node.table.lower() == "deleted" and isinstance(statement, exp.Insert):
        return exp.null()

    return exp.column(node.name, table=target_alias)
