import logging
import typing as t
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from sqlleaf import exception
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models import query as q
from sqlleaf.processors.collector import classify
from sqlleaf.processors.qualifier import expander
from sqlleaf.processors.substitutor import dynamic_sql, parameters, udf
from sqlleaf.processors.substitutor.variables import substitute_session_variables
from sqlleaf.processors.transformer import transformer
from sqlleaf.processors.transformer.expressions.functional_notation import rewrite_functional_notation_columns
from sqlleaf.registry import mappings, variables
from sqlleaf.util import expression

logger = logging.getLogger("sqlleaf")

TRANSFORM_BEFORE_COLLECT = (
    q.BlockQuery,
    q.CaseQuery,
    q.ExceptionQuery,
    q.ForInQuery,
    q.IfQuery,
    q.LoopQuery,
    q.OpenQuery,
    q.WhileQuery,
)

"""
Parses text for SQL statements and collects them into q.Query models.
"""


@dataclass(frozen=True)
class CollectQueryResult:
    queries: list[q.QueryHolder] = field(default_factory=list)  # Successfully processed, top-level queries
    unknown: dict[str, int] = field(default_factory=dict)  # Unsupported by sqlleaf (no handler)
    unsupported: list[tuple[int, exp.Expr]] = field(default_factory=list)  # Unsupported by sqlglot (no grammar)


def collect_queries(text: str, dialect: str, object_mapping: mappings.ObjectMapping) -> CollectQueryResult:
    """
    Parse a series of SQL statements provided as text.
    This includes tables, views, procedures, functions, sequences, etc.

    Each query may contain multiple child queries. For example, a stored procedure often
    has multiple individual queries; or a MERGE query has INSERTs or UPDATEs in its WHEN clauses.

    The statements must be provided in the order in which they depend on each other.
    If B depends on A, A must be created before B.
    """
    queries: list[q.QueryHolder] = []
    unknown: dict[str, int] = {}
    unsupported: list[tuple[int, exp.Expr]] = []

    parsed = _split_combined_statements(_parse_statements(text, dialect=dialect))
    for index, stmt in enumerate(parsed):
        if not stmt:
            continue

        stmt, kind, supported = _classify_statement(stmt, dialect)
        if not supported:
            if not kind:
                logger.warning(f"Unsupported statement: {stmt.sql(dialect=dialect)}")
            unsupported.append((index, stmt))
            continue

        holder = process_statement(stmt, dialect, object_mapping, statement_index=index, kind=kind)
        if holder is not None:
            queries.append(holder)
        elif _is_unnamed_kind(kind):
            unknown[kind] = unknown[kind] + 1 if kind in unknown else 1

    return CollectQueryResult(queries=queries, unknown=unknown, unsupported=unsupported)


_NAMED_QUERY_CLASSES: dict[str, type[q.Query]] = {
    "database": q.DatabaseQuery,
    "prepare": q.PrepareQuery,
    "procedure": q.ProcedureQuery,
    "schema": q.SchemaQuery,
    "select_into": q.SelectIntoQuery,
    "stage": q.StageQuery,
    "trigger": q.TriggerQuery,
    "type": q.TypeQuery,
}

_UNREGISTERED_QUERY_CLASSES: dict[str, type[q.Query]] = {
    "execute": q.ExecuteQuery,
    "replace": q.ReplaceQuery,
    "unload": q.UnloadQuery,
}

# The q.Query class of the statement of a plan or command that has been substituted into an EXECUTE
_EXECUTE_PLAN_QUERY_CLASSES: dict[type, type[q.Query]] = {
    exp.Insert: q.InsertQuery,
    exp.Update: q.UpdateQuery,
    exp.Delete: q.DeleteQuery,
    exp.Merge: q.MergeQuery,
    exp.Select: q.SelectQuery,
    exp.Union: q.SelectQuery,
}


