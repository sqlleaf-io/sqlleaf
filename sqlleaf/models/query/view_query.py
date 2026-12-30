from __future__ import annotations

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query import CTASQuery, Query, TableQuery
from sqlleaf.processors.qualifier import qualifier
from sqlleaf.registry import mappings
from sqlleaf.typing import SourceInfo, TargetInfo
from sqlleaf.util import expression


class ViewQuery(Query[exp.Create]):
    KIND = QueryKind.VIEW

    def __init__(
        self,
        statement: exp.Create,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
        columns: list[exp.ColumnDef] | None = None,
    ) -> None:
        source = statement.expression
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
        self.inherited_by: list[TableQuery] = []

        self.property: str = expression.find_property(statement, self.get_target_info().expression, dialect)

    def set_column_defs(self, columns: list[exp.ColumnDef] | None) -> None:
        """
        Set the columns of the view, e.g. once they are known from the transformed statement.
        """
        self.column_defs: list[exp.ColumnDef] = columns or []

    def is_automatically_updatable_view(self) -> bool:
        """
        A view is automatically updatable if it selects from exactly one table (or another updatable view),
        has no top-level WITH, DISTINCT, GROUP BY, HAVING, LIMIT or OFFSET clauses, and its select list
        contains no aggregates, window functions or set-returning functions.
        """
        select = self.get_source_info().expression
        if not isinstance(select, exp.Select):
            return False

        if any(select.args.get(arg) for arg in ("with_", "distinct", "group", "having", "limit", "offset")):
            return False

        from_ = select.args.get("from_")
        if not from_ or select.args.get("joins") or not isinstance(from_.this, exp.Table):
            return False

        if any(expr.find(exp.UDTF) for expr in select.expressions):
            return False

        base = self._get_base_query()
        return not isinstance(base, ViewQuery) or base.is_automatically_updatable_view()

    def get_updatable_base_table(self) -> exp.Table:
        """
        The base table that an automatically updatable view writes to, following nested updatable views.
        """
        base = self._get_base_query()
        if base is None:
            raise exception.InvalidQueryError(
                message=f"View {self.get_target_as_table().sql()} has no known base table"
            )
        if isinstance(base, ViewQuery):
            return base.get_updatable_base_table()
        return base.get_target_as_table()

    def get_updatable_column_names(self) -> dict[str, str | None]:
        """
        Map each view column to the base table column it is a simple reference to, or None if it is read-only.
        """
        base = self._get_base_query()
        if isinstance(base, ViewQuery):
            base_columns = base.get_updatable_column_names()
        else:
            base_columns = {col.name: col.name for col in base.get_column_defs()}

        pairs: list[tuple[str, str | None]] = []
        # The transformed select has its stars expanded and its projections named after the view's columns
        transformed = self.get_transformed_self()
        select = transformed.get_source_info().expression

        for expr in select.expressions:
            column = expr.unalias()
            base_name = base_columns.get(column.name) if isinstance(column, exp.Column) else None
            pairs.append((expr.alias_or_name, base_name))

        if self.column_defs and len(self.column_defs) == len(pairs):
            return {col_def.name: base_name for col_def, (_, base_name) in zip(self.column_defs, pairs)}

        return dict(pairs)

    def _get_base_query(self) -> CTASQuery | TableQuery | ViewQuery:
        from_table = self.get_source_info().expression.args["from_"].this
        return self.object_mapping.lookup_table_query(table=from_table)
