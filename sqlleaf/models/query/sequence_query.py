from __future__ import annotations

from sqlglot import exp

from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.processors.qualifier import qualifier
from sqlleaf.registry import mappings
from sqlleaf.typing import TargetInfo
from sqlleaf.util import expression


class SequenceQuery(Query[exp.Create]):
    KIND = QueryKind.SEQUENCE

    def __init__(
        self,
        statement: exp.Create,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        source = None
        target = statement.this
        qualifier.qualify_target_schema(target, statement, object_mapping)

        target_type = self._determine_expression_type(target, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=source,
            target_info=TargetInfo(expression=target, type=target_type),
        )
        self.property = expression.find_property(statement, self.get_target_info().expression, dialect)
