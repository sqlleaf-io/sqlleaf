import logging
import typing as t

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.scope import Scope, traverse_scope
from sqlglot.optimizer.simplify import simplify

from sqlleaf.util.log import transformation
from sqlleaf import exception, mappings
from sqlleaf.util import expression as ex
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import (CallQuery, FunctionParam, Query, UserDefinedFunctionQuery)
from sqlleaf.processors.qualifier.qualifier import apply_qualify
from sqlleaf.processors.transformer.expressions import normalize_values, simplify_format
from sqlleaf.processors.transformer.expressions.row import (
    rewrite_anonymous_row_field_access,
    transform_row_function_to_subquery,
)
from sqlleaf.util.column import get_expression_for_column
from sqlleaf.dialects.config import get_dialect_config
from sqlleaf.processors.binder import RelationBinder
from sqlleaf.util.scope import find_source_scope

logger = logging.getLogger("sqlleaf")


def _replace_session_parameter(
    node: exp.Expr,
    session_variables: dict[str, exp.Expr],
) -> exp.Expr:
    if isinstance(node, exp.Parameter) and isinstance(node.this, exp.Var):
        var_name = node.this.name.lower()
        value = next((v for k, v in session_variables.items() if k.lower() == var_name), None)
        if value is not None:
            logger.debug(f"Substituting session variable: ${var_name}")
            return value.copy()
    return node


def _transform_dynamic_identifier(node: exp.Expr) -> exp.Expr:
    if isinstance(node, exp.DynamicIdentifier):
        inner = node.this
        if isinstance(inner, exp.Literal) and inner.is_string:
            resolved_name = inner.this

            if isinstance(node.parent, exp.Table):
                # FROM IDENTIFIER($b) → FROM my_table
                # Here we modify the parent Table node's 'this' arg
                node.parent.set("this", exp.to_identifier(resolved_name.upper()))
                return node  # It's already disconnected or about to be ignored
            else:
                # SELECT IDENTIFIER($col) → SELECT col_name
                return exp.column(resolved_name.upper())
    return node


