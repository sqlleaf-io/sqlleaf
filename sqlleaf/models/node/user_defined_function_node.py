from __future__ import annotations

import typing as t

from sqlleaf.util import expression
from sqlleaf.models.context import GeneratorContext
from sqlleaf.models.node import NodeAttributes, NodeKind


class UserDefinedFunctionNode(NodeAttributes):
    KIND = NodeKind.UDF
    WITH_POSITIONS = True

    def __init__(self, name: str = "", schema: str = "", data_type: str = ""):
        super().__init__(name=name, data_type=data_type)
        self.schema = schema

    def with_context(self, gen_ctx: GeneratorContext) -> t.Self:
        schema, function = expression.get_udf_name(gen_ctx.expr)
        self.schema = schema
        self.name = function
        super().with_context(gen_ctx)
        return self

    def get_name(self) -> str:
        return str(self.name).upper()

    @property
    def friendly_name(self) -> str:
        tokens = [self.schema, self.name]
        name = ".".join([tok for tok in tokens if tok]).upper()
        return self.wrap(name)

    def fields(self) -> dict[str, str]:
        return {
            "type": self.data_type,
            "schema": self.schema.upper() if self.schema else "",
        }
