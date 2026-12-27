from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.util import expression
from sqlleaf.models.query.base_query import Query
from sqlleaf.processors.qualifier import qualifier
from sqlleaf.typing import TargetInfo


class SequenceQuery(Query):
    KIND = "sequence"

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
        self.property = expression.find_property(statement, self.target_info.expression, dialect)