def _find_arg(args: list[exp.Expr], param: FunctionParam, index: int) -> exp.Expr | None:
    """
    Finds the argument corresponding to a parameter by its name or position.

    Example:
        Given query: SELECT my_func(1, y => 2)
        and parameter 'y',
        we get output 2.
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
                if isinstance(expr, exp.Array) and not is_variadic_call and not isinstance(expr, exp.Variadic):
                    raise exception.MappingError(
                        f"VARIADIC keyword must be used when passing an array to variadic parameter '{param.name}'"
                    )
                if isinstance(expr, exp.Variadic):
                    return expr.this
                if is_variadic_call:
                    return expr
            return expr

    # 2. Positional lookup
    if index < len(args) and not isinstance(args[index], (exp.Kwarg, exp.PropertyEQ)):
        arg = args[index]
        if not param.is_variadic:
            return arg

        # If the parameter is variadic and the supplied argument is an array,
        # the keyword 'VARIADIC' must also be supplied.
        if isinstance(arg, exp.Array):
            raise exception.MappingError(
                f"VARIADIC keyword must be used when passing an array to variadic parameter '{param.name}'"
            )

        if isinstance(arg, exp.Variadic):
            return arg.this

        # Convert variadic arguments into an array
        # e.g. (1,2,3) -> ARRAY[1,2,3]
        variadic = [a.copy() for a in args[index:] if not isinstance(a, (exp.Kwarg, exp.PropertyEQ))]
        return exp.Array(expressions=variadic) if variadic else None

    return None


def _build_parameter_maps(
    args: list[exp.Expr],
    params: list[FunctionParam],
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
        arg_expr = _find_arg(args, param, i)
        if arg_expr is None:
            var_val = params_from_variables.get(param.name)
            if var_val is not None:
                arg_expr = var_val.copy()
        if arg_expr is None:
            arg_expr = param.default

        if arg_expr:
            # Normalize people.* to people
            if isinstance(arg_expr, exp.Column) and arg_expr.this.name == "*":
                arg_expr = exp.column(arg_expr.table)
            elif isinstance(arg_expr, exp.TableColumn):
                arg_expr = exp.column(arg_expr.this)

            # If the parameter is a table type and the argument is a ROW expression without a cast,
            # we need to add the cast to the expected type.
            if ex.is_row_function(arg_expr) and (
                isinstance(param.type, exp.DataType) and param.type.this == exp.DataType.Type.USERDEFINED
            ):
                arg_expr = exp.Cast(
                    this=arg_expr,
                    to=param.type.copy(),
                )

            param_map[param.name.lower()] = arg_expr
            positional_map[str(i + 1)] = arg_expr

    return param_map, positional_map


def substitute_cursor_parameters(
    cursor_query: exp.Expr,
    call_args: list[exp.Expr],
    cursor_args: list[pgexp.PGCursorArg],
    object_mapping: mappings.ObjectMapping | None = None,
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
    params = [FunctionParam(name=arg.this.name, type=arg.args.get("kind")) for arg in cursor_args]
    params_from_variables = {param.name: object_mapping.variables.get_variable(param.name, raise_on_missing=False) for param in params}
    param_map, positional_map = _build_parameter_maps(args=call_args or [], params=params, params_from_variables=params_from_variables)
    return substitute_parameters(cursor_query, None, param_map, positional_map, object_mapping=object_mapping)


def substitute_parameters(
    expr: exp.Expr,
    query: UserDefinedFunctionQuery | None,
    param_map: dict[str, exp.Expr],
    positional_map: dict[str, exp.Expr],
    object_mapping: mappings.ObjectMapping | None = None,
) -> exp.Expr:
    """
    Replaces parameter references within an expression and its child expressions with their corresponding arguments.

    Example:
        Expression: `SELECT $1 + x`
        Maps: param_map={'x': 10}, positional_map={'1': 5}
        Result: `SELECT 5 + 10`
    """
    # 1. Handle case where the root replacement expression itself needs substitution (e.g., expression is just 'x')
    if isinstance(expr, exp.Column) and not expr.table:
        col_name = expr.this.name.lower()
        if col_name in param_map:
            return param_map[col_name].copy()

    elif isinstance(expr, exp.Parameter):
        param_id = expr.this.name
        if param_id in positional_map:
            return positional_map[param_id].copy()

    # 2. Keep the arguments' qualifiers from being captured by aliases declared in the body
    _rename_conflicting_aliases(expr, [*param_map.values(), *positional_map.values()])

    # 3. Bind every parameter reference once, against the body as written
    if object_mapping is None and query is not None:
        object_mapping = query.object_mapping
    bound = _bind_parameters(expr, param_map, query.function_name if query else None, object_mapping)

    # 4. Walk and replace the bound references in the expression tree
    for subnode in expr.walk():
        _substitute_parameter_node(subnode, bound, param_map, positional_map)

    return expr


def _bind_parameters(
    body: exp.Expr,
    param_map: dict[str, exp.Expr],
    function_name: str | None,
    object_mapping: mappings.ObjectMapping | None,
) -> dict[int, exp.Column]:
    """
    Finds the columns in `body` that refer to a parameter, keyed by `id(column)`.

    Like Postgres, a name is first looked up in the query scopes (innermost to outermost, including CTEs and
    derived tables), and only falls back to the parameter if no source provides it. A column qualified with the
    function name (`fn.param`) always refers to the parameter, unless a source has that alias.

    The returned columns are kept alive by the dict so that their ids cannot be reused during substitution.

    Example:
        Body: `SELECT (SELECT x FROM other) FROM src`, parameter `x`, where only `src` has column `x`
        -> `{}`, since `x` is bound to `src.x`
    """
    if not param_map:
        return {}

    scope_of = {id(column): scope for scope in traverse_scope(body) for column in scope.columns}
    bound = {}
    for column in body.find_all(exp.Column):
        if column.name.lower() not in param_map:
            continue

        scope = scope_of.get(id(column))
        if not column.table:
            is_parameter = scope is None or not _is_provided_by_sources(column.name, scope, object_mapping)
        elif function_name and not column.db and column.table.lower() == function_name.lower():
            is_parameter = scope is None or find_source_scope(column.table, scope) is None
        else:
            is_parameter = False

        if is_parameter:
            bound[id(column)] = column
    return bound


def _is_provided_by_sources(name: str, scope: Scope | None, object_mapping: mappings.ObjectMapping | None) -> bool:
    """
    Whether a column called `name` is exposed by a source of `scope` or of any scope it can be correlated to.

    Example: in `SELECT (SELECT x FROM other) FROM src`, `x` is provided by `src` when looked up from the inner scope.
    """
    while scope is not None:
        sources = [*(source for _, source in scope.selected_sources.values()), *dict(scope.lateral_sources).values()]
        if any(_does_source_provide_column(name, source, object_mapping) for source in sources):
            return True
        scope = scope.parent if scope.can_be_correlated else None
    return False


def _does_source_provide_column(
    name: str, source: exp.Expr | Scope, object_mapping: mappings.ObjectMapping | None
) -> bool:
    """
    Whether a FROM source (a table, or the Scope of a CTE/derived table) has a column called `name`.

    Example: for the CTE `WITH c AS (SELECT 1 AS x) ...`, `x` is provided.
    """
    name = name.lower()
    expression = source.expression if isinstance(source, Scope) else source

    for node in (expression, expression.parent):
        if alias_columns := getattr(node, "alias_column_names", None):
            return name in {c.lower() for c in alias_columns}

    if isinstance(source, Scope):
        if not isinstance(expression, exp.Query):
            return False
        selects = [s.lower() for s in expression.named_selects]
        if "*" in selects:
            return any(_does_source_provide_column(name, s, object_mapping) for _, s in source.selected_sources.values())
        return name in selects

    if object_mapping is None or not isinstance(source, exp.Table) or not isinstance(source.this, exp.Identifier):
        return False
    table_query = object_mapping.lookup_table_query(source, raise_on_missing=False)
    return table_query is not None and name in {c.name.lower() for c in table_query.get_column_defs()}


def _rename_conflicting_aliases(body: exp.Expr, arguments: list[exp.Expr]) -> None:
    """
    Renames sources declared in `body` whose alias equals a column qualifier used by an argument,
    so that inlining the argument cannot capture it.

    Example:
        Body: `SELECT p + s.b FROM other s`, argument: `s.a` -> body becomes `SELECT p + s_2.b FROM other s_2`
    """
    qualifiers = {column.table for arg in arguments for column in arg.find_all(exp.Column) if column.table}
    declared = {
        node.args["alias"].name
        for node in body.find_all(exp.Table, exp.Subquery, exp.Lateral, exp.Unnest, exp.Values)
        if node.args.get("alias") is not None
    }
    for alias in sorted(qualifiers & declared):
        ex.rename_source_alias(body, alias, ex.create_fresh_alias(body, alias, reserved=qualifiers))


def _substitute_parameter_node(
    node: exp.Expr,
    bound: dict[int, exp.Column],
    param_map: dict[str, exp.Expr],
    positional_map: dict[str, exp.Expr],
) -> None:
    """
    Replaces parameter references and member access for a single node.

    Example:
        Before: `x + $1`
        After: `10 + 5` (where x=10, $1=5)
    """
    replacement = None

    # 1. Determine if this node is a parameter reference and find its replacement
    if isinstance(node, exp.Column):
        if id(node) in bound:
            replacement = param_map[node.name.lower()]
    elif isinstance(node, exp.Parameter):
        param_id = node.this.name
        if param_id in positional_map:
            replacement = positional_map[param_id]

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
        _replace_dot_reference(node, bound, param_map, positional_map)


def _replace_dot_reference(
    node: exp.Dot,
    bound: dict[int, exp.Column],
    param_map: dict[str, exp.Expr],
    positional_map: dict[str, exp.Expr],
) -> None:
    """
    Replacements related to member access on parameters (e.g., $1.field -> table.field).

    Example:
        Before: `$1.name` (where $1 is a table-type argument 'people')
        After: `people.name`
    """
    # 1. Substitute the left side if it's a parameter
    left = node.left
    sub = (
        param_map.get(left.this.name.lower())
        if isinstance(left, exp.Column) and not left.table and id(left) in bound
        else positional_map.get(left.this.name)
        if isinstance(left, (exp.Parameter, exp.Placeholder))
        else None
    )
    if not sub:
        return

    # 2. Extract table name from the substituted expression
    table_name = (
        sub.table or (sub.this.name if isinstance(sub.this, exp.Identifier) else None)
        if isinstance(sub, exp.Column)
        else sub.this.name
        if isinstance(sub, exp.TableColumn)
        else sub.name
        if isinstance(sub, exp.Table)
        else None
    )

    if table_name:
        node.replace(exp.Column(table=exp.Identifier(this=table_name, quoted=False), this=node.right.copy()))
    elif isinstance(sub, exp.Cast):
        # Wrap cast in parentheses so we can look up fields on it, e.g. (ROW(...)::type).field
        node.set("this", exp.Paren(this=sub.copy()))


def _resolve_call_args(query: CallQuery) -> list[exp.Expr]:
    """Resolve CALL argument expressions while the caller's variables are visible."""
    resolved_args = []
    for arg in query.args:
        arg_copy = arg.copy()
        wrapper = exp.select(arg_copy)
        replace_variables_in_expression(wrapper, query)
        resolved = substitute_session_variables(wrapper.expressions[0], query.object_mapping.variables.get_variables())
        resolved_args.append(resolved)
    return resolved_args


