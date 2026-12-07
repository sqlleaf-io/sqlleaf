from __future__ import annotations

import logging
import typing as t
from dataclasses import dataclass

from networkx import MultiDiGraph
from sqlglot import exp
from sqlglot.optimizer import Scope, build_scope

if t.TYPE_CHECKING:
    pass

from sqlleaf import exception, mappings, util
from sqlleaf.models.context import GeneratorContext, PositionContext
from sqlleaf.models.hook import Hook
from sqlleaf.models.node import (
    ColumnNode,
    EdgeAttributes,
    NodeAttributes,
    NodeKind,
    TargetNodeType,
)
from sqlleaf.models.node.edges import EdgeSubtype, EdgeType
from sqlleaf.models.query import (
    CTASQuery,
    CopyQuery,
    ExecuteDynamicQuery,
    ExecuteQuery,
    InsertQuery,
    PutQuery,
    Query,
    QueryHolder,
    SelectIntoQuery,
    TableQuery,
    UnloadQuery,
    UpdateQuery,
    ViewQuery,
)
from sqlleaf.processors.generator.dialects.base import BaseGenerator
from sqlleaf.typing import TableOrScopeType, TableType, SqlObjectType
from sqlleaf.util.expression import get_column_index, get_expression_for_column

logger = logging.getLogger("sqlleaf")


def generate_lineage_for_query(query_holder: QueryHolder, graph: MultiDiGraph, hooks: list[Hook]) -> MultiDiGraph:
    """
    Calculate the lineage for an SQL query.

    We collect all the columns from the query's target table, and then iterate
    over sqlglot's abstract syntax tree (AST) to determine the set of nodes
    and transformations used along the path to reach the table's columns.

    Everything is extracted: columns, literals, functions, etc.
    """
    query = query_holder.transformed

    logger.debug("---- Generator ----")
    logger.debug(f"Generating for: {type(query)}")

    statement = query.statement
    logger.debug("Getting lineage for query: %s", statement.sql(dialect=query.dialect))
    logger.debug(repr(statement))

    target_object = query.target_info.expression
    pos_ctx = PositionContext(statement_index=query.statement_index)
    gen_ctx = GeneratorContext(
        graph=graph,
        query=query,
        expr=statement,
        child_node=target_object,
        scope=None,
    )
    generator = BaseGenerator.from_dialect(query.dialect)
    generator.add_hooks(hooks)

    if check_for_put(generator, gen_ctx, pos_ctx):
        return graph

    if check_for_trigger(target_object, query.object_mapping):
        return graph

    if check_for_external_table(generator, gen_ctx, pos_ctx):
        return graph

    if isinstance(query, CopyQuery):
        # Check for a COPY without a SELECT source
        source = query.source_info.expression
        if isinstance(source, exp.Query):
            gen_ctx = gen_ctx.replace(expr=source)
        else:
            generate_lineage_for_copy_without_select(generator, gen_ctx, pos_ctx)
            return graph

    generate_lineage_for_columns(generator, gen_ctx, pos_ctx)

    logger.debug("---- Generator End ----")
    return graph


def generate_lineage_for_columns(
    generator: BaseGenerator,
    gen_ctx: GeneratorContext,
    pos_ctx: PositionContext,
) -> None:
    """
    Generate the lineage for a set of columns from a given table.
    """
    scope = get_scope(statement=gen_ctx.query.source_info.expression.root())
    gen_ctx.scope_positions.calculate(scope)

    target_cte = gen_ctx.query.find_cte_for_table(gen_ctx.query.target_info.expression)
    cte_scope = scope.sources.get(target_cte.alias_or_name) if target_cte else None

    # Process the selected columns
    for selected_node, default_node in generator.iter_child_nodes(gen_ctx, pos_ctx):
        child_node = selected_node or default_node
        if not child_node:
            break

        logger.info(f"Calculating lineage downstream of {child_node.friendly_name}")

        # A column may have both lineage and a default expression; process both.
        # TODO: make this a CLI flag for whether to include these exprs in lineage
        if default_node:
            walk_column_constraints(generator, gen_ctx, pos_ctx, column_node=default_node, include_identity=True)

        if selected_node:
            child_pos_ctx = child_node.ctx
            walk_query_and_build_graph(generator, child_node, scope, gen_ctx, child_pos_ctx)

            if cte_scope:
                # The INSERT target is a CTE: walk its body from the same target node, with edges reversed
                walk_query_and_build_graph(
                    generator, child_node, cte_scope, gen_ctx.replace(reverse_edges=True), child_pos_ctx
                )


