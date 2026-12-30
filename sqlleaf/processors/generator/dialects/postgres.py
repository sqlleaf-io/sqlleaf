from __future__ import annotations

import dataclasses
import logging
import typing as t

from sqlglot import exp
from sqlglot.optimizer.scope import Scope

from sqlleaf import exception
from sqlleaf.models.context import GeneratorContext, PositionContext
from sqlleaf.models.node import (
    ColumnNode,
    SequenceNode,
    SeriesNode,
    StarNode,
)
from sqlleaf.models.node.edges import FieldOp, FieldOpKind
from sqlleaf.models.row_constructor import RowConstructor
from sqlleaf.processors.generator.dialects.base import BaseGenerator, EdgeToCreate, singledispatchmethodlogger
from sqlleaf.processors.typing import type_resolver
from sqlleaf.util import expression as ex
from sqlleaf.util.scope import get_lateral_source, get_subquery_scope, is_null_extended

logger = logging.getLogger("sqlleaf")


class PostgresGenerator(BaseGenerator):
    dialect = "postgres"

    @singledispatchmethodlogger
    def process(self, expr: exp.Expr, gen_ctx: GeneratorContext, pos_ctx: PositionContext) -> t.Iterator[EdgeToCreate]:
        yield from super().process(expr, gen_ctx, pos_ctx)

    @process.register
    def process_table(
        self, expr: exp.Table, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process a table or a table function.
        Table functions are a bit awkward as we have the sequence: Table -> ColumnDef -> Table
        """
        if "rows_from" in expr.args:
            yield from self._process_rows_from(expr, gen_ctx, pos_ctx)
        elif isinstance(expr.this, exp.Anonymous):
            yield from super().process(expr.this, gen_ctx.replace(expr=expr.this), pos_ctx.replace(select_index=0))
        else:
            yield from super().process(expr, gen_ctx, pos_ctx)

    def _process_rows_from(
        self, expr: exp.Table, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT * FROM ROWS FROM
        (
            unnest(ARRAY['x', 'y']),
            json_to_recordset('[{"a":40,"b":"foo"}]')
                AS y(a INTEGER, b TEXT),
            generate_series(1, 3)
        ) AS x (name, age, kind, amount)
        """
        downstream_exprs = []
        for table_function in expr.args["rows_from"]:
            # Determine the immediate children of the expression.
            # These are either table functions or aliases to table functions (ColumnDefs)
            cols = list(table_function.find_all(exp.ColumnDef))
            downstream_exprs.extend(cols if cols else [table_function])

        # Get the expression associated with the column name
        child_expr = gen_ctx.get_child_node().expr
        if child_expr is None:
            return

        child_column_name = child_expr.name
        for i, col in enumerate(expr.alias_column_names):
            if col == child_column_name:
                # Returns ColumnDef | Function | Table
                down_expr = downstream_exprs[i] if len(downstream_exprs) > 1 else downstream_exprs[0]
                if isinstance(down_expr, exp.Table) and down_expr.arg_key == "rows_from":
                    # A table function inside a 'ROWS FROM'
                    down_expr = down_expr.this

                gen_ctx = gen_ctx.replace(expr=down_expr)
                yield from self.process(down_expr, gen_ctx, pos_ctx.replace(select_index=i))
                return

    @process.register
    def process_table_column(
        self, expr: exp.TableColumn, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        A UDTF such as 'string_agg(my_table)'
        """
        yield from super().process_table_column(expr, gen_ctx, pos_ctx)

    @process.register
    def process_lateral(
        self, expr: exp.Lateral, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Example query: "SELECT .. LATERAL function() AS t(name)"
        This only handles cases where a function follows LATERAL. If a subquery follows instead,
        its expressions are walked inside walk_query_scope().
        """
        gen_ctx = gen_ctx.replace(expr=expr.this)
        yield from self.process(expr.this, gen_ctx, pos_ctx)

    @process.register
    def process_anonymous(
        self, expr: exp.Anonymous, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Either user-defined functions or sequence functions.

        SELECT my.func() or SELECT nextval('my_sequence')
        """
        schema, function = ex.get_udf_name(expr)

        # Process a sequence
        if not schema and function in [
            "nextval",
            "currval",
            "setval",
            # 'lastval()' is not supported since it requires tracking state
        ]:
            yield from self._process_sequence(expr, gen_ctx, pos_ctx)
        else:
            yield from super().process(expr, gen_ctx, pos_ctx)

    def _process_sequence(
        self, expr: exp.Anonymous, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Either user-defined functions or sequence functions.

        SELECT my.func() or SELECT nextval('my_sequence')
        """
        seq_name_expr: exp.Literal = expr.args["expressions"][0]
        # The transformer has already qualified the name, e.g. 'pg_temp.my_seq'
        seq_schema, _, seq_name = seq_name_expr.name.rpartition(".")

        # Ensure the sequence exists
        seq_table = exp.table_(table=seq_name, db=seq_schema)
        seq_query = gen_ctx.query.object_mapping.lookup_sequence_query(table=seq_table)
        if not seq_query:
            raise exception.MappingError(f"Sequence '{seq_name_expr.name}' not found.")

        subkind = seq_query.property
        gen_ctx = gen_ctx.replace(new_data_type=exp.DataType.build("INT"))
        parent = self.create_node(
            SequenceNode(name=seq_name, subkind=subkind).with_context(gen_ctx).with_positions(pos_ctx)
        )
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register
    def process_identity(
        self, expr: exp.GeneratedAsIdentityColumnConstraint, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        A 'GENERATED ... AS IDENTITY' column that isn't given a value is generated as a series.
        """
        parent = self.create_node(SeriesNode().with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register
    def process_column_def(
        self, expr: exp.ColumnDef, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        gen_ctx = gen_ctx.replace(new_data_type=expr.kind)

        if isinstance(expr.parent, exp.TableAlias):
            # A table alias inside a 'ROWS FROM' cannot have a name
            parent = (
                ColumnNode(
                    catalog="",
                    schema="",
                    table="",
                    column=expr.name,
                )
                .with_context(gen_ctx)
                .with_positions(pos_ctx)
            )
            yield EdgeToCreate(parent, gen_ctx.child_node)

            # Process the inner table function of the table alias
            table_function: exp.Table = t.cast(exp.Table, expr.parent.parent)
            yield from self.do_grandparents([table_function.this], parent, gen_ctx, pos_ctx.replace(select_index=0))

    @process.register
    def process_column(
        self, expr: exp.Column, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        COPY x FROM/TO y
        """
        is_whole_row = ex.is_whole_row_reference(expr)
        if isinstance(gen_ctx.scope, Scope) and is_whole_row and is_null_extended(expr.table, gen_ctx.scope):
            if node := self.create_node(StarNode(source=expr.table).with_context(gen_ctx).with_positions(pos_ctx)):
                yield EdgeToCreate(node, gen_ctx.child_node)
            return

        yield from super().process(expr, gen_ctx, pos_ctx)

    @process.register
    def process_dot(
        self, expr: exp.Dot, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process a field access on a composite value, e.g. `(v).q.x`, `(SELECT p FROM items p).a`, `(UNNEST(arr)).a`

        Walks back to the composite-valued base, tracking the selected field names.
        """
        base: exp.Expr = expr
        field = expr.expression
        field_names: list[str] = []  # Innermost last
        only_fields = True

        while isinstance(base, (exp.Dot, exp.Bracket)):
            if isinstance(base, exp.Dot) and isinstance(base.expression, exp.Identifier):
                field = base.expression
                field_names.append(base.expression.name)
            else:
                only_fields = False

            base = base.this.unnest()

        if isinstance(base, exp.Column):
            logger.debug(f"Struct/Array access: processing base column {base.sql(dialect=self.dialect)}")
            gen_ctx = gen_ctx.replace(expr=base)

            if only_fields and field_names:
                yield from self.process_field_access(base, tuple(reversed(field_names)), gen_ctx, pos_ctx)
            else:
                yield from self.process(base, gen_ctx, pos_ctx)

        elif isinstance(expr.expression, exp.Identifier):
            if isinstance(base, exp.Query):
                yield from self.process_subquery_field_source(base, field, gen_ctx, pos_ctx)
            else:
                yield from self.process_field_source(base, field, gen_ctx, pos_ctx)

        else:
            yield from super().process_field_chain(expr, gen_ctx, pos_ctx)

    def process_field_access(
        self, base: exp.Column, field_names: tuple[str, ...], gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process the composite column a field path is read from, e.g. `(v).q.x`.

        The edge pops the selected positions off the path's stack. For a stored column, leaves outside the
        selection fail the pop and are pruned when the edge is created.
        """
        indexes = type_resolver.get_field_indexes(base.type, field_names, gen_ctx.query.object_mapping)
        pop = FieldOp(FieldOpKind.POP, indexes)

        for edge in self.process(base, gen_ctx, pos_ctx):
            yield dataclasses.replace(edge, field_ops=edge.field_ops + (pop,))

    def process_field_source(
        self, expr: exp.Expr, field: exp.Identifier, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process the source of one composite field selected from a single-column subquery.

        Example: `(SELECT p FROM items p).a` processes `p.a`.
        """
        narrowed = self.narrow_to_field(expr, field, gen_ctx)
        if isinstance(narrowed, (exp.Subquery, exp.Query)):
            yield from self.process_subquery_field_source(narrowed, field, gen_ctx, pos_ctx)
        else:
            yield from self.process(narrowed, gen_ctx.replace(expr=narrowed), pos_ctx)

    def process_subquery_field_source(
        self, base: exp.Subquery | exp.Query, field: exp.Identifier, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        Process the projection of a subquery that supplies one composite field.

        Example: `(SELECT p FROM items p).a` processes `p` inside the subquery for the field `a`.
        """
        selected = (
            base.selects[0]
            if len(base.selects) == 1
            else next((sel for sel in base.selects if sel.alias_or_name == field.name), None)
        )
        if selected is None:
            return

        scope = t.cast(Scope, gen_ctx.scope)
        query = base.unwrap() if isinstance(base, exp.Subquery) else base
        subquery_scope = get_subquery_scope(scope, query)

        height, width = gen_ctx.scope_positions.get_position_for_expr(query)
        child_ctx = pos_ctx.replace(query_depth=height, query_width=width)
        selected_expr = selected.unalias()
        selected_ctx = gen_ctx.replace(expr=selected_expr, scope=subquery_scope)

        if len(base.selects) == 1:
            yield from self.process_field_source(selected_expr, field, selected_ctx, child_ctx)
        else:
            yield from self.process(selected_expr, selected_ctx, child_ctx)

    def narrow_to_field(self, expr: exp.Expr, field: exp.Identifier, gen_ctx: GeneratorContext) -> exp.Expr:
        """
        Narrow a composite-valued expression to the part of it that supplies one field.

        Examples: `p` -> `p.a`, `CAST(ROW(s.a, s.b) AS items)` -> `s.a`, `FIRST_VALUE(p) OVER ()` -> `FIRST_VALUE(p.a) OVER ()`
        """
        expr = expr.unnest()
        scope = gen_ctx.scope

        if (
            isinstance(expr, (exp.Column, exp.TableColumn))
            and not expr.args.get("table")
            and isinstance(scope, Scope)
            and expr.name in scope.selected_sources
        ):
            return exp.column(field.copy(), table=expr.this.copy())

        row = RowConstructor.from_expression(expr, gen_ctx.query.object_mapping)
        if row is not None and row.is_function and row.cast is not None:
            index = row.get_field_index(field.name)
            if len(row.field_names) == len(row.items):
                return row.items[index]

        if isinstance(expr, exp.Window) and isinstance(expr.this, (exp.FirstValue, exp.LastValue, exp.NthValue)):
            narrowed = expr.copy()
            narrowed.this.set("this", self.narrow_to_field(narrowed.this.this, field, gen_ctx))
            return narrowed

        return expr