def resolve_call_statements(query: CallQuery) -> tuple[list[exp.Expr], dict[str, mappings.ParamBinding]]:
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
        return [], {}

    logger.debug(f"Substituting CALL query '{query.name}' with procedure body")

    # Re-use find_arg logic. We don't have an Anonymous node,
    # just a list of args from the CallQuery.
    bindings = {}
    positional_map = {}
    args = resolved_args

    for i, param in enumerate(matched_proc.parameters):
        arg_expr = _find_arg(args, param, i)
        raw_arg_expr = _find_arg(query.args, param, i)

        if param.is_output:
            initial_value = exp.Null()
            if param.is_input and arg_expr is not None:
                initial_value = arg_expr.copy()
            arg_name = raw_arg_expr.name if isinstance(raw_arg_expr, exp.Column) and not raw_arg_expr.table else None
            mode = "INOUT" if param.is_input else "OUT"
            bindings[param.name.lower()] = mappings.ParamBinding(value=initial_value, mode=mode, arg_name=arg_name)
        else:
            value = arg_expr or param.default or exp.Null()
            bindings[param.name.lower()] = mappings.ParamBinding(value=value.copy(), mode="IN")

        if arg_expr:
            positional_map[str(i + 1)] = arg_expr
        elif param.default:
            positional_map[str(i + 1)] = param.default

    replacement_exprs = []
    for stmt in matched_proc.inner_statements:
        # Procedures can contain multiple statements
        new_stmt = substitute_parameters(stmt.copy(), None, {}, positional_map)
        replacement_exprs.append(new_stmt)

    logger.debug(f"Substituted to {len(replacement_exprs)} statements:")
    for r in replacement_exprs:
        logger.debug("  %s", r.sql(dialect=query.dialect))
    return replacement_exprs, bindings


