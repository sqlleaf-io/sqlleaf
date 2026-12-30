from __future__ import annotations

import typing as t

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.models import query as q
from sqlleaf.util import routines
from sqlleaf.util.types import is_composite_type, same_composite_name


def resolve_overloaded_function(
    node: exp.Anonymous, candidates: list[q.UserDefinedFunctionQuery], strict: bool = False
) -> q.UserDefinedFunctionQuery | None:
    """
    Resolves the best function candidate for an overloaded function call, or None if no candidate matches the arguments.
    Applies some precedence rules (e.g., type matching, or non-variadic > variadic) but many are currently
    excluded due to the complexity of the rules.
    With `strict`, a single candidate is also checked against the arguments.

    Example:
        # process(a INT) is the only candidate, but the call passes TEXT
        resolve_overloaded_function(node, [process_int]) -> None
    """
    args = node.expressions
    if len(candidates) == 1 and not strict:
        return candidates[0]

    matches = [c for c in candidates if match_callable_arguments(args, c.parameters)]
    if not matches:
        return None

    if len(matches) == 1:
        return matches[0]

    # Preference rule: non-variadic is preferred over variadic
    non_variadic_matches = [m for m in matches if not any(p.is_variadic for p in m.parameters)]
    if non_variadic_matches:
        # Prefer more specific non-variadic matches over polymorphic ones
        specific_matches = [
            m
            for m in non_variadic_matches
            if not any(str(p.type).lower() in ("anyelement", "anyarray") for p in m.parameters)
        ]
        if specific_matches:
            return specific_matches[0]

        # If we only have polymorphic matches, prefer anyarray for array arguments
        if all(arg.type and arg.type.is_type(exp.DataType.Type.ARRAY) for arg in args):
            anyarray_matches = [
                m for m in non_variadic_matches if any(str(p.type).lower() == "anyarray" for p in m.parameters)
            ]
            if anyarray_matches:
                return anyarray_matches[0]

        return non_variadic_matches[0]

    return matches[0]


def _has_same_parameter_types(
    left: q.ProcedureQuery | q.UserDefinedFunctionQuery, right: q.ProcedureQuery | q.UserDefinedFunctionQuery
) -> bool:
    """
    Compare the parameter types of two procedures.
    """
    return [str(p.type) for p in left.parameters] == [str(p.type) for p in right.parameters]


def match_overloads[Q: q.ProcedureQuery | q.UserDefinedFunctionQuery](
    args: list[exp.Expr],
    candidates: list[Q],
    matcher: t.Callable[[list[exp.Expr], Q], bool],
    kind: str,
) -> list[Q]:
    """
    Returns the candidates whose signature matches the arguments.
    Raises if no candidate matches.
    """
    matches = [candidate for candidate in candidates if matcher(args, candidate)]
    if not matches:
        raise exception.MappingError(f"No matching {kind} signatures found for args: {args}")

    return matches


def resolve_overloaded_procedure(args: list[exp.Expr], candidates: list[q.ProcedureQuery]) -> q.ProcedureQuery:
    """
    Resolves the procedure overload that the CALL arguments bind to.
    Raises if no overload matches.

    Example:
        args = [annotate_types(exp.Literal.number(42))]  # type INT
        candidates = [p_text_proc, p_int_proc]
        # p_text_proc: q.ProcedureQuery for process_order(a TEXT)
        # p_int_proc:  q.ProcedureQuery for process_order(a INT)
        resolve_overloaded_procedure(args, candidates)
        -> p_int_proc  # process_order(a INT), even though the TEXT candidate is listed first
    """
    matches = match_overloads(args, candidates, lambda a, c: match_callable_arguments(a, c.parameters), "procedure")
    if len(matches) > 1 and any(_has_unknown_type(get_call_argument_value(arg)) for arg in args):
        raise exception.MappingError(f"Ambiguous procedure signatures for args with unknown types: {args}")
    return matches[0]


def _has_unknown_type(value: exp.Expr) -> bool:
    """
    Whether an argument's type could not be inferred. NULL matches any type, so it is not unknown.

    Example:
        _has_unknown_type(exp.column("c", "t"))  # un-annotated column
        -> True
    """
    if isinstance(value, exp.Null):
        return False
    return not value.type or value.type.is_type(exp.DataType.Type.UNKNOWN)


def get_call_argument_value(arg: exp.Expr) -> exp.Expr:
    """Returns the value of a CALL argument, unwrapping named notation (`name => value`)."""
    if isinstance(arg, exp.Kwarg):
        return arg.expression
    if isinstance(arg, exp.PropertyEQ):
        return arg.right
    return arg


