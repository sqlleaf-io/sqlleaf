import logging
import typing as t

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import CallQuery
from sqlleaf.processors.substitutor.variables import replace_variables_in_expression, substitute_session_variables
from sqlleaf.registry import mappings
from sqlleaf.registry.variables import ParamBinding
from sqlleaf.util import expression as ex
from sqlleaf.util.routines import RoutineParam
from sqlleaf.util.types import is_composite_type

logger = logging.getLogger("sqlleaf")


def _resolve_variadic_value(expr: exp.Expr, param: RoutineParam, is_variadic_call: bool) -> exp.Expr:
    """
    Unwraps a value supplied to a variadic parameter. An array may only be passed with the VARIADIC keyword.

    Example:
        Variadic parameter `nums`, call `my_func(VARIADIC ARRAY[1, 2])`
        Result: `ARRAY[1, 2]`
        Variadic parameter `nums`, call `my_func(ARRAY[1, 2])`
        Result: MappingError
    """
    if isinstance(expr, exp.Array) and not is_variadic_call:
        raise exception.MappingError(
            f"VARIADIC keyword must be used when passing an array to variadic parameter '{param.name}'"
        )
    if isinstance(expr, exp.Variadic):
        return expr.this
    return expr


def find_argument_for_parameter(args: list[exp.Expr], param: RoutineParam, index: int) -> exp.Expr | None:
    """
    Finds the argument corresponding to a parameter by its name or position.

    Example:
        Given query: SELECT my_func(1, y => 2)
        and parameter 'y', we get output 2.
    """
    # 1. Named lookup
    param_name = param.name.lower()
    for arg in args:
        if isinstance(arg, exp.Kwarg):
            arg_key = arg.this
            expr = arg.expression
        elif isinstance(arg, exp.PropertyEQ):
            arg_key = arg.left
            expr = arg.right
        else:
            continue

        is_variadic_call = isinstance(arg_key, exp.Variadic)
        arg_name = (arg_key.this.name if is_variadic_call else arg_key.name).lower()

        if arg_name == param_name:
            if param.is_variadic:
                return _resolve_variadic_value(expr, param, is_variadic_call)

            return expr

    # 2. Positional lookup
    if index < len(args) and not isinstance(args[index], (exp.Kwarg, exp.PropertyEQ)):
        arg = args[index]
        if not param.is_variadic:
            return arg

        # If the parameter is variadic and the supplied argument is an array,
        # the keyword 'VARIADIC' must also be supplied.
        if isinstance(arg, (exp.Array, exp.Variadic)):
            return _resolve_variadic_value(arg, param, is_variadic_call=False)

        # Convert variadic arguments into an array
        # e.g. (1,2,3) -> ARRAY[1,2,3]
        variadic = [a.copy() for a in args[index:] if not isinstance(a, (exp.Kwarg, exp.PropertyEQ))]
        return exp.Array(expressions=variadic) if variadic else None

    return None


def normalize_argument(arg_expr: exp.Expr, param: RoutineParam) -> exp.Expr:
    """
    Normalizes an argument so it can be substituted into the body of a routine for the given parameter.

    Example:
        `people.*` -> `people`
        `TableColumn` -> `Column`
        `ROW(1, 'a')` passed to a table-typed parameter -> `ROW(1, 'a')::table_type`
    """
    # Normalize people.* to people
    if isinstance(arg_expr, exp.Column) and arg_expr.this.name == "*":
        arg_expr = exp.column(arg_expr.table)
    elif isinstance(arg_expr, exp.TableColumn):
        arg_expr = exp.column(arg_expr.this)

    # If the parameter is a table type and the argument is a ROW expression without a cast,
    # we need to add the cast to the expected type.
    if ex.is_row_function(arg_expr) and is_composite_type(param.type):
        arg_expr = exp.Cast(
            this=arg_expr,
            to=param.type.copy(),
        )
    return arg_expr


