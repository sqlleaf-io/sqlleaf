from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import Scope

from sqlleaf.mappings import ObjectMapping
from sqlleaf.util.expression import find_enclosing, get_row_alias, is_ambiguous_column
from sqlleaf.util.scope import build_row_scopes
from sqlleaf.processors.typing.type_resolver import (
    get_composite_table,
    get_row_type,
    get_source_column_type,
    lookup_composite_fields,
    try_lookup_udf_call,
)

ANNOTATED_EXPRESSIONS = (
    exp.Column,
    exp.Dot,
    exp.Paren,
    exp.Subquery,
    exp.Array,
    exp.ArrayAgg,
    exp.Bracket,
    exp.Explode,
    exp.Unnest,
    exp.Window,
    exp.Anonymous,
)


def annotate_statement(
    statement: exp.Expr, mapping: ObjectMapping, overwrite_types: bool = False
) -> CompositeTypeAnnotator | None:
    """Annotate a statement's types in place: sqlglot's types first, then PostgreSQL composite types.

    Returns the annotator so a caller can ask for further types without rebuilding scopes, or None for
    dialects without composite types.

    Example: in `SELECT (i.payload).y FROM items i`, `i.payload` gets `pair` and the dot gets `TEXT`.
    """
    annotate_types(statement, dialect=mapping.dialect, schema=mapping, overwrite_types=overwrite_types)
    if not mapping.dialect_config.SUPPORTS_COMPOSITE_TYPES:
        return None
    annotator = CompositeTypeAnnotator(statement, mapping)
    annotator.annotate()
    return annotator