def substitute_session_variables(
    stmt: exp.Expr,
    session_variables: dict[str, exp.Expr],
) -> exp.Expr:
    """
    Replaces $var Parameter nodes with their stored session variable values,
    and resolves IDENTIFIER($var) DynamicIdentifier nodes to concrete identifiers.
    """
    # Replace exp.Parameter nodes recursively.
    # This ensures nested variables are fully resolved, e.g., $b where b = $a + 1
    # and a = 1 should become 1 + 1 after two passes.
    replace_parameter = lambda node: _replace_session_parameter(node, session_variables)

    # Guard against cycles (e.g. SET a = $b; SET b = $a) by tracking seen AST states.
    seen_states: set[str] = set()
    while True:
        state = repr(stmt.dump())
        if state in seen_states:
            break
        seen_states.add(state)

        stmt = stmt.transform(replace_parameter, copy=False)
        if repr(stmt.dump()) == state:
            break

    # Resolve any remaining DynamicIdentifier nodes that wrap a resolved Literal
    # (e.g. IDENTIFIER('my_table') or IDENTIFIER($var)
    stmt.transform(_transform_dynamic_identifier, copy=False)

    return stmt


def _substitute_udf(node: exp.Anonymous, query: UserDefinedFunctionQuery) -> list[exp.Expr]:
    """
    Builds the expressions that will replace a UDF call.

    Example:
        Given a UDF `hello()` defined as `SELECT 'Hello'` and a call site `hello()`:
            → [SELECT 'Greetings!' AS greeting]

        Given a UDF `hello()` with a RETURNING body `INSERT INTO people (age) VALUES (5) RETURNING age`:
            → [SELECT people.age FROM people]
    """
    if query.return_type and query.return_type.this == exp.DataType.Type.NULL:
        return [exp.select(exp.Null())]

    param_map, positional_map = _build_parameter_maps(
        args=node.expressions, params=query.parameters, params_from_variables={}
    )

    replacement_exprs = []
    for stmt in query.inner_statements:
        stmt = ex.copy_expression(stmt)
        replacement_exprs.append(_transform_inner_query(stmt, param_map, query, positional_map))

    return replacement_exprs


def substitute_udf(query: Query) -> t.Generator[tuple[exp.Expr, int]]:
    """
    Substitute UDFs in-place for an expression.

    For example,
    """
    visited_calls: dict[int, exp.Anonymous] = {}
    while True:
        node, matched_udf = _find_next_udf_call(query.statement, query.object_mapping, visited_calls)
        if not node:
            break

        # Check for any DML inner statements (e.g. INSERT ... VALUES ... RETURNING)
        raw_inner = matched_udf.inner_statements
        param_map, positional_map = _build_parameter_maps(
            args=node.expressions, params=matched_udf.parameters, params_from_variables={}
        )
        for idx, raw_stmt in enumerate(raw_inner):
            if isinstance(raw_stmt, (exp.Insert, exp.Update, exp.Delete, exp.Merge)) and raw_stmt.args.get("returning"):
                subst_expr = substitute_parameters(raw_stmt.copy(), matched_udf, param_map, positional_map)
                yield subst_expr, idx

        target_node = _get_target_node(node)
        replacement_exprs = _substitute_udf(node, matched_udf)
        if not replacement_exprs:
            break

        visited_calls[id(node)] = node
        _apply_replacement(target_node, replacement_exprs[-1], matched_udf)


def _find_next_udf_call(
    expression: exp.Expr, object_mapping: mappings.ObjectMapping, visited_calls: dict[int, exp.Anonymous]
) -> tuple[exp.Anonymous, UserDefinedFunctionQuery] | tuple[None, None]:
    """
    Searches the AST for the next UDF call that matches any of the provided UDF definitions.
    Returns the call node and the matched UDF definition.
    """
    for node in expression.find_all(exp.Anonymous):
        if id(node) in visited_calls:
            continue
        best_match = object_mapping.lookup_udf_call(node)
        if best_match:
            return node, best_match

    return None, None


def _get_alias(node: exp.Expr) -> str | None:
    """Helper to extract an alias from a node or its parent."""
    alias = node.alias
    if not alias:
        if isinstance(node.parent, exp.Table):
            alias = node.parent.alias

    if not alias and hasattr(node, "this"):
        alias = node.this

    return alias


def _create_subquery_with_alias(
    replacement_expr: exp.Expr, columns: list[exp.Identifier], alias: str = "t"
) -> exp.Subquery:
    """Creates a Subquery with a table alias and the given column names."""
    return exp.Subquery(
        this=replacement_expr,
        alias=exp.TableAlias(this=exp.Identifier(this=alias, quoted=False), columns=columns),
    )


def _transform_udf_to_subquery_if_table_reference(
    node: exp.Anonymous, replacement_expr: exp.Expr, query: UserDefinedFunctionQuery
) -> None:
    """
    Transforms a UDF call into a subquery when used in a FROM clause as a table.

    Example:
        SELECT FROM hello() -> SELECT FROM (SELECT ...) AS t(name, age)
        where hello() returns (name, age)
    """
    outer_table = node.parent.parent
    if (
        node.parent.arg_key == "rows_from"
        and len(outer_table.args["rows_from"]) == 1
        and outer_table.args.get("alias")
        and not outer_table.args.get("ordinality")
    ):
        # A single 'ROWS FROM' function is equivalent to a plain table function, so its body becomes the derived table
        outer_table.replace(exp.Subquery(this=replacement_expr, alias=outer_table.args["alias"].copy()))
        return

    if query.return_columns:
        alias = _get_alias(node) or ex.create_fresh_alias(node, "t")
        table_alias = node.parent.args.get("alias")
        if table_alias and table_alias.columns:
            columns = [c.copy() for c in table_alias.columns]
        else:
            columns = [c.this if isinstance(c, exp.ColumnDef) else exp.to_identifier(c) for c in query.return_columns]
        replacement_expr = _create_subquery_with_alias(replacement_expr, columns, alias=alias)

    node.parent.replace(replacement_expr)