def generate_lineage_for_copy_without_select(
    generator: BaseGenerator, gen_ctx: GeneratorContext, pos_ctx: PositionContext
) -> None:
    """
    Generate the lineage for a COPY whose source is not a SELECT, e.g. FROM STDIN or FROM STAGE.
    Source and target columns are paired by name. Table target defaults are processed for every target column,
    mirroring iter_child_nodes(), without calling it.
    """
    query = gen_ctx.query
    source_columns = {c.name: c for c in query.get_sources()}
    target_type = query.target_info.type

    target_slot = query.statement.this
    named_columns = {c.name for c in target_slot.expressions} if isinstance(target_slot, exp.Schema) else None

    select_idx = 0
    for target_column in query.get_targets():
        column_name = target_column.name
        is_selected = column_name in source_columns and (named_columns is None or column_name in named_columns)

        target_node = generator.create_node_from_type(
            object_type=target_type,
            expression=query.target_info.expression,
            column_name=column_name,
            gen_ctx=gen_ctx.replace(expr=target_column),
            pos_ctx=pos_ctx.replace(select_index=select_idx),
        )

        if target_type == SqlObjectType.TABLE:
            walk_column_constraints(
                generator, gen_ctx, pos_ctx, column_node=target_node, include_identity=not is_selected
            )

        if not is_selected:
            continue

        source_column = source_columns[column_name]
        source_expr = (
            query.source_info.expression if query.source_info.type == SqlObjectType.DYNAMODB else source_column
        )
        source_node = generator.create_node_from_type(
            object_type=query.source_info.type,
            expression=query.source_info.expression,
            column_name=column_name,
            gen_ctx=gen_ctx.replace(
                expr=source_expr,
                new_data_type=GeneratorContext.get_data_type_of_expr(source_column),
            ),
            pos_ctx=pos_ctx.replace(select_index=select_idx),
        )
        add_nodes_with_edge_to_graph(source_node, target_node, gen_ctx.graph, query)
        select_idx += 1


def walk_column_constraints(
    generator: BaseGenerator,
    gen_ctx: GeneratorContext,
    pos_ctx: PositionContext,
    column_node: ColumnNode,
    include_identity: bool,
) -> None:
    """
    Walk the DEFAULT or GENERATED expression of a table column. An IDENTITY constraint is walked too, when the column
    is not selected, so that it can be given a source.
    """
    constraint_expr = util.get_column_constraint_expression(column_node.expr)
    if constraint_expr and constraint_expr.this:
        expr = constraint_expr.this
    elif include_identity:
        expr = util.get_identity_constraint(column_node.expr)
    else:
        return

    if expr:
        constraint_ctx = gen_ctx.replace(
            expr=expr,
            new_data_type=column_node.data_type,
            child_node=column_node,
        )
        walk_expressions_and_build_graph(generator=generator, gen_ctx=constraint_ctx, pos_ctx=pos_ctx)


def walk_query_and_build_graph(
    generator: BaseGenerator,
    child_node: TargetNodeType,
    scope: Scope,
    gen_ctx: GeneratorContext,
    pos_ctx: PositionContext,
) -> None:
    """
    Walk over each query (and its subqueries) to collect the expressions for each column.
    For any expression subtrees found, invoke an 'expression walker' to process them.
    """
    gen_ctx = gen_ctx.replace(scope=scope, child_node=child_node)

    for scope_traversal in walk_query_scope(
        column=t.cast(t.Union[exp.Column, int], child_node.expr),
        scope=scope,
    ):
        logger.debug(f"Processing node expr: {scope_traversal.expression}, Id: {id(scope_traversal)}")
        logger.debug(f"Child node: {child_node.full_name}")

        height, width = gen_ctx.scope_positions.get_position_for_expr(scope_traversal.scope.expression)
        child_ctx = pos_ctx.replace(query_depth=height, query_width=width, select_index=scope_traversal.select_index)
        gen_ctx = gen_ctx.replace(
            expr=scope_traversal.expression,
            scope=scope_traversal.scope,
            child_node=child_node,
        )

        nodes = walk_expressions_and_build_graph(generator, gen_ctx, child_ctx)
        if nodes:
            logger.debug(f"Produced nodes: {[n.full_name for n in nodes]}")

            for n in nodes:
                if isinstance(n, ColumnNode) and isinstance(n.source_scope, Scope) and not n.is_ordinality_column():
                    # There are additional expressions to traverse (e.g. inside a CTE)
                    walk_query_and_build_graph(generator, n, n.source_scope, gen_ctx, pos_ctx)


