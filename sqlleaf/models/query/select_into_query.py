from __future__ import annotations

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.registry import mappings
from sqlleaf.typing import SourceInfo, TargetInfo


class SelectIntoQuery(Query[exp.Select]):
    KIND = QueryKind.SELECT_INTO

    def __init__(
        self, statement: exp.Select, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        source = statement
        source_type = self._determine_expression_type(source, dialect)

        into = statement.args.get("into")
        assert into is not None

        target = into.this
        target_type = self._determine_expression_type(target, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=SourceInfo(expression=source, type=source_type),
            target_info=TargetInfo(expression=target, type=target_type),
        )
        self.column_defs = [col for col in self.get_target_info().expressions if isinstance(col, exp.ColumnDef)]

    def get_ctes(self) -> list[exp.CTE]:
        return getattr(self.statement, "ctes", [])
