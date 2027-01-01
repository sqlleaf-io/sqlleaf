import logging
import re
import typing as t

from sqlglot import exp

from sqlleaf.models.query import Query, UserDefinedFunctionQuery
from sqlleaf.processors.qualifier.aliasing import (
    AliasKind,
    build_alias,
    find_all_identifier_names,
)
from sqlleaf.processors.qualifier.qualifier import (
    apply_qualify,
    qualify_parameters,
    rename_aliases_captured_by_arguments,
)
from sqlleaf.processors.substitutor.parameters import build_parameter_maps, substitute_parameters
from sqlleaf.processors.transformer.expressions import normalize_values
from sqlleaf.processors.transformer.expressions.row import (
    convert_row_function_to_subquery,
    rewrite_anonymous_row_field_access,
)
from sqlleaf.registry import mappings
from sqlleaf.util import expression as ex
from sqlleaf.util.column import get_expression_for_column

logger = logging.getLogger("sqlleaf")


def build_udf_replacements(node: exp.Anonymous, query: UserDefinedFunctionQuery) -> list[exp.Expr]:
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

    param_map, positional_map = build_parameter_maps(
        args=node.expressions, params=query.parameters, params_from_variables={}
    )

    replacement_exprs = []
    for stmt in query.inner_statements:
        stmt = ex.copy_expression(stmt)
        replacement_exprs.append(_transform_inner_query(stmt, param_map, query, positional_map))

    return replacement_exprs


def inline_udf_calls(query: Query) -> t.Generator[tuple[exp.Expr, int]]:
    """
    Inlines the calls of known UDFs in the query's statement, in place.
    Yields each DML body with a RETURNING clause (and its index) so it can be processed as a statement of its own.

    Example:
        Given a UDF `hello()` defined as `SELECT 'Greetings!' AS greeting`:
            Before: `SELECT hello()`
            After: `SELECT (SELECT 'Greetings!' AS greeting)`
    """
    # TODO: improve this (without loop -> replace -> restart loop)
    visited_calls: dict[int, exp.Anonymous] = {}
    while found := _find_next_udf_call(query.statement, query.object_mapping, visited_calls):
        node, matched_udf = found

        # Check for any DML inner statements (e.g. INSERT ... VALUES ... RETURNING)
        raw_inner = matched_udf.inner_statements
        param_map, positional_map = build_parameter_maps(
            args=node.expressions, params=matched_udf.parameters, params_from_variables={}
        )
        for idx, raw_stmt in enumerate(raw_inner):
            if isinstance(raw_stmt, exp.DML) and raw_stmt.args.get("returning"):
                subst_expr = substitute_parameters(
                    raw_stmt.copy(), matched_udf.object_mapping, param_map, positional_map
                )
                yield subst_expr, idx

        target_node = _get_target_node(node)
        replacement_exprs = build_udf_replacements(node, matched_udf)
        if not replacement_exprs:
            break

        visited_calls[id(node)] = node
        _apply_replacement(target_node, replacement_exprs[-1], matched_udf)


def _find_next_udf_call(
    expr: exp.Expr, object_mapping: mappings.ObjectMapping, visited_calls: dict[int, exp.Anonymous]
) -> tuple[exp.Anonymous, UserDefinedFunctionQuery] | None:
    """
    Searches the AST for the next UDF call that matches any of the provided UDF definitions.
    Returns the call node and the matched UDF definition.
    """
    for node in expr.find_all(exp.Anonymous):
        if id(node) in visited_calls:
            continue

        best_match = object_mapping.lookup_udf_call(node, raise_on_missing=False)
        if best_match:
            return node, best_match

    return None


def _create_subquery_with_alias(replacement_expr: exp.Expr, columns: list[exp.Identifier], alias: str) -> exp.Subquery:
    """Creates a Subquery with a table alias and the given column names."""
    return exp.Subquery(
        this=replacement_expr,
        alias=exp.TableAlias(this=exp.Identifier(this=alias, quoted=False), columns=columns),
    )


