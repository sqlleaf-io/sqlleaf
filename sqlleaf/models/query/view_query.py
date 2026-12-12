from __future__ import annotations

from sqlglot import exp

from sqlleaf import mappings, util
from sqlleaf.models.query.base_query import Query
from sqlleaf.models.query.table_query import TableQuery
from sqlleaf.processors.transformer import expander
from sqlleaf.typing import SourceInfo, TargetInfo


class ViewQuery(Query):
    KIND = "view"

    def __init__(
        self,
        statement: exp.Create,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
        columns: list[exp.ColumnDef] | None = None,
    ) -> None:
        source = statement.expression
        target = util.get_table(statement)
        expander.qualify_target_schema(target, statement, object_mapping)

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
        self.column_defs: list[exp.ColumnDef] = columns or []
        self.inherited_by: list[TableQuery] = []

        self.property: str = util.find_property(statement, self.target_info.expression, dialect)

    @property
    def is_materialized(self) -> bool:
        """
        Whether the view is a materialized view. In Postgres, these have system columns (e.g. ctid) like tables do.
        """
        # TODO: move this into a view properties dataclass
        return bool(self.statement.args.get("properties") and self.statement.args["properties"].find(exp.MaterializedProperty))

    def is_automatically_updatable_view(self) -> bool:
        """
        A view is automatically updatable if it selects from exactly one table (or another updatable view),
        has no top-level WITH, DISTINCT, GROUP BY, HAVING, LIMIT or OFFSET clauses, and its select list
        contains no aggregates, window functions or set-returning functions.
        """
        select = self.source_info.expression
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
        if base is None:
            return False

        return not isinstance(base, ViewQuery) or base.is_automatically_updatable_view()

    def get_updatable_base_table(self) -> exp.Table:
        """
        The base table that an automatically updatable view writes to, following nested updatable views.
        """
        base = self._get_base_query()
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

        select = self.source_info.expression
        pairs: list[tuple[str, str | None]] = []
        for expr in select.expressions:
            column = expr.unalias()
            base_name = base_columns.get(column.name) if isinstance(column, exp.Column) else None
            pairs.append((expr.alias_or_name, base_name))

        if self.column_defs and len(self.column_defs) == len(pairs):
            return {col_def.name: base_name for col_def, (_, base_name) in zip(self.column_defs, pairs)}

        return dict(pairs)

    def _get_base_query(self) -> TableQuery | ViewQuery | None:
        from_table = self.source_info.expression.args["from_"].this
        return self.object_mapping.lookup_table_query(table=from_table, raise_on_missing=False)
