from __future__ import annotations

import importlib
import typing as t
from dataclasses import dataclass

from sqlglot import exp

from sqlleaf.dialects import DIALECT_MODULES

if t.TYPE_CHECKING:
    from sqlleaf.models.node.base import EdgeSubtype


class DialectConfig:
    # A registry to store subclasses
    _dialects: dict[str, DialectConfig] = {}
    DIALECT: str = ""
    # All catalogs that the dialect provides out of the box or can't be configured via DDL statements
    DEFAULT_CATALOGS: list[str] = []
    # The catalog that the dialect's objects belong to, if the dialect has a catalog level above schemas
    DEFAULT_CATALOG: str = ""
    DEFAULT_TEMPORARY_CATALOG: str = ""
    DEFAULT_USER_SCHEMA: str = ""
    DEFAULT_SYSTEM_SCHEMA: str = ""
    # The schema that temporary objects are created in, if the dialect has one
    DEFAULT_TEMPORARY_SCHEMA: str = ""
    # The language of procedures that do not declare one explicitly
    DEFAULT_PROCEDURE_LANGUAGE: str = ""
    # The functions that take a sequence name as their first argument (e.g. nextval('my_seq'))
    SEQUENCE_FUNCTIONS: list[str] = []
    # Metadata fields, keyed by their suffix (e.g. '$files' in 'my_table$files'), mapped to their column names and types
    METADATA_FIELDS: dict[str, dict[str, str]] = {}

    def __init_subclass__(cls, **kwargs):
        """Automatically registers subclasses when they are defined."""
        super().__init_subclass__(**kwargs)
        if cls.DIALECT:
            DialectConfig._dialects[cls.DIALECT] = cls

    def __new__(cls, dialect: str) -> DialectConfig:
        """Returns the config registered for the dialect name, or the base config if none is registered."""
        if dialect in DIALECT_MODULES:
            importlib.import_module(DIALECT_MODULES[dialect])
        return super().__new__(DialectConfig._dialects.get(dialect, DialectConfig))

    @property
    def SYSTEM_COLUMNS(self) -> list[exp.ColumnDef]:
        """
        Represents system columns.
        """
        return []

    @property
    def SYSTEM_FUNCTIONS(self) -> dict[str, list[str]]:
        """
        Represents system functions.
        """
        return {}

    def get_function_from_registry(self, name: str, arity: int) -> Func | None:
        """Returns the registry entry for a function call, or None if the dialect has no function registry."""
        return None

    def has_function(self, name: str, arity: int) -> bool:
        """Whether the dialect's function registry knows a function with this name and arity."""
        return False

    def get_metadata_field(self, table_name: str) -> str | None:
        """
        Returns the metadata field of a table name (e.g. '$files' for 'my_table$files').
        """
        for suffix in self.METADATA_FIELDS:
            if table_name.lower().endswith(suffix):
                return suffix
        return None

    def get_metadata_field_column_defs(self, suffix: str) -> list[exp.ColumnDef]:
        """
        Returns the column definitions of the metadata table with the given field (e.g. '$files').
        """
        return [
            exp.ColumnDef(this=exp.to_identifier(name), kind=exp.DataType.build(kind, self.DIALECT))
            for name, kind in self.METADATA_FIELDS[suffix].items()
        ]


@dataclass(frozen=True)
class Func:
    name: str
    args: t.Sequence[EdgeSubtype | None]

    def get_arg_for_func(self, arg_index: int) -> EdgeSubtype | None:
        """Returns the registered argument type of a function at the position of an edge, falling back to TRANSFORM if the position is not registered."""
        from sqlleaf.models.node.base import EdgeSubtype

        if arg_index >= len(self.args) or self.args[arg_index] is None:
            return EdgeSubtype.TRANSFORM
        return self.args[arg_index]
