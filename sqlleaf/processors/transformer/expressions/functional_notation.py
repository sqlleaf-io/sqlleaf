from __future__ import annotations

from sqlglot import exp
from sqlglot.helper import ensure_list
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.scope import Scope, build_scope

from sqlleaf import exception, mappings
from sqlleaf.processors.transformer import expander
from sqlleaf.processors.transformer.expressions.row import is_row_cast_to_table

_POSTGRES_DIALECTS = expander.POSTGRES_DIALECTS
_NON_SCALAR_TYPES = (exp.DataType.Type.UNKNOWN, exp.DataType.Type.STRUCT, exp.DataType.Type.USERDEFINED)


def rewrite_dot_function_columns(statement: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping) -> None:
    """
    Rewrite Postgres dot-notation references to functions [<table>.<function>] into the function-call form [function(table)],
    so that they are not treated as columns by the qualifiers. A reference is only rewritten when its name is not a column
    of the table and that a UDF with that name exists.

    Examples:
        `SELECT u.full_name FROM users u` -> `SELECT full_name(u) FROM users u`
    """
    if dialect not in _POSTGRES_DIALECTS:
        return

    cte_names = {cte.alias for cte in statement.find_all(exp.CTE)}
    all_tables = {table.alias_or_name: table for table in statement.find_all(exp.Table)}
    subquery_names = {sq.alias for sq in statement.find_all(exp.Subquery) if sq.alias}
    _normalize_row_references(statement, set(all_tables) | subquery_names, object_mapping)
    tables = {alias: table for alias, table in all_tables.items() if table.name not in cte_names}

    scopes = _scopes_by_expression(statement)
    for node in list(statement.find_all(exp.Column, exp.Anonymous)):
        if isinstance(node, exp.Anonymous):
            _rewrite_functional_notation_column(node, statement, scopes, object_mapping)
            continue

        column = node
        if not column.table or column.catalog or column.is_star:
            continue

        source = _resolve_source(column, column.table, statement, scopes)
        column_names = _source_column_names(column, source, object_mapping)
        if column_names is None or column.name.lower() in column_names or not expander.is_udf(column.name, object_mapping):
            continue

        row_type = _row_type_of_type(source) if isinstance(source, exp.Table) else None
        if not _is_callable_with_row(column.name, object_mapping, row_type):
            raise exception.InvalidQueryError(f"Identifier '{column.sql(dialect)}' is neither a column nor a UDF that takes a row-type parameter.")

        column.replace(exp.Anonymous(this=column.name, expressions=[exp.TableColumn(this=column.args["table"].copy())]))

    expander.expand_whole_row_references(statement, tables, object_mapping)
    _annotate_row_arguments(statement, tables)


def _rewrite_functional_notation_column(
    anon: exp.Anonymous, statement: exp.Expr, scopes: dict[int, Scope], object_mapping: mappings.ObjectMapping
) -> None:
    """
    Rewrite the functional notation of a column [<column>(<table>)] into the regular dot-notation [<table>.<column>], when
    the name is a column of the table, CTE or subquery. Otherwise it is a function call and is left alone.

    Examples:
        `SELECT name(s) FROM source s`                           -> `SELECT s.name FROM source s`
        `WITH c AS (SELECT 1 AS x) SELECT row_to_json(c) FROM c` -> unchanged
    """
    if len(anon.expressions) != 1 or not isinstance(anon.this, str):
        return
    arg = anon.expressions[0]
    if not isinstance(arg, exp.Column) or arg.table or arg.is_star or not isinstance(arg.this, exp.Identifier):
        return

    source = _resolve_source(arg, arg.name, statement, scopes)
    column_names = _source_column_names(arg, source, object_mapping)
    if column_names is None:
        return

    if anon.this.lower() not in column_names:
        if isinstance(source, Scope) and not expander.is_udf(anon.this, object_mapping):
            # A whole-row reference of a CTE or subquery passed to a function, e.g. `row_to_json(c)`
            names = _ordered_derived_column_names(source)
            if names:
                arg.replace(exp.Anonymous(this="ROW", expressions=[exp.column(name, table=arg.name) for name in names]))
        return

    anon.replace(exp.Column(this=exp.to_identifier(anon.this), table=arg.this.copy()))