def walk_query_scope(column: exp.Column | int, scope: Scope) -> t.Generator[ScopeTraversal]:
    """
    Walk over each query scope (i.e. nested or standalone SELECT statement) and return the expression linked to the column.
    """
    # Subqueries, unions, etc are the first layers
    if isinstance(scope.expression, exp.Subquery):
        sources = scope.subquery_scopes
        if not sources:
            # Occurs during "INSERT .. (WITH cte .. ) SELECT FROM cte"
            sources = [scope.sources[""]]
        for source in sources:
            logger.debug("Yielding from first subquery scope")
            yield from walk_query_scope(
                column=column,
                scope=source,
            )
        if sources:
            return
    elif isinstance(scope.expression, exp.SetOperation):
        # UNION, EXCEPT, etc
        index = get_column_index(column, scope.expression)

        sources = scope.set_operation_scopes
        for source in sources:
            logger.debug("Yielding from union scope")
            yield from walk_query_scope(
                column=index,
                scope=source,
            )
        if sources:
            return
    elif isinstance(scope.expression, exp.Lateral):
        # LATERAL ( SELECT )
        sources = [src for src in scope.sources.values() if isinstance(src, Scope)]
        for source in sources:
            if isinstance(source, Scope):
                logger.debug("Yielding from lateral scope")
                yield from walk_query_scope(
                    column=column,
                    scope=source,
                )
        if sources:
            return

    # Get the associated expression for the column name
    select, select_index = get_expression_for_column(column, scope.expression)
    st = ScopeTraversal(
        expression=select.unalias(),
        scope=scope,
        select_index=select_index,
    )
    logger.debug(
        "Yielding standard expression: '%s', Idx: %s, Type: %s, Expr: %s, Id: %s",
        column,
        select_index,
        type(select.unalias()),
        select.sql(),
        id(st),
    )
    yield st


def walk_expressions_and_build_graph(
    generator: BaseGenerator,
    gen_ctx: GeneratorContext,
    pos_ctx: PositionContext,
) -> list[NodeAttributes]:
    """
    Collect the leaves of an expression so that we can get the full set of data sources and function arguments
    for a particular column.

    For example, given the query:
        INSERT INTO x (name)
        SELECT UPPER(CONCAT('p', 'q')) AS name
    We construct the graph by moving 'upwards' from the target (child) to source (parent):
    - Start with child 'x.name'. Its parent is 'UPPER', so we create a FunctionNode.
    - Next, the parent of UPPER is CONCAT, which is also x.name's grandparent. This too becomes a FunctionNode.
    - Finally, the parents of CONCAT are 'p' and 'q'. These become LiteralNodes.
    """
    nodes_created = []

    for edge in generator.process(gen_ctx.expr, gen_ctx, pos_ctx):
        parent_node, child_node = edge.parent, edge.child
        if parent_node:
            node_exists = gen_ctx.graph.has_node(parent_node.full_name)
            if not node_exists:
                nodes_created.append(parent_node)

            # Include any inherited columns
            inherited_columns_of_parent = find_inherited_columns_for_parent(
                column_node=parent_node, generator=generator, gen_ctx=gen_ctx, pos_ctx=pos_ctx
            )
            inherited_columns_of_child = find_inherited_columns_for_child(
                column_node=child_node, generator=generator, gen_ctx=gen_ctx, pos_ctx=pos_ctx
            )

            for parent in [parent_node] + inherited_columns_of_parent:
                for child in [child_node] + inherited_columns_of_child:
                    if gen_ctx.reverse_edges:
                        add_nodes_with_edge_to_graph(child, parent, gen_ctx.graph, gen_ctx.query)
                    else:
                        add_nodes_with_edge_to_graph(parent, child, gen_ctx.graph, gen_ctx.query)
    return nodes_created


