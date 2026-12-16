from __future__ import annotations

import logging
import typing as t

from sqlglot import exp
from sqlglot.optimizer import annotate_types, qualify
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import Scope, traverse_scope

from sqlleaf import exception, mappings, util

if t.TYPE_CHECKING:
    from sqlleaf.models.query.base_query import Query

logger = logging.getLogger("sqlleaf")


def qualify_and_annotate(
    expr: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, remove_added_aliases: bool = False
) -> None:
    qualify_temporary_tables_in_catalog(expr, object_mapping)
    stmt = _qualify(expr, dialect, object_mapping, db=object_mapping.get_current_schema(expr))

    # Rename the aliases automatically added by sqlglot
    if remove_added_aliases:
        if dialect == "mysql" and is_ctas_query(stmt):
            _align_ctas_columns(stmt, dialect, object_mapping)

        elif not isinstance(stmt.expression, exp.Values):
            named_columns = stmt.args["this"].expressions
            for i, ins in enumerate(named_columns):
                # Overwrite the aliases because sqlglot may have added incorrect ones
                if isinstance(ins, exp.ColumnDef):
                    ins = ins.this
                stmt.selects[i] = stmt.selects[i].as_(ins)

    annotate_types.annotate_types(stmt, dialect=dialect, schema=object_mapping)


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


def remove_temporary_catalog_from_schema(table: exp.Table, catalog: str) -> None:
    """
    T-SQL parses 'tempdb.#MyTable' with 'tempdb' in the schema slot. Remove it so the temporary catalog can be applied.
    """
    if table.name.startswith("#") and not table.catalog and table.text("db") == catalog:
        table.set("db", None)