def _replace_scalar_call(target_node: exp.Expr, replacement_expr: exp.Expr) -> None:
    """
    Replaces a scalar UDF call, wrapping query-like expressions in a Subquery.

    Example:
        Given hello() as `SELECT 1`,
        Before: `SELECT hello()`
        After: `SELECT (SELECT 1)`
    """
    if isinstance(replacement_expr, (exp.Select, exp.Values)):
        replacement_expr = exp.Subquery(this=replacement_expr)
    copied = replacement_expr.copy()
    target_node.replace(copied)


def _wrap_composite_return(replacement_expr: exp.Expr, query: UserDefinedFunctionQuery) -> exp.Expr:
    """
    Wraps the projections of a scalar UDF body in `ROW(...)` so the call evaluates to a single value:
    `ROW(...)::<return type>` for a named composite type, or an uncast `ROW(...)` (an anonymous record)
    for a function with several `RETURNS TABLE`/`OUT` columns.

    Example:
        Given `get_users()` declared as `RETURNS person` with body `SELECT m.* FROM users m LIMIT 1`:
            -> SELECT ROW(m.*)::person FROM users AS m LIMIT 1
        Given `get_pairs()` declared as `RETURNS TABLE(a TEXT, b TEXT)` with body `SELECT 'x', 'y'`:
            -> SELECT ROW('x', 'y')
    """
    return_type = query.return_type
    if not isinstance(replacement_expr, exp.Select) or return_type is None or not query.return_columns:
        return replacement_expr

    is_record = not return_type.args.get("kind")
    if is_record and len(query.return_columns) < 2:
        return replacement_expr

    projections = [projection.unalias().copy() for projection in replacement_expr.selects]
    if len(projections) == 1 and isinstance(projections[0], exp.Cast) and projections[0].to == return_type:
        return replacement_expr

    row = exp.func("ROW", *projections, dialect=query.dialect)
    if not is_record:
        row = exp.Cast(this=row, to=return_type.copy())
    replacement_expr = replacement_expr.copy()
    replacement_expr.set("expressions", [row])
    return replacement_expr


def _get_target_node(node: exp.Anonymous) -> exp.Expr:
    """
    Returns the node to be replaced.
    """
    parent = node.parent
    # Qualified with a schema (e.g., myschema.myfunc())
    if isinstance(parent, exp.Dot) and isinstance(parent.left, exp.Identifier):
        return parent
    return node


def _resolve_returning_to_select(
    stmt: exp.Expr,
    param_map: dict[str, exp.Expr],
    query: UserDefinedFunctionQuery,
    positional_map: dict[str, exp.Expr],
) -> exp.Select:
    """
    Given a statement with a RETURNING clause (INSERT, UPDATE, DELETE, MERGE),
    resolve each RETURNING expression and return a SELECT expression.

    Notes on INSERT ... VALUES ... RETURNING:
    - We intentionally resolve INSERT ... VALUES ... RETURNING by selecting the
      requested columns from the target table rather than from the VALUES-derived
      UNION. This preserves the semantics that RETURNING reflects the post-insert
      target-row value.

    Example:
        INSERT INTO people (age) VALUES (5), (2) RETURNING age
        → SELECT people.age FROM people
    """
    returning_node = stmt.args.get("returning")
    if isinstance(stmt, exp.Insert) and isinstance(stmt.expression, exp.Values):
        # TODO: this shouldn't be the select expr, but just direct lineage from the target column to the returning column
        # For INSERT ... VALUES ... RETURNING, select the RETURNING columns from the target table.
        table = stmt.find(exp.Table)
        returning_select = exp.select(*[r.copy() for r in returning_node.expressions]).from_(table.copy())
        return substitute_parameters(returning_select, query, param_map, positional_map)

    col_to_val = {}
    resolved = []
    for ret_col in returning_node.expressions:
        col_name = ret_col.name if isinstance(ret_col, exp.Column) else ret_col.alias_or_name
        resolved_val = col_to_val.get(col_name, ret_col).copy()
        # Apply parameter substitution on the resolved value
        resolved_val = substitute_parameters(resolved_val, query, param_map, positional_map)
        resolved.append(resolved_val)

    return exp.select(*resolved)


def _transform_inner_query(
    stmt: exp.Expr,
    param_map: dict[str, exp.Expr],
    query: UserDefinedFunctionQuery,
    positional_map: dict[str, exp.Expr],
) -> exp.Expr:
    """
    Performs replacement and transformations over a UDF's inner query.

    Example:
        Given a UDF body statement `SELECT $1 * 2 AS val` with param_map `{"$1": 5}`:
            → SELECT 5 * 2 AS val

        Given a UDF body statement `INSERT INTO people (age) VALUES (5) RETURNING age`:
            → SELECT people.age FROM people
    """
    # handle INSERT/UPDATE/DELETE/MERGE ... RETURNING inside a UDF body
    if isinstance(stmt, (exp.Insert, exp.Update, exp.Delete, exp.Merge)) and stmt.args.get("returning"):
        return _resolve_returning_to_select(stmt, param_map, query, positional_map)

    if isinstance(stmt, exp.Values):
        stmt = normalize_values(query, stmt)

    logger.debug("Transforming inner query: %s", stmt.sql())
    replacement_expr = substitute_parameters(stmt, query, param_map, positional_map)
    logger.debug("Query after parameter substitution: %s", replacement_expr.sql())

    # Handle ROW(...)::table_name replacement (composite/table type casting)
    replacement_expr = transform_row_function_to_subquery(replacement_expr, query)

    new_expr = replacement_expr
    return new_expr


