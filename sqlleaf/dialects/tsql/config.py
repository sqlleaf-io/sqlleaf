from sqlleaf.dialects.base import DialectConfig


class TSQLConfig(DialectConfig):
    DIALECT = "tsql"
    DEFAULT_USER_SCHEMA = "dbo"
