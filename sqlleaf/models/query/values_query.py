from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.typing import SourceInfo, SqlObjectType


class ValuesQuery(Query[exp.Values]):
    KIND = QueryKind.VALUES

    def __init__(
        self, statement: exp.Values, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        source_info = SourceInfo(expression=statement, type=SqlObjectType.VALUES)
        target_info = None
        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=source_info,
            target_info=target_info,
        )
