from __future__ import annotations

import logging
import typing as t
from collections import defaultdict
from functools import cached_property

from networkx import MultiDiGraph, descendants_at_distance

from sqlleaf import exception
from sqlleaf.util import helpers
from sqlleaf.models.node import EdgeCategory, EdgeAttributes, NodeAttributes
from sqlleaf.models.node.edges import EdgeType, FieldOp, FieldOpKind, resolve_subtype

logger = logging.getLogger("sqlleaf")

FieldStack = tuple[int | None, ...]  # immutable; top of stack = last element


def apply_field_ops(stack: FieldStack, ops: tuple[FieldOp, ...]) -> FieldStack | None:
    """
    Apply an edge's field operations to the current path's stack. Returns None if the branch must be pruned.

    Example: apply_field_ops((0, 1), (FieldOp(POP, (1, 0)),)) -> ()   # matches 'b' reaching v:q.x
             apply_field_ops((0, 1), (FieldOp(POP, (0,)),))   -> None # 'b' can't reach v:p
    """
    for op in ops:
        if op.kind == FieldOpKind.PUSH:
            stack = stack + tuple(reversed(op.path))
        elif op.kind == FieldOpKind.CLEAR:
            stack = ()
        else:
            for element in op.path:
                if not stack:
                    break
                top = stack[-1]
                if element is not None and top is not None and element != top:
                    return None
                stack = stack[:-1]
    return stack


class LineagePath:
    def __init__(self, hops: list[EdgeAttributes]) -> None:
        self.hops = hops
        self.length = len(hops)

    @cached_property
    def id(self) -> str:
        return "path:" + helpers.short_sha256_hash(":".join(self.get_edge_ids()))

    def node_hops(self) -> list[NodeAttributes]:
        """
        Return the list of nodes on this path.
        """
        hops = [self.hops[0].parent]
        for hop in self.hops:
            hops.append(hop.child)
        return hops

    def get_edge_ids(self) -> list[str]:
        """
        In order to distinguish between multiple edges that are part of the same path,
        we need to create a unique id based off data that differentiates them.
        This is done using the edges' "id" attribute.
        """
        return [edge.id for edge in self.hops]

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "length": len(self.hops),
            "hops": [edge.id for edge in self.hops],
        }


def find_all_paths(
    graph: MultiDiGraph, filters: dict[str, str] | None = None, unique: bool = False
) -> t.Generator[LineagePath]:
    """
    Find all the paths in a graph.

    Nodes matching all of the `filters` (e.g. {'kind': 'column', 'parent_kind': 'cte'}) are skipped: the hop
    into such a node is replaced by new edges from its parent to the node's children, so the path stays connected.

    There are two algorithms depending on the graph's structure:
    - one for those containing root node (a Rooted graph)
    - one for those containing only cycles (a Circuit graph)

    If `unique` is True, only the first edge between each pair of nodes is traversed, skipping duplicate edges.
    """
    cycles = []
    cycle_errors = 0

    for cycle, errors in _get_cycles(graph):
        if errors > 0:
            cycle_errors += errors
        else:
            cycles.append(cycle)

    if cycle_errors:
        raise exception.GraphError(message=f"Found {cycle_errors} errors with cycles in graph. Remove these.")

    cycles = sorted(cycles)  # simple_cycles() underneath is non-deterministic
    root_columns = get_root_nodes(graph)

    if root_columns:
        logger.debug(f"Found root columns in graph: {root_columns}")
        for i, root in enumerate(root_columns):
            for path in find_edges_from_root(graph, root, filters=filters, unique=unique):
                if not path:
                    continue

                if path[0].parent.id == path[0].child.id:
                    # Skip selfloops; these are covered in the dedicated loop below
                    continue

                logger.debug(
                    "Found edge path using root: %s --- %s",
                    [e.id for e in path],
                    [(e.parent.friendly_name, e.child.friendly_name) for e in path],
                )
                lineage_path = LineagePath(hops=path)
                yield lineage_path

    # Check for selfloops (e.g. a column that goes through another node, such as a function)
    for cycle in cycles:
        for path in _find_edges_along_cycle_path(graph, cycle, unique=unique):
            logger.debug(
                "Found edge path from cycle: %s --- %s",
                [e.id for e in path],
                [(e.parent.friendly_name, e.child.friendly_name) for e in path],
            )
            lineage_path = LineagePath(hops=path)
            yield lineage_path


