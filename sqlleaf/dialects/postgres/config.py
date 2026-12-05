from sqlglot import exp
from sqlglot.dialects import postgres

from sqlleaf.dialects.base import DialectConfig


class PostgresConfig(DialectConfig):
    DIALECT = "postgres"
    DEFAULT_USER_SCHEMA = "public"
    DEFAULT_SYSTEM_SCHEMA = "pg_catalog"
    DEFAULT_TEMPORARY_SCHEMA = "pg_temp"
    PSEUDOCOLUMNS = {
        "cmax": "OID",
        "cmin": "OID",
        "ctid": "OID",
        "oid": "OID",
        "tableoid": "OID",
        "xmax": "OID",
        "xmin": "OID",
    }
    DEFAULT_CATALOGS = ["postgres", "template0", "template1"]
    SEQUENCE_FUNCTIONS = ["nextval", "currval", "setval"]

    @property
    def SYSTEM_COLUMNS(self) -> list[exp.ColumnDef]:
        return [
            exp.ColumnDef(this=exp.to_identifier(name), kind=exp.DataType.build(kind, self.DIALECT))
            for name, kind in self.PSEUDOCOLUMNS.items()
        ]

    @property
    def SYSTEM_FUNCTIONS(self) -> dict[str, list[str]]:
        """
        Map function names to their returned column names.
        """
        return {
            "aclexplode": ["grantor", "grantee", "privilege_type", "is_grantable"],
            "json_array_elements": ["value"],
            "json_array_elements_text": ["value"],
            "json_each": ["key", "value"],
            "json_each_text": ["key", "value"],
            "jsonb_array_elements": ["value"],
            "jsonb_array_elements_text": ["value"],
            "jsonb_each": ["key", "value"],
            "jsonb_each_text": ["key", "value"],
            "ts_debug": ["alias", "description", "token", "dictionaries", "dictionary", "lexemes"],
            "ts_parse": ["tokid", "token"],
            "ts_stat": ["word", "ndoc", "nentry"],
            "ts_token_type": ["tokid", "alias", "description"],
        }


# sqlglot is missing pseudocolumns for Postgres
postgres.Postgres.PSEUDOCOLUMNS = {c.upper() for c in PostgresConfig.PSEUDOCOLUMNS.keys()}

# Prevents pseudocolumns from being included in 'SELECT *' expansions
postgres.Postgres.EXCLUDES_PSEUDOCOLUMNS_FROM_STAR = True

# Prevents sqlglot's optimizer from assigning [n+1] to arrays of [n]
postgres.Postgres.INDEX_OFFSET = 0