def qualify_target_table(table: exp.Table, expr: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the target table of a CREATE with its temporary catalog, or the current catalog and schema.
    """
    remove_temporary_catalog_from_schema(table, object_mapping.get_current_catalog(table))
    qualify_target_schema(table, expr, object_mapping)
    if table.db and not table.catalog and (catalog := object_mapping.get_current_catalog(table)):
        table.set("catalog", exp.to_identifier(catalog))


def qualify_target_schema(table: exp.Table, expr: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the target of a CREATE with the current schema when it has none.
    """
    if not table.db and object_mapping.current_user_schema:
        table.set("db", exp.to_identifier(object_mapping.get_current_schema(expr)))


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
    fn_columns_map = object_mapping.dialect_config.SYSTEM_FUNCTIONS
    postgres = object_mapping.dialect == "postgres"
    resolvers = {}
    if postgres and statement.find(exp.Lateral, exp.Unnest):
        resolvers = {
            id(scope.expression): Resolver(scope, object_mapping)
            for scope in traverse_scope(statement)
            if scope.is_udtf
        }

    for source in statement.find_all(exp.Table, exp.Lateral, exp.Unnest):
        if not isinstance(source, exp.Table) and (not postgres or id(source) not in resolvers):
            continue
        function = source if isinstance(source, exp.Unnest) else source.this
        if postgres and isinstance(function, exp.Dot) and isinstance(function.expression, exp.Anonymous):
            function = function.expression

        if isinstance(function, exp.JSONTable):
            # The output columns of JSON_TABLE are defined by its COLUMNS clause
            function_name = "json_table"
            columns = [exp.to_identifier(col.name) for col in function.find_all(exp.JSONColumnDef)]
        elif isinstance(function, exp.Anonymous):
            function_name = function.name
            columns = [exp.to_identifier(c) for c in fn_columns_map.get(function_name.lower(), [])]
        elif postgres and isinstance(function, (exp.GenerateSeries, exp.Unnest)):
            function_name = function.sql_name().lower()
            columns = []
        else:
            continue

        alias = source.args.get("alias")
        name = alias.this if alias and alias.this else exp.to_identifier(function_name)
        if postgres:
            resolver = resolvers.get(id(source))
            if isinstance(function, exp.Unnest) and (not resolver or not _selects_source_star(resolver.scope.parent, name.name)):
                continue
            if isinstance(source, exp.Lateral) and function_name.lower() in _POPULATE_RECORD_FUNCTIONS:
                # SQLGlot treats an unqualified whole row inside LATERAL as an unresolved column.
                for expr in function.walk(prune=lambda node: isinstance(node, exp.Query)):
                    if _find_whole_row_source(expr, resolver) is not None:
                        expr.replace(exp.Column(this=exp.Star(), table=expr.this.copy()))
            if not columns:
                columns = _get_postgres_function_columns(source, function, name, resolver, object_mapping)
            if columns and isinstance(function, exp.Unnest) and function.args.get("offset") is True:
                function.set("offset", exp.to_identifier("ordinality"))
            elif columns and source.args.get("ordinality"):
                columns.append(exp.to_identifier("ordinality"))

        if not columns:
            continue
        if not alias:
            source.set("alias", exp.TableAlias(this=name.copy(), columns=columns))
        elif len(alias.columns) < len(columns) and (postgres or not alias.columns):
            alias.set("columns", [c.copy() for c in alias.columns] + columns[len(alias.columns):])


_POPULATE_RECORD_FUNCTIONS = {"json_populate_record", "jsonb_populate_record", "json_populate_recordset", "jsonb_populate_recordset"}


def _selects_source_star(scope: Scope | None, name: str) -> bool:
    """Check whether a source needs star expansion, e.g. `SELECT f.*` or `SELECT *`.

    Example:
        `SELECT f.* FROM items f` needs expansion for source `f`.
    """
    return scope is not None and isinstance(scope.expression, exp.Select) and any(
        isinstance(projection, exp.Star)
        or isinstance(projection, exp.Column) and projection.is_star and projection.table == name
        for projection in scope.expression.selects
    )


def _get_postgres_function_columns(
    source: exp.Expr,
    function: exp.Func,
    alias: exp.Identifier,
    resolver: Resolver | None,
    mapping: mappings.ObjectMapping,
) -> list[exp.Identifier]:
    """Get output names, e.g. `get_users() f` returns the fields of `users`.

    Example:
        `generate_series(1, 2) AS f` produces the output name `f`.
    """
    if isinstance(function, exp.GenerateSeries):
        return [alias.copy()]
    if isinstance(function, exp.Unnest):
        columns = []
        scalar_name = alias if len(function.expressions) == 1 else exp.to_identifier("unnest")
        for argument in function.expressions:
            element_columns = _get_unnest_columns(argument, scalar_name, resolver, mapping)
            if not element_columns:
                return []
            columns.extend(element_columns)
        return columns

    call = function
    if isinstance(source, exp.Table) and source.db:
        call = exp.Dot(this=source.args["db"].copy(), expression=function.copy()).expression
    try:
        udf = mapping.lookup_udf_call(call)
    except exception.MappingError:
        return []
    if udf:
        if udf.return_columns:
            return [column.this.copy() for column in udf.return_columns]
        return _get_type_columns(udf.return_type, alias, mapping)

    if function.name.lower() in _POPULATE_RECORD_FUNCTIONS and function.expressions:
        argument = function.expressions[0].unnest()
        data_type = argument.to if isinstance(argument, exp.Cast) else argument.type
        if not isinstance(data_type, exp.DataType) or data_type.this != exp.DType.USERDEFINED:
            return []
        return _get_type_columns(data_type, alias, mapping)
    return []


def _get_type_columns(
    data_type: exp.DataType | None, scalar_name: exp.Identifier, mapping: mappings.ObjectMapping
) -> list[exp.Identifier]:
    """Get a composite's fields or the supplied name for a known scalar, e.g. `INT` gives `[f]`.

    Example:
        The type `INT` with scalar name `f` yields the output name `f`.
    """
    if not isinstance(data_type, exp.DataType) or data_type.this in (exp.DType.UNKNOWN, exp.DType.STRUCT):
        return []
    if data_type.this == exp.DType.USERDEFINED:
        table = exp.to_table(data_type.sql(dialect="postgres"), dialect="postgres")
        query = mapping.lookup_type_query(table, raise_on_missing=False) or mapping.lookup_table_query(
            table, raise_on_missing=False
        )
        return [column.this.copy() for column in query.get_column_defs()] if query else []
    return [scalar_name.copy()]


def _get_unnest_columns(
    argument: exp.Expr, alias: exp.Identifier, resolver: Resolver | None, mapping: mappings.ObjectMapping
) -> list[exp.Identifier]:
    """Resolve `unnest(ARRAY[p])` using p's row type, or use the array element type.

    Example:
        `unnest(ARRAY[p])` yields the columns of table alias `p`.
    """
    argument = argument.unnest()
    if isinstance(argument, exp.Array) and argument.expressions:
        first = argument.expressions[0].unnest()
        if resolver is not None and isinstance(first, exp.Column) and first.is_star:
            row_source = resolver.scope.lateral_sources.get(first.table)
        else:
            row_source = _find_whole_row_source(first, resolver)
        if isinstance(row_source, exp.Table) and isinstance(row_source.this, exp.Identifier):
            query = mapping.lookup_table_query(row_source, raise_on_missing=False)
            if query:
                return [column.this.copy() for column in query.get_column_defs()]
            return [exp.to_identifier(name) for name in mapping.column_names(row_source)]
        if first.type and first.type.is_type(exp.DType.USERDEFINED):
            return _get_type_columns(first.type, alias, mapping)
    data_type = argument.to if isinstance(argument, exp.Cast) else argument.type
    if not isinstance(data_type, exp.DataType) or data_type.this != exp.DType.ARRAY or not data_type.expressions:
        return []
    element = data_type.expressions[0]
    while isinstance(element, exp.DataType) and element.this == exp.DType.ARRAY and element.expressions:
        element = element.expressions[0]
    return _get_type_columns(element, alias, mapping)


def _find_whole_row_source(expression: exp.Expr, resolver: Resolver | None) -> exp.Table | None:
    """Find p's table in a function argument like `to_jsonb(p)` if no column shadows p.

    Example:
        The unqualified argument `p` in `to_jsonb(p)` identifies table alias `p` when unshadowed.
    """
    if resolver is None or not isinstance(expression, exp.Column) or expression.table:
        return None
    source = resolver.scope.lateral_sources.get(expression.name)
    if not isinstance(source, exp.Table) or not isinstance(source.this, exp.Identifier):
        return None
    if expression.name not in resolver.all_columns and not resolver.has_unknown_sources:
        return source
    return None


def qualify_temporary_tables_in_catalog(
    statement: exp.Expr, object_mapping: mappings.ObjectMapping, qualify_schema: bool = False
) -> None:
    """
    Temporary tables (prefixed with '#') live in the temporary catalog, so they are qualified with it.
    Optionally, they are also given the current user schema if they have none.
    """
    for table in statement.find_all(exp.Table):
        if table.name.startswith("#") and not table.catalog:
            catalog = object_mapping.get_current_catalog(table)
            remove_temporary_catalog_from_schema(table, catalog)
            table.set("catalog", exp.to_identifier(catalog))
            if qualify_schema and not table.db:
                table.set("db", exp.to_identifier(object_mapping.current_user_schema))


def qualify_sequence_names(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the sequence name passed to a sequence function (e.g. nextval('my_seq')) with its schema, so that it
    can be looked up by its full name. A temporary sequence takes precedence over a permanent one, as in Postgres.
    """
    for node in list(statement.find_all(exp.Anonymous)):
        schema, function = util.get_udf_name(node)
        if schema or function not in object_mapping.dialect_config.SEQUENCE_FUNCTIONS:
            continue

        args = node.expressions
        if not args or not args[0].is_string or "." in args[0].name:
            continue

        seq_name = args[0].name
        temporary_schema = object_mapping.temporary_schema
        if temporary_schema and object_mapping.lookup_sequence_query(
            table=exp.table_(seq_name, db=temporary_schema), raise_on_missing=False
        ):
            schema = temporary_schema
        elif object_mapping.lookup_sequence_query(
            table=exp.table_(seq_name, db=object_mapping.current_user_schema), raise_on_missing=False
        ):
            schema = object_mapping.current_user_schema

        args[0].replace(exp.Literal.string(f"{schema}.{seq_name}"))


def _qualify_tables_in_schemas(statement: exp.Expr, schemas: list[str], object_mapping: mappings.ObjectMapping) -> None:
    """
    The dialect searches the given schemas, in order, before the user schema, so an unqualified table that exists
    in one of those schemas resolves to it.
    """
    cte_names = {cte.alias for cte in statement.find_all(exp.CTE)}
    for table in statement.find_all(exp.Table):
        for schema in schemas:
            if table.db or not table.name or table.name in cte_names:
                break

            if object_mapping.lookup_table_query(table=exp.table_(table.name, db=schema), raise_on_missing=False):
                table.set("db", exp.to_identifier(schema))


def qualify_next_value_for_sequences(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Convert the sequence in 'NEXT VALUE FOR seq' from a column into a table, so that qualify() does not
    try to resolve it as a column of a table.
    """
    for node in list(statement.find_all(exp.NextValueFor)):
        if not isinstance(node.this, exp.Column):
            continue

        column = node.this
        db = column.table or object_mapping.current_user_schema
        node.set("this", exp.table_(column.name, db=db, catalog=column.db or None))


def apply_qualify(
    statement: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, validate_columns: bool
) -> None:
    """
    Run sqlglot's qualify() function against the statement for schema validation and naming/aliasing population.
    """
    dc = object_mapping.dialect_config
    logger.debug(
        f"Qualifying statement using: TEMPORARY_CATALOG={dc.DEFAULT_TEMPORARY_CATALOG} TEMPORARY_SCHEMA={dc.DEFAULT_TEMPORARY_SCHEMA} SYSTEM_SCHEMA={dc.DEFAULT_SYSTEM_SCHEMA}"
    )
    if dc.DEFAULT_TEMPORARY_CATALOG:
        qualify_temporary_tables_in_catalog(statement, object_mapping, qualify_schema=True)
    _qualify_tables_in_schemas(
        statement, [s for s in (dc.DEFAULT_TEMPORARY_SCHEMA, dc.DEFAULT_SYSTEM_SCHEMA) if s], object_mapping
    )

    _qualify(statement, dialect, object_mapping, db=object_mapping.current_user_schema, validate_columns=validate_columns)


def _qualify(
    expr: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, db: str, validate_columns: bool = False
) -> exp.Expr:
    functions = []
    if dialect == "postgres":
        # A table-shaped UDF can be looked up as a regular table before SQLGlot reads
        # its output aliases. A LATERAL function exposes those names directly instead.
        for table in list(expr.find_all(exp.Table)):
            if (
                isinstance(table.this, exp.Anonymous)
                and table.alias_column_names
                and object_mapping.lookup_udf_query(table, raise_on_missing=False)
            ):
                lateral = exp.Lateral(this=table.this, alias=table.args["alias"].copy())
                table.replace(lateral)
                functions.append((table, lateral))

    try:
        return qualify.qualify(
            expr,
            db=db,
            catalog=object_mapping.current_catalog,
            schema=object_mapping,
            dialect=dialect,
            isolate_tables=False,
            validate_qualify_columns=validate_columns,
            quote_identifiers=False,
        )
    finally:
        for table, lateral in reversed(functions):
            lateral.replace(table)
            table.set("this", lateral.this)