def _inline_udf_to_subquery_when_table_reference(
    node: exp.Expr, replacement_expr: exp.Expr, query: UserDefinedFunctionQuery
) -> None:
    """
    Transforms a UDF call into a subquery when used in a FROM clause as a table.

    Example:
        SELECT FROM hello() -> SELECT FROM (SELECT ...) AS t(name, age)
        where hello() returns (name, age)
    """
    if not node.parent or not node.parent.parent:
        return None

    outer_table = node.parent.parent
    if (
        node.parent.arg_key == "rows_from"
        and len(outer_table.args["rows_from"]) == 1
        and outer_table.args.get("alias")
        and not outer_table.args.get("ordinality")
    ):
        # A single 'ROWS FROM' function is equivalent to a plain table function, so its body becomes the derived table
        outer_table.replace(exp.Subquery(this=replacement_expr, alias=outer_table.args["alias"].copy()))
        return None

    if query.return_columns:
        table_alias = node.parent.args.get("alias")

        if table_alias and table_alias.columns:
            columns = [c.copy() for c in table_alias.columns]
        else:
            columns = [c.this if isinstance(c, exp.ColumnDef) else exp.to_identifier(c) for c in query.return_columns]

        taken = {
            source.alias_or_name.lower()
            for source in node.root().find_all(exp.Table, exp.Subquery, exp.CTE)
            if source is not node.parent
        }
        alias = build_alias(AliasKind.TABLE, taken, name=node.parent.alias or node.name)
        replacement_expr = _create_subquery_with_alias(replacement_expr, columns, alias=alias)

    node.parent.replace(replacement_expr)
    return None


def _inline_udf_to_lateral_subquery(
    node: exp.Expr, replacement_expr: exp.Expr, query: UserDefinedFunctionQuery
) -> None:
    """
    Transforms a UDF call after LATERAL into a subquery, keeping LATERAL and naming its output columns on the alias.

    Example:
        LATERAL hello() AS t -> LATERAL (SELECT ...) AS t(name, age)
        where hello() returns (name, age)
    """
    if not node.parent:
        return

    lateral = node.parent
    table_alias = lateral.args.get("alias")

    if table_alias and table_alias.columns:
        columns = [c.copy() for c in table_alias.columns]
    else:
        columns = [c.this if isinstance(c, exp.ColumnDef) else exp.to_identifier(c) for c in query.return_columns]

    name = table_alias.this.copy() if table_alias and table_alias.this else exp.to_identifier(node.name)
    lateral.set("alias", exp.TableAlias(this=name, columns=columns))
    node.replace(exp.Subquery(this=replacement_expr))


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


def _wrap_composite_return(replacement_expr: exp.Select, query: UserDefinedFunctionQuery) -> exp.Select:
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
    if return_type is None or not query.return_columns:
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
    returning: exp.Returning,
    param_map: dict[str, exp.Expr],
    query: UserDefinedFunctionQuery,
    positional_map: dict[str, exp.Expr],
) -> exp.Expr:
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
    if isinstance(stmt, exp.Insert) and isinstance(stmt.expression, exp.Values):
        # TODO: is this still needed if the cols are qualified already?
        # For INSERT ... VALUES ... RETURNING, select the RETURNING columns from the target table.
        table = ex.get_table(stmt)
        returning_select = exp.select(*[r.copy() for r in returning.expressions]).from_(table.copy())
        return substitute_parameters(returning_select, query.object_mapping, param_map, positional_map)

    resolved = []
    for ret_col in returning.expressions:
        # Apply parameter substitution on the returned expression
        resolved.append(substitute_parameters(ret_col.copy(), query.object_mapping, param_map, positional_map))

    return exp.select(*resolved)