def _apply_replacement(target_node: exp.Expr, replacement_expr: exp.Expr, query: UserDefinedFunctionQuery) -> None:
    """
    Applies the replacement of a UDF call node with its body logic.

    Dispatches to the appropriate replacement strategy based on the call context:
    - LATERAL context: wraps the replacement in a LATERAL subquery.
    - Table reference context: wraps the replacement as a derived table.
    - Field access (dot notation): replaces with a field-access subquery.
    - Scalar call: replaces the call node inline.

    Example:
        Given `SELECT hello()` where `hello()` resolves to `SELECT 'Greetings!' AS greeting`:
            → SELECT (SELECT 'Greetings!' AS greeting) AS hello
    """
    logger.debug(f"Applying replacement for UDF: {query.name}")

    if isinstance(target_node.parent, exp.Table):
        logger.debug("Applying Table reference replacement")
        _transform_udf_to_subquery_if_table_reference(target_node, replacement_expr, query)
    elif query.dialect == "postgres" and _replace_composite_udf_access(
        target_node, replacement_expr, query
    ):
        return
    else:
        logger.debug("Applying Scalar call replacement")
        statement = target_node.root()
        _replace_scalar_call(target_node, _wrap_composite_return(replacement_expr, query))
        if query.dialect == "postgres" and query.return_type is not None and not query.return_type.args.get("kind"):
            rewrite_anonymous_row_field_access(statement, query)


def _replace_set_returning_access(
    dot: exp.Dot, item: exp.Expr, select: exp.Select, body: exp.Select, query: UserDefinedFunctionQuery, fields: list
) -> None:
    """
    Inlines the field access on a set-returning call as one derived table per call that produces a `ROW(...)`,
    joined to the enclosing select, so every field of the same call reads the same row.

    Example:
        Given `get_pairs()` declared as `RETURNS TABLE(a INT, b TEXT)` with body `SELECT p.a, p.b FROM items p`:
            Before: SELECT (get_pairs()).a, (get_pairs()).b
            After:  SELECT (get_pairs.r).f1 AS a, (get_pairs.r).f2 AS b
                    FROM (SELECT ROW(p.a, p.b) AS r FROM items AS p) AS get_pairs
    """
    names = [column.name for column in query.return_columns]
    single = len(names) == 1
    if single:
        row_select = body.copy()
        row_select.set("expressions", [exp.alias_(row_select.expressions[0].unalias(), "r")])
    else:
        row_select = _wrap_composite_return(body, query)
        row = row_select.expressions[0]
        row_select.set("expressions", [exp.alias_(row.this if isinstance(row, exp.Cast) else row, "r")])
    alias = ex.attach_derived_table(select, row_select, query.name.split(".")[-1].lower())

    accesses = [
        exp.column("r", table=alias)
        if single
        else exp.Dot(
            this=exp.Paren(this=exp.column("r", table=alias)),
            expression=exp.to_identifier(f"f{names.index(field.name) + 1}"),
        )
        for field in fields
    ]
    if isinstance(dot.expression, exp.Identifier):
        host = item.parent
        value = accesses[0]
        item.replace(exp.alias_(value, fields[0].name) if isinstance(host, exp.Select) else value)
    else:
        aliased = [exp.alias_(access, field.name) for access, field in zip(accesses, fields)]
        select.set("expressions", select.expressions[:item.index] + aliased + select.expressions[item.index + 1:])


