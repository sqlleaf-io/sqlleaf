from __future__ import annotations

import logging
import typing as t
from dataclasses import dataclass
from functools import singledispatchmethod

from sqlglot import exp
from sqlglot.optimizer import Scope

from sqlleaf import exception
from sqlleaf.models import node as n
from sqlleaf.models.context import GeneratorContext, PositionContext
from sqlleaf.models.hook import Hook
from sqlleaf.models.query import CopyQuery, PutQuery, QueryKind, TableQuery, UnloadQuery
from sqlleaf.processors.typing import type_resolver
from sqlleaf.typing import SqlObjectType, TableType
from sqlleaf.util import column
from sqlleaf.util import expression as ex
from sqlleaf.util.scope import find_column_source, get_lateral_source, get_select_scopes, get_subquery_scope
from sqlleaf.util.types import is_record_type

logger = logging.getLogger("sqlleaf")


class SingleDispatchMethodLogger(singledispatchmethod):
    """
    Override the functools.singledispatchmethod class to print the methods that get called.
    Used for debugging purposes.
    """

    def __get__(self, obj: t.Any, cls: t.Any = None) -> t.Any:
        def wrapper(*args: t.Any, **kwargs: t.Any) -> t.Any:
            """
            Intercept execution and print the function calls.
            """
            target_type = type(args[0])
            actual_func = self.dispatcher.dispatch(target_type)

            class_name, func_name = actual_func.__qualname__.rsplit(".", 1)
            logger.debug(f"Dispatching to: '{func_name}' ({class_name}) for expr: {type(args[0])}")

            result = actual_func(obj, *args, **kwargs)
            return result

        t.cast(t.Any, wrapper).register = self.register
        return wrapper


singledispatchmethodlogger = SingleDispatchMethodLogger


@dataclass(frozen=True)
class EdgeToCreate:
    parent: n.NodeAttributes | None
    child: n.NodeAttributes | None
    field_ops: tuple[n.edges.FieldOp, ...] = ()


