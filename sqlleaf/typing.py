import typing as t
from dataclasses import dataclass, field
from enum import StrEnum, auto

from sqlglot import exp
from sqlglot.optimizer import Scope

E = t.TypeVar("E", bound=exp.Expr)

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


@dataclass(frozen=True)
class TargetInfo:
    expression: exp.Expr
    type: SqlObjectType
    expressions: list[exp.Expr] = field(default_factory=list)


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


class NameKind(StrEnum):
    """
    The meaning of a name/identifier in a query.
    """

    # The name refers to a FROM item as a whole row.
    # Example: `p` in `SELECT p FROM items p`
    ALIAS = auto()

    # The name could mean more than one thing.
    # Example: `a` in `SELECT a FROM t1, t2` when both expose `a`
    AMBIGUOUS = auto()

    # The name reads a column exposed by exactly one FROM item in its scope.
    # Example: `a` in `SELECT a FROM items p`
    COLUMN = auto()
