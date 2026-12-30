from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query


class ResetQuery(Query[exp.Command]):
    """
    Represents RESET statement.
    """

    KIND = QueryKind.RESET

    def __init__(
        self, statement: exp.Command, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=None,
            target_info=None,
        )

        self.reset_schema()

    def reset_schema(self) -> None:
        self.object_mapping.current_user_schema = self.object_mapping.dialect_config.DEFAULT_USER_SCHEMA
