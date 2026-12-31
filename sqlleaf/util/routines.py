from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.util import expression
from sqlleaf.util.types import get_user_defined_data_type


@dataclass
class RoutineParam:
    """A parameter of a user-defined function or procedure."""

    name: str
    type: exp.DataType
    default: exp.Expression | None = None
    is_input: bool = True
    is_output: bool = False
    is_variadic: bool = False


def is_sql_text_expression(expr: exp.Expr) -> bool:
    """Checks whether an expression stores SQL text, e.g. a `DO $$ SELECT 1 $$` body."""
    return isinstance(expr, (exp.Literal, exp.Heredoc))


def extract_routine_inner_statements(statements: t.Iterable[exp.Expr | None]) -> list[exp.Expr]:
    """Extracts executable statements from a parsed routine body, e.g. excluding `END`."""
    return [
        stmt
        for stmt in statements
        if isinstance(stmt, exp.Expr) and not isinstance(stmt, (exp.EndStatement, exp.Column, exp.Identifier))
    ]


def extract_routine_info(expr: exp.Create, dialect: str) -> tuple[str, str | None, list[RoutineParam]]:
    """Extracts the name, schema, and parameters from a CREATE FUNCTION/PROCEDURE expression."""
    target = expr.this
    parameters: list[RoutineParam] = []

    if isinstance(target, exp.UserDefinedFunction):
        function_expr = target.this
        for i, col_def in enumerate(target.expressions):
            if isinstance(col_def, exp.ColumnDef):
                parameters.append(_build_named_parameter(col_def, i))
            elif _is_unnamed_parameter(col_def):
                parameters.append(_build_unnamed_parameter(col_def, i, dialect))
    else:
        function_expr = target.this

    name, schema = _extract_routine_name(function_expr)
    return name, schema, parameters


def _extract_routine_name(expr: exp.Expr) -> tuple[str, str | None]:
    """Extracts the name and schema from the function's table-like expression, e.g. `s.f` -> ("f", "s")."""
    if isinstance(expr, exp.Table):
        db = expr.args.get("db")
        return expr.name, db.this if db else None

    return expr.sql(), None


def _build_named_parameter(col_def: exp.ColumnDef, index: int) -> RoutineParam:
    """Builds a parameter from a ColumnDef, e.g. `OUT x INT DEFAULT 1` or `VARIADIC numeric[]`."""
    param_name = col_def.this.name
    param_type = col_def.kind
    param_default = None
    is_input = True
    is_output = False
    is_variadic = False

    constraints = col_def.args.get("constraints")
    if constraints:
        for constraint in constraints:
            kind = constraint.args.get("kind")
            if isinstance(kind, exp.DefaultColumnConstraint):
                param_default = kind.this
            elif isinstance(constraint, exp.InOutColumnConstraint):
                is_input = bool(constraint.args.get("input_"))
                is_output = bool(constraint.args.get("output"))
                is_variadic = bool(constraint.args.get("variadic"))

    # Unnamed VARIADIC parameter: sqlglot parses 'variadic' as the name and the type as e.g. numeric[]
    if param_name.upper() == "VARIADIC":
        is_variadic = True
        param_name = f"${index + 1}"

    # Keywords used as parameter names are unnamed parameters with a mode; assign positional placeholders
    if param_name.upper() in ("IN", "OUT", "INOUT"):
        if param_name.upper() == "OUT":
            is_input = False
            is_output = True
        elif param_name.upper() == "INOUT":
            is_input = True
            is_output = True
        param_name = f"${index + 1}"

    assert param_type is not None
    return RoutineParam(
        name=param_name,
        type=param_type,
        default=param_default,
        is_input=is_input,
        is_output=is_output,
        is_variadic=is_variadic,
    )


def _build_unnamed_parameter(col_def: exp.Expr, index: int, dialect: str) -> RoutineParam:
    """Builds a parameter with no name, e.g. `hello(TEXT)` or `hello(VARIADIC numeric[])`."""
    is_variadic = False
    type_node = col_def
    if isinstance(col_def, exp.UserDefinedFunction):
        is_variadic = col_def.sql().upper().startswith("variadic")
        type_node = col_def.this

    type_sql = type_node.this.lower()

    if type_sql in ("anyelement", "anyarray"):
        param_type = get_user_defined_data_type(dialect, kind=type_sql)
    else:
        param_type = exp.DataType.build(type_node.this, dialect=dialect, udt=True)
        if param_type.this == exp.DType.USERDEFINED:
            # e.g. for tables as parameters - CREATE FUNCTION hello(people), where 'people' is a table
            param_type = get_user_defined_data_type(dialect, kind=type_node.this)

    return RoutineParam(name=f"${index + 1}", type=param_type, is_variadic=is_variadic)


def _is_unnamed_parameter(col_def: exp.Expr) -> bool:
    """Checks whether a function parameter has only a type and no name, e.g. `TEXT` in `hello(TEXT)`."""
    return isinstance(col_def, exp.Identifier) or (
        isinstance(col_def, exp.UserDefinedFunction) and isinstance(col_def.this, exp.Identifier)
    )


def validate_query_is_not_recursive(expr: exp.Create, inner_statements: t.Iterable[exp.Expr]) -> None:
    """
    Raise an InvalidQueryError if a routine's body re-creates the routine itself.

    Example: `CREATE PROCEDURE x() AS $$ CREATE PROCEDURE x() AS $$ ... $$ $$` raises.
    """
    table = expression.get_table(expr)
    kind = str(expr.args.get("kind") or "").upper()

    for stmt in inner_statements:
        for inner in stmt.find_all(exp.Create):
            inner_kind = str(inner.args.get("kind") or "").upper()
            inner_table = inner.find(exp.Table)

            if inner_kind != kind or inner_table is None or inner_table.name.lower() != table.name.lower():
                continue

            if inner_table.db and table.db and inner_table.db.lower() != table.db.lower():
                continue

            exception.raise_error(
                exception.InvalidQueryError,
                message=f"The {kind.lower()} '{table.name}' must not recursively define itself.",
            )
