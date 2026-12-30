from __future__ import annotations

from sqlglot import exp

from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.registry import mappings
from sqlleaf.typing import SqlObjectType, TargetInfo


class DeleteQuery(Query[exp.Delete]):
    KIND = QueryKind.DELETE

    def __init__(
        self, statement: exp.Delete, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=None,
            target_info=TargetInfo(expression=statement.this, type=SqlObjectType.TABLE),
        )

    def get_ctes(self) -> list[exp.CTE]:
        if "with_" in self.statement.args:
            return self.statement.args["with_"].expressions
        return []
