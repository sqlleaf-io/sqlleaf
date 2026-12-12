from __future__ import annotations

import logging
import typing as t

from sqlglot import exp
from sqlglot.dialects.dialect import Dialect
from sqlglot.optimizer import annotate_types, qualify
from sqlglot.optimizer.scope import Scope, ScopeType, traverse_scope

from sqlleaf import exception, mappings, util
from sqlleaf.dialects.config import get_dialect_config

if t.TYPE_CHECKING:
    from sqlleaf.models.query.base_query import Query

"""
Functions for expanding stars in expressions, such as 'SELECT *', 'RETURNING *', and for
fully qualifying objects (i.e. setting their catalog, database, and schema name).

These functions extend sqlglot's own star expansion functions, which handle only top-level
projections in SELECTs, to provide additional functionality and transformations, such as a
star inside functions/casts, outer subqueries, and others.
"""

logger = logging.getLogger("sqlleaf")

POSTGRES_DIALECTS = ("postgres", "plpgsql")


def qualify_and_annotate(
    expr: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, remove_added_aliases: bool = False
) -> None:
    from sqlleaf.processors.transformer.expressions.functional_notation import rewrite_dot_function_columns

    qualify_temporary_tables_in_catalog(expr, object_mapping)
    rewrite_dot_function_columns(expr, dialect, object_mapping)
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


def expand_set_subquery_stars(query: Query, subquery: exp.Select) -> None:
    """
    Expand a qualified star in the SELECT of a SET subquery.

    Examples:
        UPDATE x SET (a, b) = (SELECT t.* FROM t)
        ->
        UPDATE x SET (a, b) = (SELECT name, number FROM t)
    """
    from_clause = subquery.args.get("from_")
    if not from_clause or not isinstance(from_clause.this, exp.Table):
        return

    from_table = from_clause.this
    table_query = query.object_mapping.lookup_table_query(table=from_table, raise_on_missing=False)
    if table_query is None:
        return

    column_names = [col_def.name for col_def in table_query.get_column_defs()]
    expanded = []
    for select in subquery.expressions:
        if isinstance(select, exp.Column) and select.is_star and select.table == from_table.alias_or_name:
            expanded.extend(exp.column(name, table=select.table) for name in column_names)
        else:
            expanded.append(select)
    subquery.set("expressions", expanded)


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


def qualify_function_columns(statement: exp.Expr, dialect: str) -> None:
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
    fn_columns_map: dict[str, list[str]] = get_dialect_config(dialect).SYSTEM_FUNCTIONS

    for tbl in statement.find_all(exp.Table):
        this_expr = tbl.this

        if isinstance(this_expr, exp.JSONTable):
            # The output columns of JSON_TABLE are defined by its COLUMNS clause
            function_name = "json_table"
            cols = [col.name for col in this_expr.find_all(exp.JSONColumnDef)]
        elif isinstance(this_expr, exp.Anonymous):
            function_name = str(this_expr.this).lower()
            cols = fn_columns_map.get(function_name)
        else:
            continue

        if not cols:
            continue

        # Ensure there is a TableAlias with the correct column list
        alias: exp.TableAlias | None = tbl.args.get("alias")
        if alias is None:
            tbl.set(
                "alias",
                exp.TableAlias(
                    this=exp.to_identifier(function_name),
                    columns=[exp.to_identifier(c) for c in cols],
                ),
            )
        elif not alias.columns:
            alias.set("columns", [exp.to_identifier(c) for c in cols])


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


