import logging

from sqlglot import exp
from sqlglot.dialects import postgres
from sqlglot.dialects.dialect import Dialect

from sqlleaf.dialects.config import DialectConfig
from sqlleaf.dialects.postgres.functions import FUNCTIONS, TRANSFORM_ONLY, VARIADIC_FUNCTIONS
from sqlleaf.models.node.edges import EdgeSubtype, FunctionToEdgeMap

logger = logging.getLogger("sqlleaf")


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
    POPULATE_RECORD_FUNCTIONS = [
        "json_populate_record",
        "jsonb_populate_record",
        "json_populate_recordset",
        "jsonb_populate_recordset",
    ]
    SUPPORTS_COMPOSITE_TYPES = True
    COLUMNS_SHADOW_PARAMETERS = True
    SUPPORTS_SELECT_INTO_TABLE = True
    SUPPORTS_DATA_MODIFYING_CTES = True
    SCALAR_TABLE_FUNCTIONS = [
        "generate_subscripts",
        "json_object_keys",
        "jsonb_object_keys",
        "jsonb_path_query",
        "jsonb_path_query_tz",
        "regexp_matches",
        "regexp_split_to_table",
        "string_to_table",
    ]
    SYSTEM_FUNCTIONS = {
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

    @property
    def SYSTEM_COLUMNS(self) -> list[exp.ColumnDef]:
        return [
            exp.ColumnDef(this=exp.to_identifier(name), kind=exp.DataType.build(kind, self.DIALECT))
            for name, kind in self.PSEUDOCOLUMNS.items()
        ]

    def get_function_from_registry(self, name: str, arity: int) -> FunctionToEdgeMap | None:
        """Returns the registry entry for a function call, or raises if it is not registered."""
        if name in TRANSFORM_ONLY:
            return FunctionToEdgeMap(name=name, args=[EdgeSubtype.TRANSFORM] * arity)

        args = FUNCTIONS.get((name, arity))
        if args is not None:
            return FunctionToEdgeMap(name=name, args=args)

        if name in VARIADIC_FUNCTIONS:
            declared_arity = max(a for n, a in FUNCTIONS if n == name)
            if arity > declared_arity:
                declared = FUNCTIONS[(name, declared_arity)]
                return FunctionToEdgeMap(name=name, args=[*declared, *[declared[-1]] * (arity - declared_arity)])

        logger.warning("Could not find function '%s' with %s args in function registry." % (name, arity))
        return None

    def has_function(self, name: str, arity: int) -> bool:
        return (name, arity) in FUNCTIONS

    def is_registered_function(self, name: str, arity: int) -> bool:
        """Whether the function registry can resolve a call with this name and arity, without logging if it cannot."""
        if name in TRANSFORM_ONLY or (name, arity) in FUNCTIONS:
            return True
        if name in VARIADIC_FUNCTIONS:
            return arity >= max(a for n, a in FUNCTIONS if n == name)
        return False


# sqlglot is missing pseudocolumns for Postgres
postgres.Postgres.PSEUDOCOLUMNS = {c.upper() for c in PostgresConfig.PSEUDOCOLUMNS.keys()}

# Bare system columns are bound to their base table by sqlglot's qualifier, so they stay columns until then
postgres.Postgres.TABLE_PSEUDOCOLUMNS = {c.upper() for c in PostgresConfig.PSEUDOCOLUMNS.keys()}


def _is_pseudocolumn_in_scope(self: Dialect, name: str, column: exp.Column, query: exp.Expr) -> bool:
    return bool(column.table)


# Only columns with an explicit table become pseudocolumns. The star exclusion is preserved.
postgres.Postgres.pseudocolumn_in_scope = _is_pseudocolumn_in_scope  # type: ignore[method-assign]

# Prevents pseudocolumns from being included in 'SELECT *' expansions
postgres.Postgres.EXCLUDES_PSEUDOCOLUMNS_FROM_STAR = True

# Prevents sqlglot's optimizer from assigning [n+1] to arrays of [n]
postgres.Postgres.INDEX_OFFSET = 0
