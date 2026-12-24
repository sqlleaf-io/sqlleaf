from __future__ import annotations

import logging

from sqlglot import exp
from sqlglot.optimizer import annotate_types, normalize_identifiers, qualify
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import traverse_scope

from sqlleaf import mappings
from sqlleaf.processors.qualifier.functions import qualify_function_columns
from sqlleaf.util import expression
from sqlleaf.util.log import transformation
from sqlleaf.util.scope import find_source_scope

logger = logging.getLogger("sqlleaf")


@transformation
def qualify_sequence_names(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the sequence name passed to a sequence function (e.g. nextval('my_seq')) with its schema, so that it
    can be looked up by its full name. A temporary sequence takes precedence over a permanent one, as in Postgres.
    """
    for node in list(statement.find_all(exp.Anonymous)):
        schema, function = expression.get_udf_name(node)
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


@transformation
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


@transformation
def rename_duplicate_star_source_columns(statement: exp.Expr) -> None:
    """
    Give the duplicate output names of a derived table that a star reads unique names, as qualify() cannot
    expand the star over repeated names.

    Example:
        `SELECT s.* FROM (SELECT u.a AS x, u.b AS x FROM users u) s`
        ->
        `SELECT s.* FROM (SELECT u.a AS x, u.b AS x_2 FROM users u) s`
    """
    star_sources = {column.table for column in statement.find_all(exp.Column) if column.is_star}
    for subquery in statement.find_all(exp.Subquery):
        if subquery.alias not in star_sources or not isinstance(subquery.this, exp.Select):
            continue

        seen: dict[str, int] = {}
        for projection in subquery.this.selects:
            name = projection.alias_or_name
            seen[name] = seen.get(name, 0) + 1
            if seen[name] > 1:
                projection.replace(projection.unalias().as_(f"{name}_{seen[name]}"))


def qualify_temporary_tables(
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


def remove_temporary_catalog_from_schema(table: exp.Table, catalog: str) -> None:
    """
    T-SQL parses 'tempdb.#MyTable' with 'tempdb' in the schema slot. Remove it so the temporary catalog can be applied.
    """
    if table.name.startswith("#") and not table.catalog and table.text("db") == catalog:
        table.set("db", None)


@transformation
def apply_qualify(
    statement: exp.Expr,
    dialect: str,
    object_mapping: mappings.ObjectMapping,
    validate_columns: bool,
    allow_partial_qualification: bool = False,
) -> None:
    """
    Run sqlglot's qualify() function against the statement for schema validation and naming/aliasing population.

    Set `allow_partial_qualification` to keep going past columns that cannot be resolved yet.
    """
    dc = object_mapping.dialect_config
    logger.debug(
        f"Qualifying statement using: TEMPORARY_CATALOG={dc.DEFAULT_TEMPORARY_CATALOG} TEMPORARY_SCHEMA={dc.DEFAULT_TEMPORARY_SCHEMA} SYSTEM_SCHEMA={dc.DEFAULT_SYSTEM_SCHEMA}"
    )
    if dc.DEFAULT_TEMPORARY_CATALOG:
        qualify_temporary_tables(statement, object_mapping, qualify_schema=True)
    _qualify_tables_in_schemas(
        statement, [s for s in (dc.DEFAULT_TEMPORARY_SCHEMA, dc.DEFAULT_SYSTEM_SCHEMA) if s], object_mapping
    )

    _qualify(
        statement,
        dialect,
        object_mapping,
        db=object_mapping.current_user_schema,
        validate_columns=validate_columns,
        allow_partial_qualification=allow_partial_qualification,
    )


def _qualify(
    expr: exp.Expr,
    dialect: str,
    object_mapping: mappings.ObjectMapping,
    db: str,
    validate_columns: bool = False,
    allow_partial_qualification: bool = False,
) -> exp.Expr:
    """
    Run sqlglot's qualify() on the expression and return the qualified result. For PostgreSQL, a table-shaped UDF
    with column aliases is turned into a LATERAL first, so its output names are read, and it is restored afterwards.

    Example: `SELECT id FROM users` is qualified with `db` as `SELECT users.id AS id FROM db.users AS users`.
    """
    functions = []
    if dialect == "postgres":
        # A table-shaped UDF can be looked up as a regular table before sqlglot reads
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

        # Lift nested whole references out
        _unnest_whole_row_references(expr)

    try:
        qualified = qualify.qualify(
            expr,
            db=db,
            catalog=object_mapping.current_catalog,
            schema=object_mapping,
            dialect=dialect,
            isolate_tables=False,
            validate_qualify_columns=validate_columns,
            allow_partial_qualification=allow_partial_qualification,
            quote_identifiers=False,
        )
        unbind_self_referencing_columns(qualified)
        return qualified
    finally:
        for table, lateral in reversed(functions):
            lateral.replace(table)
            table.set("this", lateral.this)


def _unnest_whole_row_references(expr: exp.Expr) -> None:
    """
    Rewrite `(name).*` to `name.*` when `name` is a source of an enclosing query, as sqlglot cannot bind a bare
    name there. Both expand the whole row of the source.

    Example: `FROM get_user() g, LATERAL (SELECT (g).*) s` becomes `LATERAL (SELECT g.*) s`.
    """
    for dot in list(expr.find_all(exp.Dot)):
        if not isinstance(dot.expression, exp.Star) or not isinstance(dot.this, exp.Paren):
            continue

        column = dot.this.this
        if not isinstance(column, exp.Column) or column.table:
            continue

        select = dot.parent_select
        if select is not None and _is_source_of_enclosing_query(column.name, select):
            dot.replace(exp.Column(this=exp.Star(), table=exp.to_identifier(column.name)))


@transformation
def expand_outer_table_stars_inside_subqueries(
    statement: exp.Expr, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Expand `u.*` when `u` is a table of an enclosing query. sqlglot gives up on these when a scope in between has
    a source with unexpanded stars, such as `v` below, so the star would reach the optimizer unexpanded.

    Example: `FROM users u, LATERAL (SELECT v.* FROM (SELECT u.*) v) s` becomes
    `FROM users u, LATERAL (SELECT v.* FROM (SELECT u.first_name, u.last_name) v) s`.
    """
    _unnest_whole_row_references(statement)
    system_columns = {column.name for column in object_mapping.dialect_config.SYSTEM_COLUMNS}
    for scope in traverse_scope(statement):
        if not isinstance(scope.expression, exp.Select):
            continue

        projections = []
        for projection in scope.expression.selects:
            # Check for `t.*` where `t` is a source of an enclosing query, not of this scope.
            # If its columns are known, they replace the star, without system columns; otherwise keep the projection.
            if (
                isinstance(projection, exp.Column)
                and projection.is_star
                and projection.table
                and projection.table not in scope.sources
                and scope.parent
                and (owner := find_source_scope(projection.table, scope.parent))
            ):
                columns = Resolver(owner, object_mapping).get_source_columns(projection.table, only_visible=True)
                columns = [name for name in columns if name not in system_columns]
                if columns and "*" not in columns:
                    projections.extend(exp.column(name, table=projection.table) for name in columns)
                    continue

            projections.append(projection)
        scope.expression.set("expressions", projections)


def unbind_self_referencing_columns(expr: exp.Expr) -> None:
    """
    Remove the qualifier that sqlglot adds when it binds a column to the alias of the derived table or
    LATERAL it sits in, which that subquery cannot see. A name that is a source of an enclosing query is
    then a whole-row reference to it, as sqlglot would have made it had it not been misbound.

    Example: `FROM users u, LATERAL (SELECT u AS u) s` is qualified as `LATERAL (SELECT s.u AS u) s`; this restores `u`.
    """
    for column in list(expr.find_all(exp.Column)):
        if not column.table:
            continue

        child, node = column, column.parent
        while node is not None:
            if isinstance(node, exp.Select) and column.table in _get_source_names(node):
                break
            # A PIVOT clause is attached to the subquery but reads the subquery's output, so it may use its alias
            if isinstance(node, (exp.Subquery, exp.Lateral)) and node.alias == column.table and child.arg_key == "this":
                column.set("table", None)
                if _is_source_of_enclosing_query(column.name, node):
                    column.replace(exp.TableColumn(this=column.this))
                break
            child, node = node, node.parent


def _is_source_of_enclosing_query(name: str, node: exp.Expr) -> bool:
    """
    Whether a source called `name` is read by any query enclosing the node.

    Example: for the subquery in `SELECT 1 FROM users u, LATERAL (SELECT 2) s`, `u` gives True and `x` gives False.
    """
    select = node.parent_select
    while select is not None:
        if name in _get_source_names(select):
            return True
        select = select.parent_select
    return False


def _get_source_names(select: exp.Select) -> set[str]:
    """
    Names of the sources a SELECT reads from directly.

    Example: `SELECT 1 FROM a AS x JOIN b ON TRUE` gives `{"x", "b"}`.
    """
    relations = [select.args["from_"].this] if select.args.get("from_") else []
    relations += [join.this for join in select.args.get("joins") or []]
    return {relation.alias_or_name for relation in relations}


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


def qualify_and_annotate(expr: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the names of a statement with its temporary catalog, the target schema of a CREATE and the user schema,
    then annotate the types of the qualified statement.

    Example: `CREATE TABLE t AS SELECT 1 AS a` gets its target `t` qualified with the current schema when it has none.
    """
    qualify_temporary_tables(expr, object_mapping)

    # Only the target lives in the temporary schema; the sources are qualified with the user schema below
    if isinstance(expr, exp.Create) and (target := expr.this.find(exp.Table)):
        qualify_target_schema(target, expr, object_mapping)

    stmt = _qualify(expr, dialect, object_mapping, db=object_mapping.current_user_schema)
    annotate_types.annotate_types(stmt, dialect=dialect, schema=object_mapping)


def normalize_annotate_and_qualify(mapping, root: exp.Expr) -> None:
    """
    Normalize, annotate and qualify a copy in place so its stars are expanded when the sources are known.

    Example:
        `SELECT t.* FROM t` becomes `SELECT t.a AS a, t.b AS b FROM t` when `t` has columns a and b.
    """
    dialect = mapping.dialect
    normalize_identifiers.normalize_identifiers(root, dialect=dialect)
    mapping.dialect_config.set_alias_names(root)
    annotate_types.annotate_types(root, dialect=dialect, schema=mapping, overwrite_types=False)
    qualify_function_columns(root, mapping)
    apply_qualify(root, dialect, mapping, validate_columns=False, allow_partial_qualification=True)
