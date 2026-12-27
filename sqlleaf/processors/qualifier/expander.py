from __future__ import annotations

import logging
import typing as t

from sqlglot import exp
from sqlglot.optimizer import annotate_types

from sqlleaf.util.log import transformation
from sqlleaf import exception
from sqlleaf.registry import mappings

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

    appended = [exp.ColumnDef(this=exp.to_identifier(s.alias), kind=s.type.copy()) for s in selects]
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


def rename_returning_columns(statement: exp.CTE, child_table: exp.Table) -> None:
    """
    Given an (INSERT .. RETURNING *) statement, expand the star to the table's column names
    and add the correct column aliases.

    For example, the query:
        INSERT INTO fruit.raw (name)
        SELECT 'orange' AS name
        RETURNING UPPER(name)

    is rewritten to:
        SELECT UPPER(name)
        FROM fruit.raw

    Note that:
    MERGE RETURNING * returns all columns from source and target
    UPDATE RETURNING * returns all columns from target
    INSERT RETURNING * returns all columns from target
    DELETE RETURNING * returns all columns from target
    """
    returning_expr: exp.Returning = statement.this.args.get("returning", None)
    if not returning_expr:
        return

    for col_expr in returning_expr.expressions:
        if not isinstance(col_expr, (exp.Alias, exp.Column, exp.Star)):
            message = f"Non-column expression ({col_expr}) must have an alias inside RETURNING to prevent ambiguity."
            raise exception.SqlLeafException(message=message)

    # Replace the OLD & NEW aliases with the table alias if it exists. Otherwise, remove it to be valid.
    returning_columns = list(returning_expr.find_all(exp.Column))
    for col in returning_columns:
        if col.table.lower() in ["old", "new"]:
            if child_table.alias:
                col.set("table", exp.to_identifier(child_table.alias, quoted=False))
            else:
                col.args["table"].pop()
                if isinstance(col.this, exp.Star):
                    # optimize() needs Star(), not Column(Star())
                    col.replace(col.this)

    new_select = exp.select(*returning_expr.expressions).from_(child_table)
    if isinstance(statement.this, exp.Merge):
        new_select = new_select.join(statement.this.args["using"], on=statement.this.args["on"])

    statement.set("this", new_select)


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

    returning = statement.args.get("returning")
    if not returning or not returning.args.get("into"):
        return

    table_query = query.object_mapping.lookup_table_query(table=query.get_target_as_table())
    if not table_query:
        return

    column_names = [c.name for c in table_query.get_column_defs()]
    expanded = []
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