def _replace_composite_udf_access(
    call: exp.Expr, body: exp.Expr, query: UserDefinedFunctionQuery
) -> bool:
    """Inline a function's declared field using the corresponding body projection.

    Example:
        `(get_pairs()).first_name` becomes `(SELECT 'a'::text)` when `first_name`
        is the first declared result column and the body selects `'a'::text, 'b'::text`.
    """
    operand = call
    if isinstance(operand.parent, exp.Dot) and operand.arg_key == "expression":
        operand = operand.parent
    while isinstance(operand.parent, exp.Paren):
        operand = operand.parent
    dot = operand.parent
    if not isinstance(dot, exp.Dot) or dot.this is not operand:
        return False
    if not query.return_columns:
        return query.return_type is not None and query.return_type.sql().upper() == "RECORD"

    item = dot
    while isinstance(item.parent, exp.Paren):
        item = item.parent
    host = item.parent
    fields = [column.this for column in query.return_columns]
    if isinstance(dot.expression, exp.Identifier):
        fields = [field for field in fields if field.name == dot.expression.name]
    elif not isinstance(dot.expression, exp.Star):
        return False
    elif item.arg_key != "expressions" or not (isinstance(host, (exp.Select, exp.Tuple)) or ex.is_row_function(host)):
        return True
    if not fields or not isinstance(body, exp.Select):
        return True

    # A TABLE return can produce zero or many rows, so a body that is not a fixed list of literals is inlined as one
    # derived table producing a ROW per call, from which every field is read.
    if any(projection.is_star for projection in body.selects):
        body = body.copy()
        apply_qualify(body, query.dialect, query.object_mapping, validate_columns=False)
    returns = query.statement.find(exp.ReturnsProperty)
    returns_set = returns is not None and (isinstance(returns.this, exp.Schema) or returns.args.get("is_table"))
    projections = [projection.unalias().unnest() for projection in body.selects]
    if (returns_set or body.find(exp.Where) is not None) and (
        any(body.args.get(key) is not None for key in ("from_", "group", "having", "offset", "limit"))
        or any(not isinstance(p.this.unnest() if isinstance(p, exp.Cast) else p, (exp.Literal, exp.Null)) for p in projections)
    ):
        select = dot.find_ancestor(exp.Select)
        if select is None or len(body.selects) != len(query.return_columns) or any(p.is_star for p in body.selects):
            return True
        _replace_set_returning_access(dot, item, select, body, query, fields)
        return True

    if len(body.selects) != len(query.return_columns) or any(p.is_star for p in body.selects):
        return True

    names = [column.name for column in query.return_columns]
    values = []
    for field in fields:
        select = body.copy()
        if select.args.get("distinct") or select.args.get("order"):
            source = select.subquery("_udf", copy=False)
            source.args["alias"].set("columns", [column.this.copy() for column in query.return_columns])
            select = exp.select(exp.Column(this=field.copy(), table=exp.to_identifier("_udf"))).from_(source, copy=False)
        else:
            projection, _ = get_expression_for_column(names.index(field.name), select)
            select.set("expressions", [projection])
        whole_row = select.expressions[0].unalias()
        if isinstance(whole_row, exp.Column) and not whole_row.table and select.args.get("from_") is None:
            # A bare column without a FROM is a whole-row argument, e.g. `SELECT $1` -> `(p).a`
            values.append(exp.Dot(this=exp.Paren(this=whole_row.copy()), expression=field.copy()))
            continue
        values.append(select.subquery(copy=False))

    if isinstance(dot.expression, exp.Identifier):
        dot.replace(values[0])
    else:
        if isinstance(host, exp.Select):
            values = [exp.Alias(this=value, alias=field.copy()) for value, field in zip(values, fields)]
        index = item.index
        host.set("expressions", host.expressions[:index] + values + host.expressions[index + 1 :])
    return True


@transformation
def replace_variables_in_expression(statement: exp.Expr, query: Query) -> None:
    """
    Replace columns that reference variables in the variable stack.
    Two cases:
      1. a single variable, e.g. `my_name` -> variable value
      2. a field access, e.g. `src.name` -> (variable-query).name
    """
    def _as_subquery(expression: exp.Query) -> exp.Subquery:
        if isinstance(expression, exp.Subquery):
            return expression
        return expression.subquery(copy=False)

    # Skip replacement of variables *inside* inner block statements; these are done for each individual statement later.
    if isinstance(statement, (pgexp.PGBlock, pgexp.PGCase, pgexp.PGException, pgexp.PGIf, pgexp.PGLoop, exp.WhileBlock)):
        return

    if isinstance(statement, pgexp.PGForIn):
        for key in ("start", "end", "step", "query"):
            child = statement.args.get(key)
            if isinstance(child, exp.Expr):
                replace_variables_in_expression(child, query)
        return

    # Skip replacement of variables inside cursor declarations; cursors are instantiated when OPEN is executed.
    # e.g. if 'key' is an existing variable in `curs CURSOR (key VARCHAR) FOR SELECT UPPER(key) as name;`
    if isinstance(statement, pgexp.PGDeclareItem) and (statement.args.get("cursor") or statement.args.get("cursor_args")):
        return

    object_mapping = query.object_mapping
    conflict_rule = get_dialect_config(query.dialect).VARIABLE_CONFLICT
    # The scope of each column, and the scope of the target and sources of UPDATE/MERGE statements, as written
    binder = RelationBinder(statement, object_mapping)
    row_scopes = binder.scopes
    scope_of = {id(column): scope for scope in row_scopes.values() for column in scope.columns}

    for column in list(statement.find_all(exp.Column)):
        if column.parent is None or _is_assignment_target(column):
            continue

        # If the column is on the LHS of an assignment or declaration, skip it.
        if isinstance(statement, (exp.PropertyEQ, pgexp.PGDeclareItem)):
            if column is statement.this or (
                isinstance(statement.this, exp.Expr) and column in statement.this.find_all(exp.Column)
            ):
                continue

        # If the column is after 'INTO', skip it.
        if isinstance(statement, pgexp.PGFetch):
            if column in statement.args.get("expressions", []):
                continue

        table_name = column.table
        scopes = _get_column_scopes(column, scope_of, row_scopes)

        if table_name:
            variable = object_mapping.variables.get_variable(table_name, raise_on_missing=False)
            if not isinstance(variable, exp.Query):
                continue
            if any(find_source_scope(table_name, scope) for scope in scopes):
                if not _does_variable_win(column, conflict_rule):
                    continue
            replacement = exp.Dot(this=_as_subquery(variable), expression=exp.to_identifier(column.name))
            logger.debug(f"Replacing field access '{column.sql(query.dialect)}' with '{replacement.sql(query.dialect)}'")
            column.replace(replacement)
        else:
            variable = object_mapping.variables.get_variable(column.name, raise_on_missing=False)
            if variable is None:
                continue
            if any(_is_provided_by_sources(column.name, scope, object_mapping) for scope in scopes):
                if not _does_variable_win(column, conflict_rule):
                    continue
            logger.debug(f"Replacing column '{column.name}' with variable '{str(variable)}'")
            column.replace(variable.copy())


