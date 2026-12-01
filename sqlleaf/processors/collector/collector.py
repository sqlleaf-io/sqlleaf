import logging
import typing as t
from dataclasses import dataclass, field

import sqlglot
from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.normalize_identifiers import normalize_identifiers

from sqlleaf import exception, mappings, typing, util
from sqlleaf.dialects.base import DialectConfig
from sqlleaf.dialects.loader import get_object_ddl, get_schema_ddl
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import *
from sqlleaf.processors.collector.classify import (
    _classify_command,
    _determine_query_kind,
    is_ctas_expression,
)
from sqlleaf.processors.substitutor import substitute
from sqlleaf.processors.transformer import transformer
from sqlleaf.processors.transformer.expressions import simplify_row_in_values

logger = logging.getLogger("sqlleaf")

IMMEDIATE_TRANSFORM = (BlockQuery, CaseQuery, ExceptionQuery, ForInQuery, IfQuery, LoopQuery, OpenQuery, WhileQuery)

"""
Parses text for SQL statements and collects them into Query models.
"""


@dataclass(frozen=True)
class CollectQueryResult:
    queries: list[QueryHolder] = field(default_factory=list)  # Successfully processed, top-level queries
    unknown: dict[str, int] = field(default_factory=dict)  # Unsupported by sqlleaf (no handler)
    unsupported: list[tuple[int, exp.Expr]] = field(default_factory=list)  # Unsupported by sqlglot (no grammar)


