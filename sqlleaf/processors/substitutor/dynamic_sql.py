import logging
import typing as t

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.simplify import simplify

from sqlleaf import exception
from sqlleaf.models.query import QueryKind
from sqlleaf.processors.substitutor.parameters import substitute_parameters
from sqlleaf.processors.substitutor.variables import substitute_session_variables
from sqlleaf.processors.transformer.expressions import simplify_format
from sqlleaf.registry import mappings

logger = logging.getLogger("sqlleaf")


def _substitute_placeholders(
    statement: exp.Expr, arguments: t.Sequence[exp.Expr], object_mapping: mappings.ObjectMapping
) -> exp.Expr:
    """
    Replaces MySQL '?' placeholders, in order, with the values of the EXECUTE ... USING variables.
    An undefined user variable is NULL in MySQL.

    Example:
        PREPARE stmt FROM 'SELECT name FROM source WHERE amount > ?';
        SET @min = 10;
        EXECUTE stmt USING @min;
        ->
        SELECT name FROM source WHERE amount > 10;
    """
    values = []
    for argument in arguments:
        value = object_mapping.variables.get_variable(argument.this.name, raise_on_missing=False)
        values.append(value.copy() if value is not None else exp.Null())

    for placeholder, value in zip(list(statement.find_all(exp.Placeholder)), values):
        placeholder.replace(value)

    return statement


def resolve_execute_statement(
    execute_name: str, execute_arguments: t.Sequence[exp.Expr], object_mapping: mappings.ObjectMapping
) -> exp.Expr:
    """
    Returns a copy of the statement of the PREPARE that an EXECUTE refers to, with the arguments substituted.
    Shared by 'EXECUTE <plan>' and 'CREATE TABLE AS EXECUTE <plan>'.

    Example:
        PREPARE stmt AS SELECT 1;
        EXECUTE stmt;
        ->
        SELECT 1;
    """
    plan_table = exp.to_table(execute_name)
    matched_prepare = object_mapping.try_lookup_query(kind=QueryKind.PREPARE, obj=plan_table)

    if not matched_prepare:
        raise exception.MappingError(message=f"Could not find PREPARE statement for plan: {execute_name}")

    expected = matched_prepare.parameter_count
    actual = len(execute_arguments)
    if expected > 0 and actual != expected:
        raise exception.MappingError(
            message=f"Wrong number of parameters for prepared statement (expected: {expected}, actual: {actual})"
        )

    logger.debug(f"Substituting EXECUTE query for plan '{execute_name}'")

    prepare_stmt = matched_prepare.get_source_info().expression
    if prepare_stmt.find(exp.Placeholder):
        result_expr = _substitute_placeholders(prepare_stmt.copy(), execute_arguments, object_mapping)
    else:
        positional_map = {str(i + 1): arg for i, arg in enumerate(execute_arguments)}
        result_expr = substitute_parameters(prepare_stmt.copy(), object_mapping, {}, positional_map)

    if session_variables := object_mapping.variables.get_variables():
        result_expr = substitute_session_variables(result_expr, session_variables)
    return result_expr


def resolve_dynamic_sql_command(
    command: exp.Expr | None,
    using: list[exp.Expr],
    object_mapping: mappings.ObjectMapping,
    dialect: str,
    error_statement: exp.Expr,
) -> exp.Expr | None:
    """
    Resolve the query inside an 'EXECUTE <command-string> [USING ...]' query.
    Returns None if the command could not be resolved.

    Example:
        EXECUTE 'SELECT $1' USING 5;
        ->
        SELECT 5;
    """
    logger.debug(f"Resolving dynamic SQL command: {command}")

    if isinstance(command, exp.Literal):
        resolved_command = command
    elif isinstance(command, exp.Column):
        variable = object_mapping.variables.get_variable(name=command.name)

        if not isinstance(variable, exp.Literal):
            exception.raise_error(
                exception.UnsupportedFeatureError,
                f"Dynamic EXECUTE with a variable of type {type(command)} is not supported yet: "
                f"{error_statement.sql(dialect=dialect)}",
            )
            return None
        resolved_command = variable

    elif isinstance(command, exp.DPipe):
        command_with_variables = command.copy()
        for column in list(command_with_variables.find_all(exp.Column)):
            if column.table:
                continue

            variable = object_mapping.variables.get_variable(name=column.name, raise_on_missing=False)
            if variable is not None:
                column.replace(variable.copy())

        formatted_command = simplify_format(command_with_variables, dialect=dialect)
        if not isinstance(formatted_command, exp.Expr):
            exception.raise_error(
                exception.UnsupportedFeatureError,
                f"Dynamic EXECUTE with an unresolvable command string is not supported yet: "
                f"{error_statement.sql(dialect=dialect)}",
            )
            return None

        simplified_command = simplify(formatted_command, dialect=dialect)
        if not isinstance(simplified_command, exp.Literal):
            exception.raise_error(
                exception.UnsupportedFeatureError,
                f"Dynamic EXECUTE with an unresolvable command string is not supported yet: "
                f"{error_statement.sql(dialect=dialect)}",
            )
            return None
        resolved_command = simplified_command

    resolved_stmt = sqlglot.parse_one(resolved_command.this, dialect=dialect)
    if using:
        resolved_using = object_mapping.variables.get_variables_for(expressions=using)
        if resolved_using:
            positional_map = {str(i + 1): value for i, value in enumerate(resolved_using)}
            resolved_stmt = substitute_parameters(resolved_stmt, object_mapping, {}, positional_map)

    return resolved_stmt
