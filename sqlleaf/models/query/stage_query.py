from __future__ import annotations

from dataclasses import dataclass

from sqlglot import exp

from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.base_query import Query
from sqlleaf.registry import mappings
from sqlleaf.typing import TargetInfo
from sqlleaf.util import expression


@dataclass(frozen=True)
class StageQueryProperties:
    path: str
    is_temporary: bool

    @classmethod
    def from_expression(cls, expr: exp.Create, dialect: str) -> StageQueryProperties:
        is_temporary = expr.find(exp.TemporaryProperty) is not None

        path = ""
        # Get the URL
        if props := expr.args.get("properties"):
            for prop in props.expressions:
                if isinstance(prop, exp.Property) and prop.name.upper() == "URL":
                    path = prop.args["value"].this
                    break
        return cls(is_temporary=is_temporary, path=path)


class StageQuery(Query[exp.Create]):
    KIND = QueryKind.STAGE

    def __init__(
        self,
        statement: exp.Create,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        source = None
        target = expression.get_table(statement)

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
        # Needed due to a bug in sqlglot. Never access the table name via print()!
        #  as it prints double-double quotes
        target.this.set("this", "@" + str(target.this))
        target.this.set("quoted", False)

        self.properties = StageQueryProperties.from_expression(statement, dialect)

    @property
    def path(self) -> str:
        return self.properties.path

    @property
    def name(self) -> str:
        return self.get_target_info().expression.name

    @property
    def is_temporary(self) -> bool:
        return self.properties.is_temporary
