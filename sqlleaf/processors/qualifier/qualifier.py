from __future__ import annotations

import logging
import typing as t
from collections.abc import Iterator
from contextlib import contextmanager

from sqlglot import exp
from sqlglot.errors import OptimizeError
from sqlglot.optimizer import annotate_types, qualify
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import traverse_scope

from sqlleaf.models.query import QueryKind
from sqlleaf.processors.qualifier.aliasing import AliasKind, build_alias, find_all_identifier_names
from sqlleaf.registry import mappings
from sqlleaf.util import expression
from sqlleaf.util.log import transformation
from sqlleaf.util.scope import find_enclosing_source_name, get_join_sources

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
        if temporary_schema and object_mapping.try_lookup_query(
            kind=QueryKind.SEQUENCE, obj=exp.table_(seq_name, db=temporary_schema)
        ):
            schema = temporary_schema
        elif object_mapping.try_lookup_query(
            kind=QueryKind.SEQUENCE, obj=exp.table_(seq_name, db=object_mapping.current_user_schema)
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


@transformation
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


@transformation
def qualify_target_table(table: exp.Table, expr: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the target table of a CREATE with its temporary catalog, or the current catalog and schema.
    """
    remove_temporary_catalog_from_schema(table, object_mapping.get_current_catalog(table))
    qualify_target_schema(table, expr, object_mapping)
    if table.db and not table.catalog and (catalog := object_mapping.get_current_catalog(table)):
        table.set("catalog", exp.to_identifier(catalog))


@transformation
def qualify_target_schema(table: exp.Table, expr: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the target of a CREATE with the current schema when it has none.
    """
    if not table.db and object_mapping.current_user_schema:
        table.set("db", exp.to_identifier(object_mapping.get_current_schema(expr)))


@transformation
def remove_temporary_catalog_from_schema(table: exp.Table, catalog: str) -> None:
    """
    T-SQL parses 'tempdb.#MyTable' with 'tempdb' in the schema slot. Remove it so the temporary catalog can be applied.
    """
    if table.name.startswith("#") and not table.catalog and table.text("db") == catalog:
        table.set("db", None)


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

    qualify_insert_target_over_cte(statement, object_mapping)
    _qualify_tables_in_schemas(
        statement, [s for s in (dc.DEFAULT_TEMPORARY_SCHEMA, dc.DEFAULT_SYSTEM_SCHEMA) if s], object_mapping
    )

    _qualify(
        statement, dialect, object_mapping, db=object_mapping.current_user_schema, validate_columns=validate_columns
    )


def _rewrite_table_functions_as_lateral(
    statement: exp.Expr, object_mapping: mappings.ObjectMapping, dialect: str
) -> list[tuple[exp.Table, exp.Lateral]]:
    """
    Rewrite table-shaped UDFs of Postgres as LATERAL functions, so that the output aliases they declare are exposed
    directly. The rewritten pairs are returned so that _rewrite_table_functions_from_lateral() can restore them.

    Example:
        `SELECT * FROM udf(1) AS t(a, b)` -> `SELECT * FROM LATERAL udf(1) AS t(a, b)`
    """
    functions: list[tuple[exp.Table, exp.Lateral]] = []
    if dialect == "postgres":
        # A table-shaped UDF can be looked up as a regular table before sqlglot reads
        # its output aliases. A LATERAL function exposes those names directly instead.
        for table in list(statement.find_all(exp.Table)):
            if (
                isinstance(table.this, exp.Anonymous)
                and table.alias_column_names
                and object_mapping.try_lookup_query(kind=QueryKind.UDF, obj=table)
            ):
                lateral = exp.Lateral(this=table.this, alias=table.args["alias"].copy())
                table.replace(lateral)
                functions.append((table, lateral))

    return functions


def _restore_table_functions_from_lateral(functions: list[tuple[exp.Table, exp.Lateral]]) -> None:
    """
    Restore the tables that _rewrite_table_functions_as_lateral() rewrote as LATERAL functions.

    Example:
        `SELECT * FROM LATERAL udf(1) AS t(a, b)` -> `SELECT * FROM udf(1) AS t(a, b)`
    """
    for table, lateral in reversed(functions):
        lateral.replace(table)
        table.set("this", lateral.this)


@contextmanager
def rewrite_then_restore(statement: exp.Expr, object_mapping: mappings.ObjectMapping, dialect: str) -> Iterator[None]:
    """
    Run a set of statements before and after sqlglot's qualify() that rewrite and then restore parts of the AST.
    The rewrites and restores are roughly inverses of each other.
    """
    functions = _rewrite_table_functions_as_lateral(statement, object_mapping, dialect)
    try:
        unnest_whole_row_references(statement, dialect)
        _rewrite_complete_table_alias_column_lists(statement, object_mapping)
        yield
        _repair_self_referencing_columns(statement)
        _restore_table_alias_columns_with_source_columns(statement, object_mapping)
    finally:
        _restore_table_functions_from_lateral(functions)


def is_view_table(table: exp.Table, object_mapping: mappings.ObjectMapping) -> bool:
    """
    Check if a table refers to a view or materialized view.
    """
    query = object_mapping.try_lookup_table_query(table)
    return query is not None and query.KIND == QueryKind.VIEW


def _get_aliased_table_columns(table: exp.Table, object_mapping: mappings.ObjectMapping) -> list[str] | None:
    """
    Get the real column names of a table that has an alias column list.

    Example: `src AS s(v)` where `src` has columns (x) -> ["x"]
    """
    if not isinstance(table.this, exp.Identifier) or not table.alias_column_names:
        return None

    names = object_mapping.column_names(table)
    if not names or len(table.alias_column_names) > len(names):
        return None

    return names


@transformation
def _rewrite_complete_table_alias_column_lists(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Extend the alias column list of a table with the names of all of its columns.

    This is needed because sqlglot treats the alias list to be all the columns of the table and would
    otherwise not expand a star over the remaining ones.

    Example:
        Given `SELECT * FROM src AS s(y, x)`
        where `src` has columns (x, y, z)
        ->
        `SELECT * FROM src AS s(y, x, z)`
    """
    for table in statement.find_all(exp.Table):
        names = _get_aliased_table_columns(table, object_mapping)
        if not names:
            continue

        alias = table.args["alias"]
        renamed = len(alias.columns)
        alias.set("columns", [*alias.columns, *(exp.to_identifier(name) for name in names[renamed:])])


@transformation
def _restore_table_alias_columns_with_source_columns(
    statement: exp.Expr, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Replace the names a table alias column list gives to columns with the real names of the table's columns,
    and remove the list, as the lineage is that of the source's columns.

    Example:
        Given `SELECT s.v AS v FROM src AS s(v)`
        where `src` has columns (x)
        ->
        `SELECT s.x AS v FROM src AS s`
    """
    renames: dict[int, dict[str, str]] = {}
    for table in statement.find_all(exp.Table):
        names = _get_aliased_table_columns(table, object_mapping)
        if names and not is_view_table(table, object_mapping):
            renames[id(table)] = dict(zip((c.lower() for c in table.alias_column_names), names))

    if not renames:
        return

    for scope in traverse_scope(statement):
        for column in [*scope.columns, *scope.external_columns]:
            current: t.Any = scope
            while current is not None and column.table not in current.sources:
                current = current.parent

            if current is None:
                continue

            source_renames = renames.get(id(current.sources[column.table]))
            if source_renames and column.name.lower() in source_renames:
                column.set("this", exp.to_identifier(source_renames[column.name.lower()]))

    for table in statement.find_all(exp.Table):
        if id(table) in renames:
            table.args["alias"].set("columns", None)


@transformation
def _qualify(
    statement: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, db: str, validate_columns: bool = False
) -> exp.Expr:
    """
    Run sqlglot's qualify() on the expression, adding catalog and schema qualifiers and binding columns.
    """
    with rewrite_then_restore(statement, object_mapping, dialect):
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
    return statement


@transformation
def qualify_parameters(
    statement: exp.Expr,
    function_name: str,
    parameter_names: list[str],
    dialect: str,
    object_mapping: mappings.ObjectMapping,
) -> exp.Expr | None:
    """
    Binds the bare names of a routine body that refer to its parameters, as a column of any source of the query
    (or of an enclosing query) wins over a parameter of the same name. The names that remain are rewritten to
    unqualified columns named after the parameter, and every other column is left qualified with its source.

    The body is qualified inside a wrapper that exposes the parameters as the only column of an outer source.
    sqlglot resolves the names it can through that source; the names it cannot (those read inside a CTE) and
    that no source of their own scope claims are then bound to the parameters.

    Returns a qualified copy of the body, or None if its names cannot be resolved (e.g. a source of unknown columns).

    Example:
        Parameter `x`, body `SELECT x FROM src` where `src` has a column `x` -> `SELECT src.x FROM src`
        Parameter `x`, body `SELECT x + 1 FROM src` where `src` has no column `x` -> `SELECT x + 1 FROM src`
    """
    names = {name.lower() for name in parameter_names}
    if not names or not isinstance(statement, exp.Query):
        return None

    statement = statement.copy()
    alias = "__t"
    function_name = function_name.lower()

    # A parameter can be qualified with the function name, unless a source of the body has that name
    if all(
        node.alias_or_name.lower() != function_name for node in statement.find_all(exp.Table, exp.Subquery, exp.CTE)
    ):
        for column in statement.find_all(exp.Column):
            if column.table.lower() == function_name and column.name.lower() in names:
                column.set("table", exp.to_identifier(alias))

    wrapper, statement = build_parameter_wrapper(statement, names, alias)

    # qualify() names every output; only the outputs that the body already named are kept
    unnamed = {id(select) for node in statement.find_all(exp.Select) for select in node.selects if not select.alias}
    try:
        # TODO: remove try/except
        qualified = _qualify(wrapper, dialect, object_mapping, db=object_mapping.current_user_schema)
    except OptimizeError:
        return None

    wrapper = t.cast(exp.Select, qualified)
    statement = t.cast(exp.Exists, wrapper.find(exp.Exists)).this
    for node in list(statement.find_all(exp.Alias)):
        if id(node.this) in unnamed:
            node.replace(node.this)

    for scope in traverse_scope(wrapper):
        resolver = Resolver(scope, object_mapping)
        for column in scope.unqualified_columns:
            if column.name.lower() not in names:
                continue

            if any(column.name in resolver.get_source_columns(source) for source in scope.sources):
                continue

            outer_source = find_enclosing_source_name(scope, column.name, object_mapping)
            column.set("table", exp.to_identifier(outer_source or alias))

    for column in statement.find_all(exp.Column):
        if column.table == alias:
            column.set("table", None)

    return statement.pop()


def build_parameter_wrapper(statement: exp.Query, names: set[str], alias: str) -> tuple[exp.Select, exp.Query]:
    """
    Wraps a routine body in a correlated subquery of an outer query whose only source exposes the parameters as columns,
    so that a name no source of the body claims resolves to the parameter. Returns the wrapper and the body inside it.

    This is a trick to workaround sqlglot `qualify()`: it only binds names to the sources of a query. Giving the parameters
    their own outer source lets its ordinary scope rules apply Postgres' precedence: a column of the body's own
    sources (or of an enclosing query) is qualified with that source, and only a name that nothing else claims
    falls through to the parameter source.

    Example:
        Parameter `x`, body `SELECT x FROM src`, alias `__t`
        -> `SELECT 1 FROM (SELECT NULL AS x) AS __t WHERE EXISTS(SELECT x FROM src)`
    """
    parameters = exp.Subquery(
        this=exp.select(*[exp.alias_(exp.Null(), name) for name in sorted(names)]),
        alias=exp.TableAlias(this=exp.to_identifier(alias)),
    )
    wrapper = exp.select("1").from_(parameters).where(exp.Exists(this=statement))
    return wrapper, t.cast(exp.Exists, wrapper.find(exp.Exists)).this


@transformation
def rename_aliases_captured_by_arguments(statement: exp.Expr, arguments: list[exp.Expr]) -> None:
    """
    Rename the sources of a routine body whose name is also used as a qualifier in an argument, so the argument
    is not captured by them once substituted into the body. This prevents conflicts in alias naming between the
    inlined/substituted query and its outer query.

    Example:
        Given the UDF DDL and the subsequent query:

            CREATE FUNCTION f(p INT) RETURNS INT AS $$
                SELECT p + s.b FROM other AS s
            $$ LANGUAGE SQL;

            INSERT INTO dest SELECT f(s.a) FROM src AS s;

        The argument `s.a` is bound to parameter `p`, and `s` is the alias of `src` in the calling query.
        Once substituted, `s.a` would be captured by the body's `s`, so the body becomes
        `SELECT p + s_1.b FROM other AS s_1`.
    """
    qualifiers = {column.table for arg in arguments for column in arg.find_all(exp.Column) if column.table}
    if not qualifiers:
        return

    taken = qualifiers | find_all_identifier_names(statement)
    renames: dict[str, str] = {}
    for node in statement.find_all(exp.Table, exp.Subquery):
        name = node.alias_or_name
        if name not in qualifiers:
            continue

        if name not in renames:
            renames[name] = build_alias(AliasKind.TABLE, taken, name=name)

        if not node.args.get("alias"):
            node.set("alias", exp.TableAlias())

        node.args["alias"].set("this", exp.to_identifier(renames[name]))

    for column in statement.find_all(exp.Column):
        if column.table in renames:
            column.set("table", exp.to_identifier(renames[column.table]))


@transformation
def unnest_whole_row_references(expr: exp.Expr, dialect: str) -> None:
    """
    Rewrite `(name).*` to `name.*` when `name` is a source of an enclosing query, as sqlglot cannot bind a bare
    name there. Both expand the whole row of the source.

    Example: `FROM get_user() g, LATERAL (SELECT (g).*) s` becomes `LATERAL (SELECT g.*) s`.
    """
    if dialect != "postgres":
        return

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
def _repair_self_referencing_columns(expr: exp.Expr) -> None:
    """
    Remove the qualifier that sqlglot adds when it binds a column to the alias of the derived table or
    LATERAL it sits in, which that subquery cannot see. A name that is a source of an enclosing query is
    then a whole-row reference to it, as sqlglot would have made it had it not been misbound.

    Example: `FROM users u, LATERAL (SELECT u AS u) s` is qualified as `LATERAL (SELECT s.u AS u) s`; this restores `u`.
    """
    for column in list(expr.find_all(exp.Column)):
        if not column.table:
            continue

        child: exp.Expr = column
        node = column.parent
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

    Example: `SELECT 1 FROM a AS x JOIN (b JOIN c ON TRUE) ON TRUE` gives `{"x", "b", "c"}`.
    """
    aliases, _ = get_join_sources(select)
    return aliases


@transformation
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

            if object_mapping.try_lookup_table_query(exp.table_(table.name, db=schema)):
                table.set("db", exp.to_identifier(schema))


@transformation
def qualify_insert_target_over_cte(statement: exp.Expr, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify an INSERT target that shares its name with a CTE of the statement's WITH clause. Only dialects with
    updatable CTEs write to a CTE, so elsewhere the target is a table and gets the user schema, which stops sqlglot
    from reading it as the CTE.

    Example: `WITH target AS (SELECT first_name FROM users) INSERT INTO target ...` writes to `public.target` in Postgres.
    """
    if object_mapping.dialect_config.SUPPORTS_UPDATABLE_CTES or not isinstance(statement, exp.Insert):
        return

    target = statement.this.this if isinstance(statement.this, exp.Schema) else statement.this
    if not isinstance(target, exp.Table) or target.db:
        return

    if any(cte.alias == target.name for cte in statement.find_all(exp.CTE)):
        target.set("db", exp.to_identifier(object_mapping.current_user_schema))


def qualify_and_annotate(expr: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping) -> None:
    """
    Qualify the expression with its catalogs and schemas, bind its columns, then annotate the types of its output.
    """
    qualify_temporary_tables_in_catalog(expr, object_mapping)

    # Only the target lives in the temporary schema; the sources are qualified with the user schema below
    if isinstance(expr, exp.Create) and (target := expr.this.find(exp.Table)):
        qualify_target_schema(target, expr, object_mapping)

    stmt = _qualify(expr, dialect, object_mapping, db=object_mapping.current_user_schema)
    annotate_types.annotate_types(stmt, dialect=dialect, schema=object_mapping)
