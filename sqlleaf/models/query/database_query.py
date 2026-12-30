from __future__ import annotations

from dataclasses import dataclass
from typing import Self

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.util import expression
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.typing import SqlObjectType, TargetInfo


@dataclass(frozen=True)
class DatabaseQueryProperties:
    location: str | None

    @classmethod
    def from_expression(cls, expr: exp.Create, dialect: str) -> Self:
        location = expression.get_location_property(expr, dialect)
        return cls(location=location)


class DatabaseQuery(Query[exp.Create]):
    KIND = QueryKind.DATABASE

    def __init__(
        self,
        statement: exp.Create,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        source = None
        target = statement.this

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=source,
            target_info=TargetInfo(expression=target, type=SqlObjectType.DATABASE),
        )

        self.properties = DatabaseQueryProperties.from_expression(statement, dialect)

    @property
    def location(self) -> str | None:
        return self.properties.location