def _transform_inner_query(
    stmt: exp.Expr,
    param_map: dict[str, exp.Expr],
    query: UserDefinedFunctionQuery,
    positional_map: dict[str, exp.Expr],
) -> exp.Expr | exp.Select:
    """
    Performs replacement and transformations over a UDF's inner query.

    Example:
        Given a UDF body statement `SELECT $1 * 2 AS val` with param_map `{"$1": 5}`:
            → SELECT 5 * 2 AS val

        Given a UDF body statement `INSERT INTO people (age) VALUES (5) RETURNING age`:
            → SELECT people.age FROM people
    """
    # handle INSERT/UPDATE/DELETE/MERGE ... RETURNING inside a UDF body
    if isinstance(stmt, exp.DML) and (returning := stmt.args.get("returning")):
        return _resolve_returning_to_select(stmt, returning, param_map, query, positional_map)

    if isinstance(stmt, exp.Values):
        stmt = normalize_values(query, stmt)

    logger.debug("Transforming inner query: %s", stmt.sql())
    bound_stmt = None
    if query.object_mapping.dialect_config.COLUMNS_SHADOW_PARAMETERS:
        bound_stmt = qualify_parameters(
            stmt, query.function_name, [p.name for p in query.parameters], query.dialect, query.object_mapping
        )

    is_bound = bound_stmt is not None
    if bound_stmt is not None:
        stmt = bound_stmt
        rename_aliases_captured_by_arguments(stmt, list(param_map.values()))

    replacement_expr = substitute_parameters(stmt, query.object_mapping, param_map, positional_map, is_bound)
    logger.debug("Query after parameter substitution: %s", replacement_expr.sql())

    # Handle ROW(...)::table_name replacement (composite/table type casting)
    replacement_expr = convert_row_function_to_subquery(replacement_expr, query)

    new_expr = replacement_expr
    return new_expr


def _apply_replacement(target_node: exp.Expr, replacement_expr: exp.Expr, query: UserDefinedFunctionQuery) -> None:
    """
    Applies the replacement of a UDF call node with its body logic.

    Dispatches to the first replacement strategy that fits the call context:
    1. Table reference (`FROM hello()`): replaces the call with a derived table.
    2. Field access (`(hello()).name`, Postgres only): replaces the access with a subquery of the matching projection.
    3. Scalar call (`SELECT hello()`): replaces the call with a subquery of the body.

    Example:
        Given `hello()` resolving to `SELECT 'Greetings!' AS greeting`:
            `SELECT * FROM hello()` -> `SELECT * FROM (SELECT 'Greetings!' AS greeting) AS hello(greeting)`
            `SELECT (hello()).greeting` -> `SELECT (SELECT 'Greetings!' AS greeting)`
            `SELECT hello()` -> `SELECT (SELECT 'Greetings!' AS greeting)`
    """
    logger.debug(f"Applying replacement for UDF: {query.name}")
    is_postgres = query.dialect == "postgres"

    if isinstance(target_node.parent, exp.Table):
        logger.debug("Applying Table reference replacement")
        _inline_udf_to_subquery_when_table_reference(target_node, replacement_expr, query)

    elif isinstance(target_node.parent, exp.Lateral) and query.return_columns:
        logger.debug("Applying Lateral table reference replacement")
        _inline_udf_to_lateral_subquery(target_node, replacement_expr, query)

    elif not (is_postgres and _inline_composite_udf_access(target_node, replacement_expr, query)):
        logger.debug("Applying Scalar call replacement")
        statement = target_node.root()
        if isinstance(replacement_expr, exp.Select):
            replacement_expr = _wrap_composite_return(replacement_expr, query)
        _replace_scalar_call(target_node, replacement_expr)

        if is_postgres and query.return_type is not None and not query.return_type.args.get("kind"):
            rewrite_anonymous_row_field_access(statement, query)


