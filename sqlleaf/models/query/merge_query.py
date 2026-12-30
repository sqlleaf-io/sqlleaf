from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.typing import TargetInfo


class MergeQuery(Query[exp.Merge]):
    KIND = QueryKind.MERGE

    def __init__(
        self, statement: exp.Merge, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        source = None
        target = statement.this

        target_type = self._determine_expression_type(target, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=source,
            target_info=TargetInfo(expression=target, type=target_type),
        )

    def get_ctes(self) -> list[exp.CTE]:
        return getattr(self.statement, "ctes", [])
