from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.typing import E, SourceInfo


class SelectQuery(Query[E]):
    KIND = QueryKind.SELECT

    def __init__(
        self, statement: E, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        source = statement
        source_type = self._determine_expression_type(source, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=SourceInfo(expression=source, type=source_type),
            target_info=None,
        )

    def get_ctes(self) -> list[exp.CTE]:
        return getattr(self.statement, "ctes", [])
