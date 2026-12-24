import logging

from sqlglot import exp
from sqlglot.dialects import postgres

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
    SUPPORTS_SELECT_INTO_TABLE = True
    VARIABLE_CONFLICT = "error"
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

    def preserve_output_names(self, root: exp.Expr) -> None:
        """
        Keep PostgreSQL's implicit names, e.g. `?column?` instead of `_col_0`.

        Example:
            `SELECT (SELECT 1 + 2)` keeps the inner projection named `?column?`.
        """
        for values in root.find_all(exp.Values):
            alias = values.args.get("alias")

            if isinstance(values.parent, exp.Subquery) and isinstance(values.parent.parent, exp.Lateral):
                alias = values.parent.parent.args.get("alias")

            if alias and values.expressions:
                width = len(values.expressions[0].expressions)
                alias.set(
                    "columns",
                    alias.columns + [exp.to_identifier(f"column{i + 1}") for i in range(len(alias.columns), width)],
                )

        for select in root.find_all(exp.Select):
            if select is root:
                continue

            for projection in select.expressions[:]:
                value = projection.unnest()
                if isinstance(projection, exp.Alias) or value.is_star or isinstance(value, exp.Column):
                    continue

                name = _get_implicit_projection_name(value) or exp.to_identifier("?column?", quoted=True)
                # The projection is moved, not copied: a copy would replace the scalar subqueries inside it, and the
                # scopes of the originals could no longer be paired with their qualified twins
                projection.replace(exp.Alias(this=exp.Null(), alias=name)).set("this", projection)


def _get_implicit_projection_name(value: exp.Expr) -> exp.Identifier | None:
    """Get an implicit PostgreSQL column name when known, e.g. `LOWER(x)` gives `lower`.

    Example:
        `LOWER(name)` yields the identifier `lower`.
    """
    while isinstance(value, exp.Cast):
        value = value.this.unnest()
    if isinstance(value, exp.Dot):
        value = value.expression
    if isinstance(value, exp.Identifier):
        return value.copy()
    if isinstance(value, exp.Column):
        return value.this.copy()
    if isinstance(value, exp.Anonymous):
        return value.this.copy() if isinstance(value.this, exp.Identifier) else exp.to_identifier(value.name)
    if isinstance(value, exp.Func):
        name, paren, _ = value.sql(dialect="postgres").partition("(")
        if paren and name.isidentifier():
            return exp.to_identifier(name.lower())
    return None


# sqlglot is missing pseudocolumns for Postgres
postgres.Postgres.PSEUDOCOLUMNS = {c.upper() for c in PostgresConfig.PSEUDOCOLUMNS.keys()}

# Prevents pseudocolumns from being included in 'SELECT *' expansions
postgres.Postgres.EXCLUDES_PSEUDOCOLUMNS_FROM_STAR = True

# Prevents sqlglot's optimizer from assigning [n+1] to arrays of [n]
postgres.Postgres.INDEX_OFFSET = 0