class BaseGenerator:
    # A registry to store subclasses
    _dialects: dict[str, type[BaseGenerator]] = {}
    dialect = ""

    def __init__(self) -> None:
        self.hooks: dict[type, Hook] = {}

    @singledispatchmethodlogger
    def process(self, expr: exp.Expr, gen_ctx: GeneratorContext, pos_ctx: PositionContext) -> t.Iterator[EdgeToCreate]:
        # See the functions below for correct examples.
        raise exception.GeneratorError(message=f"Type is not yet registered with a method: {type(expr)}")

    def __init_subclass__(cls, **kwargs: t.Any) -> None:
        """Automatically registers subclasses when they are defined."""
        super().__init_subclass__(**kwargs)
        BaseGenerator._dialects[cls.dialect] = cls

    @process.register(exp.DataType)
    @process.register(exp.Identifier)
    @process.register(exp.ColumnDef)
    def skip(self, expr: exp.Expr, gen_ctx: GeneratorContext, pos_ctx: PositionContext) -> t.Iterator[EdgeToCreate]:
        """
        This causes tree traversal to stop.
        """
        logger.debug(f"Skipping expression: {type(expr)} {str(expr)}")
        yield EdgeToCreate(None, None)

    @classmethod
    def from_dialect(cls, dialect: str) -> BaseGenerator:
        """Instantiates a class from the registry by name."""
        target_class = cls._dialects.get(dialect)
        if not target_class:
            return BaseGenerator()
        return target_class()

    def add_hooks(self, hooks: list[Hook]) -> None:
        """
        Add user-defined hooks.
        """
        self.hooks = {h.kind: h for h in hooks}

    def do_grandparents(
        self,
        grandparents: list[exp.Expr],
        parent: n.NodeAttributes | None,
        gen_ctx: GeneratorContext,
        pos_ctx: PositionContext,
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process a list of grandparents, which are parents of parent expressions.

        This is called after a parent->child edge as been processed, and now we
        have additional expressions to now process, i.e. [grandparents]->parent->child
        """
        if parent is None:
            if gen_ctx.child_node is None:
                # Catches programming errors when adding new visitors
                raise exception.GeneratorError(message="A parent cannot be None when processing grandparents.")

            # This may occur due to a user-provided hook function that turned the parent into None.
            # For example, perhaps we attempted to create the path [A -> B -> C] in the graph, but the hook prevented the
            # creation of B; thus we set A is the previous node and C as the next, resulting in the path [A -> C].
            parent = gen_ctx.child_node

        if parent.kind in n.NODE_KINDS_WITH_PARAMETERS:
            pos_ctx = pos_ctx.replace(function_depth=[*pos_ctx.function_depth, pos_ctx.function_arg_index])

        # Arguments are indexed relative to their parent, so reset rather than inherit the parent's own position
        pos_ctx = pos_ctx.replace(function_arg_index=0)
        for grand_expr in grandparents:
            gen_ctx = gen_ctx.replace(expr=grand_expr, child_node=parent)
            yield from self.process(gen_ctx.expr, gen_ctx=gen_ctx, pos_ctx=pos_ctx)
            pos_ctx = pos_ctx.replace(function_arg_index=pos_ctx.function_arg_index + 1)

    def create_node[N: n.NodeAttributes](self, node: N) -> N | None:
        """
        Create a node, but first run it through the list of hooks to modify its behavior.
        """
        # Run against the hooks
        hook = self.hooks.get(type(node))
        if hook:
            logger.debug(f"Running hook '{hook.name}' on node type '{node.__class__.__name__}'")
            result = hook.func(node)
            return result
        return node

    @process.register(exp.AtTimeZone)
    @process.register(exp.Func)
    def process_function(
        self, expr: exp.Func, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process a function.
        """
        if isinstance(expr, exp.Cast) and ex.is_row_function(expr.this.unnest()) and is_record_type(expr.to):
            # ROW(...)::composite folds the cast into the RowNode
            yield from self.process_row(expr.this.unnest(), expr.to, gen_ctx, pos_ctx)
            return

        parent = self.create_node(n.FunctionNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

        grandparents = ex.get_function_args(expr=expr)
        yield from self.do_grandparents(grandparents, parent, gen_ctx, pos_ctx)

    def process_row(
        self, row: exp.Anonymous, cast_type: exp.DataType | None, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        A record constructor, optionally cast to a composite type: ROW('a', ROW('b', 'c'))::val

        The type is the cast's, else the field type the enclosing ROW expects at this position, else `record`.
        """
        mapping = gen_ctx.query.object_mapping
        data_type = cast_type
        child = gen_ctx.child_node

        if data_type is None and isinstance(child, n.RowNode) and pos_ctx.function_arg_index < len(child.row_fields):
            expected = child.row_fields[pos_ctx.function_arg_index][1]
            if expected:
                data_type = exp.DataType.build(expected, dialect=gen_ctx.query.dialect, udt=True)

        if data_type is None:
            data_type = exp.DataType.build("record", udt=True)

        fields = type_resolver.lookup_composite_fields(data_type, mapping) or []
        row_fields = tuple((f.name, f.kind.sql(dialect=gen_ctx.query.dialect) if f.kind else "") for f in fields)

        row_ctx = gen_ctx.replace(expr=row, new_data_type=data_type)
        parent = self.create_node(n.RowNode(row_fields, str(data_type)).with_context(row_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

        yield from self.do_grandparents(row.expressions, parent, gen_ctx, pos_ctx)

    @process.register
    def process_lateral(
        self, expr: exp.Lateral, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT ... CROSS APPLY ...
        """
        gen_ctx = gen_ctx.replace(expr=expr.this)
        yield from self.process(expr.this, gen_ctx, pos_ctx)

    @process.register
    def process_ts_or_ds_to_date(
        self, expr: exp.TsOrDsToDate, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT EOMONTH(created_at) FROM source
        """
        parent = gen_ctx.child_node
        yield from self.do_grandparents([expr.this], parent, gen_ctx, pos_ctx)

    @process.register
    def process_tuple(
        self, expr: exp.Tuple, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        parent = gen_ctx.child_node
        grandparents = expr.expressions
        yield from self.do_grandparents(grandparents, parent, gen_ctx, pos_ctx)

    @process.register
    def process_distinct(
        self, expr: exp.Distinct, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT COUNT(DISTINCT name) AS cnt
        """
        parent = gen_ctx.child_node
        grandparents = expr.expressions
        yield from self.do_grandparents(grandparents, parent, gen_ctx, pos_ctx)

    @process.register
    def process_lambda(
        self, expr: exp.Lambda, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT TRANSFORM(numbers, x -> x * 2)
        """
        parent = gen_ctx.child_node
        yield from self.do_grandparents([expr.this], parent, gen_ctx, pos_ctx)

    @process.register
    def process_array(
        self, expr: exp.Array, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT ARRAY[1, p.a + 2] AS result
        SELECT ARRAY(SELECT p.a FROM items p) AS result
        """
        array_ctx = gen_ctx
        if (
            gen_ctx.data_type is not None
            and gen_ctx.data_type.is_type(exp.DType.UNKNOWN)
            and expr.type
            and expr.is_type(exp.DType.ARRAY)
        ):
            array_ctx = gen_ctx.replace(new_data_type=expr.type)

        parent = self.create_node(n.ArrayNode().with_context(array_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

        if len(expr.expressions) == 1 and isinstance(expr.expressions[0], exp.Select):
            # ARRAY(SELECT ...) collects every returned row, so walk the projection inside the inner query's scope
            query = expr.expressions[0]
            scope = t.cast(Scope, gen_ctx.scope)
            subquery_scope = get_subquery_scope(scope, query)
            height, width = gen_ctx.scope_positions.get_position_for_expr(query)
            child_ctx = pos_ctx.replace(query_depth=height, query_width=width)
            yield from self.do_grandparents(
                [query.selects[0]], parent, gen_ctx.replace(scope=subquery_scope), child_ctx
            )
            return

        yield from self.do_grandparents(expr.expressions, parent, gen_ctx, pos_ctx)

    @process.register
    def process_window(
        self, expr: exp.Window, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT ROW_NUMBER() OVER (ORDER BY name DESC) AS amount
        """
        if isinstance(expr.this, exp.WithinGroup):
            # SELECT PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY amount) OVER () AS median
            yield from self.process(expr.this, gen_ctx, pos_ctx)
            return

        parent = self.create_node(n.WindowNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

        func = expr.this.this if isinstance(expr.this, (exp.IgnoreNulls, exp.RespectNulls)) else expr.this
        grandparents = ex.get_function_args(expr=func)
        yield from self.do_grandparents(grandparents, parent, gen_ctx, pos_ctx)

    @process.register(exp.Literal)
    @process.register(exp.Boolean)
    def process_literal(
        self, expr: exp.Literal, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        select 'hello' as greeting
        """
        parent = self.create_node(n.LiteralNode(name=expr.sql()).with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register(exp.National)
    @process.register(exp.HexString)
    @process.register(exp.BitString)
    @process.register(exp.ByteString)
    @process.register(exp.RawString)
    @process.register(exp.UnicodeString)
    def process_prefixed_string(
        self, expr: exp.Expr, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT N'hello' AS greeting, X'1F' AS hex, B'101' AS bits, E'a\\nb' AS bytes, $$hi$$ AS raw, U&'d\\0061t' AS uni
        """
        literal = exp.Literal.string(expr.this)
        yield from self.process_literal(literal, gen_ctx.replace(expr=literal), pos_ctx)

    @process.register
    def process_star(
        self, expr: exp.Star, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        select count(*) as cnt
        """
        parent = self.create_node(n.StarNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register
    def process_null(
        self, expr: exp.Null, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        parent = self.create_node(n.NullNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register
    def process_neg(
        self, expr: exp.Neg, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT -10
        """
        parent = self.create_node(n.LiteralNode(name="-" + expr.name).with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register
    def process_bitwise_not(
        self, expr: exp.BitwiseNot, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT ~id AS inverted
        """
        parent = self.create_node(n.FunctionNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

        yield from self.do_grandparents([expr.this], parent, gen_ctx, pos_ctx)

    @process.register
    def process_anonymous(
        self, expr: exp.Anonymous, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Functions or user-defined functions, e.g. SELECT my.func()
        sqlglot recognises most functions as 'Anonymous', so we assume they're functions
        unless they're in the mapping.
        """
        if ex.is_row_function(expr):
            yield from self.process_row(expr, None, gen_ctx, pos_ctx)
            return

        schema, function = ex.get_udf_name(expr)
        node_args = expr.expressions
        # node_args = list(expr.flatten())

        # A function has to be registered to be a UDF
        udf_query = gen_ctx.query.object_mapping.lookup_udf_call(expr, raise_on_missing=False)
        parent: n.NodeAttributes | None
        if udf_query:
            parent = self.create_node(n.UserDefinedFunctionNode().with_context(gen_ctx).with_positions(pos_ctx))
        else:
            parent = self.create_node(n.FunctionNode().with_context(gen_ctx).with_positions(pos_ctx))

        # TODO: pass the type to the above

        yield EdgeToCreate(parent, gen_ctx.child_node)

        grandparents = node_args
        yield from self.do_grandparents(grandparents, parent, gen_ctx, pos_ctx)

    @process.register
    def process_within_group(
        self, expr: exp.WithinGroup, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT MODE() WITHIN GROUP (ORDER BY name DESC) AS name
        """
        gen_ctx = gen_ctx.replace(expr=expr.this)
        parent = self.create_node(n.FunctionNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

        grandparents = ex.get_function_args(expr=expr.this) + [ordered.this for ordered in expr.expression.expressions]
        yield from self.do_grandparents(grandparents, parent, gen_ctx, pos_ctx)

    @process.register
    def process_select(
        self, expr: exp.Select, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT (SELECT 1) AS name
                ^-------
        """
        # This is processed by the traversal into the subquery
        yield EdgeToCreate(None, None)

    @process.register
    def process_case(
        self, expr: exp.Case, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT CASE WHEN count(*) > 1 THEN 1 ELSE 0 END AS my_var
        """
        # If no default is specified, the default is NULL (via ANSI SQL) TODO: however in PL/pgsql it's an error instead
        default = expr.args.get("default") or exp.Null()
        thens = [if_expr.args.get("true") or if_expr.args.get("false") for if_expr in expr.args.get("ifs", [])]
        grandparents = [default] + thens

        yield from self.do_grandparents(grandparents, gen_ctx.child_node, gen_ctx, pos_ctx)

    @process.register
    def process_binary(
        self, expr: exp.Binary, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT 1 + 2 AS age
        """
        if isinstance(expr, (exp.Dot, exp.Bracket)):
            yield from self.process_field_chain(expr, gen_ctx, pos_ctx)
        else:
            parent = self.create_node(n.FunctionNode().with_context(gen_ctx).with_positions(pos_ctx))
            yield EdgeToCreate(parent, gen_ctx.child_node)

            grandparents = [expr.left, expr.right]
            yield from self.do_grandparents(grandparents, parent, gen_ctx, pos_ctx)

    def process_field_chain(
        self, expr: exp.Dot | exp.Bracket, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process a chain of field/array accesses, e.g. `a.b`, `a.b.c`, `a[0]`, `a.b[0]`.

        Walks back to the left-most object so lineage points at the real source column, not the final field token.
        """
        base: exp.Expr = expr
        while isinstance(base, (exp.Dot, exp.Bracket)):
            base = base.this

        if isinstance(base, exp.Column):
            # If the base is a Column, run it through normal Column handling.
            logger.debug(f"Struct/Array access: processing base column {base.sql(dialect=self.dialect)}")
            yield from self.process(base, gen_ctx.replace(expr=base), pos_ctx)

        elif (
            isinstance(base, exp.Subquery) and isinstance(expr, exp.Dot) and isinstance(expr.expression, exp.Identifier)
        ):
            yield from self.process_inline_subquery_field(base, expr.expression, gen_ctx, pos_ctx)

        else:
            # If the base isn't a Column (e.g., a schema-qualified routine),
            # process only the right-hand side so that UDF/qualified-name dispatch still works
            gen_ctx = gen_ctx.replace(expr=expr.right if isinstance(expr, exp.Binary) else expr.this)
            yield from self.process(gen_ctx.expr, gen_ctx, pos_ctx)

    def process_inline_subquery_field(
        self, base: exp.Subquery, field: exp.Identifier, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process composite access on an inline subquery, e.g.:
        `(SELECT source.name AS name, source.age AS age FROM source).name`

        Resolves the selected field inside the subquery scope.
        """
        selected = next((sel for sel in base.selects if sel.alias_or_name == field.name), None)
        if selected is None:
            return

        scope = t.cast(Scope, gen_ctx.scope)
        query = base.this
        subquery_scope = next((s for s in scope.subquery_scopes if s.expression == query), None)
        if subquery_scope is None:
            return

        height, width = gen_ctx.scope_positions.get_position_for_expr(query)
        child_ctx = pos_ctx.replace(query_depth=height, query_width=width)
        selected_expr = selected.unalias()
        selected_ctx = gen_ctx.replace(expr=selected_expr, scope=subquery_scope)
        yield from self.process(selected_expr, selected_ctx, child_ctx)

    def process_table_column(
        self, expr: exp.TableColumn, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        A UDTF such as 'string_agg(my_table)'
        """
        scope = gen_ctx.scope
        if not isinstance(scope, Scope):
            raise exception.GeneratorError(f"Unexpected scope type: {scope}")

        source_table: exp.Expr | None = dict(scope.references).get(expr.name)  # Should be UNNEST()

        # A subquery inside a LATERAL reads the row of a source of the outer query
        outer = scope.parent
        while source_table is None and outer is not None:
            source_table = get_lateral_source(outer, expr.name)
            outer = outer.parent

        parent = (
            n
            .ColumnNode(catalog="", schema="", table=expr.name, column=expr.name, source=source_table)
            .with_context(gen_ctx)
            .with_positions(pos_ctx)
        )
        # Preserve the object as we need to access the object's properties below
        if maybe_parent := self.create_node(parent):
            yield EdgeToCreate(maybe_parent, gen_ctx.child_node)

    @process.register
    def process_var(
        self, expr: exp.Var, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Var "QUARTER" in: "SELECT EXTRACT(QUARTER FROM <DATE>)"
        """
        if gen_ctx.query.object_mapping.dialect_config.has_function(expr.name.lower(), 0):
            # A zero-argument function without parentheses, e.g. SELECT system_user.
            # We re-route it here because some system functions are missing from sqlglot and are
            # parsed as exp.Column. Rather than patch the parser, we create a temporary Anonymous node instead
            anonymous = exp.Anonymous(this=expr.name)
            yield from self.process_anonymous(anonymous, gen_ctx.replace(expr=anonymous), pos_ctx)
            return

        parent = self.create_node(n.VarNode(name=gen_ctx.expr.name).with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register
    def process_column(
        self, expr: exp.Column, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process a column of a relation (table, CTE, etc).
        """
        source_table = find_column_source(expr.table, t.cast(Scope, gen_ctx.scope))

        if source_table and not isinstance(
            source_table, (exp.Table, exp.Subquery, exp.Select, exp.SetOperation, exp.Lateral, exp.Unnest)
        ):
            raise exception.GeneratorError(message=f"Unexpected source type: {type(source_table)}")

        parent = (
            n
            .ColumnNode(
                catalog=expr.catalog,
                schema=expr.db,
                table=expr.table,
                column=expr.name,
                source=source_table,
            )
            .with_context(gen_ctx)
            .with_positions(pos_ctx)
        )
        # Preserve the object as we need to access the object's properties below
        if maybe_parent := self.create_node(parent):
            yield EdgeToCreate(maybe_parent, gen_ctx.child_node)

            if parent.is_ordinality_column():
                # The WITH ORDINALITY column has no source other than a series
                series = self.create_node(n.SeriesNode().with_context(gen_ctx).with_positions(pos_ctx))
                yield EdgeToCreate(series, maybe_parent)
                return

            if isinstance(source_table, exp.Table) and parent.parent_kind == TableType.CTE:
                yield from self._process_cte_alias_column(maybe_parent, source_table, gen_ctx, pos_ctx)
            if isinstance(source_table, exp.Table) and parent.parent_kind == TableType.VIEW:
                yield from self._process_view_alias_column(maybe_parent, source_table, gen_ctx, pos_ctx)

        source = parent.source_scope
        if isinstance(source, Scope) and isinstance(source.expression, exp.Unnest):
            # Traverse into the UNNEST function, e.g. UNNEST(ARRAY['a']) WITH ORDINALITY AS src(name, age)
            # A LATERAL UNNEST is not followed here, as process_lateral() already processes it
            source = source.expression

        if isinstance(source, (exp.Table, exp.Unnest)):
            # Traverse into the table (esp. needed by "ROWS FROM")
            gen_ctx = gen_ctx.replace(expr=source, child_node=parent)
            yield from self.process(source, gen_ctx, pos_ctx)

    def _process_cte_alias_column(
        self, parent: n.ColumnNode, source: exp.Table, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Link a column renamed by the alias list of a CTE reference to the CTE column it renames.
        The renamed column is fed by that CTE column, which is then walked through the CTE body.

        Example: for "WITH c AS (SELECT first_name FROM users) SELECT y FROM c AS c2(y)", 'c2.y' is fed by 'c.first_name'.
        """
        if parent.name not in source.alias_column_names:
            return

        cte_scope = t.cast(Scope, parent.source_scope)
        cte_select = cte_scope.expression.selects[source.alias_column_names.index(parent.name)]
        cte_column = exp.column(cte_select.alias_or_name, table=source.alias)
        cte_node = (
            n
            .ColumnNode(column=cte_column.name, table=source.alias, source=source)
            .with_context(gen_ctx.replace(expr=cte_column))
            .with_positions(pos_ctx)
        )
        cte_node.table = source.name
        if maybe_cte := self.create_node(cte_node):
            yield EdgeToCreate(maybe_cte, parent)

    def _process_view_alias_column(
        self, parent: n.ColumnNode, source: exp.Table, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Link a column renamed by the alias list of a view reference to the view column it renames.
        The renamed column is fed by that view column.

        Example: for "SELECT m.p FROM v AS m(p)" where 'v' has column 'first_name', 'm.p' is fed by 'v.first_name'.
        """
        if parent.name not in source.alias_column_names:
            return

        view_names = gen_ctx.query.object_mapping.column_names(source)
        view_column = view_names[source.alias_column_names.index(parent.name)]
        view_node = (
            n
            .ColumnNode(column=view_column, table=source.alias, source=source)
            .with_context(gen_ctx)
            .with_positions(pos_ctx)
        )
        view_node.table = source.name
        if maybe_view := self.create_node(view_node):
            yield EdgeToCreate(maybe_view, parent)

    @process.register(exp.JSONExtractScalar)
    @process.register(exp.JSONExtract)
    @process.register(exp.JSONBExtract)
    def process_json(
        self, expr: exp.JSONExtract, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process a JSON path expression.
        """
        parent = self.create_node(n.JsonPathNode().with_context(gen_ctx).with_positions(pos_ctx))

        # Get the bottom expression to extract the JSON paths
        source = expr.this
        while isinstance(source, (exp.JSONExtract, exp.JSONExtractScalar)):
            source = source.this

        yield EdgeToCreate(parent, gen_ctx.child_node)

        gen_ctx = gen_ctx.replace(expr=source, child_node=parent)
        yield from self.process(source, gen_ctx, pos_ctx)

    @process.register(exp.Table)
    def process_table(
        self, expr: exp.Table, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process a table function.
        """
        if isinstance(expr.this, exp.JSONTable):
            yield from self._process_json_table(expr, gen_ctx, pos_ctx)

        elif isinstance(expr.this, exp.GenerateSeries):
            gen_ctx = gen_ctx.replace(expr=expr.this)
            yield from self.process(expr.this, gen_ctx, pos_ctx)

    def _process_json_table(
        self, expr: exp.Table, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        A JSON_TABLE expression, e.g.
        SELECT jt.user_id FROM JSON_TABLE(data, '$[*]' COLUMNS (user_id INT PATH '$.id')) AS jt
        """
        json_table: exp.JSONTable = expr.this
        child_expr = gen_ctx.get_child_node().expr
        if child_expr is None:
            return

        child_column_name = child_expr.name

        for col_def in json_table.find_all(exp.JSONColumnDef):
            if col_def.name != child_column_name:
                continue

            # A `FOR ORDINALITY` column has no path and no JSON source, it is generated as a series
            if col_def.args.get("ordinality"):
                series = self.create_node(n.SeriesNode().with_context(gen_ctx).with_positions(pos_ctx))
                yield EdgeToCreate(series, gen_ctx.child_node)
                return

            # Each `NESTED PATH` enclosing the column is a JSON path the data flows through, innermost first
            json_defs = [col_def]
            ancestor = col_def.parent

            while ancestor is not None and ancestor is not json_table:
                if isinstance(ancestor, exp.JSONColumnDef):
                    json_defs.append(ancestor)

                ancestor = ancestor.parent

            child_node: n.NodeAttributes | None = gen_ctx.child_node
            for json_def in json_defs:
                parent = self.create_node(
                    n.JsonPathNode().with_context(gen_ctx.replace(expr=json_def)).with_positions(pos_ctx)
                )
                yield EdgeToCreate(parent, child_node)
                child_node = parent

            # The row path of the JSON_TABLE, e.g. '$[*]', is applied to the data before any column path
            parent = self.create_node(
                n.JsonPathNode().with_context(gen_ctx.replace(expr=json_table)).with_positions(pos_ctx)
            )
            is_row_path_in_graph = parent is not None and gen_ctx.graph.has_node(parent.full_name)
            yield EdgeToCreate(parent, child_node)

            # The data source is shared by all columns, so it is only walked for the first column;
            # otherwise we duplicate the paths
            if parent is not None and not is_row_path_in_graph:
                gen_ctx = gen_ctx.replace(expr=json_table.this, child_node=parent)
                yield from self.process(json_table.this, gen_ctx, pos_ctx)
            return

    @process.register
    def process_json_value(
        self, expr: exp.JSONValue, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        JSON_VALUE(payload, 'lax $.user.age' RETURNING INT DEFAULT 0 ON EMPTY NULL ON ERROR)

        The extracted path flows from the source column through a jsonpath node, while
        the ON EMPTY default is returned directly to the target.
        """
        parent = self.create_node(n.JsonPathNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

        yield from self.process(expr.this, gen_ctx.replace(expr=expr.this, child_node=parent), pos_ctx)

        on_condition = expr.args.get("on_condition")
        if on_condition and (empty := on_condition.args.get("empty")):
            yield from self.process(empty, gen_ctx.replace(expr=empty), pos_ctx)

    @process.register
    def process_interval(
        self, expr: exp.Interval, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT INTERVAL '-10.75 MINUTE' as my_interval;
        """
        parent = self.create_node(n.IntervalNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register
    def process_bracket(
        self, expr: exp.Bracket, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Array/JSON subscripting: my_arr[0] or data['user']
        """
        # Array access often behaves like a binary expression for lineage purposes (points to a base column)
        return self.process_binary(expr, gen_ctx, pos_ctx)

    @process.register
    def process_subquery(
        self, expr: exp.Subquery, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT 1 + (SELECT 2)

        Given the above,
        1 is part of SELECT 1 ...
        2 is part of (SELECT 2 ...)
        (SELECT 2 ...) is part of SELECT 1 ...
        """
        if len(expr.selects) > 1:
            raise exception.GeneratorError("A subquery must return only one column")

        # Update the scope to be the subquery itself, as it is a subscope
        scope = t.cast(Scope, gen_ctx.scope)
        logger.debug(
            "process_subquery: scope.subquery_scopes=%s, expr.this=%s", len(scope.subquery_scopes), expr.this.sql()[:40]
        )
        subquery_scope = get_subquery_scope(scope, expr.this)
        height, width = gen_ctx.scope_positions.get_position_for_expr(expr.this)
        child_ctx = pos_ctx.replace(query_depth=height, query_width=width)

        # A UNION yields one source per branch, each read in its own scope
        for select_scope in get_select_scopes(subquery_scope):
            select = t.cast(exp.Select, select_scope.expression)
            p_ctx = gen_ctx.replace(expr=select.selects[0], scope=select_scope)
            yield from self.process(p_ctx.expr, gen_ctx=p_ctx, pos_ctx=child_ctx)

    def create_node_from_type(
        self,
        object_type: SqlObjectType,
        expr: exp.Expr | exp.Expr,
        column_name: str,
        gen_ctx: GeneratorContext,
        pos_ctx: PositionContext,
    ) -> n.TargetNodeType | None:
        """
        Create a node for a given object type.
        """
        new_node: n.TargetNodeType
        match object_type:
            case SqlObjectType.FILE:
                file_format = t.cast(
                    CopyQuery | PutQuery | UnloadQuery, gen_ctx.query.get_original_self()
                ).parameters.file_format
                new_node = (
                    n
                    .FileColumnNode(
                        column=column_name,
                        file_format=file_format,
                        path=expr.name,
                    )
                    .with_context(gen_ctx)
                    .with_positions(pos_ctx)
                )

            case SqlObjectType.STAGE:
                stage_expression = expr.this if isinstance(expr, exp.Table) else expr
                stage_query = gen_ctx.query.object_mapping.try_lookup_query(
                    kind=QueryKind.STAGE, obj=t.cast(exp.Table, expr)
                )
                new_node = (
                    n
                    .StageColumnNode(
                        column=column_name,
                        stage=stage_expression.name.removeprefix("@").replace('"', ""),
                        path=stage_query.path if stage_query else "",
                    )
                    .with_context(gen_ctx)
                    .with_positions(pos_ctx)
                )

            case SqlObjectType.TABLE:
                new_node = (
                    n
                    .ColumnNode(
                        catalog=expr.catalog if isinstance(expr, exp.Table) else "",
                        schema=expr.db if isinstance(expr, exp.Table) else "",
                        table=expr.name,
                        column=column_name,
                    )
                    .with_context(gen_ctx)
                    .with_positions(pos_ctx)
                )

            case SqlObjectType.STREAM:
                new_node = n.StreamNode(name=expr.name).with_context(gen_ctx).with_positions(pos_ctx)

            case SqlObjectType.PROGRAM:
                new_node = n.ProgramNode().with_context(gen_ctx).with_positions(pos_ctx)

            case SqlObjectType.DYNAMODB:
                new_node = n.DynamoDbNode(column=column_name).with_context(gen_ctx).with_positions(pos_ctx)

            case _:
                raise exception.GeneratorError(f"Unhandled case for type: {object_type}")

        return self.create_node(new_node)

    def iter_child_nodes(
        self, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Generator[tuple[n.TargetNodeType | None, n.ColumnNode | None]]:
        """
        Iterate over every column of a table that was either selected in a query or has a default expression.
        """
        query = gen_ctx.query
        target_info = query.get_target_info()
        target_type = target_info.type
        expr = target_info.expression
        target_columns = query.get_targets()
        if not target_columns:
            raise exception.InvalidQueryError(f"Could not find any columns for expression: {expr}")

        select_idx = 0

        sources = query.get_sources()
        # TODO: should this be inside the SourceInfo.expressions instead, rather than be empty?
        source_expr = query.get_source_info().expression
        if isinstance(source_expr, exp.SetOperation):
            sources = source_expr.this.selects

        selected_column_names = [s.alias_or_name for s in sources]

        # Iterate over every column and yield it if it is referenced in the query.
        for col_def in target_columns:
            selected_node = None
            default_node = None
            gen_ctx = gen_ctx.replace(expr=col_def)
            pos_ctx = pos_ctx.replace(select_index=select_idx)

            # logger.debug(f"Iter nodes - found node: {target_type}")
            child_node = self.create_node_from_type(
                object_type=target_type,
                expr=expr,
                column_name=col_def.name,
                gen_ctx=gen_ctx,
                pos_ctx=pos_ctx,
            )
            process_defaults = target_type == SqlObjectType.TABLE

            if col_def.name in selected_column_names or isinstance(query, TableQuery):
                # Check if the column is selected.
                # A 'CREATE TABLE' has no SELECT, so include all columns if this case.
                selected_node = child_node

            if (
                process_defaults
                and isinstance(child_node, n.ColumnNode)
                and (
                    column.get_column_constraint_expression(child_node.expr)
                    or column.get_identity_constraint(child_node.expr)
                )
                and not selected_node  # Don't double-process the default node
            ):
                default_node = child_node
                # TODO: unset all index positions, set 'default=true' as position

            if selected_node or default_node:
                yield selected_node, default_node

            if selected_node:
                select_idx += 1
