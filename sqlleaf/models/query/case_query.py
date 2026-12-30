from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query


class CaseQuery(Query[pgexp.PGCase]):
    KIND = QueryKind.CASE

    def __init__(
        self,
        statement: pgexp.PGCase,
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
    def branches(self) -> list[pgexp.PGWhen]:
        return self.statement.args["ifs"]

    @property
    def default_statements(self) -> list[exp.Expr]:
        return self.statement.args.get("default") or []
