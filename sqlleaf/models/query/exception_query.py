from __future__ import annotations

from sqlleaf.registry import mappings
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query


class ExceptionQuery(Query[pgexp.PGException]):
    KIND = QueryKind.EXCEPTION

    def __init__(
        self,
        statement: pgexp.PGException,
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
    def whens(self) -> list[pgexp.PGWhen]:
        return self.statement.args.get("whens") or []