def _replace_set_returning_access(
    item: exp.Expr, select: exp.Select, body: exp.Select, query: UserDefinedFunctionQuery, fields: list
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
    name = query.name.split(".")[-1].lower()
    row_select = _build_row_select(body, query)
    source = _find_reusable_row_source(select, row_select, name)

    if source is None:
        taken = find_all_identifier_names(select.root())
        row_alias = build_alias(AliasKind.ROW, taken)
        row_select.set("expressions", [exp.alias_(row_select.expressions[0], row_alias)])
        alias = build_alias(AliasKind.TABLE, taken, name=name)
        ex.attach_derived_table(select, row_select, alias)
    else:
        alias = source.alias
        row_alias = source.this.expressions[0].alias

    accesses = [
        exp.column(row_alias, table=alias)
        if single
        else exp.Dot(
            this=exp.Paren(this=exp.column(row_alias, table=alias)),
            expression=exp.to_identifier(ex.build_field_name(names.index(field.name) + 1)),
        )
        for field in fields
    ]

    _replace_field_access(item, accesses, fields)


def _build_row_select(body: exp.Select, query: UserDefinedFunctionQuery) -> exp.Select:
    """
    Builds the select producing the row of a set-returning call, with its projection not yet aliased.

    Example:
        Given `get_pairs()` declared as `RETURNS TABLE(a INT, b TEXT)` with body
        `SELECT p.a, p.b FROM items p`
        ->
        SELECT ROW(p.a, p.b) FROM items AS p
    """
    if len(query.return_columns) == 1:
        row_select = body.copy()
        row_select.set("expressions", [row_select.expressions[0].unalias()])
        return row_select

    row_select = _wrap_composite_return(body, query)
    row = row_select.expressions[0]
    row_select.set("expressions", [row.this if isinstance(row, exp.Cast) else row])
    return row_select


def _build_unaliased_select(expr: exp.Select) -> exp.Select:
    """
    Copies a select with its projections unaliased, so two row selects compare equal whatever their ROW alias.

    Example: `SELECT ROW(p.a) AS _r FROM items AS p` -> `SELECT ROW(p.a) FROM items AS p`
    """
    unaliased = expr.copy()
    unaliased.set("expressions", [projection.unalias() for projection in unaliased.expressions])
    return unaliased


def _find_reusable_row_source(select: exp.Select, row_select: exp.Select, name: str) -> exp.Subquery | None:
    """
    Finds a derived table already attached to the select that reads the same call, so every field of one call
    reads the same row. Its alias is `name` or `name_<n>`, and its body matches `row_select` up to the ROW alias.

    Example:
        `SELECT (get_pairs()).a, (get_pairs()).b` -> the derived table `get_pairs` is found for the second access
    """
    pattern = re.compile(rf"{re.escape(name)}(_\d+)?")
    for source in ex.get_derived_sources(select):
        if pattern.fullmatch(source.alias) and isinstance(source.this, exp.Select):
            if _build_unaliased_select(source.this) == row_select:
                return source

    return None


def _get_outermost_paren(node: exp.Expr) -> exp.Expr:
    """
    Returns the outermost `Paren` wrapping a node, or the node itself if it is not parenthesised.

    Example:
        `((x))` where node is `x` -> `((x))`
    """
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    return node


def _find_field_access(call: exp.Expr) -> tuple[exp.Dot, exp.Expr] | None:
    """
    Finds the field access `.field` or `.*` applied to a call, and the (possibly parenthesised) access expression.
    Returns None if the call is not the operand of a field access.

    Example:
        `(get_pairs()).first_name` -> (Dot, Paren) where the Paren is the whole `((get_pairs()).first_name)` if wrapped
    """
    operand = call
    if isinstance(operand.parent, exp.Dot) and operand.arg_key == "expression":
        operand = operand.parent
    operand = _get_outermost_paren(operand)

    dot = operand.parent
    if not isinstance(dot, exp.Dot) or dot.this is not operand:
        return None
    if not isinstance(dot.expression, (exp.Identifier, exp.Star)):
        return None
    return dot, _get_outermost_paren(dot)


def _get_accessed_fields(dot: exp.Dot, item: exp.Expr, query: UserDefinedFunctionQuery) -> list[exp.Identifier]:
    """
    Returns the declared result fields read by a field access: the named field, or all fields for `.*`.
    The list is empty if there is nothing to inline (an unknown field, or `.*` outside of a select list or row).

    Example:
        `(get_pairs()).a` with `RETURNS TABLE(a INT, b TEXT)` -> [a]
        `SELECT (get_pairs()).*` -> [a, b]
    """
    fields = [column.this for column in query.return_columns]
    if isinstance(dot.expression, exp.Identifier):
        return [field for field in fields if field.name == dot.expression.name]

    host = item.parent
    if item.arg_key == "expressions" and (
        isinstance(host, (exp.Select, exp.Tuple)) or (host is not None and ex.is_row_function(host))
    ):
        return fields
    return []


def _is_set_returning_body(body: exp.Select, query: UserDefinedFunctionQuery) -> bool:
    """
    Determines whether a UDF body can produce zero or many rows, i.e. it is not a fixed list of literals.

    Example:
        `RETURNS TABLE(a INT) ... SELECT x FROM items` -> True
        `RETURNS TABLE(a INT) ... SELECT 1` -> False
    """
    returns = query.statement.find(exp.ReturnsProperty)
    returns_set = returns is not None and (isinstance(returns.this, exp.Schema) or returns.args.get("is_table"))
    if not (returns_set or body.find(exp.Where) is not None):
        return False

    if any(body.args.get(key) is not None for key in ("from_", "group", "having", "offset", "limit")):
        return True

    for projection in body.selects:
        value = projection.unalias().unnest()
        if isinstance(value, exp.Cast):
            value = value.this.unnest()
        if not isinstance(value, (exp.Literal, exp.Null)):
            return True

    return False


def _build_field_value(
    body: exp.Select, field: exp.Identifier, query: UserDefinedFunctionQuery
) -> exp.Dot | exp.Subquery:
    """
    Builds the expression that reads one declared field from a UDF body.

    Example:
        Given `get_pairs()` declared as `RETURNS TABLE(a TEXT, b TEXT)` with body `SELECT 'x', 'y'`:
        field `b` -> (SELECT 'y')
    """
    select = body.copy()
    index = [column.name for column in query.return_columns].index(field.name)
    projection, _ = get_expression_for_column(index, select)
    select.set("expressions", [projection])

    whole_row = select.expressions[0].unalias()
    if isinstance(whole_row, exp.Column) and not whole_row.table and select.args.get("from_") is None:
        # A bare column without a FROM is a whole-row argument, e.g. `SELECT $1` -> `(p).a`
        return exp.Dot(this=exp.Paren(this=whole_row.copy()), expression=field.copy())

    return select.subquery(copy=False)


def _replace_field_access(item: exp.Expr, values: t.Sequence[exp.Expr], fields: list[exp.Identifier]) -> None:
    """
    Replaces a field access with the values read from the UDF body: one value per accessed field,
    aliased with the field name when directly in a select list so the output column keeps its name.

    Example:
        `SELECT (get_pairs()).*` -> `SELECT (SELECT 'x') AS a, (SELECT 'y') AS b`
        `SELECT (get_pairs()).a` -> `SELECT (SELECT 'x') AS a`
    """
    host = item.parent
    if not host or item.index is None:
        return

    replacements: list[exp.Expr] = list(values)
    if isinstance(host, exp.Select):
        replacements = [exp.Alias(this=value, alias=field.copy()) for value, field in zip(values, fields)]

    if len(replacements) == 1:
        item.replace(replacements[0])
    else:
        host.set("expressions", host.expressions[: item.index] + replacements + host.expressions[item.index + 1 :])


def _inline_composite_udf_access(call: exp.Expr, body: exp.Expr, query: UserDefinedFunctionQuery) -> bool:
    """
    Inlines a field access on a UDF call (`(fn()).field` or `(fn()).*`) using the matching projections of the body.
    Returns True if the access was handled (or must be left untouched), False if the call is not a field access
    and should be replaced as a plain scalar call.

    Example:
        `(get_pairs()).first_name` becomes `(SELECT 'a'::text)` when `first_name`
        is the first declared result column and the body selects `'a'::text, 'b'::text`.
    """
    access = _find_field_access(call)
    if access is None:
        return False

    dot, item = access

    if not query.return_columns:
        return query.return_type is not None and query.return_type.sql().upper() == "RECORD"

    fields = _get_accessed_fields(dot, item, query)
    if not fields or not isinstance(body, exp.Select):
        return True

    if any(projection.is_star for projection in body.selects):
        body = body.copy()
        apply_qualify(body, query.dialect, query.object_mapping, validate_columns=False)

    if len(body.selects) != len(query.return_columns) or any(projection.is_star for projection in body.selects):
        return True

    if _is_set_returning_body(body, query):
        # One derived table producing a ROW per call, from which every field is read.
        select = dot.find_ancestor(exp.Select)
        if select is not None:
            _replace_set_returning_access(item, select, body, query, fields)
        return True

    values = [_build_field_value(body, field, query) for field in fields]
    _replace_field_access(item, values, fields)
    return True
