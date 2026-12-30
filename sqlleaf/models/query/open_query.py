from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query


class OpenQuery(Query[pgexp.PGOpen]):
    KIND = QueryKind.OPEN

    def __init__(
        self,
        statement: pgexp.PGOpen,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=None,
            target_info=None,
        )

    def source(self) -> exp.Expr | None:
        return self.statement.args.get("expression")

    def target(self) -> exp.Identifier:
        return self.statement.this

    def get_source_expression(self) -> exp.Expr | None:
        return self.source()

    def get_target_expression(self) -> exp.Identifier:
        return self.target()

    def get_cursor_args(self) -> list[pgexp.PGCursorArg]:
        """
        Get the arguments for a cursor.

        Example:
            curs CURSOR (key VARCHAR) FOR SELECT UPPER(key) as name;
            ->
            [key]
        """
        cursor_name = self.target()
        cursor_expr = self.object_mapping.variables.get_variable(name=cursor_name.name)
        if cursor_expr is None or cursor_expr.parent is None:
            return []
        return cursor_expr.parent.args.get("cursor_args") or []