class CompositeTypeAnnotator:
    """Infer the composite types of a statement's expressions and store them on `.type`.

    Example: `CompositeTypeAnnotator(stmt, mapping).type_of(column)` gives `pair` for a `pair` column.
    """

    def __init__(self, statement: exp.Expr, mapping: ObjectMapping) -> None:
        self.statement = statement
        self.mapping = mapping
        self.resolvers = {key: Resolver(scope, mapping) for key, scope in build_row_scopes(statement).items()}
        self._cache: dict[tuple[int, int], tuple[exp.Expr, exp.DataType | None]] = {}

    def annotate(self) -> None:
        """Store the inferred type of every annotatable expression, children before parents.

        Example: `ARRAY[i.payload]` stores `pair` on `i.payload` and then `pair[]` on the array.
        """
        for node in reversed(list(self.statement.walk(bfs=False))):
            if isinstance(node, ANNOTATED_EXPRESSIONS):
                store_type(node, self.type_of(node))

    def type_of(self, expression: exp.Expr, resolver: Resolver | None = None) -> exp.DataType | None:
        """Return an expression's type, inferring composite types once per expression and resolver.

        Example: `unnest(i.tags)` with `tags pair[]` gives `pair`.
        """
        expression = expression.unnest()
        resolver = resolver or find_enclosing(expression, self.resolvers)
        key = (id(expression), id(resolver))
        cached = self._cache.get(key)
        if cached is not None and cached[0] is expression:
            return cached[1]
        self._cache[key] = (expression, None)  # stops infinite recursion on self-referencing CTEs
        data_type = self._infer(expression, resolver)
        self._cache[key] = (expression, data_type)
        return data_type

    def fields_of(self, expression: exp.Expr, resolver: Resolver | None = None) -> list[exp.ColumnDef] | None:
        """Return the fields of a composite expression, preferring a UDF's declared OUT columns.

        Example: `(get_pairs()).*` gives the two columns of its `RETURNS TABLE`.
        """
        call = expression.expression if isinstance(expression, exp.Dot) else expression
        udf = try_lookup_udf_call(call, self.mapping)
        if udf and udf.return_columns:
            return udf.return_columns
        return lookup_composite_fields(self.type_of(expression, resolver), self.mapping)

    def _infer(self, expression: exp.Expr, resolver: Resolver | None) -> exp.DataType | None:
        """Infer an expression's type, dispatching on its shape and falling back to sqlglot's own type.

        Example: for `p.items pair[]`, both `p.items[1]` and `unnest(p.items)` give `pair`.
        """
        match expression:
            case exp.Cast():
                return expression.to
            case exp.Subquery() | exp.Select():
                return self._infer_subquery(expression)
            case exp.Column() if resolver is not None:
                return self._infer_column(expression, resolver)
            case exp.Dot() if isinstance(expression.expression, exp.Identifier):
                return self._infer_dot_field(expression, resolver)
            case exp.Array() | exp.ArrayAgg():
                return self._infer_array(expression, resolver)
            case exp.Bracket() | exp.Explode() | exp.Unnest():
                return self._infer_array_element(expression, resolver)
            case exp.Window():
                return self._infer_window(expression, resolver)
            case _:
                return self._infer_call(expression, resolver)

    def _infer_subquery(self, expression: exp.Subquery | exp.Select) -> exp.DataType | None:
        """Infer a single-column subquery's output type.

        Example: `(SELECT p.items FROM items p)` gives the type of `p.items`.
        """
        projections = expression.selects
        if len(projections) != 1 or projections[0].unalias().is_star:
            return None
        source = expression.unwrap() if isinstance(expression, exp.Subquery) else expression
        return self.type_of(projections[0].unalias(), self.resolvers.get(id(source)))

    def _infer_column(self, expression: exp.Column, resolver: Resolver) -> exp.DataType | None:
        """Infer a column's composite type, trying each enclosing resolver in turn.

        Falls back to SQLGlot's own inferred type when no candidate resolver can answer.

        Example: `p.items` inside a scalar subquery can resolve against an outer `FROM items p`.
        """
        for candidate in (resolver, *resolver.outer_resolvers()):
            table = get_column_table_name(expression, candidate)

            if not expression.table and is_inside_source(expression, candidate, table):
                if expression.name in candidate.scope.selected_sources:
                    return get_row_type(expression.name, candidate)
                continue

            alias = None if table else get_row_alias(expression, candidate)
            if alias is not None:
                return get_row_type(alias.name, candidate) or self._infer_unnest_row(alias.name, candidate)

            if table in candidate.scope.selected_sources:
                return self._infer_from_source(expression, table, candidate)

            if not expression.table and is_ambiguous_column(expression.name, candidate):
                return None

        return expression.type

    def _infer_from_source(self, expression: exp.Column, table: str, resolver: Resolver) -> exp.DataType | None:
        """Infer a column's type from the table or derived-table source bound to `table`.

        Example: `p.total` over `FROM (SELECT SUM(amount) AS total FROM sales) p` gives the type of `SUM(amount)`.
        """
        node, source = resolver.scope.selected_sources[table]

        if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
            return get_source_column_type(source, node, expression.name, self.mapping)

        if isinstance(source, Scope):
            names = resolver.get_source_columns(table)
            projection = find_scope_projection(source, names, expression.name)
            if projection is not None and not projection.is_star:
                return self.type_of(projection.unalias(), self.resolvers.get(id(source.expression)))
        return None

    def _infer_unnest_row(self, alias: str, resolver: Resolver) -> exp.DataType | None:
        """Infer the element type of an UNNEST bound to an alias in the resolver's scope.

        Example: `p` in `FROM unnest(ARRAY[ROW(1, 'a')::pair]) AS p` gives `pair`.
        """
        node, source = resolver.scope.selected_sources[alias]
        relation = source.expression if isinstance(source, Scope) else node
        unnest = relation.this if isinstance(relation, exp.Lateral) else relation
        if isinstance(unnest, exp.Table):
            rows_from = unnest.args.get("rows_from") or []
            unnest = rows_from[0] if len(rows_from) == 1 else None
        if not isinstance(unnest, exp.Unnest):
            return None
        return self.type_of(unnest, resolver)

    def _infer_dot_field(self, expression: exp.Dot, resolver: Resolver | None) -> exp.DataType | None:
        """Infer a composite field's type from a dot access.

        Example: `(p.address).city` gives the type of the `city` field.
        """
        fields = self.fields_of(expression.this.unnest(), resolver)
        return next((field.kind for field in fields or [] if field.name == expression.expression.name), None)

    def _infer_array(self, expression: exp.Array | exp.ArrayAgg, resolver: Resolver | None) -> exp.DataType | None:
        """Infer an array's type from its first element.

        Falls back to SQLGlot's own inferred type when the element's type can't be determined.

        Example: `ARRAY[p.items]` gives an array of `p.items`'s type.
        """
        element = expression.this if isinstance(expression, exp.ArrayAgg) else next(iter(expression.expressions), None)
        element_type = self.type_of(element, resolver) if element is not None else None
        if element_type is None:
            return expression.type
        return exp.DataType(this=exp.DType.ARRAY, expressions=[element_type.copy()], nested=True)

    def _infer_array_element(
        self, expression: exp.Bracket | exp.Explode | exp.Unnest, resolver: Resolver | None
    ) -> exp.DataType | None:
        """Infer an array element's type from an indexing, EXPLODE, or UNNEST operation.

        Falls back to SQLGlot's own inferred type when the array's own type can't be determined.

        Example: `UNNEST(p.items)` gives the element type of `p.items`.
        """
        if isinstance(expression, exp.Bracket) and any(isinstance(index, exp.Slice) for index in expression.expressions):
            return None

        array = expression.expressions[0] if isinstance(expression, exp.Unnest) else expression.this
        array_type = self.type_of(array, resolver)
        if array_type is not None and array_type.is_type(exp.DType.ARRAY) and array_type.expressions:
            return array_type.expressions[0]
        return expression.type

    def _infer_window(self, expression: exp.Window, resolver: Resolver | None) -> exp.DataType | None:
        """Infer a window function's type, taking the argument's type for value-picking functions.

        Example: `FIRST_VALUE(p.items) OVER (...)` gives the type of `p.items`.
        """
        if isinstance(expression.this, (exp.FirstValue, exp.LastValue, exp.NthValue)):
            return self.type_of(expression.this.this, resolver)
        return expression.type

    def _infer_call(self, expression: exp.Expr, resolver: Resolver | None) -> exp.DataType | None:
        """Infer a function call's return type, covering record-populating and user-defined functions.

        Falls back to SQLGlot's own inferred type when the call has no known return type.

        Example: `make_pair(1, 2)` gives the user-defined function's declared return type.
        """
        call = expression.expression if isinstance(expression, exp.Dot) else expression
        if not isinstance(call, exp.Anonymous):
            return expression.type

        if call.name.lower() in self.mapping.dialect_config.POPULATE_RECORD_FUNCTIONS and call.expressions:
            return self.type_of(call.expressions[0], resolver) or expression.type

        udf = try_lookup_udf_call(call, self.mapping)
        return udf.return_type if udf and udf.return_type is not None else expression.type


