from __future__ import annotations

from dataclasses import dataclass
from typing import Self

import sqlglot
from sqlglot import exp

from sqlleaf.registry import mappings
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.typing import SqlObjectType, TargetInfo


@dataclass(frozen=True)
class ExecuteQueryProperties:
    name: str
    arguments: list[exp.Literal]

    @classmethod
    def from_expression(cls, expr: exp.Command, dialect: str) -> Self:
        """
        EXECUTE <name>(<arguments>);
        """
        expression_name = expr.expression.name
        if dialect == "mysql":
            # EXECUTE stmt_name [USING @var [, @var] ...]
            name, _, using = expression_name.partition(" USING ")
            arguments = sqlglot.parse_one(f"SELECT {using}", read=dialect).expressions if using else []
            return cls(name=name, arguments=arguments)

        parsed = sqlglot.parse_one(expression_name, read=dialect)

        if isinstance(parsed, exp.Anonymous):
            name = parsed.this
            arguments = parsed.expressions
        else:
            name = parsed.name
            arguments = []

        return cls(name=name, arguments=arguments)


class ExecuteQuery(Query[exp.Command]):
    KIND = QueryKind.EXECUTE

    def __init__(
        self,
        statement: exp.Command,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        self.parameters = ExecuteQueryProperties.from_expression(statement, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=None,
            target_info=TargetInfo(
                expression=exp.to_table(self.parameters.name), type=SqlObjectType.PREPARED_STATEMENT
            ),
        )

    @property
    def name(self) -> str:
        return self.parameters.name

    @property
    def arguments(self) -> list[exp.Literal]:
        return self.parameters.arguments