def match_callable_arguments(args: list[exp.Expr], params: list[routines.RoutineParam]) -> bool:
    """
    Checks if the call arguments bind to the parameters of a UDF or procedure.
    Positional arguments bind in order, named arguments bind by name, and any unbound parameter must have a default.
    A trailing variadic parameter absorbs the remaining positional arguments.
    Bound input parameters are type-checked, while OUT parameters and NULL arguments match any type.
    """
    positional = [arg for arg in args if not isinstance(arg, (exp.Kwarg, exp.PropertyEQ))]
    named = [arg for arg in args if isinstance(arg, (exp.Kwarg, exp.PropertyEQ))]

    has_variadic = bool(params) and params[-1].is_variadic
    fixed_count = len(params) - 1 if has_variadic else len(params)
    absorbed = [get_call_argument_value(arg) for arg in positional[fixed_count:]]
    if absorbed and not has_variadic:
        return False

    bound = {i: get_call_argument_value(arg) for i, arg in enumerate(positional[:fixed_count])}
    taken = set(bound)
    if absorbed:
        taken.add(fixed_count)

    for arg in named:
        arg_key = arg.this if isinstance(arg, exp.Kwarg) else arg.left
        index = next((i for i, p in enumerate(params) if p.name.lower() == arg_key.name.lower()), None)
        if index is None or index in taken:
            return False

        taken.add(index)
        bound[index] = get_call_argument_value(arg)

    for i, param in enumerate(params):
        if absorbed and i == fixed_count:
            if not _match_variadic_arguments(absorbed, param.type):
                return False

        elif i not in bound:
            if param.default is None and not param.is_variadic:
                return False

        elif param.is_input and not isinstance(bound[i], exp.Null):
            value = bound[i]
            if param.is_output and isinstance(value, exp.Column) and not value.table:
                continue

            if not _match_argument(value, param.type):
                return False

    return True


def _match_argument(value: exp.Expr, target_type: exp.DataType) -> bool:
    # Mirror match_type's VARCHAR -> TEXT normalization, which is only applied to the argument side
    if target_type.is_type(exp.DataType.Type.VARCHAR):
        target_type = exp.DataType.build("TEXT")
    return match_type(value, target_type)


def _match_variadic_arguments(values: list[exp.Expr], array_type: exp.DataType) -> bool:
    """
    Checks the arguments absorbed by a variadic parameter. A single array argument (`VARIADIC arr`) is matched
    against the whole array type, otherwise each argument is matched against the array's element type.

    Example:
        # Each INT value matches the element type of INT[]
        values = [annotate_types(exp.Literal.number(1)), annotate_types(exp.Literal.number(2))]
        _match_variadic_arguments(values, exp.DataType.build("INT[]"))
        -> True
        # A string (VARCHAR) does not match INT
        values_fail = [annotate_types(exp.Literal.string("a"))]
        _match_variadic_arguments(values_fail, exp.DataType.build("INT[]"))
        -> False
    """
    if len(values) == 1 and values[0].type and values[0].type.is_type(exp.DataType.Type.ARRAY):
        return _match_argument(values[0], array_type)

    element_type = array_type.expressions[0] if array_type.is_type(exp.DataType.Type.ARRAY) else array_type
    return all(isinstance(value, exp.Null) or _match_argument(value, element_type) for value in values)


def match_type(arg: exp.Expr, target_type: exp.DataType) -> bool:
    """Matches an argument expression to a target data type."""
    arg_type = arg.type
    if not arg_type or arg_type.is_type(exp.DataType.Type.UNKNOWN):
        # An unknown argument type can match any parameter; resolve_overloaded_procedure rejects the ambiguity
        return True

    if arg_type.this == exp.DataType.Type.VARCHAR:
        arg_type = exp.DataType.build("TEXT")

    target_type_name = target_type.sql().lower()

    if target_type_name == "anyelement":
        return True
    if target_type_name == "anyarray":
        return arg_type.is_type(exp.DataType.Type.ARRAY)

    # If target is DECIMAL but arg is TEXT, they don't match
    if target_type.is_type(exp.DataType.Type.DECIMAL) and arg_type.is_type(exp.DataType.Type.TEXT):
        return False

    # Handle numeric type matching - Postgres allows implicit cast from literal to numeric
    if target_type.is_type(exp.DataType.Type.DECIMAL):
        if arg_type.is_type(exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT, exp.DataType.Type.DECIMAL):
            return True
        # Literals often come as DOUBLE but should match NUMERIC
        if isinstance(arg, (exp.Literal, exp.Cast)) or (isinstance(arg, exp.Neg) and isinstance(arg.this, exp.Literal)):
            return True

    if is_composite_type(arg_type) and is_composite_type(target_type):
        return same_composite_name(arg_type, target_type)
    return exp.DataType.is_type(arg_type, target_type)