def find_inherited_columns_for_parent(
    column_node: NodeAttributes, generator: BaseGenerator, gen_ctx: GeneratorContext, pos_ctx: PositionContext
) -> list[ColumnNode]:
    """
    Find the inherited columns for a particular column, but only for the form 'SELECT FROM ONLY <table>'
    TODO fix comments etc
    """
    if not isinstance(column_node, ColumnNode) or column_node.parent_kind == TableType.CTE:
        return []

    # Find the column's exp.Table in the expression and check if it has 'ONLY' set
    if not column_node.expr.parent_select:
        return []

    inherited_columns = []
    for table in column_node.expr.parent_select.find_all(exp.Table):
        if table.catalog == column_node.catalog and table.db == column_node.schema and table.name == column_node.table:
            parent_table = table
            if parent_table.args.get("only", False):
                inherited_columns = []
            else:
                inherited_columns = find_inherited_columns(
                    column_node=column_node, generator=generator, gen_ctx=gen_ctx, pos_ctx=pos_ctx
                )
                logger.debug(f"Including inherited columns as sources: {[c.friendly_name for c in inherited_columns]}")

    return inherited_columns


def find_inherited_columns_for_child(
    column_node: NodeAttributes | None, generator: BaseGenerator, gen_ctx: GeneratorContext, pos_ctx: PositionContext
) -> list[ColumnNode]:
    """
    Find the inherited columns for a particular column, but only for the form 'MERGE|UPDATE ONLY <table>'
    """
    inherited_columns = []
    if not isinstance(column_node, ColumnNode) or column_node.parent_kind == TableType.CTE:
        return inherited_columns

    original_query = gen_ctx.query.get_original_self()
    if isinstance(original_query, UpdateQuery) and not getattr(original_query, "only", False):
        inherited_columns = find_inherited_columns(
            column_node=column_node, generator=generator, gen_ctx=gen_ctx, pos_ctx=pos_ctx
        )
        logger.debug(f"Including inherited columns as targets: {[c.friendly_name for c in inherited_columns]}")

    return inherited_columns


def find_inherited_columns(
    column_node: ColumnNode, generator: BaseGenerator, gen_ctx: GeneratorContext, pos_ctx: PositionContext
) -> list[ColumnNode]:
    """
    Find all inherited columns from a table that are similar to some column.

    For example, if we have
        CREATE TABLE a (name VARCHAR);
        CREATE TABLE b (age VARCHAR) INHERITS (a);
    then whenever we process column `a.name`, we also need to include `b.name`.
    """
    inherited_column_nodes = []
    table = column_node.as_table()
    table_query = gen_ctx.query.object_mapping.lookup_table_query(table=table)

    # Collect any columns from inherited tables with the same name
    for inh_table in getattr(table_query, "inherited_by", []):
        col_def = [c for c in inh_table.get_column_defs() if c.name == column_node.name][0]
        col = util.column_def_to_column(column_def=col_def, parent_table=inh_table.get_target_as_table())
        col_ctx = gen_ctx.replace(expr=col, scope=None)  # Remove the node so that the column isn't renamed
        for edge in generator.process_column(col, col_ctx, pos_ctx):
            inh_node_attrs = edge.parent
            inherited_column_nodes.append(inh_node_attrs)

    return inherited_column_nodes


def add_nodes_with_edge_to_graph(
    parent_node: NodeAttributes | None,
    child_node: NodeAttributes | None,
    graph: MultiDiGraph,
    query: Query,
)-> None:
    """
    Add two node and an edge between them to the graph.
    """
    # Read the position before the node is swapped for the re-used one, which carries the first-seen position
    arg_index = parent_node.ctx.function_arg_index if parent_node and parent_node.ctx else None

    p_attrs, p_created = add_node_if_not_exists(parent_node, graph)
    c_attrs, c_created = add_node_if_not_exists(child_node, graph)

    if p_attrs and c_attrs:
        p_full_name = p_attrs.full_name
        c_full_name = c_attrs.full_name

        edges = graph.get_edge_data(p_full_name, c_full_name) or {}
        if edges:
            pass
        edge_attrs = EdgeAttributes(
            parent=p_attrs,
            child=c_attrs,
            query=query,
            path_idx=len(edges),
        )
        if c_attrs.kind in (NodeKind.FUNCTION, NodeKind.UDF, NodeKind.SERIES):
            edge_attrs.arg_index = arg_index

        edge_type, edge_subtype = determine_edge_type_and_subtype(p_attrs, c_attrs, arg_index, query)
        logger.debug(f"Got edge subtype: {edge_subtype}")
        if edge_type and edge_subtype:
            edge_attrs.type = edge_type
            edge_attrs.subtype = edge_subtype

        graph.add_edge(p_full_name, c_full_name, attrs=edge_attrs)
        logger.debug(f"Added edge between {p_full_name} [{id(p_attrs)}] -> {c_full_name} [{id(c_attrs)}]")