def resolve_argument_value(
    arg_expr: exp.Expr | None,
    param: RoutineParam,
    variable_value: exp.Expr | None,
) -> exp.Expr | None:
    """
    Resolves the value of a parameter by falling back from the explicit argument, to a variable of the same name,
    to the declared default.

    Example:
        Parameter `x` with default `0`:
        explicit `5` -> `5`
        no argument, variable `3` -> `3`
        no argument, no variable -> `0`
    """
    if arg_expr is not None:
        return arg_expr
    if variable_value is not None:
        return variable_value.copy()
    return param.default


def build_parameter_maps(
    args: list[exp.Expr],
    params: list[RoutineParam],
    params_from_variables: dict[str, exp.Expr | None],
) -> tuple[dict[str, exp.Expr], dict[str, exp.Expr]]:
    """
    Builds the parameter and positional maps for a list of actual arguments against a list of declared parameters.

    Example:
        For parameters `(x, y)` called as `my_func(1, y => 2)`, returns:
        param_map = {"x": 1, "y": 2}
        positional_map = {"1": 1, "2": 2}
    """
    logger.debug(f"Building parameter maps for arguments: {[param.name for param in params]}")
    param_map = {}
    positional_map = {}

    for i, param in enumerate(params):
        arg_expr = resolve_argument_value(
            find_argument_for_parameter(args, param, i), param, params_from_variables.get(param.name)
        )
        if arg_expr:
            arg_expr = normalize_argument(arg_expr, param)
            param_map[param.name.lower()] = arg_expr
            positional_map[str(i + 1)] = arg_expr

    return param_map, positional_map


def substitute_cursor_parameters(
    cursor_query: exp.Expr,
    call_args: list[exp.Expr],
    cursor_args: list[pgexp.PGCursorArg],
    object_mapping: mappings.ObjectMapping,
) -> exp.Expr:
    """
    Substitutes a cursor's declared parameters with the actual arguments passed to its OPEN call,
    or with variables from the surrounding scope if not provided.

    Example:
        Cursor query: `SELECT UPPER(key) AS name`
        Declared parameters: `(key VARCHAR)`
        Call arguments: `('abc')`
        Result: `SELECT UPPER('abc') AS name`
    """
    params = []
    for arg in cursor_args:
        kind = arg.args.get("kind")
        params.append(RoutineParam(name=arg.this.name, type=kind))

    params_from_variables = {
        param.name: object_mapping.variables.get_variable(param.name, raise_on_missing=False) for param in params
    }
    param_map, positional_map = build_parameter_maps(
        args=call_args or [], params=params, params_from_variables=params_from_variables
    )
    return substitute_parameters(cursor_query, object_mapping, param_map, positional_map)


def find_parameter_replacement(
    node: exp.Expr,
    param_map: dict[str, exp.Expr],
    positional_map: dict[str, exp.Expr],
) -> exp.Expr | None:
    """
    Finds the argument that replaces a node if it is a parameter reference.

    Example:
        Node: `x` (unqualified column), param_map={'x': 10}
        Result: `10`
        Node: `$1` (parameter), positional_map={'1': 5}
        Result: `5`
    """
    if isinstance(node, exp.Column) and not node.table:
        return param_map.get(node.this.name.lower())
    if isinstance(node, (exp.Parameter, exp.Placeholder)):
        return positional_map.get(node.name)
    return None


def substitute_parameters[E: exp.Expr](
    expr: E,
    object_mapping: mappings.ObjectMapping,
    param_map: dict[str, exp.Expr],
    positional_map: dict[str, exp.Expr],
    is_bound: bool = False,
) -> E | exp.Expr:
    """
    Replaces parameter references within an expression and its child expressions with their corresponding arguments.
    If `is_bound`, the names of the parameters were already told apart from the columns (see `qualify_parameters`),
    so no bare name is checked against the columns of the tables.

    Example:
        Expression: `SELECT $1 + x`
        Maps: param_map={'x': 10}, positional_map={'1': 5}
        Result: `SELECT 5 + 10`
    """
    # 1. Handle case where the root replacement expression itself needs substitution (e.g., expression is just 'x')
    replacement = find_parameter_replacement(expr, param_map, positional_map)
    if replacement is not None:
        return replacement.copy()

    # 2. Walk and replace all references in the expression tree
    for subnode in list(expr.walk()):
        _substitute_parameter_node(subnode, None if is_bound else object_mapping, param_map, positional_map)

    return expr


