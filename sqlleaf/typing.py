from __future__ import annotations

import dataclasses
import typing as t
from dataclasses import dataclass, field
from enum import StrEnum, auto
from typing import TypeVar

from sqlglot import exp
from sqlglot.optimizer import Scope

TableOrScopeType = exp.Table | Scope


class SqlObjectType(StrEnum):
    """
    The types of models that represent a 'source' or 'target' in an SQL statement.
    """

    # Targets and sources
    DATABASE = auto()
    DYNAMODB = auto()
    FILE = auto()
    PREPARED_STATEMENT = auto()
    PROCEDURE = auto()
    PROGRAM = auto()
    SCHEMA = auto()
    STAGE = auto()
    STREAM = auto()
    TABLE = auto()
    VARIABLE = auto()
    # Sources
    DML = auto()
    SELECT = auto()
    SET = auto()  # Temporary
    TUPLE = auto()  # Temporary
    UNION = auto()
    VALUES = auto()

    @classmethod
    def type_has_no_column_defs(cls, *clses: t.Iterable) -> bool:
        """
        Return all the types that do not define any columns of their own.
        """
        return not set(clses).isdisjoint({
            cls.DYNAMODB,
            cls.FILE,
            cls.PROGRAM,
            cls.STAGE,
            cls.STREAM,
            cls.PROCEDURE,
            cls.PREPARED_STATEMENT,
            cls.VARIABLE,
        })


@dataclass(frozen=True)
class SourceInfo:
    expression: exp.Expr
    type: SqlObjectType
    expressions: list[exp.Expr] = field(default_factory=list)

    def replace(self, **args: t.Any) -> SourceInfo:
        """
        Convenience method to take us to this class definition.
        """
        return dataclasses.replace(self, **args)


@dataclass(frozen=True)
class TargetInfo:
    expression: exp.Expr
    type: SqlObjectType
    expressions: list[exp.Expr] = field(default_factory=list)

    def replace(self, **args: t.Any) -> TargetInfo:
        """
        Convenience method to take us to this class definition.
        """
        return dataclasses.replace(self, **args)


# TODO: merge this with SqlObjectType?
class TableType(StrEnum):
    TABLE = auto()
    VIEW = auto()
    CTE = auto()
    DERIVED_TABLE = auto()
    STAGE = auto()
    FILE = auto()
    UDTF = auto()  # LATERAL hello() as hello(col1, col2)
    PROCEDURE = auto()


class TableSubtype(StrEnum):
    RECURSIVE = auto()
    TEMPORARY = auto()
    EXTERNAL = auto()
    MATERIALIZED = auto()


class TableFormat(StrEnum):
    REGULAR = auto()
    ICEBERG = auto()


E = TypeVar("E", bound=exp.Expr)
