from __future__ import annotations

import itertools
import logging
import typing as t
from dataclasses import dataclass

from networkx import MultiDiGraph
from sqlglot import exp
from sqlglot.optimizer import Scope, build_scope

if t.TYPE_CHECKING:
    pass

from sqlleaf import exception
from sqlleaf.models.context import GeneratorContext, PositionContext
from sqlleaf.models.hook import Hook
from sqlleaf.models.node import (
    NODE_KINDS_WITH_PARAMETERS,
    ColumnNode,
    EdgeAttributes,
    NodeAttributes,
    NodeKind,
    RowNode,
    TargetNodeType,
)
from sqlleaf.models.node.edges import EdgeSubtype, EdgeType, FieldOp, FieldOpKind
from sqlleaf.models.query import (
    CopyQuery,
    CTASQuery,
    ExecuteDynamicQuery,
    ExecuteQuery,
    InsertQuery,
    PutQuery,
    Query,
    QueryHolder,
    QueryKind,
    TableQuery,
    UnloadQuery,
    UpdateQuery,
    ViewQuery,
)
from sqlleaf.path import apply_field_ops
from sqlleaf.processors.generator.dialects.base import BaseGenerator
from sqlleaf.processors.typing import type_resolver
from sqlleaf.registry import mappings
from sqlleaf.typing import SqlObjectType, TableOrScopeType, TableType
from sqlleaf.util.column import (
    column_def_to_column,
    get_column_constraint_expression,
    get_column_index,
    get_expression_for_column,
    get_identity_constraint,
)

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
    assert query is not None
    assert query.target_info is not None

    logger.debug("---- Generator ----")
    logger.debug(f"Generating for: {type(query)}")

    statement = query.statement
    logger.debug("Getting lineage for query: %s", statement.sql(dialect=query.dialect))
    logger.debug(repr(statement))

    target_object = query.get_target_info().expression
    pos_ctx = PositionContext(statement_index=query.statement_index)
    gen_ctx = GeneratorContext(
        graph=graph,
        query=query,
        expr=statement,
        # Dummy values to prevent None types
        child_node=NodeAttributes(),
        scope=Scope(exp.Expr()),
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
        source = query.get_source_info().expression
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
    scope = get_scope(statement=gen_ctx.query.get_source_info().expression.root())
    gen_ctx.scope_positions.calculate(scope)

    target_cte = gen_ctx.query.find_cte_for_updatable_target(gen_ctx.query.get_target_info().expression)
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

            if isinstance(cte_scope, Scope):
                # The target is a CTE (an updatable CTE): walk its body from the same target node, with edges reversed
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
    target_type = query.get_target_info().type

    target_slot = query.statement.this
    named_columns = {c.name for c in target_slot.expressions} if isinstance(target_slot, exp.Schema) else None

    select_idx = 0
    for target_column in query.get_targets():
        column_name = target_column.name
        is_selected = column_name in source_columns and (named_columns is None or column_name in named_columns)

        target_node = generator.create_node_from_type(
            object_type=target_type,
            expr=query.get_target_info().expression,
            column_name=column_name,
            gen_ctx=gen_ctx.replace(expr=target_column),
            pos_ctx=pos_ctx.replace(select_index=select_idx),
        )

        if target_type == SqlObjectType.TABLE and isinstance(target_node, ColumnNode):
            walk_column_constraints(
                generator, gen_ctx, pos_ctx, column_node=target_node, include_identity=not is_selected
            )

        if not is_selected:
            continue

        source_column = source_columns[column_name]
        source_info = query.get_source_info()
        source_expr = source_info.expression if source_info.type == SqlObjectType.DYNAMODB else source_column
        source_node = generator.create_node_from_type(
            object_type=source_info.type,
            expr=source_info.expression,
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
    constraint_expr = get_column_constraint_expression(column_node.expr)
    if constraint_expr and constraint_expr.this:
        expr = constraint_expr.this
    elif include_identity:
        expr = get_identity_constraint(column_node.expr)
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


def resolve_lateral_column(column: exp.Column | int, lateral: exp.Lateral) -> exp.Column | int:
    """
    Map a column of a LATERAL alias to its position in the subquery, using the alias' column list.
    The subquery's own column names are ignored in favour of the positional alias.

    Example: for "LATERAL (SELECT 'a' AS a, 'b' AS b) AS p(first_name, last_name)", column 'p.last_name' maps to index 1.
    """
    alias = lateral.args.get("alias")
    if isinstance(column, int) or not alias or not alias.columns:
        return column

    alias_names = [c.name for c in alias.columns]
    if column.name not in alias_names:
        return column

    return alias_names.index(column.name)


def walk_query_scope(column: exp.Column | int, scope: Scope) -> t.Generator[ScopeTraversal]:
    """
    Walk over each query scope (i.e. nested or standalone SELECT statement) and return the expression linked to the column.
    """
    # Subqueries, unions, etc are the first layers
    if isinstance(scope.expression, exp.Subquery):
        sources = scope.subquery_scopes
        if not sources:
            # Occurs during "INSERT .. (WITH cte .. ) SELECT FROM cte"
            root_source = scope.sources[""]
            if isinstance(root_source, Scope):
                sources = [root_source]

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
                    column=resolve_lateral_column(column, scope.expression),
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
                    # Every pair of leaves is linked; pairs that can never be on a valid path are dropped when added
                    for (src, push), (dst, pop) in itertools.product(
                        _split_composite_column(parent, FieldOpKind.PUSH, gen_ctx),
                        _split_composite_column(child, FieldOpKind.POP, gen_ctx),
                    ):
                        field_ops = push + edge.field_ops + pop
                        if gen_ctx.reverse_edges:
                            add_nodes_with_edge_to_graph(dst, src, gen_ctx.graph, gen_ctx.query, field_ops=field_ops)
                        else:
                            add_nodes_with_edge_to_graph(src, dst, gen_ctx.graph, gen_ctx.query, field_ops=field_ops)
    return nodes_created


def _split_composite_column(
    node: NodeAttributes | None, kind: FieldOpKind, gen_ctx: GeneratorContext
) -> list[tuple[NodeAttributes | None, tuple[FieldOp, ...]]]:
    """
    Split a stored composite column into one node per deepest field, each with the op for its field position.
    Anything else, e.g. a scalar column or a CTE column, is returned unchanged with no op.

    Example: the table `dest` has the column `v`, of composite type `val(p text, q user(x text, y text))`.
    The leaves of `v` are `p`, `q.x` and `q.y`, at field positions (0,), (1, 0) and (1, 1).

    - A write, as in `INSERT INTO dest (v) SELECT ROW(..)` (kind POP): the edge `row -> column[dest.v]` becomes
      `row -> column[dest.v:q.x]`, among others, with `pop(1, 0)`.
    - A read, as in `SELECT fn(src.v)` where `src.v` also has type `val` (kind PUSH): the edge
      `column[src.v] -> fn` becomes `column[src.v:q.x] -> fn`, among others, with `push(1, 0)`.

    For `expand_composite_column(column[dest.v], POP, gen_ctx)` the result is
    `[(column[dest.v:p], (pop(0),)), (column[dest.v:q.x], (pop(1, 0),)), (column[dest.v:q.y], (pop(1, 1),))]`
    """
    if not isinstance(node, ColumnNode) or not node.is_object() or node.field_path or node.name == "*":
        return [(node, ())]

    mapping = gen_ctx.query.object_mapping
    declared = type_resolver.get_declared_column_type(node.as_table(), node.name, mapping)
    leaves = type_resolver.get_composite_leaves(declared, mapping)
    result: list[tuple[NodeAttributes | None, tuple[FieldOp, ...]]] = [
        (node.with_field(names, str(leaf_type)), (FieldOp(kind, positions),)) for names, positions, leaf_type in leaves
    ]

    if result:
        return result
    else:
        return [(node, ())]


def find_inherited_columns_for_parent(
    column_node: NodeAttributes, generator: BaseGenerator, gen_ctx: GeneratorContext, pos_ctx: PositionContext
) -> list[ColumnNode]:
    """
    Find the inherited columns for a particular column, but only if 'ONLY' was in the query,
    e.g. 'SELECT FROM ONLY <table>'
    """
    if not isinstance(column_node, ColumnNode) or column_node.parent_kind == TableType.CTE:
        return []

    # Find the column's exp.Table in the expression and check if it has 'ONLY' set
    if not column_node.expr.parent_select:
        return []

    inherited_columns: list[ColumnNode] = []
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
    inherited_columns: list[ColumnNode] = []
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

    if table_query := gen_ctx.query.object_mapping.try_lookup_table_query(table):
        # Collect any columns from inherited tables with the same name
        for inh_table in table_query.inherited_by:
            col_def = [c for c in inh_table.get_column_defs() if c.name == column_node.name][0]
            col = column_def_to_column(column_def=col_def, parent_table=inh_table.get_target_as_table())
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
    field_ops: tuple[FieldOp, ...] = (),
) -> None:
    """
    Add two node and an edge between them to the graph.
    """
    # Read the position before the node is swapped for the re-used one, which carries the first-seen position
    arg_index = parent_node.ctx.function_arg_index if parent_node and parent_node.ctx.is_initialised else None

    p_attrs, p_created = add_node_if_not_exists(parent_node, graph)
    c_attrs, c_created = add_node_if_not_exists(child_node, graph)

    if p_attrs and c_attrs:
        p_full_name = p_attrs.full_name
        c_full_name = c_attrs.full_name
        field_ops = get_field_ops_for_edge(p_attrs, c_attrs, arg_index) + field_ops
        if apply_field_ops((), field_ops) is None:
            # No path can ever cross this edge, e.g. push(1,0) followed by pop(1,1)
            return

        edges = graph.get_edge_data(p_full_name, c_full_name) or {}
        if p_attrs.kind == NodeKind.ROW and any(data["attrs"].field_ops == field_ops for data in edges.values()):
            # Branches such as CASE share one ROW node, so the same edge out of it is created once per branch
            return

        edge_type, edge_subtype = determine_edge_type_and_subtype(c_attrs, arg_index, query, p_attrs)
        logger.debug(f"Got edge subtype: {edge_subtype}")

        edge_attrs = EdgeAttributes(
            parent=p_attrs,
            child=c_attrs,
            query=query,
            path_idx=len(edges),
            type=edge_type,
            subtype=edge_subtype,
            field_ops=field_ops,
        )
        if c_attrs.kind in NODE_KINDS_WITH_PARAMETERS:
            edge_attrs.arg_index = arg_index

        graph.add_edge(p_full_name, c_full_name, attrs=edge_attrs)
        logger.debug(f"Added edge between {p_full_name} [{id(p_attrs)}] -> {c_full_name} [{id(c_attrs)}]")


def get_field_ops_for_edge(
    parent_node: NodeAttributes, child_node: NodeAttributes, arg_index: int | None
) -> tuple[FieldOp, ...]:
    """
    Determine the field operations an edge applies to the stack of a path crossing it.

    - An argument of ROW(...) is pushed at its position: `lit['b'] -> row` gives push(0).
    - A record consumed by any function is cleared: `row -> function[COALESCE]` gives clear.
    """
    ops: tuple[FieldOp, ...] = ()
    if parent_node.kind in (NodeKind.FUNCTION, NodeKind.UDF, NodeKind.WINDOW):
        ops += (FieldOp(FieldOpKind.CLEAR),)

    if child_node.kind == NodeKind.ROW:
        position = None if parent_node.kind == NodeKind.STAR else arg_index
        ops += (FieldOp(FieldOpKind.PUSH, (position,)),)
    return ops


def determine_edge_type_and_subtype(
    child_node: NodeAttributes, arg_index: int | None, query: Query, parent_node: NodeAttributes
) -> tuple[EdgeType, EdgeSubtype]:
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
        return EdgeType.DIRECT, EdgeSubtype.AGGREGATE

    if child_node.kind == NodeKind.ROW:
        return EdgeType.DIRECT, get_row_edge_subtype(parent_node, child_node, arg_index, query.dialect)

    if query.dialect != "postgres":
        # Other dialects require their function lists first
        return EdgeType.DIRECT, EdgeSubtype.UNKNOWN

    if child_node.expr is None:
        return EdgeType.DIRECT, EdgeSubtype.UNKNOWN

    arity = len(list(child_node.expr.iter_expressions()))
    if child_node.kind == NodeKind.WINDOW:
        # A window expression contains the aggregate expression plus the conditions.
        # We pass only the aggregate expression to the registry.
        arity -= 1

    if child_node.kind in [NodeKind.FUNCTION, NodeKind.UDF, NodeKind.WINDOW]:
        func = query.object_mapping.dialect_config.get_function_from_registry(name=child_node.name.lower(), arity=arity)
        logger.debug(f"Got function from registry: {func.name if func else func}")
        if func is None or arg_index is None:
            return EdgeType.DIRECT, EdgeSubtype.UNKNOWN
        return EdgeType.DIRECT, func.get_arg(arg_index)

    return EdgeType.DIRECT, EdgeSubtype.UNKNOWN


def get_row_edge_subtype(
    child_node: NodeAttributes,
    parent_node: NodeAttributes,
    arg_index: int | None,
    dialect: str,
) -> EdgeSubtype:
    """
    An item entering a ROW is transformed if its type differs from the type of the field it fills.

    Examples:
        `ROW(1.5)::t` with `t(x int)` -> TRANSFORM
        `ROW('a')::t` with `t(p text)` -> IDENTITY
    """
    if not isinstance(child_node, RowNode):
        return EdgeSubtype.TRANSFORM

    row_fields = child_node.row_fields
    item_type = parent_node.get_data_type()

    if arg_index is None or arg_index >= len(row_fields) or not row_fields[arg_index][1]:
        return EdgeSubtype.IDENTITY

    if item_type.is_type(exp.DType.UNKNOWN):
        return EdgeSubtype.IDENTITY

    field_type = exp.DataType.build(row_fields[arg_index][1], dialect=dialect, udt=True)
    both_text = item_type.this in exp.DataType.TEXT_TYPES and field_type.this in exp.DataType.TEXT_TYPES
    if both_text or item_type.is_type(field_type):
        return EdgeSubtype.IDENTITY

    return EdgeSubtype.TRANSFORM


def add_node_if_not_exists(
    node_attrs: NodeAttributes | None, graph: MultiDiGraph
) -> tuple[NodeAttributes | None, bool]:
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


def check_for_trigger(table: exp.Expr, object_mapping: mappings.ObjectMapping) -> bool:
    """
    Check if a trigger overrides the query's behaviour.
    """
    if not isinstance(table, exp.Table):
        return False

    if trigger := object_mapping.try_lookup_query(kind=QueryKind.TRIGGER, obj=table):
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
    TableQuery,
    UnloadQuery,
    UpdateQuery,
    ViewQuery,
)


def is_pg_catalog_view(query: ViewQuery) -> bool:
    """
    Check if a view is created in the pg_catalog schema.
    """
    target = query.get_target_info().expression
    return isinstance(target, exp.Table) and target.db == "pg_catalog"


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
    elif isinstance(query, CopyQuery) and query.get_source_info().type == SqlObjectType.VALUES:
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
    elif isinstance(query, ViewQuery) and query.dialect == "postgres" and is_pg_catalog_view(query):
        # CREATE VIEW in a system schema. The view is not user lineage.
        has_lineage = False

    if not has_lineage:
        logger.debug(f"Query type '{query.__class__.__name__}' does NOT have lineage. Skipping.")
    return has_lineage
