from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query


class WhileQuery(Query[exp.WhileBlock]):
    KIND = QueryKind.WHILE

    def __init__(
        self,
        statement: exp.WhileBlock,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=None,
            target_info=None,
        )

    @property
    def inner_statements(self) -> list[exp.Expr]:
        return self.statement.args["body"]
