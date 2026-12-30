from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query


class BlockQuery(Query[pgexp.PGBlock]):
    KIND = QueryKind.BLOCK

    def __init__(
        self,
        statement: pgexp.PGBlock,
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
    def declare_statements(self) -> list[exp.Expr]:
        return self.statement.args.get("declare") or []

    @property
    def inner_statements(self) -> list[exp.Expr]:
        return self.statement.expressions

    @property
    def exception_statement(self) -> pgexp.PGException | None:
        return self.statement.args.get("exception")