def _find_edges_along_cycle_path(
    g: MultiDiGraph,
    cycle: list[str],
    path: list[EdgeAttributes] | None = None,
    unique: bool = False,
    stack: FieldStack = (),
) -> t.Generator[list[EdgeAttributes]]:
    """
    Given a cycle, find all the edges along it and return these as the new path.
    A path must be provided so that iteration doesn't deviate into non-cycle paths.
    """
    if path is None:
        path = []

    depth = len(path)
    if depth == len(cycle) - 1:
        yield path
    else:
        node_src = cycle[depth]
        node_dst = cycle[depth + 1]
        edges = g.get_edge_data(node_src, node_dst)
        for idx, data in _edges(edges, unique).items():
            hop = data["attrs"]
            new_stack = apply_field_ops(stack, hop.field_ops)
            if new_stack is None:
                continue
            yield from _find_edges_along_cycle_path(g, cycle, path + [hop], unique, new_stack)


def find_edges_from_root(
    g: MultiDiGraph,
    node: str,
    path: list[EdgeAttributes] | None = None,
    seen: set[str] | None = None,
    filters: dict[str, str] | None = None,
    unique: bool = False,
    stack: FieldStack = (),
) -> t.Generator[list[EdgeAttributes]]:
    """
    Find all the complete paths in a graph by traversing the descendants of a node until we find
    a node without any descendants.

    For example, given the graph:
        A -> B -> C -> D

    If there are two edges between A->B and two edges between C->D:
           __         __
          /  \\       /  \
     --> A    B --> C    D -->
          \\__/       \\__/

    then traversing all the edges gives:
        A -> B -> C -> D
        A -> B -> C -> D
        A -> B -> C -> D
        A -> B -> C -> D

    Thus we consider each path during traversal, as each likely has slightly different attributes.
    """
    if path is None:
        path = []
    if seen is None:
        seen = set()

    if node in seen:
        yield path
    else:
        # If there's a loop [.., X, .., X], discard everything outside of the Xs as the path.
        if selfloop_edges := g.get_edge_data(node, node):
            for idx, data in _edges(selfloop_edges, unique).items():
                hop = data["attrs"]
                yield [hop]

        # Get direct descendants
        desc = descendants_at_distance(g, node, 1)
        if not desc:
            yield path
        else:
            desc = sorted(desc)  # nx.desc() above is non-deterministic
            for n in desc:
                yield from _traverse_path_along_edges(g, node, n, path, seen, filters, unique, stack)


def _traverse_path_along_edges(
    g: MultiDiGraph,
    node_src: str,
    node_dst: str,
    path: list | None = None,
    seen: set | None = None,
    filters: dict[str, str] | None = None,
    unique: bool = False,
    stack: FieldStack = (),
) -> t.Generator[list[EdgeAttributes]]:
    """
    Get the list of edges between two node, and find the paths for each of them.
    """
    if path is None:
        path = []
    if seen is None:
        seen = set()

    edges = g.get_edge_data(node_src, node_dst)
    for idx, data in _edges(edges, unique).items():
        hop = data["attrs"]
        yield from _merge_path(g, node_dst, hop, path, seen.union([node_src]), filters, unique, stack)


