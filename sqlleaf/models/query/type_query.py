from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.util import expression as ex
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.processors.qualifier import qualifier
from sqlleaf.typing import TargetInfo


class TypeQuery(Query[exp.Create]):
    KIND = QueryKind.TYPE

    def __init__(
        self, statement: exp.Create, dialect: str, object_mapping: mappings.ObjectMapping, statement_index: int
    ) -> None:
        source = None
        target = ex.get_table(statement)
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
        self.column_defs: list[exp.ColumnDef] = []
        self._collect()

    def _collect(self) -> None:
        """
        Collect the type's column definitions.
        """
        expression = self.statement.args.get("expression")
        if isinstance(expression, exp.Schema):
            for col_def in expression.expressions:
                if isinstance(col_def, exp.ColumnDef):
                    self.column_defs.append(col_def)