def _row_type_of_type(table: exp.Table) -> exp.DataType:
    """
    The row type of a table or view, which is named after it. Note that a view's row type is not the row type of the
    table it selects from.
    """
    return exp.DataType(this=exp.DataType.Type.USERDEFINED, kind=exp.to_identifier(table.name))


def _is_callable_with_row(name: str, object_mapping: mappings.ObjectMapping, row_type: exp.DataType | None) -> bool:
    """
    Whether a UDF with that name can be called with the row as its only argument. Dot notation [<table>.<function>] only
    works for such functions, i.e. the first parameter must have the row type and every other parameter must have a default.
    The row type is unknown (None) for CTEs and subqueries, which match any parameter type.
    """
    candidates = object_mapping.lookup_udf_query(table=exp.table_(name), raise_on_missing=False) or []
    row = exp.TableColumn(this=exp.to_identifier("row"))
    if row_type is not None:
        row.type = row_type
    row = [row]
    return any(mappings.match_callable_arguments(row, candidate.parameters) for candidate in candidates)


def rewrite_dot_function_scalars(statement: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping) -> None:
    """
    Rewrite Postgres attribute (dot) notation applied to a scalar value [(<expr>).<function>] into the function-call form
    [function(<expr>)]. The base must have a known scalar type, otherwise the dot is a composite field access.
    The types are annotated first, so that this can run after the base was replaced (e.g. by the body of a UDF).
    Chains are rewritten innermost first.

    Examples:
        `SELECT (u.email).lower FROM users u`          -> `SELECT LOWER(u.email) FROM users u`
        `SELECT ((u.email).ltrim).lower FROM users u`  -> `SELECT LOWER(LTRIM(u.email)) FROM users u`
    """
    if dialect not in _POSTGRES_DIALECTS:
        return

    dots = [dot for dot in statement.find_all(exp.Dot) if isinstance(dot.expression, exp.Identifier)]
    if not dots:
        return

    annotate_types(statement, dialect=dialect, schema=object_mapping, overwrite_types=False)
    rewritten: list[exp.Expr] = []
    for dot in reversed(dots):
        base = dot.this.unnest()
        if not (any(base is func for func in rewritten) or _is_scalar(base, object_mapping)):
            continue
        if _is_field_of_subquery_row(base, dot.expression):
            continue

        arg = base.copy()
        if isinstance(arg, exp.Query) and not isinstance(arg, exp.Subquery):
            arg = arg.subquery()
        func = exp.func(dot.expression.name, arg, dialect=dialect)
        dot.replace(func)
        rewritten.append(func)




def _scopes_by_expression(statement: exp.Expr) -> dict[int, Scope]:
    """
    The scopes of the statement, keyed by the id of the expression that each one is built from.
    The scopes are built once, before any column is rewritten, as they are not updated when the tree changes.
    """
    root = build_scope(statement)
    return {id(scope.expression): scope for scope in root.traverse()} if root is not None else {}


def _resolve_source(
    column: exp.Expr, table_name: str, statement: exp.Expr, scopes: dict[int, Scope]
) -> exp.Table | Scope | None:
    """
    The table, or the scope of the CTE or subquery, that the table qualifier of the column refers to. The qualifier is looked
    up in the scope of the column first and then in each of its parent scopes, as correlated subqueries can refer to the
    tables of the enclosing queries. The tables of an INSERT, UPDATE, DELETE or MERGE itself are not sources of any scope.
    """
    parent = column.parent
    while parent is not None and id(parent) not in scopes:
        parent = parent.parent

    scope = scopes[id(parent)] if parent is not None else None
    while scope is not None:
        if table_name in scope.sources:
            return scope.sources[table_name]
        scope = scope.parent

    return _get_dml_sources(statement).get(table_name)


