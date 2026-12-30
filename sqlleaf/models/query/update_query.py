from __future__ import annotations

from sqlglot import exp

from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.registry import mappings
from sqlleaf.typing import SourceInfo, TargetInfo
from sqlleaf.util import expression


class UpdateQuery(Query[exp.Update]):
    KIND = QueryKind.UPDATE

    def __init__(
        self,
        statement: exp.Update,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
        table: exp.Table | None = None,
    ):
        if not table:
            table = expression.get_table(statement)

        if isinstance(statement, exp.OnConflict):
            source = statement
        else:
            source = statement.args["expressions"]
        target = table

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
        self.only = table.args.get("only", False) if table else False  # Not available inside a MERGE

    def get_ctes(self) -> list[exp.CTE]:
        with_ = self.statement.args.get("with_", None)
        return with_.expressions if with_ else []
