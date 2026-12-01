from __future__ import annotations

from sqlglot import exp

from sqlleaf import mappings
from sqlleaf.models.query.base import Query
from sqlleaf.typing import SourceInfo, TargetInfo


class SelectIntoQuery(Query):
    KIND = "select_into"

    def __init__(self, expr: exp.Select, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int) -> None:
        source = expr
        source_type = self._determine_expression_type(source, dialect)
        target = expr.args.get("into").this
        target_type = self._determine_expression_type(target, dialect)

        super().__init__(
            dialect=dialect,
            statement=expr,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=SourceInfo(expression=source, type=source_type),
            target_info=TargetInfo(expression=target, type=target_type)
        )

    def get_ctes(self) -> list[exp.CTE]:
        return getattr(self.statement, "ctes", [])
