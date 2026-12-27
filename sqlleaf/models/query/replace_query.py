from __future__ import annotations

import sqlglot
from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query.insert_query import InsertQuery


class ReplaceQuery(InsertQuery):
    KIND = "replace"

    def __init__(
        self,
        statement: exp.Command,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        # Transform to Insert temporarily to initialize source/target info
        expression = statement.args.get("expression")
        new_sql = f"INSERT {expression.this}" if expression else "INSERT"
        insert_expr = sqlglot.parse_one(new_sql, dialect=dialect)

        super().__init__(
            statement=insert_expr,
            dialect=dialect,
            object_mapping=object_mapping,
            statement_index=statement_index,
        )
        # Restore the original statement
        self.statement = statement