def _get_dml_sources(statement: exp.Expr) -> dict[str, exp.Table]:
    """
    The tables that an INSERT, UPDATE, DELETE or MERGE reads or writes directly [the target and its FROM or USING tables],
    keyed by alias or name. The scope of such a statement only contains its target, so these are not found in any scope.
    """
    if not isinstance(statement, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
        return {}

    sources: dict[str, exp.Table] = {}
    for item in [statement.this, statement.args.get("from_"), *ensure_list(statement.args.get("using"))]:
        item = item.this if isinstance(item, (exp.From, exp.Schema)) else item
        if isinstance(item, exp.Table):
            for table in [item, *(join.this for join in item.args.get("joins") or [])]:
                if isinstance(table, exp.Table):
                    sources[table.alias_or_name] = table
    return sources


def _source_column_names(
    column: exp.Column, source: exp.Table | Scope | None, object_mapping: mappings.ObjectMapping
) -> set[str] | None:
    """
    The lowercase column names of the table, CTE or subquery that the column refers to, or None when it cannot be resolved.
    """
    if source is None:
        return None

    if isinstance(source, Scope):
        return None if column.db else _derived_column_names(source, object_mapping)

    if (column.db and column.db != source.db) or object_mapping.lookup_table_query(table=source, raise_on_missing=False) is None:
        return None
    return {name.lower() for name in object_mapping.column_names(source)}


def _derived_column_names(scope: Scope, object_mapping: mappings.ObjectMapping) -> set[str]:
    """
    The lowercase output column names of the scope of a CTE or subquery. A star is expanded to the columns of the sources
    that the scope selects from. The columns of a set operation are named by its first branch.
    """
    if scope.set_operation_scopes:
        return _derived_column_names(scope.set_operation_scopes[0], object_mapping)

    names: set[str] = set()
    for select in scope.expression.selects if isinstance(scope.expression, exp.Query) else []:
        if not select.is_star:
            names.add(select.alias_or_name.lower())
            continue

        for source in scope.sources.values():
            if isinstance(source, Scope):
                names.update(_derived_column_names(source, object_mapping))
            elif object_mapping.lookup_table_query(table=source, raise_on_missing=False) is not None:
                names.update(name.lower() for name in object_mapping.column_names(source))
    return names


def _ordered_derived_column_names(scope: Scope) -> list[str]:
    """
    The output column names of the scope of a CTE or subquery, in order. Empty when it has a star.
    """
    if scope.set_operation_scopes:
        return _ordered_derived_column_names(scope.set_operation_scopes[0])
    selects = scope.expression.selects if isinstance(scope.expression, exp.Query) else []
    if any(select.is_star for select in selects):
        return []
    return [select.alias_or_name for select in selects]


def _annotate_row_arguments(statement: exp.Expr, tables: dict[str, exp.Table]) -> None:
    """
    Give the table-alias arguments of function calls the row type of their table, so that overloaded functions
    taking a row (e.g. `full_name(users)` and `full_name(contractors)`) can be told apart.
    """
    for anon in statement.find_all(exp.Anonymous):
        for arg in anon.expressions:
            if isinstance(arg, exp.Column) and not arg.table and isinstance(arg.this, exp.Identifier):
                alias = arg.name
            elif isinstance(arg, exp.TableColumn) and isinstance(arg.this, exp.Identifier):
                alias = arg.this.name
            else:
                continue

            table = tables.get(alias)
            if table is not None:
                arg.type = exp.DataType(this=exp.DataType.Type.USERDEFINED, kind=exp.to_identifier(table.name))


def _normalize_row_references(
    statement: exp.Expr, table_names: set[str], object_mapping: mappings.ObjectMapping
) -> None:
    """
    Normalize the other spellings of a function applied to a row into the plain forms
    [<table>.<function>] (a Column) and [function(<table>)] (an Anonymous).

    Examples:
        `(u).full_name`, `(u.*).full_name`  -> `u.full_name`
        `(u).*`, `(u.*).*`                  -> `u.*`
        `public.full_name(u)`               -> `full_name(u)`  (when the function has no registered schema)
        `(u.address).city_upper`            -> `city_upper(u.address)`
        `(ROW(1, 'a')::users).full_name`    -> `full_name(ROW(1, 'a')::users)`
    """
    for dot in list(statement.find_all(exp.Dot)):
        replacement = _normalized_row_reference(dot, table_names, object_mapping)
        if replacement is not None:
            dot.replace(replacement)


def _normalized_row_reference(
    dot: exp.Dot, table_names: set[str], object_mapping: mappings.ObjectMapping
) -> exp.Expr | None:
    field = dot.expression
    if isinstance(dot.this, exp.Identifier) and isinstance(field, exp.Anonymous):
        # A function that was registered without a schema is still found when called with the current schema
        if not expander.is_udf(field.name, object_mapping, db=dot.this.name) and expander.is_udf(field.name, object_mapping):
            return field.copy()
        return None

    if not isinstance(dot.this, exp.Paren) or not isinstance(field, (exp.Identifier, exp.Star)):
        return None
    base = dot.this.unnest()

    if (
        isinstance(field, exp.Identifier)
        and (_is_composite_column(base) or is_row_cast_to_table(base, object_mapping))
        and expander.is_udf(field.name, object_mapping)
    ):
        return exp.Anonymous(this=field.name, expressions=[base.copy()])

    if not isinstance(base, exp.Column):
        return None
    if base.is_star and base.table and not base.db:
        alias = base.table
    elif not base.table and isinstance(base.this, exp.Identifier):
        alias = base.name
    else:
        return None
    if alias not in table_names:
        return None

    return exp.Column(this=field.copy(), table=exp.to_identifier(alias))


def _is_composite_column(base: exp.Expr) -> bool:
    """
    Whether the expression is a column of a composite type. Unqualified columns, stars and columns without a known type are not.

    Examples:
        `u.address` where `address` is `CREATE TYPE address AS (city text, zip text)` -> True
        `u.email` where `email` is TEXT                                              -> False
    """
    return (
        isinstance(base, exp.Column)
        and bool(base.table)
        and not base.is_star
        and base.type is not None
        and base.type.this == exp.DataType.Type.USERDEFINED
    )


def _is_scalar(base: exp.Expr, object_mapping: mappings.ObjectMapping) -> bool:
    """
    Whether the expression has a known scalar type, i.e. not unknown, a struct or a composite (user-defined) type.
    A scalar subquery is typed by its only column, and a field access is typed by the declared type of that field.

    Examples:
        `u.email` where `email` is TEXT                  -> True
        `u.address` where `address` is a composite type  -> False
        `(u.address).city` where `city` is TEXT          -> True
        `(SELECT max(id) FROM users)` where `id` is INT  -> True
    """
    base_type = base.type
    if isinstance(base, exp.Query):
        # A scalar subquery has the type of its only column
        base_type = base.selects[0].type if len(base.selects) == 1 else None
    elif isinstance(base, exp.Dot):
        base_type = _composite_field_type(base, object_mapping) or base_type

    return base_type is not None and base_type.this not in _NON_SCALAR_TYPES


def _is_field_of_subquery_row(base: exp.Expr, field: exp.Expr) -> bool:
    """
    Whether `(<subquery>).<field>` accesses the field of the row returned by a subquery with that single column.

    Examples:
        `(SELECT name FROM users).name` -> True
        `(SELECT name FROM users).id`   -> False
    """
    return isinstance(base, exp.Query) and [select.alias_or_name.lower() for select in base.selects] == [field.name.lower()]


def _composite_field_type(field: exp.Dot, object_mapping: mappings.ObjectMapping) -> exp.DataType | None:
    """
    The declared type of a field of a composite column.

    Example:
        `(u.address).city` where `address` is `CREATE TYPE address AS (city text, zip text)` -> TEXT
    """
    if not isinstance(field.this, exp.Paren) or not isinstance(field.expression, exp.Identifier):
        return None

    composite_type = field.this.unnest().type
    if composite_type is None or composite_type.this != exp.DataType.Type.USERDEFINED:
        return None
    kind = composite_type.args.get("kind")
    if kind is None:
        return None

    type_name = kind.name if isinstance(kind, exp.Expr) else str(kind)
    type_query = object_mapping.lookup_type_query(table=exp.table_(type_name), raise_on_missing=False)
    if type_query is None:
        return None

    field_name = field.expression.name.lower()
    return next((col_def.args.get("kind") for col_def in type_query.column_defs if col_def.name.lower() == field_name), None)
