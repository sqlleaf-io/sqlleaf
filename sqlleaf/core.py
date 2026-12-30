import json
import logging
import typing as t

from networkx import MultiDiGraph

from sqlleaf import exception, path
from sqlleaf.models.hook import Hook
from sqlleaf.models.node import EdgeAttributes, GraphAttributes, NodeAttributes
from sqlleaf.models.query.base_query import Query
from sqlleaf.models.query.holder import QueryHolder
from sqlleaf.processors.collector import collector
from sqlleaf.processors.generator import generator
from sqlleaf.registry import mappings
from sqlleaf.util import helpers

logging.getLogger("sqlglot").setLevel(logging.WARNING)
logger = logging.getLogger("sqlleaf")


class Lineage:
    """
    Holds the lineage as a networkx graph.
    """

    def __init__(self) -> None:
        self.graph = new_graph()  # The graph that contains all lineage
        self.subgraphs: list[MultiDiGraph] = []  # The subgraphs that make up the main graph
        self.collected_queries = collector.CollectQueryResult()
        self.user_defined_hooks: list[Hook] = []
        self.dialect: str = ""
        self.object_mapping: mappings.ObjectMapping | None = None

    def __repr__(self) -> str:
        """
        A summary of the lineage. Example: `<Lineage: 3 queries, 1 node, 2 edges>`.
        """
        num_queries = len(self.graph.graph["attrs"].queries)
        num_nodes = len(self.graph.nodes)
        num_edges = len(self.graph.edges)
        return (
            f"<Lineage: {helpers.pluralize(num_queries, 'query', 'queries')}, "
            f"{helpers.pluralize(num_nodes, 'node')}, {helpers.pluralize(num_edges, 'edge')}>"
        )

    def add(self, sql: str, dialect: str = "", on_error: str = "error", atomic: bool = True) -> Lineage:
        """
        Add the lineage of one or more SQL statements to the state.

        You can control how failed statements affect the lineage graph:
        If `atomic` is True, the lineage is only merged if *all* statements succeed.
        If `atomic` is False, each statement is merged as soon as it succeeds.

        Example:
            lineage = Lineage()
            lineage.add(sql="INSERT INTO b SELECT a FROM c", dialect="postgres")

            # The dialect can be reused from previous calls
            lineage.add(sql="INSERT INTO temp SELECT UPPER('a'")
        """
        exception.set_error_action(action=on_error)

        if not self.dialect and dialect == "":
            raise exception.SqlLeafException(
                "An empty dialect cannot be provided. Specify one via the 'dialect' parameter."
            )

        if not self.object_mapping:
            self.dialect = dialect
            self.object_mapping = mappings.ObjectMapping(dialect=dialect)

        self.collected_queries = collector.collect_queries(
            text=sql, dialect=self.dialect, object_mapping=self.object_mapping
        )

        pending: list[tuple[QueryHolder, MultiDiGraph]] = []
        for parent_holder in self.collected_queries.queries:
            # A parent holder wraps a top-level query, possibly containing downstream holders
            graph = new_graph()
            query_holders = parent_holder.get_all_holders()

            for holder in query_holders:
                # Produce lineage only for certain queries
                if holder.transformed and generator.query_has_lineage(holder.transformed):
                    generator.generate_lineage_for_query(holder, graph, self.user_defined_hooks)

            # Associate the query with the graph even if it has no lineage
            graph.graph["attrs"].add_query_to_graph(parent_holder)
            if atomic:
                pending.append((parent_holder, graph))
            else:
                self.merge_graph(graph)
                self.graph.graph["attrs"].add_query_to_graph(parent_holder)

        for parent_holder, graph in pending:
            self.merge_graph(graph)
            self.graph.graph["attrs"].add_query_to_graph(parent_holder)

        return self

    def merge_graph(self, subgraph: MultiDiGraph) -> None:
        """
        Merge the subgraph into the main graph, and also track the individual subgraphs.
        """
        self.subgraphs.append(subgraph)

        for n, data in subgraph.nodes(data=True):
            if self.graph.has_node(n):
                old_node_attrs = self.graph.nodes[n]["attrs"]

                # The incoming graph's edges must have their NodeAttributes updated to
                # match the existing graph's NodeAttributes.
                # This is because different graphs with identical Nodes will have different NodeAttributes models.
                for par, chi, edge_data in subgraph.edges(data=True):
                    # Overwrite the new edge's Node to be the old Node
                    if edge_data["attrs"].parent.full_name == n:
                        edge_data["attrs"].parent = old_node_attrs
                    if edge_data["attrs"].child.full_name == n:
                        edge_data["attrs"].child = old_node_attrs
            else:
                self.graph.add_node(n, **data)

        self.graph.add_edges_from(subgraph.edges(data=True))

    def get_edges(self) -> list[EdgeAttributes]:
        # TODO: use find_all_paths instead? so we can use a generator
        edges: list[EdgeAttributes] = [data["attrs"] for par, chi, data in self.graph.edges(data=True)]
        edges = sorted(
            edges, key=lambda e: (e.arg_index is None, e.arg_index or 0, e.parent.full_name, e.child.full_name)
        )
        for edge in edges:
            logger.debug(f"Found edge: {edge.parent.friendly_name} -> {edge.child.friendly_name}")
        return edges

    def get_nodes(self) -> list[NodeAttributes]:
        nodes: list[NodeAttributes] = [data["attrs"] for n, data in self.graph.nodes(data=True)]
        # TODO: sort on selected index?
        nodes = sorted(
            nodes, key=lambda e: (getattr(e, "catalog", ""), getattr(e, "schema", ""), getattr(e, "table", ""), e.name)
        )
        return nodes

    def get_original_queries(self) -> list[Query]:
        """
        Get the original queries from the graph.
        """
        return [q.original for q in self.graph.graph["attrs"].queries]

    def get_transformed_queries(self) -> list[Query]:
        """
        Get the transformed queries from the graph.
        """
        return [q.transformed for q in self.graph.graph["attrs"].queries]

    @property
    def paths(self) -> None:
        self.print_paths()
        return None

    def get_paths(self) -> t.Generator[path.LineagePath]:
        """
        paths: [
            {
                "id": "",
                "length": 2,
                "hops": [
                    "edge1",
                    "edge2
                ]
            }
        ]
        """
        for p in path.find_all_paths(graph=self.graph):
            yield p

    def print_json(self) -> None:
        """
        Print the graph as JSON.
        """
        nodes = self.get_nodes()
        edges = self.get_edges()
        queries = self.get_original_queries()
        paths = self.get_paths()

        _nodes = [n.to_dict() for n in nodes]
        _edges = [e.to_dict() for e in edges]
        _queries = [q.to_dict() for q in queries]
        _paths = [p.to_dict() for p in paths]

        print(
            json.dumps(
                {
                    "node": _nodes,
                    "edges": _edges,
                    "queries": _queries,
                    "paths": _paths,
                },
                indent=2,
            )
        )

    def print_tree(self, full_name: bool = False) -> None:
        """
        Print from the leaves to the root (as left to right) so that the tree is displayed correctly.
        Mimics the `tree` utility on Linux.

        For example, given query:
            INSERT INTO fruit.processed
            SELECT SUBSTRING(name, 2, 4) AS name
            FROM fruit.raw

        Output:
            .
            └── column[fruit.processed.name]
                └── function[SUBSTRING]
                    ├── column[fruit.raw.name]
                    ├── literal[2]
                    └── literal[4]
        """
        g = self.graph.reverse(copy=False)  # We print from the leaves to the roots
        attr = "full_name" if full_name else "friendly_name"

        def print_entry(name: str, prefix: str, is_last: bool, ancestors: frozenset[str]) -> None:
            connector = "└── " if is_last else "├── "
            print(prefix + connector + getattr(g.nodes[name]["attrs"], attr))
            # A last entry has no siblings below it, so its children are indented instead of guided
            child_prefix = prefix + ("    " if is_last else "│   ")
            print_children(name, child_prefix, ancestors | {name})

        def print_children(name: str, prefix: str, ancestors: frozenset[str]) -> None:
            children = sorted(n for n in g.successors(name) if n != name and n not in ancestors)
            for i, child in enumerate(children):
                print_entry(child, prefix, i == len(children) - 1, ancestors)

        root_columns = path.get_root_nodes(g)
        print(".")
        for i, root in enumerate(root_columns):
            print_entry(root, "", i == len(root_columns) - 1, frozenset())

    def print_paths(self) -> None:
        """
        Iterate over all the paths in the graph and print each one.

        Example output:
          column[fruit.raw.apple] -> function[UPPER] - column[fruit.processed.apple]
        """
        for _path in self.get_paths():
            nodes = _path.node_hops()
            line = ""

            for i, node in enumerate(nodes):
                line += node.friendly_name
                if i < len(nodes) - 1:
                    line += " -> "
            print(line)

    def register_hooks(self, hooks: list[Hook]) -> None:
        """
        Register user-defined hooks.

        A hook allows a user to provide their own logic to control how nodes are created.
        Each hook is represented by a Hook object which specifies:
        - name: a unique identifier for the hook
        - kind: the Node class the hook applies to
        - func: a callable that accepts a Node instance and returns the Node to use, or None to skip it

        A hook runs after a node has been created, but before the node is added to the graph.
        This gives the user maximum control over the node's properties, exposing attributes
        such as the object's name and its underlying SQL expression for inspection.

        When we attempt to create the path [A -> B -> C] in the graph, if we have a hook that
        prevents the creation of B, then we set A is the previous node, and C as the next,
        resulting in the path [A -> C].

        Examples:
            ### 1. Never create a FunctionNode.
            hooks = [Hook(name="skip_all_functions", kind=FunctionNode, func=lambda n: None)]

            ### 2. Only create a FunctionNode if its name is 'SUM'.
            def my_func(node):
                return node if node.name == "SUM" else None
            hooks = [Hook(name="only_sum", kind=FunctionNode, func=my_func)]
        """
        self.user_defined_hooks.extend(hooks)

    def deregister_hooks(self, hooks: list[Hook]) -> None:
        """
        The inverse of `register_hooks()`: remove a hook (by name) from the list of user-defined hooks.
        """
        self.user_defined_hooks = [udh for udh in self.user_defined_hooks if udh not in hooks]


def new_graph() -> MultiDiGraph:
    """
    A graph has attributes along with its node and edges.
    """
    return MultiDiGraph(attrs=GraphAttributes())
