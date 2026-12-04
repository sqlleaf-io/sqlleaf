from __future__ import annotations

import logging
import typing as t

from sqlglot import exp
from sqlglot.optimizer import annotate_types, qualify

from sqlleaf import exception, mappings, util
from sqlleaf.dialects.base import DialectConfig

if t.TYPE_CHECKING:
    from sqlleaf.models.query.base import Query

logger = logging.getLogger("sqlleaf")

# TODO: move to be dialect-specific
SEQUENCE_FUNCTIONS = ["nextval", "currval", "setval"]


def qualify_and_annotate(
    expr: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, remove_added_aliases: bool = False
) -> None:
    for table in expr.find_all(exp.Table):
        if not table.catalog and table.name.startswith("#"):
            catalog = object_mapping.get_current_catalog(table)
            remove_temporary_catalog_from_schema(table, catalog)
            table.set("catalog", exp.to_identifier(catalog))

    stmt = qualify.qualify(
        expression=expr,
        db=object_mapping.get_current_schema(expr),
        catalog=object_mapping.current_catalog,
        schema=object_mapping,
        expand_stars=True,
        expand_alias_refs=True,
        qualify_columns=True,
        dialect=dialect,
        isolate_tables=False,
        validate_qualify_columns=False,
        quote_identifiers=False,
    )

    # Rename the aliases automatically added by sqlglot
    if remove_added_aliases:
        if dialect == "mysql" and is_ctas_query(stmt):
            _align_ctas_columns(stmt, dialect)

        elif not isinstance(stmt.expression, exp.Values):
            named_columns = stmt.args["this"].expressions
            for i, ins in enumerate(named_columns):
                # Overwrite the aliases because sqlglot may have added incorrect ones
                if isinstance(ins, exp.ColumnDef):
                    ins = ins.this
                stmt.selects[i] = stmt.selects[i].as_(ins)

    annotate_types.annotate_types(stmt, dialect=dialect, schema=object_mapping)


def _align_ctas_columns(stmt: exp.Create, dialect: str) -> None:
    """
    For `CREATE TABLE x (a, b) SELECT ...`, the target columns come first in the SELECT, using the
    matching source column if one exists or NULL otherwise. Source columns not in the target are appended.

    Example:
        `CREATE TABLE bar (m INT, n INT) SELECT n, 2 AS k FROM foo`
        ->
        the SELECT is rewritten to `SELECT NULL AS m, n AS n, 2 AS k FROM foo`.
    """
    if dialect == "mysql":
        selects = list(stmt.selects)
        aligned = []
        for col in stmt.this.expressions:
            idx = next((i for i, s in enumerate(selects) if s.alias_or_name == col.name), None)
            if idx is None:
                aligned.append(exp.null().as_(col.this))
            else:
                aligned.append(selects.pop(idx).as_(col.this))
        stmt.expression.set("expressions", aligned + selects)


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


def expand_output_star(expressions: list[exp.Expr], column_names: list[str]) -> list[exp.Expr]:
    """
    Expand an 'inserted.*' or 'deleted.*' star in a T-SQL OUTPUT clause into one column per name in `column_names`.

    Example:
        OUTPUT inserted.* INTO t2 (id, val)  with column_names ['id', 'val']
        ->
        OUTPUT inserted.id, inserted.val INTO t2 (id, val)
    """
    expanded = []
    for expr in expressions:
        if (
            isinstance(expr, exp.Column)
            and isinstance(expr.this, exp.Star)
            and expr.table.lower() in ("inserted", "deleted")
        ):
            expanded.extend(exp.column(name, table=expr.table) for name in column_names)
        else:
            expanded.append(expr)
    return expanded


def _expand_output_star(query: Query, statement: exp.Expr) -> None:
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
    returning.set("expressions", expand_output_star(returning.expressions, column_names))


def _rename_returning_columns(statement: exp.CTE, child_table: exp.Table) -> None:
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

    if isinstance(statement.this, exp.Merge):
        using = statement.this.args["using"]
        on = statement.this.args["on"]
        new_select = exp.select(*returning_expr.expressions).from_(child_table).join(using, on=on)
    else:
        new_select = exp.select(*returning_expr.expressions).from_(child_table)

    statement.set("this", new_select)


