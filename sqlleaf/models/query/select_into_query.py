from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query.base_query import Query
from sqlleaf.typing import SourceInfo, TargetInfo


class SelectIntoQuery(Query):
    KIND = "select_into"

    def __init__(
        self, statement: exp.Select, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        source = statement
        source_type = self._determine_expression_type(source, dialect)
        target = statement.args.get("into").this
        target_type = self._determine_expression_type(target, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=SourceInfo(expression=source, type=source_type),
            target_info=TargetInfo(expression=target, type=target_type),
        )
        self.column_defs = [col for col in self.target_info.expressions if isinstance(col, exp.ColumnDef)]

    def get_ctes(self) -> list[exp.CTE]:
        return getattr(self.statement, "ctes", [])