def expand_natural_joins(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Rewrite each NATURAL JOIN between tables as a USING join over the user-visible columns common to both sides.
    Otherwise qualify() includes the system columns (e.g. ctid, xmin) in the join condition, which Postgres rejects.

    Example:
        SELECT * FROM users u NATURAL JOIN users t
    is rewritten to
        SELECT * FROM users u JOIN users t USING (first_name, last_name)
    """
    cte_names = {cte.alias for cte in statement.find_all(exp.CTE)}
    for select in statement.find_all(exp.Select):
        left_tables = [select.args["from_"].this] if select.args.get("from_") else []
        for join in select.args.get("joins") or []:
            right_tables = [join.this]
            if join.method == "NATURAL":
                right_names = set(_visible_column_names(right_tables, cte_names, object_mapping))
                common = [name for name in _visible_column_names(left_tables, cte_names, object_mapping) if name in right_names]
                if common:
                    join.set("method", None)
                    join.set("using", [exp.to_identifier(name) for name in common])
            left_tables.extend(right_tables)


def _visible_column_names(
    tables: list[exp.Expr], cte_names: set[str], object_mapping: mappings.ObjectMapping
) -> list[str]:
    """
    The user-visible column names of the tables, in order, or no names if any of them is not a known table.
    A CTE shadows a base table of the same name, so such a table is not known.
    """
    names: list[str] = []
    for table in tables:
        if not isinstance(table, exp.Table) or table.name in cte_names:
            return []
        table_query = object_mapping.lookup_table_query(table=table, raise_on_missing=False)
        if table_query is None:
            return []
        for col_def in table_query.get_column_defs():
            if col_def.name not in names:
                names.append(col_def.name)
    return names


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

    if validate_columns:
        validate_pseudocolumn_sources(statement, dialect, object_mapping)

    expand_natural_joins(statement, object_mapping)
    _qualify(statement, dialect, object_mapping, db=object_mapping.current_user_schema, validate_columns=validate_columns)


def is_udf(name: str, object_mapping: mappings.ObjectMapping, db: str | None = None) -> bool:
    return bool(object_mapping.lookup_udf_query(table=exp.table_(name, db=db), raise_on_missing=False))


def expand_star_of_subquery_row(statement: exp.Expr, dialect: str) -> None:
    """
    Expand the star applied to the row returned by a subquery [(<subquery>).*] into one field access per column of the
    subquery. This must run once the stars inside the subquery have been expanded.

    Example:
        `SELECT (SELECT a, b FROM t LIMIT 1).*` -> `SELECT (SELECT a, b FROM t LIMIT 1).a, (SELECT a, b FROM t LIMIT 1).b`
    """
    if dialect not in POSTGRES_DIALECTS:
        return

    for dot in list(statement.find_all(exp.Dot)):
        if not isinstance(dot.expression, exp.Star) or not isinstance(base := dot.this.unnest(), exp.Query):
            continue
        names = [select.alias_or_name for select in base.selects]
        if not names or not all(names) or any(select.is_star for select in base.selects):
            continue

        position = dot.parent if isinstance(dot.parent, exp.Alias) else dot
        container = position.parent
        if not isinstance(container, exp.Select):
            continue

        expanded = []
        for name in names:
            field = dot.copy()
            field.set("expression", exp.to_identifier(name))
            expanded.append(exp.alias_(field, name))

        selects = container.expressions
        index = next(i for i, select in enumerate(selects) if select is position)
        container.set("expressions", selects[:index] + expanded + selects[index + 1 :])


def narrow_subquery_field_access(statement: exp.Expr, dialect: str) -> None:
    """
    Rewrite a field access of a subquery [(<subquery>).<field>] into a subquery that selects only that field.
    Postgres rejects a scalar subquery that returns more than one column.

    Example:
        `SELECT (SELECT a, b FROM t LIMIT 1).a` -> `SELECT (SELECT a FROM t LIMIT 1)`
    """
    for dot in list(statement.find_all(exp.Dot)):
        subquery = dot.this if isinstance(dot.this, exp.Subquery) else dot.this.unnest()
        if not isinstance(subquery, exp.Subquery) or not isinstance(dot.expression, exp.Identifier):
            continue

        base = subquery.unnest()
        if not isinstance(base, exp.Select):
            continue

        selected = next((select for select in base.selects if select.alias_or_name == dot.expression.name), None)
        if selected is None:
            continue

        narrowed = subquery.copy()
        narrowed.unnest().set("expressions", [selected.copy()])
        dot.replace(narrowed)


def expand_whole_row_references(
    statement: exp.Expr, tables: dict[str, exp.Table], object_mapping: mappings.ObjectMapping
) -> None:
    """
    Expand a whole-row reference of a table, passed to a function that is not a UDF or cast, into the ROW of its columns.

    Examples:
        `row_to_json(u.*)`, `row_to_json(u)`, `count(u.*)`  -> `row_to_json(ROW(u.a, u.b))`, `count(ROW(u.a, u.b))`
        `(u.*)::text`                                      -> `CAST(ROW(u.a, u.b) AS TEXT)`

    A row whose field is accessed is cast to the type of the table, so that the field access can be resolved later:
        `((array_agg(u.*))[1]).a`                          -> `((array_agg(CAST(ROW(u.a, u.b) AS users)))[1]).a`
    """
    for node in list(statement.find_all(exp.Column, exp.TableColumn)):
        alias = _get_whole_row_table_alias(node, tables, object_mapping)
        table = tables.get(alias) if alias else None
        if table is None:
            continue
        table_query = object_mapping.lookup_table_query(table=table, raise_on_missing=False)
        if table_query is None:
            continue

        names = [col_def.name for col_def in table_query.get_column_defs()]
        if not names:
            continue
        if isinstance(node, exp.Column) and not node.is_star and _is_column_in_scope(node.name, tables, object_mapping):
            continue

        row: exp.Expr = exp.Anonymous(this="ROW", expressions=[exp.column(name, table=alias) for name in names])
        if _is_row_field_accessed(node):
            # An anonymous ROW has no field names, so give it the composite type of the table to resolve the field access
            row = exp.Cast(
                this=row, to=exp.DataType(this=exp.DataType.Type.USERDEFINED, kind=exp.to_identifier(table.name))
            )
        _outermost_paren(node).replace(row)


def _is_row_field_accessed(node: exp.Expr) -> bool:
    """
    Whether a field of the row is accessed [(<expr>).<field>] by an expression that the row is part of. The search stops at
    a function that is not known, as it may return a different row, and at the query that the row is selected in.

    Examples:
        `(u.*).a`, `((array_agg(u.*))[1]).a`, `(unnest(array_agg(u.*))).*` -> True
        `row_to_json(u.*)`, `count(u.*)`                                   -> False
    """
    child, parent = node, node.parent
    while parent is not None and not isinstance(parent, exp.Anonymous):
        if isinstance(parent, exp.Dot):
            return parent.this is child
        if isinstance(parent, exp.Select) and not isinstance(parent.parent, exp.Subquery):
            return False
        child, parent = parent, parent.parent
    return False


def _get_whole_row_table_alias(
    node: exp.Column | exp.TableColumn, tables: dict[str, exp.Table], object_mapping: mappings.ObjectMapping
) -> str | None:
    """
    The table alias if the node is a whole-row reference of a table [<table>.* or <table>] used as the argument of a
    function that is not a UDF, or as the operand of a cast or a binary operator, otherwise None.
    Parentheses around the reference are ignored.

    Examples:
        `row_to_json(u.*)`, `count(u)`, `(u.*)::text` -> `u`
        `u.a`, `my_udf(u.*)` (where `my_udf` is a UDF) -> None
    """
    if isinstance(node, exp.TableColumn):
        parent = node.parent
        if not isinstance(parent, exp.Anonymous) or not isinstance(node.this, exp.Identifier):
            return None
        alias = node.this.name
    else:
        if node.is_star:
            if not node.table or node.db:
                return None
            alias = node.table
        elif node.table or not isinstance(node.this, exp.Identifier):
            return None
        else:
            alias = node.name

        parent = _outermost_paren(node).parent
        if _is_whole_row_operand_parent(parent):
            return alias

    if not isinstance(parent, exp.Func):
        return None
    if isinstance(parent, exp.Anonymous):
        if is_udf(parent.name, object_mapping):
            return None
    return alias


def _outermost_paren(node: exp.Expr) -> exp.Expr:
    """
    The outermost parentheses that wrap the node, or the node itself when it is not wrapped.
    """
    while isinstance(node.parent, exp.Paren):
        node = node.parent
    return node


def _is_whole_row_operand_parent(expr: exp.Expr | None) -> bool:
    """
    Whether the expression operates on a whole row as a value, i.e. a cast or a binary operator such as `IS` or `=`.
    Field and element access [.] and [] are excluded, as they are applied to a row rather than using it as a value.
    """
    return isinstance(expr, exp.Cast) or (
        isinstance(expr, exp.Binary) and not isinstance(expr, (exp.Dot, exp.Bracket, exp.Connector))
    )


def _lower_column_names(table: exp.Table, object_mapping: mappings.ObjectMapping) -> set[str]:
    """
    Get all column names of a table, lowercased.
    """
    table_query = object_mapping.lookup_table_query(table=table, raise_on_missing=False)
    if table_query is None:
        return set()
    column_defs = table_query.get_column_defs(include_system=True, include_invisible=True)
    return {col_def.name.lower() for col_def in column_defs}


def _is_column_in_scope(name: str, tables: dict[str, exp.Table], object_mapping: mappings.ObjectMapping) -> bool:
    """
    Whether any table has a column with the name. A column takes precedence over a whole-row reference of the same name.
    """
    return any(name.lower() in _lower_column_names(table, object_mapping) for table in tables.values())


def _qualify(
    expr: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, db: str, validate_columns: bool = False
) -> exp.Expr:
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


def validate_pseudocolumn_sources(statement: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping) -> None:
    """
    Reject a pseudocolumn (e.g. Postgres 'ctid') read from a derived table, CTE or view that does not expose it.

    sqlglot's qualify() treats every pseudocolumn name as valid, so it never validates them. Pseudocolumns belong
    only to physical tables; once a query selects from one they are hidden unless explicitly projected.

    For example, `SELECT s.ctid FROM (SELECT * FROM users) s` is invalid, but
    `SELECT s.ctid FROM (SELECT ctid FROM users) s` is valid. The same applies to a view over a table, but not to a materialized view which has its own system columns.
    """
    pseudocolumns = Dialect.get_or_raise(dialect).PSEUDOCOLUMNS
    if not pseudocolumns:
        return

    for scope in traverse_scope(statement):
        for column in scope.columns:
            if column.name.upper() not in pseudocolumns:
                continue

            if column.table:
                sources = [scope.sources.get(column.table)]
            else:
                sources = [source for _, source in scope.selected_sources.values()]

            if sources and all(_is_source_hiding_column(src, column.name, object_mapping) for src in sources):
                raise exception.InvalidQueryError(f"Column {column.sql(dialect)} does not exist")


def _is_source_hiding_column(
    source: Scope | exp.Table | None, column_name: str, object_mapping: mappings.ObjectMapping
) -> bool:
    """
    Whether the source is a derived table, CTE or view that does not project the column.
    """
    if isinstance(source, exp.Table):
        view = object_mapping.lookup_table_query(table=source, raise_on_missing=False)
        if not isinstance(view, mappings.ViewQuery) or view.is_materialized:
            return False
        return column_name.lower() not in {col_def.name.lower() for col_def in view.get_column_defs()}
    if not isinstance(source, Scope) or source.scope_type not in (ScopeType.CTE, ScopeType.DERIVED_TABLE):
        return False
    if not isinstance(source.expression, exp.Query):
        return False
    return column_name.lower() not in {name.lower() for name in source.expression.named_selects}
