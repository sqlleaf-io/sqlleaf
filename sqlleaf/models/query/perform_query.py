from __future__ import annotations

from sqlleaf.registry import mappings
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query.select_query import SelectQuery


class PerformQuery(SelectQuery[pgexp.PGPerform]):
    KIND = "perform"

    def __init__(
        self, statement: pgexp.PGPerform, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        super().__init__(
            statement=statement, dialect=dialect, object_mapping=object_mapping, statement_index=statement_index
        )
