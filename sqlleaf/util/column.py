from __future__ import annotations

import typing as t

from sqlglot import exp

from sqlleaf import exception


def column_def_to_column(column_def: exp.ColumnDef, parent_table: exp.Table | None = None) -> exp.Column:
    """
    Convert an exp.ColumnDef to an exp.Column
    """
    if parent_table:
        table = parent_table
    elif isinstance(column_def.parent, exp.Schema):
        table: exp.Table = column_def.parent.this
    else:
        table = column_def.parent

    col = exp.column(
        column_def.name,
        table=table.name if table else None,
        db=table.db if table else None,
        catalog=table.catalog if table else None,
    )
    col.type = column_def.kind
    return col


def str_to_column_def(name: str) -> exp.ColumnDef:
    """
    Convert a string into a ColumnDef.
    """
    return exp.ColumnDef(this=exp.to_identifier(name), kind=exp.DType.UNKNOWN.into_expr())


def get_selected_column_names(statement: exp.Expr) -> list[str]:
    if isinstance(statement.expression, exp.Values):
        return [s.name for s in statement.this.expressions]
    return [s.alias_or_name for s in statement.selects]


def get_expression_for_column(column: exp.Column | int, expr: exp.Expr) -> tuple[exp.Expr, int]:
    """
    Get the expression that matches the given column name, along with its index (position) in the SELECT.
    For example, given "SELECT 1 AS a, 2 AS b", column 'b' maps to expression 2.
    """
    if isinstance(column, int):
        # The index of the query in "SELECT 1 UNION SELECT 2"
        select = getattr(expr, "selects")[column]
        idx = column
    else:
        if isinstance(expr, exp.Lateral):
            selects = [(expr, 0)]
        else:
            # Common path
            selects = [
                (select, idx)
                for idx, select in enumerate(getattr(expr, "selects"))
                if select.alias_or_name == column.name
            ]

        if len(selects) > 1:
            message = f"Column reference '{column}' is ambiguous ({len(selects)} possible options)"
            raise exception.MappingError(message)

        if selects:
            select, idx = selects[0]
        else:
            select = expr
            idx = -1
    return select, idx


def get_column_index(column: exp.Column | int, expr: exp.Expr) -> int:
    """
    Return the positional index of a column within a SELECT list.
    Raises if the column cannot be found.
    """
    index = (
        column
        if isinstance(column, int)
        else next(
            (i for i, sel in enumerate(getattr(expr, "selects")) if sel.alias_or_name == column.name),
            -1,  # a negative index should never be returned on success
        )
    )
    if index == -1:
        col_name = column if isinstance(column, int) else column.name
        raise exception.MappingError(message=f"Could not find {col_name} in {expr}")
    return index


def get_column_constraint_expression(expr: exp.ColumnDef) -> exp.ColumnConstraintKind | None:
    """
    Get the DEFAULT or GENERATED expression for this column, if it exists.
    There is only one, but this
    """
    types = (exp.DefaultColumnConstraint, exp.ComputedColumnConstraint)
    constraints = [
        c.kind for c in expr.constraints if isinstance(c, exp.ColumnConstraint) and isinstance(c.kind, types)
    ]
    return t.cast(exp.ColumnConstraintKind, constraints[0]) if constraints else None


def get_column_default_expression(expr: exp.ColumnDef) -> exp.Expr:
    """
    Get a copy of the DEFAULT or GENERATED expression for this column, or NULL if it has none.

    Example: `a INT DEFAULT 5` -> `5`, `b INT` -> `NULL`
    """
    constraint = get_column_constraint_expression(expr)
    return constraint.this.copy() if constraint else exp.Null()


def get_identity_constraint(expr: exp.ColumnDef) -> exp.GeneratedAsIdentityColumnConstraint | None:
    """
    Get the GENERATED ... AS IDENTITY constraint for this column, if it exists.
    """
    constraints = [
        c.kind
        for c in expr.constraints
        if isinstance(c, exp.ColumnConstraint) and isinstance(c.kind, exp.GeneratedAsIdentityColumnConstraint)
    ]
    return constraints[0] if constraints else None


def is_array_element_star(column: exp.Column) -> bool:
    """Check whether a qualified star is one whole-row element of an `ARRAY[...]` constructor.

    PostgreSQL keeps `p.*` inside `ARRAY[...]` as a single element, so it must stay one node.
    Unlike a `SELECT` list, where `p.*` expands to one output per column, here it is the whole row of `p`
    as one composite value; a bare `*` has no such value meaning.

    Example:
        `ARRAY[p.*]` matches; `ARRAY[s.p.*]` and `ARRAY[*]` do not.
    """
    return (
        column.is_star
        and bool(column.table)
        and not (column.db or column.catalog)
        and isinstance(column.parent, exp.Array)
    )