def process_statement(
    statement: exp.Expr,
    dialect: str,
    object_mapping: mappings.ObjectMapping,
    statement_index: int,
    kind: str = "",
    parent_holder: q.QueryHolder | None = None,
) -> q.QueryHolder | None:
    """
    Classify, transform, and build a query holder for a single statement.
    """
    if dialect == "tsql":
        statement = expression.restore_temporary_prefix(statement)

    if not kind:
        statement, kind, supported = _classify_statement(statement, dialect)
        if not supported:
            return None

    stmt = normalize_identifiers(statement, dialect=dialect, store_original_column_identifiers=True)

    if kind != "set" and object_mapping.variables.get_variables():
        stmt = substitute_session_variables(stmt, object_mapping.variables.get_variables())

    query: q.Query | None
    if kind in _QUERY_PROCESSORS:
        query = _QUERY_PROCESSORS[kind](
            statement=stmt, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
    elif kind in _NAMED_QUERY_CLASSES:
        query = _process_object(
            statement=stmt,
            dialect=dialect,
            object_mapping=object_mapping,
            statement_index=statement_index,
            query_class=_NAMED_QUERY_CLASSES[kind],
        )
    elif kind in _UNREGISTERED_QUERY_CLASSES:
        query = _process_unregistered(
            statement=stmt,
            dialect=dialect,
            object_mapping=object_mapping,
            statement_index=statement_index,
            query_class=_UNREGISTERED_QUERY_CLASSES[kind],
        )
    else:
        try:
            query = _process_unnamed(
                statement=stmt, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
            )
        except exception.UnsupportedFeatureError:
            # No handler for this statement; collect_queries counts it as unknown
            return None

    if query is None:
        return None

    # Store the original query
    holder = q.QueryHolder(original=query)
    if parent_holder:
        parent_holder.add_downstream_holder(holder)

    # This is a key point. There are two execution paths:
    # - Top-down. The parent is transformed first, and then its children are collected and transformed.
    # - Bottom-up. The children are collected and transformed, and then the parent is transformed.
    if isinstance(query, TRANSFORM_BEFORE_COLLECT):
        # Immediately transform queries so that subsequent statements can use their values
        do_transform_query(holder)
        if holder.transformed:
            _collect_sequential_children(holder.transformed, holder, dialect, object_mapping)
    else:
        # Collect all children before transformations (e.g. to inline UDF calls)
        _resolve_call_sites(query, holder, dialect, object_mapping)
        _collect_structural_children(query, holder, dialect, object_mapping)
        for child_holder in holder.get_all_holders():
            if child_holder.transformed is None:
                do_transform_query(child_holder)

    return holder


def _classify_statement(statement: exp.Expr, dialect: str) -> tuple[exp.Expr, str, bool]:
    """
    Classify a statement into a (statement, kind, is_supported) tuple.
    The returned statement may differ from the input (e.g. a parenthesised query is unwrapped).
    An unrecognised command has an empty kind and is not supported.
    """
    if isinstance(statement, exp.Command):
        kind, supported = classify.classify_command(statement, dialect)
        return statement, kind, bool(kind) and supported

    statement, kind = classify.determine_query_kind(statement, dialect)
    return statement, kind, True


def do_transform_query(query_holder: q.QueryHolder) -> None:
    """
    Calls the Transformer for a query. This converts a query into a normalized form.
    """
    query = query_holder.original

    if isinstance(query, (q.ExecuteQuery, q.ExecuteDynamicQuery)):
        # Get the EXECUTE's underlying query that was created via PREPARE
        resolved = _resolve_execute(query)
        if resolved is None:
            return
        query = resolved

    transformed_statement = transformer.transform_statement(query)

    kwargs: dict[str, t.Any] = {}
    if isinstance(query, (q.CTASQuery, q.ViewQuery)) and isinstance(transformed_statement, exp.Create):
        # The new table's columns are known once its SELECT has been transformed (e.g. its stars are expanded)
        col_defs = _determine_column_defs(transformed_statement, query.dialect)
        _register_created_table(query, col_defs)
        kwargs["columns"] = col_defs

    transformed_query = _build_transformed_query(
        original_query=query, transformed_statement=transformed_statement, **kwargs
    )
    query_holder.set_transformed_query(query=transformed_query)

    # Set the variables here
    variables.set_variables_in_scope(query=transformed_query)


def _resolve_execute(query: q.ExecuteQuery | q.ExecuteDynamicQuery) -> q.Query | None:
    """
    Build the q.Query for the statement that an EXECUTE stands for.

    Example:
        q.PrepareQuery(PREPARE stmt AS INSERT INTO target SELECT name FROM source)
        q.ExecuteQuery(EXECUTE stmt)
        ->
        q.InsertQuery(INSERT INTO target SELECT name FROM source)

    Returns None if the statement could not be resolved (a dynamic EXECUTE of an unresolvable command).
    """
    statement: exp.Expr | None
    if isinstance(query, q.ExecuteQuery):
        statement = dynamic_sql.resolve_execute_statement(
            execute_name=query.parameters.name,
            execute_arguments=query.parameters.arguments,
            object_mapping=query.object_mapping,
        )
    else:
        statement = dynamic_sql.resolve_dynamic_sql_command(
            command=query.command,
            using=query.using,
            object_mapping=query.object_mapping,
            dialect=query.dialect,
            error_statement=query.statement,
        )
        if statement is None:
            return None

    cls = _EXECUTE_PLAN_QUERY_CLASSES.get(type(statement))
    if cls is None:
        raise exception.UnsupportedFeatureError(
            f"EXECUTE of a prepared statement of type '{type(statement)}' is not supported."
        )

    return _make_query(cls, statement, from_query=query, statement_index=query._index)


def _register_created_table(query: q.CTASQuery | q.ViewQuery, col_defs: list[exp.ColumnDef]) -> None:
    """
    Set the columns of a CTAS or view and store it in the object mapping so that later statements can read it.

    Example:
        CREATE TABLE t AS SELECT * FROM src  (src has columns a, b)
        ->
        table `t` is registered with columns a, b
    """
    query.set_column_defs(col_defs)
    query.object_mapping.add_query(
        query=query,
        column_mapping=query.get_column_names_with_types(include_system=True),
    )
    query.refresh_source_and_target_info()


def _build_transformed_query(original_query: q.Query, transformed_statement: exp.Expr, **kwargs: t.Any) -> q.Query:
    """
    Create a new q.Query instance whose statement is the transformed expression.
    Statements converted to INSERT become an q.InsertQuery. Otherwise the q.Query subclass is kept.
    """
    cls = q.InsertQuery if isinstance(transformed_statement, exp.Insert) else type(original_query)

    return _make_query(
        cls, transformed_statement, from_query=original_query, statement_index=original_query._index, **kwargs
    )


def _make_query(
    query_class: type[q.Query], statement: exp.Expr, from_query: q.Query, statement_index: int, **kwargs: t.Any
) -> q.Query:
    """
    Create a q.Query that shares its dialect and object mapping with an existing query.
    """
    return query_class(
        statement=statement,
        dialect=from_query.dialect,
        object_mapping=from_query.object_mapping,
        statement_index=statement_index,
        **kwargs,
    )


def _attach_child_to_holder(parent_holder: q.QueryHolder, query: q.Query) -> q.QueryHolder:
    """
    Wrap a query in a new q.QueryHolder and attach it as a downstream holder of the parent.
    """
    holder = q.QueryHolder(original=query)
    parent_holder.add_downstream_holder(holder)
    return holder


def _resolve_call_sites(
    query: q.Query,
    holder: q.QueryHolder,
    dialect: str,
    object_mapping: mappings.ObjectMapping,
) -> None:
    """
    Resolve and substitute function, procedure, or prepared statement call sites within a query.
    Extract child statements and inline user-defined functions into downstream query holders.
    """
    subst_statements: list[exp.Expr] = []
    call_scope_pushed = False
    if isinstance(query, q.CallQuery):
        subst_statements, bindings = parameters.resolve_call_statements(query=query)
        object_mapping.variables.push_scope(bindings)
        call_scope_pushed = True
    elif isinstance(query, q.DoQuery):
        subst_statements = query.inner_statements
    elif isinstance(query, q.UserDefinedFunctionQuery):
        return
    else:
        annotate_types(query.statement, dialect=dialect, schema=object_mapping)
        rewrite_functional_notation_columns(query.statement, object_mapping)

        for subst_stmt, stmt_index in udf.inline_udf_calls(query):
            process_statement(subst_stmt, dialect, object_mapping, stmt_index, parent_holder=holder)

    for i, stmt in enumerate(subst_statements):
        process_statement(stmt, dialect, object_mapping, i, parent_holder=holder)

    if call_scope_pushed:
        object_mapping.variables.pop_scope(write_back=True)


def _collect_sequential_children(
    query: q.Query, holder: q.QueryHolder, dialect: str, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Collect queries inside a dynamic SQL block.
    This transforms queries as soon as they are discovered, allowing subsequent queries
    to use their results (e.g. variables/state).
    """
    if isinstance(query, (q.BlockQuery, q.ForInQuery, q.LoopQuery, q.WhileQuery)):
        object_mapping.variables.push_block()

    if isinstance(query, q.BlockQuery):
        statement_idx = 0
        for item in query.declare_statements:
            process_statement(item, dialect, object_mapping, statement_idx, parent_holder=holder)
            statement_idx += 1

        for block_expr in query.inner_statements:
            process_statement(block_expr, dialect, object_mapping, statement_idx, parent_holder=holder)
            statement_idx += 1

        if query.exception_statement:
            process_statement(query.exception_statement, dialect, object_mapping, statement_idx, parent_holder=holder)
            statement_idx += 1

    elif isinstance(query, q.ExceptionQuery):
        statement_idx = 0
        for when in query.whens:
            for stmt in when.args.get("then") or []:
                process_statement(stmt, dialect, object_mapping, statement_idx, parent_holder=holder)
                statement_idx += 1

    elif isinstance(query, q.ForInQuery):
        if query.is_range:
            target_name = query.target.name
            statement_idx = 0
            # Loop over the inner statements N times (where N = the loop count)
            for loop_val in query.range_values():
                val_expr = exp.Neg(this=exp.Literal.number(-loop_val)) if loop_val < 0 else exp.Literal.number(loop_val)
                object_mapping.variables.declare_variable(target_name, val_expr)

                for stmt in query.inner_statements:
                    stmt_copy = expression.copy_expression(stmt)
                    process_statement(stmt_copy, dialect, object_mapping, statement_idx, parent_holder=holder)
                    statement_idx += 1
        else:
            if query.query is not None:
                process_statement(query.query, dialect, object_mapping, 0, parent_holder=holder)

            for i, stmt in enumerate(query.inner_statements):
                process_statement(stmt, dialect, object_mapping, i + 1, parent_holder=holder)

    elif isinstance(query, (q.IfQuery, q.CaseQuery)):
        statement_idx = 0
        for branch in query.branches:
            for stmt in branch.args.get("then") or []:
                process_statement(stmt, dialect, object_mapping, statement_idx, parent_holder=holder)
                statement_idx += 1
        for stmt in query.default_statements:
            process_statement(stmt, dialect, object_mapping, statement_idx, parent_holder=holder)
            statement_idx += 1

    elif isinstance(query, (q.LoopQuery, q.WhileQuery)):
        for i, stmt in enumerate(query.inner_statements):
            process_statement(stmt, dialect, object_mapping, i + 1, parent_holder=holder)

    if isinstance(query, (q.BlockQuery, q.ForInQuery, q.LoopQuery, q.WhileQuery)):
        object_mapping.variables.pop_block()


def _collect_structural_children(
    query: q.Query, holder: q.QueryHolder, dialect: str, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Collect 'structural' children of a query. These are purely structural decompositions of an
    already-parsed statement, such as a MERGE's child INSERT/UPDATE statements, or a CTE with an INSERT.
    """
    if isinstance(query, q.InsertQuery):
        _collect_insert_children(query, holder)
    elif isinstance(query, q.MergeQuery):
        _collect_merge_children(query, holder)
    elif isinstance(query, q.MultitableInsertQuery):
        _collect_multitable_insert_children(query, holder)

    if isinstance(query, (q.InsertQuery, q.UpdateQuery, q.DeleteQuery)):
        _collect_output_into_children(query, holder)

    if not isinstance(query, (q.CopyQuery, q.PutQuery)):
        _collect_writable_cte_queries(query, holder, dialect, object_mapping)

    for child_holder in list(holder.downstream_holders):
        _collect_structural_children(child_holder.original, child_holder, dialect, object_mapping)


def _collect_writable_cte_queries(
    parent_query: q.Query, parent_holder: q.QueryHolder, dialect: str, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Collect any writable (DML) CTEs and attach them as downstream holders to the parent query.

    If this query is of the form:
        WITH cte AS (
            INSERT ... RETURNING ...
        )
        INSERT INTO ...

    then the outer and inner queries form a parent-child relationship.
    The inner query is left as-is and copied, while the outer query transformer its
    inner query's SELECT columns with the RETURNING columns. This is so that
    the lineage functions collect the right columns during expression traversal.
    The two queries are processed independently later.
    """
    ctes = parent_query.get_ctes()
    if any(isinstance(cte.this, exp.DML) for cte in ctes):
        if not object_mapping.dialect_config.SUPPORTS_DATA_MODIFYING_CTES:
            raise exception.UnsupportedFeatureError(f"Data-modifying CTEs are not supported for dialect '{dialect}'.")

        expander.expand_writable_cte_returning_stars(ctes, object_mapping)

    for i, cte in enumerate(ctes):
        cte_expr = cte.this

        if not isinstance(cte_expr, exp.DML):
            continue

        if not object_mapping.dialect_config.SUPPORTS_DATA_MODIFYING_CTES:
            raise exception.UnsupportedFeatureError(f"Data-modifying CTEs are not supported for dialect '{dialect}'.")

        cte_expr = _attach_sibling_ctes(cte_expr, parent_query.get_ctes()[:i], object_mapping)
        query = _process_unnamed(cte_expr, dialect, object_mapping, i)
        # Detach the query in the AST so that certain transformations work later
        _attach_child_to_holder(parent_holder, query)


def _attach_sibling_ctes(
    cte_expr: exp.Expr, preceding_ctes: list[exp.CTE], object_mapping: mappings.ObjectMapping
) -> exp.Expr:
    """
    Give a writable CTE's DML statement a copy of the preceding CTEs of its parent, so that it can read them.
    A preceding writable CTE is given as `SELECT <RETURNING expressions> FROM <target table>`.

    Example: for `WITH s AS (SELECT a FROM t), m AS (INSERT INTO x SELECT a FROM s RETURNING a) ...`,
    the child INSERT becomes `WITH s AS (SELECT a FROM t) INSERT INTO x SELECT a FROM s RETURNING a`.
    """
    siblings = []
    for cte in preceding_ctes:
        sibling = cte.copy()
        if isinstance(sibling.this, exp.DML):
            dml = sibling.this
            target = dml.this if isinstance(dml, (exp.Update, exp.Delete)) else dml.find(exp.Table)
            if target is None or not expander.rewrite_returning_as_select(sibling, target.copy(), object_mapping):
                continue

        siblings.append(sibling)

    if not siblings:
        return cte_expr

    own_with = cte_expr.args.get("with_")
    if own_with:
        siblings.extend(own_with.expressions)

    cte_expr.set("with_", exp.With(expressions=siblings))
    return cte_expr


def _collect_insert_children(query: q.InsertQuery, parent_holder: q.QueryHolder) -> None:
    """
    Collect any additional queries inside an INSERT. For Postgres, this is 'INSERT .. ON CONFLICT DO UPDATE'.
    """
    if not isinstance(query.statement, exp.Insert):
        return

    on_conflict = query.statement.args.get("conflict")
    if not isinstance(on_conflict, exp.OnConflict) or on_conflict.args["action"].name == "DO NOTHING":
        return

    update_query = _make_query(
        q.UpdateQuery, on_conflict, from_query=query, statement_index=0, table=query.get_target_as_table()
    )
    _attach_child_to_holder(parent_holder, update_query)


def _collect_output_into_children(
    query: q.InsertQuery | q.UpdateQuery | q.DeleteQuery, parent_holder: q.QueryHolder
) -> None:
    """
    Collect the T-SQL 'OUTPUT <pseudotable>.<col> INTO <table> (<col>)' clause of an INSERT, UPDATE or DELETE
    as a child INSERT. The 'inserted' and 'deleted' pseudotables are mapped to the target table.

    For example, the query:

        INSERT INTO target (name)
        OUTPUT inserted.name INTO audit_log (name)
        SELECT name FROM source;

    has two queries:
        INSERT INTO target (name)
        SELECT name FROM source;
    and
        INSERT INTO audit_log (name)
        SELECT name FROM target;
    """
    statement = query.statement
    if query.dialect != "tsql" and not isinstance(statement, (exp.Insert, exp.Update, exp.Delete)):
        return

    returning = statement.args.get("returning")
    into = returning.args.get("into") if returning else None
    if not returning or not into:
        return

    if isinstance(into, exp.Anonymous):
        # sqlglot parses 'audit_log (name)' as a function call
        target = exp.to_table(into.name, dialect=query.dialect)
        columns = [col.copy() for col in into.expressions]
    else:
        target = into.copy()
        columns = []

    parent_target = query.get_target_as_table()
    expander.expand_output_star(query, statement)

    values = []
    for i, expr in enumerate(returning.expressions):
        expr = expr.transform(
            _map_output_pseudocolumn,
            statement=statement,
            target_alias=parent_target.alias_or_name,
        )
        if columns:
            expr = exp.alias_(expr, columns[i].name)
        values.append(expr)

    select_expr = exp.select(*values).from_(parent_target.copy())
    if isinstance(statement, exp.Update) and (from_clause := statement.args.get("from_")):
        select_expr = select_expr.join(from_clause.this.copy())

    insert_expr = exp.insert(
        expression=select_expr,
        into=target,
        columns=[exp.to_identifier(col.name) for col in columns] or None,
        dialect=query.dialect,
    )
    _attach_child_to_holder(parent_holder, _make_query(q.InsertQuery, insert_expr, from_query=query, statement_index=0))


def _map_output_pseudocolumn(
    node: exp.Expr,
    statement: exp.Insert | exp.Update | exp.Delete,
    target_alias: str,
) -> exp.Expr:
    """
    Map an 'inserted' or 'deleted' pseudocolumn in an OUTPUT clause to an expression on the target table.
    """
    if not isinstance(node, exp.Column) or node.table.lower() not in ("inserted", "deleted"):
        return node

    if node.table.lower() == "inserted" and isinstance(statement, exp.Delete):
        return exp.null()
    if node.table.lower() == "deleted" and isinstance(statement, exp.Insert):
        return exp.null()

    return exp.column(node.name, table=target_alias)


def _collect_merge_children(parent_query: q.MergeQuery, parent_holder: q.QueryHolder) -> None:
    """
    Transform any nested statements (INSERT or UPDATE) into fully qualified queries.

    This is to allow the statements to be processed independently of the parent MERGE query.

    For example, the merge query:

        MERGE INTO fruit.processed AS t
        USING fruit.raw AS s
        ON t.kind = s.kind
        WHEN MATCHED THEN
            UPDATE SET name = s.name
        WHEN NOT MATCHED THEN
            INSERT (label) VALUES (s.kind);

    has 2 nested queries that get transformed into:

        UPDATE fruit.processed AS t
        SET name = s.name
        FROM fruit.raw AS t
        WHERE t.kind = s.kind

        INSERT INTO fruit.processed t
        SELECT s.kind as label
        FROM fruit.raw s;
    """
    merge = parent_query
    parent_expr = parent_query.statement
    whens = [when.args["then"] for when in parent_expr.args["whens"].expressions]

    for i, when in enumerate(whens):
        # Ensure the full expression tree is kept
        when_expr = expression.copy_expression(when)

        if isinstance(when_expr, exp.Update):
            update_query = _make_query(
                q.UpdateQuery, when_expr, from_query=parent_query, statement_index=i, table=merge.get_target_as_table()
            )
            _attach_child_to_holder(parent_holder, update_query)

        elif isinstance(when_expr, exp.Insert):
            insert_query = _make_query(
                q.InsertQuery, when_expr, from_query=parent_query, statement_index=i, table=merge.get_target_as_table()
            )
            insert_query.target_info = merge.target_info
            _attach_child_to_holder(parent_holder, insert_query)


def _collect_multitable_insert_children(parent_query: q.MultitableInsertQuery, parent_holder: q.QueryHolder) -> None:
    """
    Extract the ConditionalInsert (exp.Insert) branches from a Multitable INSERT statement.
    """
    statement = parent_query.statement
    for i, branch in enumerate(statement.expressions):
        if not isinstance(branch, exp.ConditionalInsert):
            continue

        insert_expr = branch.this
        if not isinstance(insert_expr, exp.Insert):
            continue

        copied_expr = expression.copy_expression(insert_expr)

        if not copied_expr.expression and not copied_expr.args.get("source"):
            # If the branch doesn't have its own source, use the parent's shared source.
            # This happens in Snowflake multi-table inserts without explicit VALUES.
            copied_expr.set("expression", parent_query.get_source_info().expression)

        _attach_child_to_holder(
            parent_holder, _make_query(q.InsertQuery, copied_expr, from_query=parent_query, statement_index=i)
        )


_UNNAMED_TYPE_MAP: dict[type, type] = {
    exp.Insert: q.InsertQuery,
    exp.Update: q.UpdateQuery,
    exp.Merge: q.MergeQuery,
    exp.MultitableInserts: q.MultitableInsertQuery,
    exp.Delete: q.DeleteQuery,
    exp.Select: q.SelectQuery,
    exp.Union: q.SelectQuery,
    exp.Copy: q.CopyQuery,
    exp.Values: q.ValuesQuery,
    exp.Put: q.PutQuery,
    exp.Set: q.SetQuery,
    exp.Use: q.UseQuery,
    # PL/pgSQL
    pgexp.PGBlock: q.BlockQuery,
    pgexp.PGCase: q.CaseQuery,
    pgexp.PGDeclareItem: q.AssignmentQuery,
    pgexp.PGException: q.ExceptionQuery,
    pgexp.PGFetch: q.FetchQuery,
    pgexp.PGForIn: q.ForInQuery,
    pgexp.PGIf: q.IfQuery,
    pgexp.PGOpen: q.OpenQuery,
    pgexp.PGPerform: q.PerformQuery,
    pgexp.PGUpdate: q.UpdateQuery,
    pgexp.PGExecute: q.ExecuteDynamicQuery,
    pgexp.PGLoop: q.LoopQuery,
    exp.PropertyEQ: q.AssignmentQuery,
    exp.Declare: q.AssignmentQuery,
    exp.WhileBlock: q.WhileQuery,
}


# The q.Query class of an exp.Command, keyed by its upper-cased command name
_COMMAND_TYPE_MAP: dict[str, type] = {
    "CALL": q.CallQuery,
    "DO": q.DoQuery,
    "EXECUTE": q.ExecuteQuery,
    "SET": q.SetQuery,
    "RESET": q.ResetQuery,
}


def _process_unnamed(
    statement: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> q.Query:
    """
    Process an unnamed statement - one not inside a 'CREATE <name>' statement.
    """
    query_class = _UNNAMED_TYPE_MAP.get(type(statement))
    if query_class is not None:
        query = query_class(
            statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
        if isinstance(query, q.DeleteQuery) and not statement.find(exp.Insert, exp.Update, exp.Merge):
            logger.warning(
                "Skipping statement: A DELETE query must have a data-modifying statement, "
                "such as an INSERT, to contain lineage."
            )
        return query

    if isinstance(statement, exp.Command):
        command = "DO" if statement.name.upper() == "DO" else statement.this.upper()
        query_class = _COMMAND_TYPE_MAP.get(command)
        if query_class is not None:
            return query_class(
                statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
            )

    if isinstance(statement, exp.Create):
        if statement.kind == "TABLE":
            if classify.is_ctas_expression(statement.expression) or statement.find(exp.ExecuteAsProperty):
                return _process_views_and_ctas(statement, dialect, object_mapping, statement_index)
            else:
                return _process_table(statement, dialect, object_mapping, statement_index)
        elif statement.kind == "VIEW":
            return _process_views_and_ctas(statement, dialect, object_mapping, statement_index)

    raise exception.UnsupportedFeatureError(f"Statement of type '{type(statement)}' does not have a collector.")


def _process_table(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> q.TableQuery:
    """
    Process a 'CREATE TABLE' statement.
    """
    query = q.TableQuery(
        statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
    )
    query.set_column_defs()
    object_mapping.add_query(
        query=query,
        column_mapping=query.get_column_names_with_types(include_system=True),
    )
    query.refresh_source_and_target_info()
    return query


def _process_sequence(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> q.SequenceQuery:
    """
    Process a 'CREATE SEQUENCE' statement.
    """
    query = q.SequenceQuery(
        statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
    )
    object_mapping.add_query(query=query)
    return query


def _process_views_and_ctas(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> q.Query:
    """
    Process a `CREATE VIEW/TABLE AS ...` statement.
    The new table is registered, with its columns, after the Transformer has run (see do_transform_query()).
    """
    if statement.kind == "TABLE" and isinstance(statement.expression, exp.Subquery):
        # CREATE TABLE ... AS (SELECT ...) -> CREATE TABLE ... AS SELECT ...
        statement.set("expression", statement.expression.unnest())

    if statement.kind == "VIEW":
        # CREATE VIEW ...
        return q.ViewQuery(
            statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
    if statement.kind == "TABLE":
        # CREATE TABLE AS ...
        return q.CTASQuery(
            statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
    raise exception.UnsupportedFeatureError(message=f"Unhandled statement kind: {statement.kind}")


def _process_functions(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> q.Query:
    """
    Process a "CREATE FUNCTION" statement.
    """
    query = q.UserDefinedFunctionQuery(
        statement=statement,
        dialect=dialect,
        object_mapping=object_mapping,
        statement_index=statement_index,
    )
    object_mapping.add_query(query, column_mapping=query.get_column_names_with_types(include_system=True))

    return query


def _process_object(
    statement: exp.Expr,
    dialect: str,
    object_mapping: mappings.ObjectMapping,
    statement_index: int,
    query_class: t.Callable[..., q.Query],
) -> q.Query:
    """
    Process a statement that creates a named object (e.g. trigger, procedure, schema) and store it in the mapping.
    """
    query = query_class(
        statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
    )
    object_mapping.add_query(query)
    return query


def _process_unregistered(
    statement: exp.Expr,
    dialect: str,
    object_mapping: mappings.ObjectMapping,
    statement_index: int,
    query_class: t.Callable[..., q.Query],
) -> q.Query:
    """
    Process a statement without a named target. It is not stored in the mapping, as it cannot be looked up by name.
    """
    return query_class(
        statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
    )


def _determine_column_defs(statement: exp.Create, dialect: str) -> list[exp.ColumnDef]:
    """
    Determine the column definitions (name and type) of the table or view created by a transformed CREATE statement.

    Example:
        CREATE TABLE t AS SELECT src.a AS a, src.b AS b FROM src
        ->
        [a <type of src.a>, b <type of src.b>]
    """
    if dialect == "mysql" and expander.is_ctas_query(statement):
        # MySQL CREATE TABLE x (a, b) SELECT ...: the target columns already include the appended SELECT columns
        return list(statement.this.expressions)

    return [exp.ColumnDef(this=exp.to_identifier(s.alias), kind=s.type) for s in statement.selects]


_QUERY_PROCESSORS: dict[str, t.Callable] = {
    "table": _process_table,
    "ctas": _process_views_and_ctas,
    "view": _process_views_and_ctas,
    "sequence": _process_sequence,
    "function": _process_functions,
}


def _is_unnamed_kind(kind: str) -> bool:
    return (
        kind not in _QUERY_PROCESSORS and kind not in _NAMED_QUERY_CLASSES and kind not in _UNREGISTERED_QUERY_CLASSES
    )


def _parse_statements(text: str, dialect: str) -> list[exp.Expr | None]:
    """
    Parse a set of SQL statements using sqlglot.
    """
    return sqlglot.parse(text, dialect=dialect)


def _split_combined_statements(parsed: t.Sequence[exp.Expr | None]) -> t.Sequence[exp.Expr | None]:
    """
    Workaround for sqlglot incorrectly bundling statements following a block-based CREATE.
    For example, with the statement "CREATE PROCEDURE .. BEGIN .. END; CALL();" the CALL()
    is included with the procedure definition.
    """
    new_parsed: list[exp.Expr | None] = []
    for stmt in parsed:
        if isinstance(stmt, exp.Create) and isinstance(stmt.args.get("expression"), exp.Block):
            block = stmt.args["expression"]
            end_index = -1
            for i, expr in enumerate(block.expressions):
                if isinstance(expr, exp.EndStatement):
                    end_index = i
                    break

            # Separate the statements
            if end_index != -1 and end_index < len(block.expressions) - 1:
                extra = block.expressions[end_index + 1 :]
                block.set("expressions", block.expressions[: end_index + 1])
                new_parsed.append(stmt)
                new_parsed.extend(_split_combined_statements(extra))
                continue

        new_parsed.append(stmt)
    return new_parsed