def process_statement(
    statement: exp.Expr,
    dialect: str,
    object_mapping: mappings.ObjectMapping,
    statement_index: int,
    kind: str = "",
    parent_holder: QueryHolder = None,
) -> QueryHolder | None:
    """
    Classify, transform, and build a query holder for a single statement.
    """
    if dialect == "tsql":
        statement = util.restore_temporary_prefix(statement)

    if not kind:
        if isinstance(statement, exp.Command):
            kind, supported = _classify_command(statement, dialect)
            if not kind or not supported:
                return None
        if not kind:
            statement, kind = _determine_query_kind(statement, dialect)

    stmt = normalize_identifiers(statement, dialect=dialect, store_original_column_identifiers=True)
    stmt = _unnest_values_inside_select(stmt, dialect=dialect)

    if kind != "set" and object_mapping.variables.get_variables():
        stmt = substitute.substitute_session_variables(stmt, object_mapping.variables.get_variables())

    processor = _get_query_processor(kind)
    if processor is _process_unnamed:
        try:
            query: Query | None = _process_unnamed(
                statement=stmt, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
            )
        except exception.UnsupportedFeatureError:
            # No handler for this statement; collect_queries counts it as unknown
            return None
    else:
        query = processor(
            statement=stmt, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
    if query is None:
        return None

    holder = QueryHolder(original=query)
    if parent_holder:
        parent_holder.add_downstream_holder(holder)

    if isinstance(query, IMMEDIATE_TRANSFORM):
        # Immediately transform queries inside a dynamic SQL block so that subsequent statements can used their values
        transformer.transform_query(holder)
        _collect_sequential_children(holder.transformed, holder, dialect, object_mapping)
    else:
        _resolve_call_sites(query, holder, dialect, object_mapping)
        _collect_structural_children(query, holder, dialect, object_mapping)
        for child_holder in holder.get_all_holders():
            if child_holder.transformed is None:
                transformer.transform_query(child_holder)

    return holder


def _resolve_call_sites(
    query: Query,
    holder: QueryHolder,
    dialect: str,
    object_mapping: mappings.ObjectMapping,
) -> None:
    """
    Resolve and substitute function, procedure, or prepared statement call sites within a query.
    Extract child statements and inline user-defined functions into downstream query holders.
    """
    subst_statements: list[exp.Expr] = []
    call_scope_pushed = False
    if isinstance(query, CallQuery):
        subst_statements, bindings = substitute.substitute_call(query=query)
        object_mapping.variables.push_scope(bindings)
        call_scope_pushed = True
    elif isinstance(query, DoQuery):
        subst_statements = query.inner_statements
    elif isinstance(query, ExecuteQuery):
        subst_statements = substitute.substitute_execute(query=query)
    elif isinstance(query, ExecuteDynamicQuery):
        subst_statements = substitute.substitute_execute_dynamic(query=query)
    elif isinstance(query, CTASQuery) and query.source_info.type == typing.SqlObjectType.PREPARED_STATEMENT:
        subst_statements = [substitute.substitute_ctas_execute(query=query)]
    elif isinstance(query, UserDefinedFunctionQuery):
        return
    else:
        annotate_types(query.statement, dialect=dialect, schema=object_mapping)

        for subst_stmt, stmt_index in substitute.substitute_udf(query):
            process_statement(subst_stmt, dialect, object_mapping, stmt_index, parent_holder=holder)

    parent_index = query.get_statement_index()

    for i, stmt in enumerate(subst_statements):
        process_statement(stmt, dialect, object_mapping, f"{parent_index}:{i}", parent_holder=holder)

    if call_scope_pushed:
        object_mapping.variables.pop_scope(write_back=True)


def _collect_sequential_children(
    query: Query, holder: QueryHolder, dialect: str, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Collect queries inside a dynamic SQL block.
    This transforms queries as soon as they are discovered, allowing subsequent queries
    to use their results (e.g. variables/state).
    """
    if isinstance(query, (BlockQuery, ForInQuery, LoopQuery, WhileQuery)):
        object_mapping.variables.push_block()

    if isinstance(query, BlockQuery):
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

    elif isinstance(query, ExceptionQuery):
        statement_idx = 0
        for when in query.whens:
            for stmt in when.args.get("then") or []:
                process_statement(stmt, dialect, object_mapping, statement_idx, parent_holder=holder)
                statement_idx += 1

    elif isinstance(query, ForInQuery):
        if query.is_range:
            target_name = query.target.name
            statement_idx = 0
            # Loop over the inner statements N times (where N = the loop count)
            for loop_val in query.range_values():
                val_expr = exp.Neg(this=exp.Literal.number(-loop_val)) if loop_val < 0 else exp.Literal.number(loop_val)
                object_mapping.variables.declare_variable(target_name, val_expr)

                for stmt in query.inner_statements:
                    stmt_copy = util.copy_expression(stmt)
                    process_statement(stmt_copy, dialect, object_mapping, statement_idx, parent_holder=holder)
                    statement_idx += 1
        else:
            if query.query is not None:
                process_statement(query.query, dialect, object_mapping, 0, parent_holder=holder)

            for i, stmt in enumerate(query.inner_statements):
                process_statement(stmt, dialect, object_mapping, i + 1, parent_holder=holder)

    elif isinstance(query, (IfQuery, CaseQuery)):
        statement_idx = 0
        for branch in query.branches:
            for stmt in branch.args.get("then") or []:
                process_statement(stmt, dialect, object_mapping, statement_idx, parent_holder=holder)
                statement_idx += 1
        for stmt in query.default_statements:
            process_statement(stmt, dialect, object_mapping, statement_idx, parent_holder=holder)
            statement_idx += 1

    elif isinstance(query, (LoopQuery, WhileQuery)):
        for i, stmt in enumerate(query.inner_statements):
            process_statement(stmt, dialect, object_mapping, i + 1, parent_holder=holder)

    if isinstance(query, (BlockQuery, ForInQuery, LoopQuery, WhileQuery)):
        object_mapping.variables.pop_block()


def _collect_structural_children(
    query: Query, holder: QueryHolder, dialect: str, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Collect 'structural' children of a query. These are purely structural decompositions of an
    already-parsed statement, such as a MERGE's child INSERT/UPDATE statements, or a CTE with an INSERT.
    """
    if isinstance(query, InsertQuery):
        _collect_insert_children(query, holder, object_mapping)
    elif isinstance(query, MergeQuery):
        _collect_merge_children(query, holder, object_mapping)
    elif isinstance(query, MultitableInsertQuery):
        _collect_multitable_insert_children(query, holder, object_mapping)

    if isinstance(query, (InsertQuery, UpdateQuery, DeleteQuery)):
        _collect_output_into_children(query, holder, object_mapping)

    if not isinstance(query, (CopyQuery, PutQuery)):
        _collect_writable_cte_queries(query, holder, dialect, object_mapping)

    for child_holder in list(holder.downstream_holders):
        _collect_structural_children(child_holder.original, child_holder, dialect, object_mapping)


def collect_queries(text: str, dialect: str, object_mapping: mappings.ObjectMapping) -> CollectQueryResult:
    """
    Parse a series of SQL statements provided as text.
    This includes tables, views, procedures, functions, sequences, etc.

    Each query may contain multiple child queries. For example, a stored procedure often
    has multiple individual queries; or a MERGE query has INSERTs or UPDATEs in its WHEN clauses.

    The statements must be provided in the order in which they depend on each other.
    If B depends on A, A must be created before B.
    """
    queries: list[QueryHolder] = []
    unknown: dict[str, int] = {}
    unsupported: list[tuple[int, exp.Expr]] = []

    parsed = _split_combined_statements(_parse_statements(text, dialect=dialect))
    for index, stmt in enumerate(parsed):
        if not stmt:
            continue

        kind = ""
        if isinstance(stmt, exp.Command):
            kind, supported = _classify_command(stmt, dialect)
            if not kind:
                logger.warning(f"Unsupported statement: {stmt.sql(dialect=dialect)}")
                unsupported.append((index, stmt))
                continue
            if not supported:
                unsupported.append((index, stmt))
                continue

        if not kind:
            stmt, kind = _determine_query_kind(stmt, dialect)

        holder = process_statement(stmt, dialect, object_mapping, statement_index=index, kind=kind)
        if holder is not None:
            queries.append(holder)
        elif _get_query_processor(kind) is _process_unnamed:
            unknown[kind] = unknown[kind] + 1 if kind in unknown else 1

    return CollectQueryResult(queries=queries, unknown=unknown, unsupported=unsupported)


def _collect_writable_cte_queries(
    parent_query: Query, parent_holder: QueryHolder, dialect: str, object_mapping: mappings.ObjectMapping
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
    for i, cte in enumerate(parent_query.get_ctes()):
        cte_expr = cte.this

        if isinstance(cte_expr, (exp.Select, exp.Union)):
            continue

        query = _process_unnamed(cte_expr, dialect, object_mapping, i)
        # Detach the query in the AST so that certain transformations work later
        downstream_holder = QueryHolder(original=query)
        parent_holder.add_downstream_holder(downstream_holder)


def _collect_insert_children(
    query: InsertQuery, parent_holder: QueryHolder, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Collect any additional queries inside an INSERT. For Postgres, this is 'INSERT .. ON CONFLICT DO UPDATE'.
    """
    if not isinstance(query.statement, exp.Insert):
        return

    on_conflict = query.statement.args.get("conflict")

    if not isinstance(on_conflict, exp.OnConflict) or on_conflict.args["action"].name == "DO NOTHING":
        return

    update_query = UpdateQuery(
        expr=on_conflict,
        dialect=query.dialect,
        object_mapping=object_mapping,
        statement_index=0,
        table=query.get_target_as_table(),
    )
    downstream_holder = QueryHolder(original=update_query)
    parent_holder.add_downstream_holder(downstream_holder)


def _collect_output_into_children(
    query: InsertQuery | UpdateQuery | DeleteQuery, parent_holder: QueryHolder, object_mapping: mappings.ObjectMapping
) -> None:
    """
    Collect the T-SQL 'OUTPUT <pseudotable>.<col> INTO <table> (<col>)' clause of an INSERT, UPDATE or DELETE
    as a child INSERT. The 'inserted' and 'deleted' pseudotables are mapped to the target table.

    For example, the query:

        INSERT INTO target (name)
        OUTPUT inserted.name INTO audit_log (name)
        SELECT name FROM source;

    has a child query that is transformed into:

        INSERT INTO audit_log (name)
        SELECT target.name AS name FROM target;
    """
    statement = query.statement
    if query.dialect != "tsql" or not isinstance(statement, (exp.Insert, exp.Update, exp.Delete)):
        return

    returning = statement.args.get("returning")
    into = returning.args.get("into") if returning else None
    if not into:
        return

    if isinstance(into, exp.Anonymous):
        # sqlglot parses 'audit_log (name)' as a function call
        target = exp.to_table(into.name, dialect=query.dialect)
        columns = [col.copy() for col in into.expressions]
    else:
        target = into.copy()
        columns = []

    parent_target = query.get_target_as_table()
    table_query = query.object_mapping.lookup_table_query(table=parent_target)
    column_names = [col.name for col in table_query.get_column_defs()]

    values = []
    for i, expr in enumerate(util.expand_output_star(returning.expressions, column_names)):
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
    child_query = InsertQuery(
        expr=insert_expr,
        dialect=query.dialect,
        object_mapping=object_mapping,
        statement_index=0,
    )
    downstream_holder = QueryHolder(original=child_query)
    parent_holder.add_downstream_holder(downstream_holder)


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


def _collect_merge_children(
    parent_query: MergeQuery, parent_holder: QueryHolder, object_mapping: mappings.ObjectMapping
) -> None:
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
        when_expr = util.copy_expression(when)

        if isinstance(when_expr, exp.Update):
            update_query = UpdateQuery(
                expr=when_expr,
                dialect=parent_query.dialect,
                object_mapping=object_mapping,
                statement_index=i,
                table=merge.get_target_as_table(),
            )
            downstream_holder = QueryHolder(original=update_query)
            parent_holder.add_downstream_holder(downstream_holder)

        elif isinstance(when_expr, exp.Insert):
            insert_query = InsertQuery(
                expr=when_expr,
                dialect=parent_query.dialect,
                object_mapping=object_mapping,
                statement_index=i,
                table=merge.get_target_as_table(),
            )
            insert_query.target_info = merge.target_info
            downstream_holder = QueryHolder(original=insert_query)
            parent_holder.add_downstream_holder(downstream_holder)


def _collect_multitable_insert_children(
    parent_query: MultitableInsertQuery, parent_holder: QueryHolder, object_mapping: mappings.ObjectMapping
) -> None:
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

        copied_expr = util.copy_expression(insert_expr)

        if not copied_expr.expression and not copied_expr.args.get("source"):
            # If the branch doesn't have its own source, use the parent's shared source.
            # This happens in Snowflake multi-table inserts without explicit VALUES.
            copied_expr.set("expression", parent_query.source_info.expression)

        child_query = InsertQuery(
            expr=copied_expr,
            dialect=parent_query.dialect,
            object_mapping=object_mapping,
            statement_index=i,
        )
        downstream_holder = QueryHolder(original=child_query)
        parent_holder.add_downstream_holder(downstream_holder)


_UNNAMED_TYPE_MAP: dict[type, type] = {
    exp.Insert: InsertQuery,
    exp.Update: UpdateQuery,
    exp.Merge: MergeQuery,
    exp.MultitableInserts: MultitableInsertQuery,
    exp.Delete: DeleteQuery,
    exp.Select: SelectQuery,
    exp.Union: SelectQuery,
    exp.Copy: CopyQuery,
    exp.Values: ValuesQuery,
    exp.Put: PutQuery,
    exp.Set: SetQuery,
    exp.Use: UseQuery,
    # PL/pgSQL
    pgexp.PGBlock: BlockQuery,
    pgexp.PGCase: CaseQuery,
    pgexp.PGDeclareItem: AssignmentQuery,
    pgexp.PGException: ExceptionQuery,
    pgexp.PGFetch: FetchQuery,
    pgexp.PGForIn: ForInQuery,
    pgexp.PGIf: IfQuery,
    pgexp.PGOpen: OpenQuery,
    pgexp.PGPerform: PerformQuery,
    pgexp.PGExecute: ExecuteDynamicQuery,
    pgexp.PGLoop: LoopQuery,
    exp.PropertyEQ: AssignmentQuery,
    exp.Declare: AssignmentQuery,
    exp.WhileBlock: WhileQuery,
}


def _process_unnamed(
    statement: exp.Expr, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int | str
) -> Query:
    """
    Process an unnamed statement - one not inside a 'CREATE <name>' statement.
    """
    query_class = _UNNAMED_TYPE_MAP.get(type(statement))
    if query_class is not None:
        query = query_class(
            expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
        if isinstance(query, DeleteQuery) and not statement.find(exp.Insert, exp.Update, exp.Merge):
            logger.warning(
                "Skipping statement: A DELETE query must have a data-modifying statement, "
                "such as an INSERT, to contain lineage."
            )
        return query

    if isinstance(statement, exp.Command) and statement.this.upper() == "CALL":
        return CallQuery(
            expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
    if isinstance(statement, exp.Command) and (statement.this.upper() == "DO" or statement.name.upper() == "DO"):
        return DoQuery(expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index)
    if isinstance(statement, exp.Command) and statement.this.upper() == "EXECUTE":
        return ExecuteQuery(
            expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
    if isinstance(statement, exp.Command) and statement.this.upper() == "SET":
        return SetQuery(
            expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
    if isinstance(statement, exp.Command) and statement.this.upper() == "RESET":
        return ResetQuery(
            expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
    if isinstance(statement, exp.Create):
        if statement.kind == "TABLE":
            if is_ctas_expression(statement.expression) or statement.find(exp.ExecuteAsProperty):
                return _process_views_and_ctas(statement, dialect, object_mapping, statement_index)
            else:
                return _process_tables(statement, dialect, object_mapping, statement_index)
        elif statement.kind == "VIEW":
            return _process_views_and_ctas(statement, dialect, object_mapping, statement_index)

    raise exception.UnsupportedFeatureError(f"Statement of type '{type(statement)}' does not have a collector.")


def _process_tables(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int | str
) -> TableQuery | SequenceQuery | None:
    """
    Process a 'CREATE TABLE' statement.
    """
    query = None

    if statement.kind == "TABLE":
        # CREATE TABLE ...
        query = TableQuery(
            expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
        query.set_column_defs()
        object_mapping.add_table_query(
            query=query,
            column_mapping=query.get_column_names_with_types(include_system=True),
        )
        query.refresh_source_and_target_info()
    elif statement.kind == "SEQUENCE":
        query = SequenceQuery(
            expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
        object_mapping.add_sequence_query(query=query)

    return query


def _process_views_and_ctas(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int | str
) -> Query:
    """
    Convert a series of `CREATE VIEW/TABLE AS ...` SQL DDL statements into sqlglot's MappingSchema
    to extract the table and column details.
    """
    if statement.kind == "TABLE" and isinstance(statement.expression, exp.Subquery):
        # CREATE TABLE ... AS (SELECT ...) -> CREATE TABLE ... AS SELECT ...
        statement.set("expression", statement.expression.unnest())

    util.qualify_and_annotate(statement, dialect, object_mapping, remove_added_aliases=True)
    col_defs = _determine_column_defs(statement, dialect, object_mapping)

    if statement.kind == "VIEW":
        # CREATE VIEW ...
        query = ViewQuery(
            expr=statement,
            dialect=dialect,
            object_mapping=object_mapping,
            columns=col_defs,
            statement_index=statement_index,
        )
    elif statement.kind == "TABLE":
        # CREATE TABLE AS ...
        query = CTASQuery(
            expr=statement,
            dialect=dialect,
            object_mapping=object_mapping,
            columns=col_defs,
            system_columns=DialectConfig(dialect).SYSTEM_COLUMNS,
            statement_index=statement_index,
        )
    else:
        raise exception.UnsupportedFeatureError(message=f"Unhandled statement kind: {statement.kind}")

    object_mapping.add_table_query(
        query=query,
        column_mapping=query.get_column_names_with_types(include_system=True),
    )
    query.refresh_source_and_target_info()
    return query


def _unnest_values_inside_select(statement: exp.Create, dialect: str):
    """
    Replace `SELECT * FROM (VALUES ())` with `VALUES ()`.
    This prevents sqlglot from assigning its own aliases.
    """
    # TODO: this should be done in a transform, checked against self.statement
    for values_expr in statement.find_all(exp.Values):
        simplify_row_in_values(values_expr, dialect)
        parent = values_expr.parent_select
        while isinstance(parent, exp.Select) and parent.is_star and parent.parent_select:
            parent = parent.parent_select

        if parent and parent.parent and parent.is_star:
            # sqlglot converts "SELECT .. UNION VALUES" into "SELECT UNION SELECT * FROM (VALUES ()) AS _values"
            # We undo that transformation (risky, as actual query may have that alias)
            if alias := values_expr.args["alias"]:
                if alias.name != "_values":
                    return statement
                alias.pop()
            parent.replace(values_expr)

    return statement


def _determine_column_defs(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping
) -> list[exp.ColumnDef]:
    """
    Look up the columns for 'y' in 'INSERT INTO x TABLE y'
    """
    if isinstance(statement.expression, exp.Values):
        # CREATE TABLE AS VALUES
        columns = [stmt.name for stmt in statement.this.expressions]
        types = [val.type for val in statement.expression.expressions[0].expressions]

        if not columns:
            columns = util.default_column_index_iterator(dialect, types)

        col_defs = [exp.ColumnDef(this=col_name, kind=col_type) for col_name, col_type in zip(columns, types)]
    elif exec_prop := statement.find(exp.ExecuteAsProperty):
        # CREATE TABLE AS EXECUTE
        plan_name = exec_prop.this.name
        plan_table = exp.to_table(plan_name)
        matched_prepare = object_mapping.lookup_prepare_query(plan_table, raise_on_missing=True)

        source = matched_prepare.statement
        if isinstance(source, exp.Select):
            col_defs = [
                exp.ColumnDef(this=exp.to_identifier(col.alias_or_name), kind=col.unalias().type)
                for col in source.expressions
            ]
        else:
            col_defs = []
    elif dialect == "mysql" and util.is_ctas_query(statement):
        # MySQL CREATE TABLE x (a, b) SELECT ...: target columns first, then the SELECT columns appended to them
        target_defs = list(statement.this.expressions)
        appended = statement.selects[len(target_defs) :]
        col_defs = target_defs + [exp.ColumnDef(this=exp.to_identifier(s.alias), kind=s.type) for s in appended]
    else:
        col_defs = [exp.ColumnDef(this=exp.to_identifier(s.alias), kind=s.type) for s in statement.selects]

    return col_defs


def _process_functions(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    """
    Process a "CREATE FUNCTION" statement.
    """
    query = UserDefinedFunctionQuery(
        expr=statement,
        dialect=dialect,
        object_mapping=object_mapping,
        statement_index=statement_index,
    )
    object_mapping.add_udf_query(query, column_mapping=query.get_column_names_with_types(include_system=True))

    return query


def _process_triggers(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    """
    Process a "CREATE TRIGGER" statement.
    """
    query = TriggerQuery(statement, dialect, object_mapping, statement_index)
    object_mapping.add_trigger_query(query)
    return query


def _process_stored_procedures(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    """
    Process a "CREATE PROCEDURE" statement.
    """
    query = ProcedureQuery(
        expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
    )
    object_mapping.add_procedure_query(query)
    return query


def _process_stage(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    query = StageQuery(statement, dialect, object_mapping=object_mapping, statement_index=statement_index)
    object_mapping.add_stage_query(query)
    return query


def _process_unload(
    statement: exp.Command, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    query = UnloadQuery(statement, dialect, object_mapping, statement_index)
    return query


def _process_replace(
    statement: exp.Command, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    query = ReplaceQuery(statement, dialect, object_mapping, statement_index)
    return query


def _process_prepare(
    statement: exp.Command, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    query = PrepareQuery(statement, dialect, object_mapping, statement_index)
    object_mapping.add_prepare_query(query)
    return query


def _process_execute(
    statement: exp.Command, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    query = ExecuteQuery(statement, dialect, object_mapping, statement_index)
    return query


def _process_type(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    query = TypeQuery(statement, dialect, object_mapping, statement_index)
    object_mapping.add_type_query(query)
    return query


def _process_schema(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    query = SchemaQuery(statement, dialect, object_mapping, statement_index)
    object_mapping.add_schema_query(query)
    return query


def _process_database(
    statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    query = DatabaseQuery(statement, dialect, object_mapping, statement_index)
    object_mapping.add_database_query(query)
    return query


def _process_select_into(
    statement: exp.Select, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
) -> Query:
    return SelectIntoQuery(
        expr=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
    )


_QUERY_PROCESSORS: dict[str, t.Callable] = {
    "table": _process_tables,
    "ctas": _process_views_and_ctas,
    "view": _process_views_and_ctas,
    "sequence": _process_tables,
    "procedure": _process_stored_procedures,
    "function": _process_functions,
    "database": _process_database,
    "select_into": _process_select_into,
    "trigger": _process_triggers,
    "schema": _process_schema,
    "unload": _process_unload,
    "replace": _process_replace,
    "prepare": _process_prepare,
    "execute": _process_execute,
    "stage": _process_stage,
    "type": _process_type,
}


def _get_query_processor(kind: str) -> t.Callable:
    return _QUERY_PROCESSORS.get(kind, _process_unnamed)


def _parse_statements(text: str, dialect: str) -> list[exp.Expr | None]:
    """
    Parse a script with sqlglot. The generic dialect also accepts IN/OUT/INOUT parameter modes.
    """
    if dialect == "":
        raise exception.SqlLeafException("An empty dialect cannot be provided.")

    return sqlglot.parse(text, dialect=dialect)


def _split_combined_statements(parsed: t.Sequence[exp.Expr | None]) -> t.Sequence[exp.Expr]:
    """
    Workaround for sqlglot incorrectly bundling statements following a block-based CREATE.
    For example, with the statement "CREATE PROCEDURE .. BEGIN .. END; CALL();" the CALL()
    is included with the procedure definition.
    """
    new_parsed = []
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


class SystemObjectLoader:
    """
    Looks up and registers system objects from their DDL that sits on disk.
    This is performed lazily per object to avoid parsing overhead at startup.
    """

    def __init__(self, dialect: str) -> None:
        self.dialect = dialect
        # Track visited objects to prevent recursion
        self.attempted_tables: set[tuple[str, str]] = set()
        self.attempted_schemas: set[str] = set()

    def __call__(self, object_mapping: mappings.ObjectMapping, obj: exp.Table, kind: str = "table") -> None:
        if kind == "schema":
            self._load_schema(object_mapping, obj.name)
        else:
            self._load_table(object_mapping, obj)

    def _load_table(self, object_mapping: mappings.ObjectMapping, table: exp.Table) -> None:
        """
        Load a system table/view or a metadata table.
        """
        if not table.db:
            return

        key = (table.db.lower(), table.name.lower())
        if key in self.attempted_tables:
            return
        self.attempted_tables.add(key)

        if ddl := get_object_ddl(table.db, table.name, self.dialect):
            collect_queries(text=ddl, dialect=self.dialect, object_mapping=object_mapping)
        else:
            self._load_metadata_table(object_mapping, table)

    def _load_metadata_table(self, object_mapping: mappings.ObjectMapping, table: exp.Table) -> None:
        """
        Creates and registers a metadata table (e.g. 'my_table$files'), only if its base table is an Iceberg table.
        """
        config = DialectConfig(self.dialect)
        field = config.get_metadata_field(table.name)
        if field is None:
            return

        base_table = exp.table_(table=table.name[: -len(field)], db=table.db, catalog=table.catalog)
        base_query = object_mapping.lookup_table_query(base_table, raise_on_missing=False)
        if not base_query or base_query.table_format != typing.TableFormat.ICEBERG:
            return

        schema = exp.Schema(this=table.copy(), expressions=config.get_metadata_field_column_defs(field))
        create = exp.Create(this=schema, kind="TABLE")
        query = TableQuery(
            expr=create, dialect=self.dialect, object_mapping=object_mapping, statement_index=0, metadata_field=field
        )
        query.set_column_defs()
        object_mapping.add_table_query(
            query=query,
            column_mapping=query.get_column_names_with_types(include_system=True),
        )
        query.refresh_source_and_target_info()

    def _load_schema(self, object_mapping: mappings.ObjectMapping, schema: str) -> None:
        """
        Load a system schema.
        """
        if schema.lower() in self.attempted_schemas:
            return
        self.attempted_schemas.add(schema.lower())

        if ddl := get_schema_ddl(schema, self.dialect):
            collect_queries(text=ddl, dialect=self.dialect, object_mapping=object_mapping)