def _is_shadowed_by_table_column(node: exp.Column, object_mapping: mappings.ObjectMapping) -> bool:
    """
    Checks if a column reference is shadowed by a column of a table in the FROM clause of its SELECT.
    In Postgres, the table column takes precedence over a parameter with the same name.

    Example:
        Parameter `id`, query `SELECT id FROM people` where `people` has column `id`
        Result: True
    """
    parent_select = node.find_ancestor(exp.Select, exp.DML)
    if isinstance(parent_select, exp.Update) and not parent_select.this:
        # The UPDATE of a MERGE's WHEN clause has no tables of its own; the sources are the MERGE's
        parent_select = parent_select.find_ancestor(exp.Merge)

    if not parent_select:
        return False

    for table in parent_select.find_all(exp.Table):
        table_query = object_mapping.lookup_table_query(table)
        if table_query and node.this.name.lower() in [c.name for c in table_query.get_column_defs()]:
            return True
    return False


def _is_target_of_update_set(expr: exp.Expr) -> bool:
    """
    Checks if an expression is the column being assigned in the SET clause of an UPDATE.

    Example:
        The left `x` in `UPDATE src SET x = x + 1` -> True
    """
    return isinstance(expr.parent, exp.EQ) and expr.arg_key == "this" and isinstance(expr.parent.parent, exp.Update)


def _substitute_parameter_node(
    node: exp.Expr,
    object_mapping: mappings.ObjectMapping | None,
    param_map: dict[str, exp.Expr],
    positional_map: dict[str, exp.Expr],
) -> None:
    """
    Replaces parameter references and member access for a single node.

    Example:
        Before: `x + $1`
        After: `10 + 5` (where x=10, $1=5)
    """
    # 1. Determine if this node is a parameter reference and find its replacement
    replacement = find_parameter_replacement(node, param_map, positional_map)
    if replacement is not None and _is_target_of_update_set(node):
        # The target of a SET is a column of the updated table, never a parameter
        return

    if isinstance(node, exp.Column) and replacement is not None and object_mapping:
        # In Postgres, if a param name matches a column name in a query with a
        # FROM clause, the column takes precedence.
        if _is_shadowed_by_table_column(node, object_mapping):
            return

    # 2. Apply replacement if found
    if replacement is not None:
        # Avoid replacing the left side of a Dot (member access), as it's handled separately
        if not (isinstance(node.parent, exp.Dot) and node.arg_key == "this"):
            replacement = replacement.copy()

            # Wrap cast in parentheses if it's being indexed to ensure valid PostgreSQL syntax
            # e.g. (ARRAY[]::numeric[])[i]
            if isinstance(node.parent, exp.Bracket) and isinstance(replacement, exp.Cast):
                replacement = exp.Paren(this=replacement)

            node.replace(replacement)

    # 3. Handle member access (e.g. SELECT x.name)
    elif isinstance(node, exp.Dot):
        _replace_dot_reference(node, param_map, positional_map)


def _get_table_name(sub: exp.Expr) -> str | None:
    """
    Returns the table name a substituted argument refers to, if it has one.

    Example:
        `people` (Column) -> `people`
        `people` (Table) -> `people`
        `ROW(1, 'a')` (Cast) -> None
    """
    if isinstance(sub, exp.Column):
        return sub.table or (sub.this.name if isinstance(sub.this, exp.Identifier) else None)
    if isinstance(sub, exp.TableColumn):
        return sub.this.name
    if isinstance(sub, exp.Table):
        return sub.name
    return None