def determine_edge_type_and_subtype(
    parent_node: NodeAttributes, child_node: NodeAttributes, arg_index: int | None, query: Query
) -> tuple[EdgeType, EdgeSubtype] | tuple[None, None]:
    """
    Determine the type and subtype of an edge based on the kinds of their nodes.

    An edge into a function takes the registered subtype of the argument at the edge's position.
    Arguments without a registered subtype fall back to TRANSFORM.

    Because sqlleaf models functions as nodes rather than edges, labelling the edges in a path
    means they receive it based on the child, not the parent.

    For example, given a path [column -> function -> column]:
    - the [column -> function] receives the edge subtype depending on the column's position in the function
    - the [function -> column] always receives the 'identity' subtype because a column always receives a value a-is.

    sqlleaf's representation has another advantage: we can assign different edge types to different functions.
    For example, given the query `SELECT SUM(UPPER(col))`, we have:
    - [column[col] -> function[UPPER]], a transformation
    - [function[UPPER] -> function[SUM]], an aggregation
    Thus we need a rule to combine different edge types when they are chained.
    """
    if child_node.kind in [NodeKind.COLUMN, NodeKind.JSONPATH, NodeKind.STREAM, NodeKind.UNPIVOT]:
        return EdgeType.DIRECT, EdgeSubtype.IDENTITY

    if child_node.kind in [NodeKind.PROGRAM]:
        return EdgeType.DIRECT, EdgeSubtype.TRANSFORM

    if child_node.kind in [NodeKind.PIVOT]:
        return EdgeType.DIRECT, EdgeSubtype.AGG

    if query.dialect != "postgres":
        # Other dialects require their function lists first
        return None, None

    arity = len(list(child_node.expr.iter_expressions()))
    if child_node.kind == NodeKind.WINDOW:
        # A window expression contains the aggregate expression plus the conditions.
        # We pass only the aggregate expression to the registry.
        arity -= 1

    if child_node.kind in [NodeKind.FUNCTION, NodeKind.WINDOW]:
        func = query.object_mapping.dialect_config.get_function_from_registry(
            name=child_node.name.lower(), arity=arity
        )
        logger.debug(f"Got function from registry: {func.name}")
        if func is None:
            return EdgeType.DIRECT, EdgeSubtype.TRANSFORM
        return EdgeType.DIRECT, func.get_arg(arg_index)

    return None, None


def add_node_if_not_exists(node_attrs: NodeAttributes | None, graph: MultiDiGraph) -> tuple[NodeAttributes | None, bool]:
    """
    Add a node to the graph if it doesn't already exist.

    We need to re-use the existing node attributes so that the edge attribute models don't refer to
    different-but-same-named node attributes.
    """
    created = False

    if not node_attrs:
        return None, created

    node_name = node_attrs.full_name

    if graph.has_node(node_name):
        logger.debug(f"Re-using Node: {node_attrs.__class__.__name__}, Name: {node_attrs.full_name}")
        return graph.nodes[node_name]["attrs"], created

    graph.add_node(node_name, attrs=node_attrs)
    logger.debug(f"Created Node: {node_attrs.__class__.__name__}, Name: {node_attrs.full_name}")
    created = True

    return node_attrs, created


def get_scope(statement: exp.Expr) -> Scope:
    """
    Build the scope for a statement.
    """
    statement_lineage = statement.copy()
    scope = build_scope(statement_lineage)
    if not scope:
        raise exception.SqlGlotException("Cannot build scope. Expression must be a SELECT")
    return scope


@dataclass(frozen=True)
class ScopeTraversal:
    expression: exp.Expr
    scope: TableOrScopeType
    select_index: int


# def set_cte_properties(path: list[ScopeTraversal]) -> None:
#     """
#     Check for properties related to recursive CTEs.
#
#     Make the first node recursive if anything in its path is also recursive.
#     Otherwise, we set it to be the anchor, as its children are the anchor part
#     of the expression.
#     """
#     root_node: ScopeTraversal = path[0]
#     if root_node.is_parent_a_recursive_cte:
#         for n in path[1:]:
#             if is_node_inside_a_recursive_cte(n):
#                 if n.is_parent_a_recursive_cte:
#                     root_node.recursive_cte_member_kind = "recursive"
#                     n.recursive_cte_member_kind = "anchor"
#                 else:
#                     root_node.recursive_cte_member_kind = "anchor"
#             break


