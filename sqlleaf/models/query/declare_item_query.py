from __future__ import annotations

from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query


class AssignmentQuery(Query[pgexp.PGDeclareItem | exp.PropertyEQ | exp.Declare]):
    KIND = QueryKind.ASSIGNMENT

    def __init__(
        self,
        statement: pgexp.PGDeclareItem | exp.PropertyEQ | exp.Declare,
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

    @property
    def is_declaration(self) -> bool:
        return isinstance(self.statement, (pgexp.PGDeclareItem, exp.Declare))

    def get_key(self) -> str:
        if isinstance(self.statement, exp.Declare):
            return self.statement.expressions[0].this[0].name
        return self.statement.this.name

    def get_value(self) -> exp.Expr:
        if isinstance(self.statement, exp.Declare):
            return self.statement.expressions[0].args.get("default") or exp.Null()
        return self.statement.args.get("expression") or self.statement.args.get("query") or exp.Null()