def is_inside_source(expression: exp.Expr, resolver: Resolver, table: str) -> bool:
    """Whether the expression sits inside the derived table or lateral subquery bound to `table`, which cannot see its own alias.

    Example: `u` in `FROM users u, LATERAL (SELECT u) s` is inside `s`, so it can't mean `s.u`.
    """
    source = resolver.scope.selected_sources.get(table, (None, None))[1]
    return isinstance(source, Scope) and find_enclosing(expression, {id(source.expression): source}) is not None


def find_scope_projection(source: Scope, outputs: list[str], name: str) -> exp.Expr | None:
    """Find a scope's unaliased projection matching an unambiguous output name.

    An alias column list renames the outputs positionally.

    Example: `p.total` gives the unaliased `SUM(amount)` projection aliased as `total`, as does `p.total` over
    `(SELECT SUM(amount) AS x FROM sales) AS p(total)`.
    """
    renamed = source.expression.parent.args.get("alias") if source.expression.parent else None
    if isinstance(renamed, exp.TableAlias) and renamed.columns:
        outputs = [column.name for column in renamed.columns] + outputs[len(renamed.columns) :]
    relation = source.expression.this if isinstance(source.expression, exp.Lateral) else source.expression
    relation = relation.unnest()
    if not isinstance(relation, exp.Query):
        return None
    selects = relation.selects
    if outputs.count(name) == 1:
        index = outputs.index(name)
        if index < len(selects):
            return selects[index].unalias()
    return None


def store_type(node: exp.Expr, data_type: exp.DataType | None) -> None:
    """Store an inferred type unless sqlglot already knows a type that is at least as specific.

    A composite result always wins, because sqlglot can't infer composites. A scalar result only fills an unknown type.

    Example: `i.payload` typed `USER-DEFINED` (no name) by sqlglot is replaced with `pair`, while `i.id INT` is kept.
    """
    if data_type is None:
        return
    current = node.type
    if current is None or current.is_type(exp.DType.UNKNOWN) or (is_composite_type(data_type) and current != data_type):
        node.type = data_type.copy()


def is_composite_type(data_type: exp.DataType | None) -> bool:
    """Whether a type is a named composite, or an array (at any depth) of one.

    Example: `pair` -> True, `pair[][]` -> True, `INT[]` -> False.
    """
    while isinstance(data_type, exp.DataType) and data_type.is_type(exp.DType.ARRAY) and data_type.expressions:
        data_type = data_type.expressions[0]
    return get_composite_table(data_type) is not None


def get_column_table_name(column: exp.Column, resolver: Resolver) -> str:
    """Return a column's table name, as written or else as resolved by the resolver, or "" if unknown.

    Example: `p.items` gives `p`; a bare `items` over `FROM items_t p` gives `p`.
    """
    if column.table:
        return column.table
    identifier = resolver.get_table(column)
    return identifier.name if identifier is not None else ""