def _merge_path(
    g: MultiDiGraph,
    node: str,
    hop: EdgeAttributes,
    path: list[EdgeAttributes],
    seen: set[str],
    filters: dict[str, str] | None,
    unique: bool = False,
    stack: FieldStack = (),
) -> t.Generator[list[EdgeAttributes]]:
    """
    Append the hop to the path and continue from its node. If the node matches the filters, the hop is skipped
    and is replaced by a new edge from the hop's parent to each of the node's children, with the same query and
    path_idx, and the traversal continues from there. Filters are applied in the graph's edge direction.

    For example, given a path [a -> b -> c], if 'b' is skipped, then we create a path [a -> c] with a 'MERGED' edge.
    """
    if filters and _matches_filters(hop.child, filters) and node not in seen:
        children = descendants_at_distance(g, node, 1)
        if children:
            for child in sorted(children):
                for data in _edges(g.get_edge_data(node, child), unique).values():
                    bridge = EdgeAttributes(
                        parent=hop.parent,
                        child=data["attrs"].child,
                        query=hop.query,
                        path_idx=hop.path_idx,
                        type=EdgeType.DIRECT,
                        subtype=resolve_subtype(hop.subtype, data["attrs"].subtype),
                        category=EdgeCategory.MERGED,
                        field_ops=hop.field_ops + data["attrs"].field_ops,
                    )
                    yield from _merge_path(g, child, bridge, path, seen.union([node]), filters, unique, stack)
            return

    new_stack = apply_field_ops(stack, hop.field_ops)
    if new_stack is None:
        return
    yield from find_edges_from_root(g, node, path + [hop], seen, filters, unique, new_stack)


def _matches_filters(node: NodeAttributes, filters: dict[str, str]) -> bool:
    return all(getattr(node, key, None) == value for key, value in filters.items())


def _edges(edges: dict | None, unique: bool) -> dict:
    """
    Keep only the first edge per distinct set of field operations between two nodes when `unique` is set,
    otherwise keep all of them.
    """
    if unique and edges:
        seen_ops: set = set()
        kept = {}
        for key, data in edges.items():
            if data["attrs"].field_ops not in seen_ops:
                seen_ops.add(data["attrs"].field_ops)
                kept[key] = data
        return kept
    return edges


def _get_cycles(graph: MultiDiGraph) -> t.Generator:
    """
    Find all cycles in a graph.
    """
    errors = 0

    from networkx import simple_cycles

    for cycle in simple_cycles(graph):
        columns = [col for col in cycle if col.startswith("column")]

        if len(helpers.unique(columns)) == 1:
            # A valid cycle. This is a selfloop that passes through another node, e.g. a function.
            first_column = columns[0]
            idx = cycle.index(first_column)
            new_cycle = cycle[idx:] + cycle[:idx] + [first_column]
            logger.debug(f"Found valid cycle in graph: {new_cycle}")
            cycle = new_cycle
        else:
            if len(columns) == 0:
                logger.error(f"A cycle must contain 1 column node: {cycle}")
                errors = 1
            elif len(helpers.unique(columns)) > 1:
                logger.error(f"A cycle cannot contain more than 1 column (found {len(helpers.unique(columns))}): {cycle}")
                errors = 1

        yield cycle, errors


class NodeIndex:
    """
    An index that maps Node classes to every occurrence of that Node in the graph.
    Useful for searching over the graph using instances of Nodes, for example
    to filter the graph for only Column nodes.

    The index is updated as each Node is added to the graph.
    """

    def __init__(self) -> None:
        self._index: dict[type, list[NodeAttributes]] = defaultdict(list)

    def add(self, node: NodeAttributes) -> None:
        self._index[type(node)].append(node)

    def get(self, node_class: type) -> list[NodeAttributes]:
        return self._index.get(node_class, [])


def get_root_nodes(graph: MultiDiGraph) -> list[str]:
    """
    Get the root node of a graph. A root node has no parents.
    """
    selfloops = []

    def remove_selfloop_edges(n1: str, n2: str, edge_key: int) -> bool:
        attrs = graph[n1][n2][edge_key]["attrs"]
        if n1 == n2 and attrs:
            if n1 not in selfloops:
                selfloops.append(n1)
            return False
        return True

    # Remove all the selfloop edges so that we can find the root node,
    # and then add them back. (This is due to in/out_degree() inclduing them as edges)
    from networkx import subgraph_view

    view = subgraph_view(graph, filter_edge=remove_selfloop_edges)
    roots = [
        n
        for n in view.nodes
        if
        # A root node
        (view.in_degree(n) == 0 and view.out_degree(n) > 0)
        or
        # A selfloop
        (n in selfloops and view.degree(n) == 0)
    ]
    if selfloops:
        logger.debug(f"Found selfloops: {selfloops}")
    return roots