def _qualify_function_columns(statement: exp.Expr, dialect: str) -> None:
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
    fn_columns_map: dict[str, list[str]] = DialectConfig(dialect).SYSTEM_FUNCTIONS

    # Iterate over SELECT statements and inspect their FROM/JOIN clauses
    for select in statement.find_all(exp.Select):
        from_clause = select.args.get("from_") or select.args.get("from")
        if not from_clause:
            continue

        # Collect tables nodes (e.g. FROM.this and any nested ones in JOIN/LATERAL)
        tables: list[exp.Table] = []
        root_tbl = getattr(from_clause, "this", None)
        if isinstance(root_tbl, exp.Table):
            tables.append(root_tbl)
        tables.extend(list(from_clause.find_all(exp.Table)))

        for tbl in tables:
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


def _qualify_temporary_tables_in_catalog(statement: exp.Expr, catalog: str, schema: str) -> None:
    """
    Temporary tables (prefixed with '#') live in the temporary catalog, so they are qualified with it.
    """
    for table in statement.find_all(exp.Table):
        if table.name.startswith("#") and not table.catalog:
            remove_temporary_catalog_from_schema(table, catalog)
            table.set("catalog", exp.to_identifier(catalog))
            if not table.db:
                table.set("db", exp.to_identifier(schema))


def _qualify_sequence_names(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the sequence name passed to a sequence function (e.g. nextval('my_seq')) with its schema, so that it
    can be looked up by its full name. A temporary sequence takes precedence over a permanent one, as in Postgres.
    """
    for node in list(statement.find_all(exp.Anonymous)):
        schema, function = util.get_udf_name(node)
        if schema or function not in SEQUENCE_FUNCTIONS:
            continue

        args = node.expressions
        if not args or not args[0].is_string or "." in args[0].name:
            continue

        seq_name = args[0].name
        temporary_schema = object_mapping.temporary_schema
        if temporary_schema and object_mapping.lookup_sequence_query(
            table=exp.table_(seq_name, db=temporary_schema), raise_on_missing=True
        ):
            schema = temporary_schema
        elif object_mapping.lookup_sequence_query(
            table=exp.table_(seq_name, db=object_mapping.current_user_schema), raise_on_missing=True
        ):
            schema = object_mapping.current_user_schema

        args[0].replace(exp.Literal.string(f"{schema}.{seq_name}"))


def _qualify_tables_in_schema(statement: exp.Expr, schema: str, object_mapping: mappings.ObjectMapping) -> None:
    """
    The dialect searches the given schema before the user schema, so an unqualified table that exists in that schema resolves to it.
    """
    cte_names = {cte.alias for cte in statement.find_all(exp.CTE)}
    for table in statement.find_all(exp.Table):
        if table.db or not table.name or table.name in cte_names:
            continue

        schema_table = object_mapping.lookup_table_query(
            table=exp.table_(table.name, db=schema), raise_on_missing=False
        )
        if schema_table is not None:
            table.set("db", exp.to_identifier(schema))


def _qualify_next_value_for_sequences(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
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


def _apply_qualify(
    statement: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, validate_columns: bool
) -> None:
    """
    Run sqlglot's qualify() function against the statement for schema validation and naming/aliasing population.
    """
    db = object_mapping.current_user_schema

    dc = DialectConfig(dialect)
    logger.debug(
        f"Qualifying statement using: TEMPORARY_CATALOG={dc.DEFAULT_TEMPORARY_CATALOG} TEMPORARY_SCHEMA={dc.DEFAULT_TEMPORARY_SCHEMA} SYSTEM_SCHEMA={dc.DEFAULT_SYSTEM_SCHEMA}"
    )
    if dc.DEFAULT_TEMPORARY_CATALOG:
        _qualify_temporary_tables_in_catalog(
            statement, dc.DEFAULT_TEMPORARY_CATALOG, object_mapping.current_user_schema
        )
    if dc.DEFAULT_TEMPORARY_SCHEMA:
        _qualify_tables_in_schema(statement, dc.DEFAULT_TEMPORARY_SCHEMA, object_mapping)
    if dc.DEFAULT_SYSTEM_SCHEMA:
        _qualify_tables_in_schema(statement, dc.DEFAULT_SYSTEM_SCHEMA, object_mapping)

    qualify.qualify(
        statement,
        db=db,
        catalog=object_mapping.current_catalog,
        schema=object_mapping,
        dialect=dialect,
        isolate_tables=False,
        validate_qualify_columns=validate_columns,
        quote_identifiers=False,
    )
