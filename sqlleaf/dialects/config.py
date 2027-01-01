from __future__ import annotations

import importlib
import typing as t

from sqlglot import exp

from sqlleaf.dialects import DIALECT_MODULES

if t.TYPE_CHECKING:
    from sqlleaf.models.node.edges import FunctionToEdgeMap


class DialectConfig:
    # A registry to store subclasses
    _dialects: dict[str, type[DialectConfig]] = {}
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
    # The prefix of temporary table names (e.g. '#' in '#my_table'), if the dialect has one
    TEMPORARY_TABLE_PREFIX: str = ""
    # The language of procedures that do not declare one explicitly
    DEFAULT_PROCEDURE_LANGUAGE: str = ""
    # The functions that take a sequence name as their first argument (e.g. nextval('my_seq'))
    SEQUENCE_FUNCTIONS: list[str] = []
    # The functions that expand a JSON record's fields into columns (e.g. json_populate_record(NULL::pair, '{}'))
    POPULATE_RECORD_FUNCTIONS: list[str] = []
    # Whether the dialect has user-defined composite types, whose fields and function outputs are resolved by type
    SUPPORTS_COMPOSITE_TYPES: bool = False
    # Whether a column of a FROM source wins over a routine parameter of the same name (the parameter is the fallback)
    COLUMNS_SHADOW_PARAMETERS: bool = False
    # Whether 'SELECT ... INTO' creates a table (converted to a CTAS). Each dialect must set it, as there is no default
    SUPPORTS_SELECT_INTO_TABLE: bool
    # Whether the dialect allows data-modifying statements inside WITH (e.g. 'WITH m AS (INSERT ... RETURNING ...)')
    SUPPORTS_DATA_MODIFYING_CTES: bool = False
    # Whether the dialect allows a CTE to be the target of a write (e.g. 'WITH c AS (SELECT ...) UPDATE c SET ...')
    SUPPORTS_UPDATABLE_CTES: bool = False
    # Maps system function names to their returned column names. Used for star expansion
    SYSTEM_FUNCTIONS: dict[str, list[str]] = {}
    # Table functions that return one column, named after the function's alias
    SCALAR_TABLE_FUNCTIONS: list[str] = []
    # Metadata fields, keyed by their suffix (e.g. '$files' in 'my_table$files'), mapped to their column names and types
    METADATA_FIELDS: dict[str, dict[str, str]] = {}

    def __init_subclass__(cls, **kwargs: t.Any) -> None:
        """Automatically registers subclasses when they are defined."""
        super().__init_subclass__(**kwargs)
        if cls.DIALECT:
            DialectConfig._dialects[cls.DIALECT] = cls

    @property
    def SYSTEM_COLUMNS(self) -> list[exp.ColumnDef]:
        """
        Represents system columns.
        """
        return []

    def get_function_from_registry(self, name: str, arity: int) -> FunctionToEdgeMap | None:
        """Returns the registry entry for a function call, or None if the dialect has no function registry."""
        return None

    def has_function(self, name: str, arity: int) -> bool:
        """Whether the dialect's function registry knows a function with this name and arity."""
        return False

    def is_registered_function(self, name: str, arity: int) -> bool:
        """Whether the function registry can resolve a call with this name and arity, without logging if it cannot."""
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


def get_dialect_config(dialect: str) -> DialectConfig:
    """Returns the config registered for the dialect name, or the base config if none is registered."""
    if dialect in DIALECT_MODULES:
        importlib.import_module(DIALECT_MODULES[dialect])
    return DialectConfig._dialects.get(dialect, DialectConfig)()
