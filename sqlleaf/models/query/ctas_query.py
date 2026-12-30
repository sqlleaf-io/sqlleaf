from __future__ import annotations

import typing as t

from sqlglot import exp

from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.processors.qualifier import qualifier
from sqlleaf.registry import mappings
from sqlleaf.typing import SourceInfo, TableFormat, TargetInfo
from sqlleaf.util import expression

if t.TYPE_CHECKING:
    from sqlleaf.models.query.table_query import TableQuery

class CTASQuery(Query[exp.Create]):
    KIND = QueryKind.CTAS

    def __init__(
        self,
        statement: exp.Create,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
        columns: list[exp.ColumnDef] | None = None,
    ) -> None:
        expression.validate_athena_table_options(statement, dialect, is_ctas=True)

        source = statement.expression
        if source is None:
            if exec_prop := statement.find(exp.ExecuteAsProperty):
                source = exec_prop.this

        target = expression.get_table(statement)
        qualifier.qualify_target_table(target, statement, object_mapping)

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
        self.set_column_defs(columns)
        self.system_column_defs: list[exp.ColumnDef] = self.object_mapping.dialect_config.SYSTEM_COLUMNS
        self.inherited_by: list[TableQuery] = []

        self.load_data: bool = True
        if props := statement.args["properties"]:
            if load_data := props.find(exp.WithDataProperty):
                self.load_data = not load_data.args["no"]

        self.property: str = expression.find_property(statement, self.get_target_info().expression, dialect)

    def set_column_defs(self, columns: list[exp.ColumnDef] | None) -> None:
        """
        Set the columns of the table, e.g. once they are known from the transformed statement.
        """
        columns = columns or []
        self.column_defs: list[exp.ColumnDef] = [col_def for col_def in columns if not self._is_invisible(col_def)]
        self.invisible_column_defs: list[exp.ColumnDef] = [
            col_def for col_def in columns if self._is_invisible(col_def)
        ]

    @property
    def table_format(self) -> TableFormat:
        return TableFormat.REGULAR

    @staticmethod
    def _is_invisible(col_def: exp.ColumnDef) -> bool:
        return col_def.find(exp.InvisibleColumnConstraint) is not None

    def get_column_defs(self, include_system: bool = False, include_invisible: bool = False) -> list[exp.ColumnDef]:
        column_defs = self.column_defs
        if include_invisible:
            column_defs = column_defs + self.invisible_column_defs
        if include_system:
            column_defs = column_defs + self.system_column_defs
        return column_defs
