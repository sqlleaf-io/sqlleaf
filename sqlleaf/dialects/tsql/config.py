from sqlleaf.dialects.config import DialectConfig


class TSQLConfig(DialectConfig):
    DIALECT = "tsql"
    DEFAULT_CATALOGS = ["master", "model", "msdb", "tempdb"]
    DEFAULT_CATALOG = "master"
    DEFAULT_TEMPORARY_CATALOG = "tempdb"
    DEFAULT_USER_SCHEMA = "dbo"
    DEFAULT_SYSTEM_SCHEMA = "sys"
    DEFAULT_TEMPORARY_SCHEMA = "dbo"
    TEMPORARY_TABLE_PREFIX = "#"
    SUPPORTS_SELECT_INTO_TABLE = True
    SUPPORTS_UPDATABLE_CTES = True
