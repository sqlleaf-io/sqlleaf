from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import traverse_scope

from sqlleaf import exception, mappings
from sqlleaf.processors.typing.type_annotator import CompositeTypeAnnotator
from sqlleaf.processors.typing.type_resolver import lookup_composite_fields
from sqlleaf.util.expression import is_named_table
from sqlleaf.util.log import transformation


@transformation
def qualify_function_columns(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Look for table functions used in FROM whose names are known
    and ensure they have a TableAlias with the correct default column list.

    This enables sqlglot.qualify() to expand '*' based on alias columns without
    rewriting the select list ourselves.

    For example,
        SELECT * FROM JSON_EACH_TEXT()
    ->
        SELECT * FROM JSON_EACH_TEXT() AS JSON_EACH_TEXT(key, value)
    """
    config = object_mapping.dialect_config
    # Composite-type resolvers and an annotator are only needed for LATERAL/UNNEST sources on dialects with composite types
    resolvers = {}
    annotator = None
    if config.SUPPORTS_COMPOSITE_TYPES and statement.find(exp.Lateral, exp.Unnest):
        # Map each table-function scope (keyed by its expression id) to a resolver that can read its output columns
        resolvers = {
            id(scope.expression): Resolver(scope, object_mapping)
            for scope in traverse_scope(statement)
            if scope.is_udtf
        }
        annotator = CompositeTypeAnnotator(statement, object_mapping)

    for source in statement.find_all(exp.Table, exp.Lateral, exp.Unnest):
        # Skip LATERAL/UNNEST sources that have no table-function resolver; only tables and resolved UDTFs are handled
        if not isinstance(source, exp.Table) and id(source) not in resolvers:
            continue
        # Find the function call behind the source, including a single unnest inside ROWS FROM
        function = source if isinstance(source, exp.Unnest) else source.this or _get_single_rows_from_unnest(source)
        # Unwrap a composite field access such as `(f()).field` to the function it calls
        if (
            config.SUPPORTS_COMPOSITE_TYPES
            and isinstance(function, exp.Dot)
            and isinstance(function.expression, exp.Anonymous)
        ):
            function = function.expression

        # Only known function kinds (JSON_TABLE, generate_series, unnest, user functions) get default column aliases
        function_name = _get_function_name_for_source(function)
        if function_name is None:
            continue

        # Reuse the alias name the query already gave the source, otherwise name it after the function
        alias = source.args.get("alias")
        alias_name = alias.this if alias and alias.this else exp.to_identifier(function_name)
        columns = _resolve_columns_for_alias(
            alias_name, source, function, resolvers.get(id(source)), annotator, object_mapping
        )
        if not columns:
            continue

        # Add an alias carrying the default column list
        if not alias:
            source.set("alias", exp.TableAlias(this=alias_name.copy(), columns=columns))

        # With a partial alias column list, append the missing default columns (composite types, or an empty list only)
        elif len(alias.columns) < len(columns) and (config.SUPPORTS_COMPOSITE_TYPES or not alias.columns):
            alias.set("columns", [c.copy() for c in alias.columns] + columns[len(alias.columns) :])


def _get_function_name_for_source(function: exp.Expr) -> str | None:
    """Get the name given to a function used as a source, or None if it is not a known function kind.

    Example:
        `GENERATE_SERIES(1, 2)` is named `generate_series`, and `get_users()` is named `get_users`.
    """
    if isinstance(function, exp.JSONTable):
        return "json_table"
    if isinstance(function, exp.Anonymous):
        return function.name
    if isinstance(function, (exp.GenerateSeries, exp.Unnest)):
        return function.sql_name().lower()
    return None


def _get_single_rows_from_unnest(source: exp.Expr) -> exp.Unnest | None:
    """Get the only function of a `ROWS FROM` source when it is an unnest, or None otherwise.

    Example:
        `ROWS FROM (unnest(ARRAY[1])) AS p` yields the unnest, while `ROWS FROM (f(), g())` yields None.
    """
    rows_from = source.args.get("rows_from") or []
    if len(rows_from) == 1 and isinstance(rows_from[0], exp.Unnest):
        return rows_from[0]
    return None


def _get_builtin_function_columns(function: exp.Expr, mapping: mappings.ObjectMapping) -> list[exp.Identifier]:
    """Get the alias columns of a JSON_TABLE or a known system function, or an empty list otherwise.

    Example:
        `JSON_EACH_TEXT()` yields the columns `key` and `value`.
    """
    if isinstance(function, exp.JSONTable):
        # The output columns of JSON_TABLE are defined by its COLUMNS clause
        return [exp.to_identifier(col.name) for col in function.find_all(exp.JSONColumnDef)]
    if isinstance(function, exp.Anonymous):
        return [exp.to_identifier(c) for c in mapping.dialect_config.SYSTEM_FUNCTIONS.get(function.name.lower(), [])]
    return []


def _resolve_columns_for_alias(
    alias: exp.Identifier,
    source: exp.Expr,
    function: exp.Expr,
    resolver: Resolver | None,
    annotator: CompositeTypeAnnotator | None,
    mapping: mappings.ObjectMapping,
) -> list[exp.Identifier]:
    """Resolve the alias columns of a function source, or an empty list if it has none or must be skipped.

    Known system functions are resolved for every dialect. Dialects with composite types also resolve the columns by type.

    Example:
        `LATERAL jsonb_populate_record(NULL::t, to_jsonb(p))` expands `p` to `p.*`, then yields the columns of `t`.
    """
    columns = _get_builtin_function_columns(function, mapping)
    if not mapping.dialect_config.SUPPORTS_COMPOSITE_TYPES:
        return columns

    select = source.find_ancestor(exp.Select)
    reads_fields = _selects_source_columns(select, alias.name)
    reads_row = _selects_whole_row(select, alias.name)

    if isinstance(function, exp.Unnest) and not (reads_fields or reads_row):
        return []

    is_populate_record = (
        isinstance(function, exp.Anonymous)
        and function.name.lower() in mapping.dialect_config.POPULATE_RECORD_FUNCTIONS
    )
    if isinstance(source, exp.Lateral) and is_populate_record:
        _rewrite_lateral_whole_row_arguments(function, resolver)

    columns = columns or _get_function_output_columns(source, function, alias, resolver, annotator, mapping)
    if isinstance(function, exp.Unnest) and not reads_fields and [c.name for c in columns] == [alias.name]:
        # A bare reference to a scalar element is the element's value, which sqlglot resolves itself
        return []

    # Since 'WITH OFFSET' has no name of its own, it is named `ordinality` to match the column Postgres exposes for 'WITH ORDINALITY'
    # Other sources with 'WITH ORDINALITY' get that column appended, since their alias column list would otherwise omit it
    if columns and isinstance(function, exp.Unnest) and function.args.get("offset") is True:
        function.set("offset", exp.to_identifier("ordinality"))
    elif columns and source.args.get("ordinality"):
        columns.append(exp.to_identifier("ordinality"))

    return columns


def _selects_source_columns(select: exp.Expr | None, name: str) -> bool:
    """Check whether a select reads fields of a source, e.g. `SELECT f.a`, `SELECT (f).*` or `SELECT *`.

    A reference named like the source, e.g. `SELECT f.f FROM unnest(...) AS f`, reads a scalar's value, not a field.

    Example:
        `SELECT f.a FROM items f` reads field `a` of source `f`.
    """
    return isinstance(select, exp.Select) and any(
        column.table == name and column.name != name for column in select.find_all(exp.Column)
    )


def _selects_whole_row(select: exp.Expr | None, name: str) -> bool:
    """Check whether a select reads a source as one value by its bare name, e.g. `SELECT p`.

    Example:
        `SELECT p FROM unnest(ARRAY[ROW(1)::t]) AS p` reads the whole row of source `p`.
    """
    return isinstance(select, exp.Select) and any(
        not column.table and column.name == name for column in select.find_all(exp.Column)
    )


def _get_function_output_columns(
    source: exp.Expr,
    function: exp.Expr | exp.Unnest | exp.Anonymous,
    alias: exp.Identifier,
    resolver: Resolver | None,
    annotator: CompositeTypeAnnotator | None,
    mapping: mappings.ObjectMapping,
) -> list[exp.Identifier]:
    """Get output names, e.g. `get_users() f` returns the fields of `users`.

    Example:
        `generate_series(1, 2) AS f` produces the output name `f`.
    """
    # A generated series yields a single output column named after its alias
    if isinstance(function, exp.GenerateSeries):
        return [alias.copy()]

    if isinstance(function, exp.Unnest):
        columns = []
        # A single argument names its scalar column with the alias; several arguments fall back to `unnest`
        scalar_name = alias if len(function.expressions) == 1 else exp.to_identifier("unnest")
        # Every argument must resolve, otherwise the whole UNNEST has no known columns
        for argument in function.expressions:
            element_columns = _get_unnest_columns(argument, scalar_name, resolver, annotator, mapping)
            if not element_columns:
                return []
            columns.extend(element_columns)
        return columns

    # Start from a copy of the call; a schema-qualified source wraps it in a Dot and keeps only the call side
    call = function
    if isinstance(source, exp.Table) and source.db:
        call = exp.Dot(this=source.args["db"].copy(), expression=function.copy()).expression

    # Look up a user-defined function matching this call; a failed lookup means no known columns
    try:
        # TODO: code smell - should we crash?
        udf = mapping.lookup_udf_call(call)
    except exception.MappingError:
        return []

    # A UDF declared with OUT or RETURNS TABLE columns gives those; otherwise its return type decides
    if udf:
        if udf.return_columns:
            return _get_column_identifiers(udf.return_columns)
        return _get_alias_types(udf.return_type, alias, mapping)

    # populate_record-style functions take their output columns from the declared type of their first argument
    if function.name.lower() in mapping.dialect_config.POPULATE_RECORD_FUNCTIONS and function.expressions:
        argument = function.expressions[0].unnest()
        data_type = annotator.type_of(argument) if annotator else _get_declared_type(argument)

        if not isinstance(data_type, exp.DataType) or data_type.this != exp.DType.USERDEFINED:
            return []
        return _get_alias_types(data_type, alias, mapping)

    return []


def _get_column_identifiers(column_defs: list[exp.ColumnDef]) -> list[exp.Identifier]:
    """Copy the names of column definitions as identifiers.

    Example:
        The column definitions `x INT, y TEXT` yield the identifiers `x` and `y`.
    """
    return [column.this.copy() for column in column_defs]


def _get_alias_types(
    data_type: exp.DataType | None, alias: exp.Identifier, mapping: mappings.ObjectMapping
) -> list[exp.Identifier]:
    """Get a composite's fields or the supplied name for an alias.

    Example:
        In `SELECT * FROM unnest(nums) AS f` where `nums` is `INT[]`, the element type `INT` is a scalar,
        so the alias `f` names the output column and the result is `[f]`.
    """
    if not isinstance(data_type, exp.DataType) or data_type.this in (exp.DType.UNKNOWN, exp.DType.STRUCT):
        return []
    if data_type.this == exp.DType.USERDEFINED:
        return _get_column_identifiers(lookup_composite_fields(data_type, mapping) or [])
    return [alias.copy()]


def _get_unnest_columns(
    argument: exp.Expr,
    alias: exp.Identifier,
    resolver: Resolver | None,
    annotator: CompositeTypeAnnotator | None,
    mapping: mappings.ObjectMapping,
) -> list[exp.Identifier]:
    """Resolve `unnest(ARRAY[p])` using p's row type, or use the array element type.

    Example:
        `unnest(ARRAY[p])` yields the columns of table alias `p`.
    """
    argument = argument.unnest()

    # For an array literal, its first element decides the columns: a row reference yields the row's columns
    if isinstance(argument, exp.Array) and argument.expressions:
        first = argument.expressions[0].unnest()

        # `p.*` inside the array reads the lateral source's columns directly; otherwise find the whole-row source
        if resolver is not None and isinstance(first, exp.Column) and first.is_star:
            row_source = resolver.scope.lateral_sources.get(first.table)
        else:
            row_source = _find_whole_row_source(first, resolver)

        # A real table behind the row gives its column names
        if is_named_table(row_source):
            return [exp.to_identifier(name) for name in mapping.column_names(row_source)]

        # Otherwise a composite-typed element gives its fields
        first_type = annotator.type_of(first) if annotator else first.type
        if first_type and first_type.this == exp.DType.USERDEFINED:
            return _get_alias_types(first_type, alias, mapping)

    # Fall back to the argument's array type, since its element type names the columns
    data_type = annotator.type_of(argument) if annotator else argument.type
    if not isinstance(data_type, exp.DataType) or data_type.this != exp.DType.ARRAY or not data_type.expressions:
        return []

    # Take the array's element type; nested arrays are unwrapped to the innermost element type
    element = data_type.expressions[0]
    while isinstance(element, exp.DataType) and element.this == exp.DType.ARRAY and element.expressions:
        element = element.expressions[0]

    return _get_alias_types(element, alias, mapping)


def _rewrite_lateral_whole_row_arguments(function: exp.Expr, resolver: Resolver | None) -> None:
    """Expand a bare row alias inside a LATERAL function to its star, so that its columns can be resolved.

    sqlglot treats an unqualified whole row inside LATERAL as an unresolved column.

    Example:
        `LATERAL jsonb_populate_record(NULL::t, to_jsonb(p))` rewrites the argument `p` to `p.*`.
    """
    for expr in function.walk(prune=lambda node: isinstance(node, exp.Query)):
        if _find_whole_row_source(expr, resolver) is not None:
            expr.replace(exp.Column(this=exp.Star(), table=expr.this.copy()))


def _find_whole_row_source(expression: exp.Expr, resolver: Resolver | None) -> exp.Table | None:
    """Find p's table in a function argument like `to_jsonb(p)` if no column shadows p.

    Example:
        The unqualified argument `p` in `to_jsonb(p)` identifies table alias `p` when unshadowed.
    """
    if resolver is None or not isinstance(expression, exp.Column) or expression.table:
        return None

    source = resolver.scope.lateral_sources.get(expression.name)
    if not is_named_table(source):
        return None

    if expression.name not in resolver.all_columns and not resolver.has_unknown_sources:
        return source

    return None


def _get_declared_type(expr: exp.Expr) -> exp.DataType | None:
    """Return a cast's target type, or the expression's annotated type otherwise.

    Example:
        `CAST(x AS pair)` gives `pair`, while a column annotated as `INT` gives `INT`.
    """
    return expr.to if isinstance(expr, exp.Cast) else expr.type
