from __future__ import annotations

import logging
import typing as t

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.models.context import GeneratorContext, PositionContext
from sqlleaf.models.node import FunctionNode, SequenceNode
from sqlleaf.processors.generator.dialects.base import BaseGenerator, EdgeToCreate, singledispatchmethodlogger

logger = logging.getLogger("sqlleaf")


class TSQLGenerator(BaseGenerator):
    dialect = "tsql"

    @singledispatchmethodlogger
    def process(self, expr: exp.Expr, gen_ctx: GeneratorContext, pos_ctx: PositionContext) -> t.Iterator[EdgeToCreate]:
        yield from super().process(expr, gen_ctx, pos_ctx)

    @process.register
    def process_parameter(
        self, expr: exp.Parameter, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT @@ERROR
        """
        node = FunctionNode().with_context(gen_ctx).with_positions(pos_ctx)
        node.name = expr.sql(dialect=self.dialect)
        parent = self.create_node(node)
        yield EdgeToCreate(parent, gen_ctx.child_node)

    @process.register
    def process_next_value_for(
        self, expr: exp.NextValueFor, gen_ctx: GeneratorContext, pos_ctx: PositionContext
    ) -> t.Iterator[EdgeToCreate]:
        """
        SELECT NEXT VALUE FOR dbo.seq;
        """
        seq_table = exp.table_(table=expr.this.name, db=expr.this.db)
        seq_query = gen_ctx.query.object_mapping.lookup_sequence_query(table=seq_table)
        assert seq_query is not None

        # TODO: remove asserts
        seq_target = seq_query.get_target_info().expression
        assert isinstance(seq_target, exp.Table)

        gen_ctx = gen_ctx.replace(new_data_type=exp.DataType.build("INT"))
        node = SequenceNode(
            name=seq_target.name,
            schema=seq_target.db,
            catalog=seq_target.catalog,
            subkind=seq_query.property,
        )
        parent = self.create_node(node.with_context(gen_ctx).with_positions(pos_ctx))
        yield EdgeToCreate(parent, gen_ctx.child_node)
