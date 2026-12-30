from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query


class UseQuery(Query[exp.Use]):
    """
    Represents a USE statement, which selects the current catalog or database.
    """

    KIND = QueryKind.USE

    def __init__(
        self, statement: exp.Use, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=None,
            target_info=None,
        )

        self.object_mapping.current_user_schema = statement.this.name