# def is_node_inside_a_recursive_cte(expr: exp.Expr) -> bool:
#     """
#     Check if we're inside a recursive CTE
#     """
#     if parent_cte := expr.find_ancestor(exp.CTE):
#         if parent_cte.parent.recursive:
#             return True
#     return False


def check_for_trigger(
    table: exp.Table | exp.Literal | exp.Identifier | exp.Schema, object_mapping: mappings.ObjectMapping
) -> bool:
    """
    Check if a trigger overrides the query's behaviour.
    """
    if not isinstance(table, exp.Table):
        return False

    if trigger := object_mapping.lookup_trigger_query(table=table, raise_on_missing=False):
        if getattr(trigger, "timing", None) == "INSTEAD OF":
            logger.debug(
                "Skipping lineage for all columns of table '%s' since trigger '%s' overrides it."
                % (exp.table_name(table), getattr(trigger, "name", ""))
            )
            # TODO: Use the trigger's function as the lineage
            # func = trigger.execute
            return True
    return False


def check_for_put(generator: BaseGenerator, gen_ctx: GeneratorContext, pos_ctx: PositionContext) -> bool:
    """
    Check if this is a PUT query.
    """
    query = gen_ctx.query
    graph = gen_ctx.graph

    if query.dialect == "snowflake" and isinstance(query, PutQuery):
        expr = query.statement
        # Short-circuit this function; it's not an insert
        for edge in generator.process(expr, gen_ctx, pos_ctx):
            file_node, stage_node = edge.parent, edge.child
            add_nodes_with_edge_to_graph(file_node, stage_node, graph, query)
            return True
    return False


def check_for_external_table(generator: BaseGenerator, gen_ctx: GeneratorContext, pos_ctx: PositionContext) -> bool:
    """
    Check if this is a CREATE EXTERNAL TABLE query.
    """
    query = gen_ctx.query

    if query.dialect in ["athena", "redshift"] and isinstance(query, TableQuery) and query.property == "external":
        location_expr = query.location

        for child_node, _ in generator.iter_child_nodes(gen_ctx, pos_ctx):
            if child_node:
                gen_ctx = gen_ctx.replace(expr=location_expr, child_node=child_node)
                pos_ctx = pos_ctx.replace(select_index=child_node.ctx.select_index)
                walk_expressions_and_build_graph(generator=generator, gen_ctx=gen_ctx, pos_ctx=pos_ctx)
        return True
    return False


QUERIES_WITH_LINEAGE = (
    CTASQuery,
    CopyQuery,
    ExecuteDynamicQuery,
    ExecuteQuery,
    InsertQuery,
    PutQuery,
    SelectIntoQuery,
    TableQuery,
    UnloadQuery,
    UpdateQuery,
    ViewQuery,
)


def query_has_lineage(query: Query) -> bool:
    """
    Check if a query has lineage within its expressions.

    This operates on the *transformed* version of queries, which reduces the kinds of queries
    that reach this function. For example, EXECUTE queries are transformed into what they reference.

    Simply having statements inside its definition is not sufficient to produce lineage.
    Some queries must be *called* in order to have their inner statements processed for lineage.
    For example, `CREATE FUNCTION` or `CREATE PROCEDURE` statements must be executed by an
    calling statement, such as `SELECT UDF()` or `CALL()`, respectively.
    """
    has_lineage = True
    if not isinstance(query, QUERIES_WITH_LINEAGE):
        has_lineage = False
    elif isinstance(query, CopyQuery) and query.source_info.type == SqlObjectType.VALUES:
        # COPY TO STDOUT VALUES (..) # TODO: this should have lineage
        has_lineage = False
    elif isinstance(query, CopyQuery) and not query.is_query_active():
        has_lineage = False
    elif isinstance(query, CTASQuery) and not query.load_data:
        # CREATE TABLE WITH NO DATA
        has_lineage = False
    elif isinstance(query, TableQuery) and query.property != "external":
        # CREATE EXTERNAL TABLE
        has_lineage = False
    elif (
        isinstance(query, ViewQuery)
        and query.dialect == "postgres"
        and query.target_info.expression.db == "pg_catalog"
    ):
        # CREATE VIEW in a system schema. The view is not user lineage.
        has_lineage = False

    if not has_lineage:
        logger.debug(f"Query type '{query.__class__.__name__}' does NOT have lineage. Skipping.")
    return has_lineage