def _replace_dot_reference(node: exp.Dot, param_map: dict[str, exp.Expr], positional_map: dict[str, exp.Expr]) -> None:
    """
    Replacements related to member access on parameters (e.g., $1.field -> table.field).

    Example:
        Before: `$1.name` (where $1 is a table-type argument 'people')
        After: `people.name`
    """
    # 1. Substitute the left side if it's a parameter
    sub = find_parameter_replacement(node.left, param_map, positional_map)
    if not sub:
        return

    # 2. Extract table name from the substituted expression
    table_name = _get_table_name(sub)

    if table_name:
        node.replace(exp.Column(table=exp.Identifier(this=table_name, quoted=False), this=node.right.copy()))
    elif isinstance(sub, exp.Cast):
        # Wrap cast in parentheses so we can look up fields on it, e.g. (ROW(...)::type).field
        node.set("this", exp.Paren(this=sub.copy()))


def _resolve_call_args(query: CallQuery) -> list[exp.Expr]:
    """
    Resolves CALL argument expressions while the caller's variables are visible.

    Example:
        DECLARE n INT := 5;
        CALL hello(n);
        ->
        [5]
    """
    resolved_args = []

    for arg in query.args:
        arg_copy = arg.copy()
        wrapper = exp.select(arg_copy)

        replace_variables_in_expression(wrapper, query)
        resolved = substitute_session_variables(wrapper.expressions[0], query.object_mapping.variables.get_variables())

        resolved_args.append(resolved)

    return resolved_args


def resolve_call_statements(query: CallQuery) -> tuple[list[exp.Expr], dict[str, ParamBinding]]:
    """
    Substitutes a CALL statement's arguments into the statmenets inside its body and returns them.
    Circular references in procedure-to-procedure calls could cause infinite recursion.

    Example:
        CREATE PROCEDURE hello() ... SELECT 3;
        CALL hello();
        ->
        SELECT 3;
    """
    resolved_args = _resolve_call_args(query)
    matched_proc = query.object_mapping.lookup_procedure_call(query, args=resolved_args)
    if not matched_proc:
        exception.raise_error(
            exception.MappingError,
            f"Could not find procedure '{query.name}'. Did you forget to define a 'CREATE PROCEDURE' statement?",
        )
        return [], {}

    logger.debug(f"Substituting CALL query '{query.name}' with procedure body")

    _, positional_map = build_parameter_maps(
        args=resolved_args, params=matched_proc.parameters, params_from_variables={}
    )

    # Re-use find_arg logic. We don't have an Anonymous node,
    # just a list of args from the CallQuery.
    bindings = {}

    for i, param in enumerate(matched_proc.parameters):
        arg_expr = find_argument_for_parameter(resolved_args, param, i)
        raw_arg_expr = find_argument_for_parameter(query.args, param, i)

        if param.is_output:
            initial_value: exp.Expr = exp.Null()
            if param.is_input and arg_expr is not None:
                initial_value = arg_expr.copy()

            arg_name = raw_arg_expr.name if isinstance(raw_arg_expr, exp.Column) and not raw_arg_expr.table else None
            mode: t.Literal["INOUT", "OUT"] = "INOUT" if param.is_input else "OUT"
            bindings[param.name.lower()] = ParamBinding(value=initial_value, mode=mode, arg_name=arg_name)
        else:
            value = resolve_argument_value(arg_expr, param, None) or exp.Null()
            bindings[param.name.lower()] = ParamBinding(value=value.copy(), mode="IN")

    replacement_exprs = []
    for stmt in matched_proc.inner_statements:
        # Procedures can contain multiple statements
        new_stmt = substitute_parameters(stmt.copy(), query.object_mapping, {}, positional_map)
        replacement_exprs.append(new_stmt)

    logger.debug(f"Substituted to {len(replacement_exprs)} statements:")
    for r in replacement_exprs:
        logger.debug("  %s", r.sql(dialect=query.dialect))
    return replacement_exprs, bindings
