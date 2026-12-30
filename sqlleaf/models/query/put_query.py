from __future__ import annotations

from dataclasses import dataclass

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.util import expression
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.typing import SourceInfo, TargetInfo


@dataclass(frozen=True)
class PutQueryProperties:
    file_format: str


class PutQuery(Query[exp.Put]):
    KIND = QueryKind.PUT

    def __init__(
        self, statement: exp.Put, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        source = statement.this
        target = statement.args["target"]

        expression.rename_if_stage(source, target)

        source_type = self._determine_expression_type(source, dialect)
        target_type = self._determine_expression_type(target, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=SourceInfo(expression=source, type=source_type),
            target_info=TargetInfo(expression=target, type=target_type),
        )
        self.parameters = PutQueryProperties(file_format="TEXT")
