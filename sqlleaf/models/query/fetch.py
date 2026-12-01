from __future__ import annotations

from sqlleaf import mappings
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query.base import Query


class FetchQuery(Query):
    KIND = "fetch"

    def __init__(
        self,
        expr: pgexp.PGFetch,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        super().__init__(
            dialect=dialect,
            statement=expr,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=None,
            target_info=None,
        )