def _is_assignment_target(column: exp.Column) -> bool:
    """
    Whether a column is the target of a `SET` or `ON CONFLICT DO UPDATE SET` assignment, which names a column of the
    table being written and never refers to a variable.

    Example: in `UPDATE tgt SET name = src.a`, `name` is a target; in `SET other = name`, `name` is not.
    """
    parent = column.parent
    return isinstance(parent, exp.EQ) and parent.this is column and isinstance(parent.parent, (exp.Update, exp.OnConflict))


def _get_column_scopes(column: exp.Column, scope_of: dict[int, Scope], row_scopes: dict[int, Scope]) -> list[Scope]:
    """
    Returns the scopes whose sources a column can refer to: its query scope, and the target and sources of the
    enclosing UPDATE/MERGE, which sqlglot does not scope.

    Example: for `UPDATE tgt SET x = (SELECT y FROM src) WHERE z = 1`, `y` sees `src` and `z` sees `tgt`.
    """
    dml = column.find_ancestor(exp.Merge) or column.find_ancestor(exp.Update)
    candidates = [scope_of.get(id(column)), row_scopes.get(id(dml)) if dml is not None else None]
    return [scope for scope in candidates if scope is not None]


def _does_variable_win(column: exp.Column, conflict_rule: str) -> bool:
    """
    Applies the dialect's rule to a reference that is both a variable and a column of a source, and returns whether
    the variable is the one referred to. An ambiguous reference is an error, as in PL/pgSQL.

    Example: with rule 'use_column', `a` in `SELECT a FROM src` (where `src` has `a`) is the column, so returns False.
    """
    if conflict_rule == "use_variable":
        return True
    if conflict_rule == "error":
        exception.raise_error(
            exception.InvalidQueryError,
            f'Column reference "{column.sql()}" is ambiguous. It could refer to either a variable or a table column.',
        )
    return False


def _substitute_placeholders(statement: exp.Expr, arguments: t.Sequence[exp.Expr], object_mapping: mappings.ObjectMapping) -> exp.Expr:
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
    matched_prepare = object_mapping.lookup_prepare_query(plan_table, raise_on_missing=False)

    if not matched_prepare:
        raise exception.MappingError(message=f"Could not find PREPARE statement for plan: {execute_name}")

    expected = matched_prepare.parameter_count
    actual = len(execute_arguments)
    if expected > 0 and actual != expected:
        raise exception.MappingError(
            message=f"Wrong number of parameters for prepared statement (expected: {expected}, actual: {actual})"
        )

    logger.debug(f"Substituting EXECUTE query for plan '{execute_name}'")

    prepare_stmt = matched_prepare.source_info.expression
    if prepare_stmt.find(exp.Placeholder):
        result_expr = _substitute_placeholders(prepare_stmt.copy(), execute_arguments, object_mapping)
    else:
        positional_map = {str(i + 1): arg for i, arg in enumerate(execute_arguments)}
        result_expr = substitute_parameters(prepare_stmt.copy(), None, {}, positional_map)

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
    """
    logger.debug(f"Resolving dynamic SQL command: {command}")

    if isinstance(command, exp.Literal):
        resolved_command = command
    elif isinstance(command, exp.Column):
        resolved_command = object_mapping.variables.get_variable(name=command.name)

        if not isinstance(resolved_command, exp.Literal):
            exception.raise_error(
                exception.UnsupportedFeatureError,
                f"Dynamic EXECUTE with a variable of type {type(command)} is not supported yet: "
                f"{error_statement.sql(dialect=dialect)}",
            )
            return None

    elif isinstance(command, exp.DPipe):
        command_with_variables = command.copy()
        for column in list(command_with_variables.find_all(exp.Column)):
            if column.table:
                continue

            variable = object_mapping.variables.get_variable(name=column.name, raise_on_missing=False)
            if variable is not None:
                column.replace(variable.copy())

        formatted_command = simplify_format(command_with_variables, dialect=dialect)
        resolved_command = simplify(formatted_command, dialect=dialect)

        if not isinstance(resolved_command, exp.Literal):
            exception.raise_error(
                exception.UnsupportedFeatureError,
                f"Dynamic EXECUTE with an unresolvable command string is not supported yet: "
                f"{error_statement.sql(dialect=dialect)}",
            )
            return None

    resolved_stmt = sqlglot.parse_one(resolved_command.this, dialect=dialect)
    if using:
        resolved_using = object_mapping.variables.get_variables_for(expressions=using)
        if resolved_using:
            positional_map = {str(i + 1): value for i, value in enumerate(resolved_using)}
            resolved_stmt = substitute_parameters(resolved_stmt, None, {}, positional_map)

    return resolved_stmt
