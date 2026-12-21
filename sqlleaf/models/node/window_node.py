from __future__ import annotations

import typing as t

from sqlglot import exp

from sqlleaf.util import expression
from sqlleaf.models.context import GeneratorContext
from sqlleaf.models.node import NodeAttributes, NodeKind


class WindowNode(NodeAttributes):
    KIND = NodeKind.WINDOW

    def with_context(self, gen_ctx: GeneratorContext) -> t.Self:
        expr = gen_ctx.expr.this
        if isinstance(expr, (exp.IgnoreNulls, exp.RespectNulls)):
            expr = expr.this
        self.name = expression.calculate_function_name(expr, gen_ctx.query.dialect)
        if gen_ctx.query.dialect == "postgres" and isinstance(expr, (exp.FirstValue, exp.LastValue, exp.NthValue)):
            self.WITH_POSITIONS = True

        super().with_context(gen_ctx)
        return self

    def fields(self) -> dict[str, str]:
        return {"type": self.data_type}
