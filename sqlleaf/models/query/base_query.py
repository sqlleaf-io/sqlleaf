from __future__ import annotations

import logging
import typing as t
from functools import cached_property

from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types

from sqlleaf import exception
from sqlleaf.models.query import QueryKind
from sqlleaf.models.query.holder import QueryHolder
from sqlleaf.registry import mappings
from sqlleaf.typing import E, SourceInfo, SqlObjectType, TargetInfo
from sqlleaf.util import helpers

logger = logging.getLogger("sqlleaf")


class Query(t.Generic[E]):
    KIND: QueryKind

    def __init__(
        self,
        dialect: str,
        statement: E,
        statement_index: int,
        object_mapping: mappings.ObjectMapping,
        source_info: SourceInfo | None,
        target_info: TargetInfo | None,
    ) -> None:
        self.kind: QueryKind = self.KIND
        self.dialect = dialect
        self.object_mapping = object_mapping
        self.child_queries: list[Query] = []
        self.column_defs: list[exp.ColumnDef] = []

        # Remove comments at initialization
        for expr in statement.walk():
            expr.pop_comments()

        annotate_types(statement, dialect=dialect, schema=object_mapping, overwrite_types=False)

        # The position of this query within its parent's list of queries
        self._index = statement_index

        self.statement: E = statement
        self.holder: QueryHolder | None = None

        self.source_info, self.target_info = self._resolve_source_and_target_info(source_info, target_info)

        logger.debug(
            f"Created new query. Query => {self.__class__.__name__} | SourceType => {self.source_info and self.source_info.type.name} | TargetType => {self.target_info and self.target_info.type.name}"
        )

    def get_source_info(self) -> SourceInfo:
        assert self.source_info is not None
        return self.source_info

    def get_target_info(self) -> TargetInfo:
        assert self.target_info is not None
        return self.target_info

    def set_holder(self, holder: QueryHolder) -> None:
        self.holder = holder

    @property
    def temporary(self) -> bool:
        """
        Whether the query's target lives in the dialect's temporary schema (e.g. 'pg_temp').
        """
        target = self.target_info.expression if self.target_info else None
        return (
            bool(self.object_mapping.temporary_schema)
            and isinstance(target, exp.Table)
            and target.db == self.object_mapping.temporary_schema
        )

    def _determine_expression_type(self, expr: exp.Expr | list[exp.Expr], dialect: str) -> SqlObjectType:
        """
        Determine the type of object that an expression represents.
        For example, the literal "/tmp/data.csv" is of type FILE; identifier "STDIN" is of type STREAM.
        """
        if isinstance(expr, exp.Literal):
            _type = SqlObjectType.DYNAMODB if expr.this.lower().startswith("dynamodb://") else SqlObjectType.FILE

        elif isinstance(expr, exp.Identifier):
            if expr.name.lower() in ["stdin", "stdout"]:
                _type = SqlObjectType.STREAM
            elif expr.name.lower() in ["program"]:
                _type = SqlObjectType.PROGRAM
            else:
                raise exception.InvalidQueryError(f"Unknown object type identifier: {expr.name}")

        elif isinstance(expr, exp.Var):
            if dialect == "snowflake":
                _type = SqlObjectType.STAGE
            else:
                _type = SqlObjectType.PREPARED_STATEMENT

        elif isinstance(expr, exp.Table):
            if isinstance(expr.this, exp.Parameter):
                # MySQL 'INTO @var' assigns a variable, not a table
                _type = SqlObjectType.VARIABLE
            elif isinstance(expr.this, exp.Var) and dialect == "snowflake":
                _type = SqlObjectType.STAGE
            else:
                _type = SqlObjectType.TABLE

        elif isinstance(expr, exp.Anonymous):
            if expr.this == "PROCEDURE":
                # CALL() statement
                _type = SqlObjectType.PROCEDURE
            else:
                # CTAS EXECUTE <statement(args)>
                _type = SqlObjectType.PREPARED_STATEMENT

        elif dialect == "postgres" and isinstance(expr, exp.Alias):
            if expr.this.name.upper() == "TABLE":
                # PREPARE X AS TABLE Y;
                _type = SqlObjectType.SELECT

        elif isinstance(expr, exp.Select):
            _type = SqlObjectType.SELECT

        elif isinstance(expr, exp.Values):
            _type = SqlObjectType.VALUES

        elif isinstance(expr, exp.OnConflict):
            # temporary; figure out how to handle this case
            _type = SqlObjectType.SET

        elif isinstance(expr, list) and isinstance(expr[0], (exp.EQ, exp.Dot)):
            # UPDATE .. SET (including T-SQL partial updates: col.WRITE(...))
            _type = SqlObjectType.SET

        elif isinstance(expr, exp.DML):
            _type = SqlObjectType.DML

        elif isinstance(expr, exp.SetOperation):
            _type = SqlObjectType.UNION

        else:
            raise exception.InvalidQueryError(f"Unknown source/target object type in query: {type(expr)}")

        return _type

    def refresh_source_and_target_info(self) -> None:
        """
        Resolve the expressions again, once the tables they depend on have been registered in the object mapping.
        """
        self.source_info, self.target_info = self._resolve_source_and_target_info(self.source_info, self.target_info)

    def _resolve_source_and_target_info(
        self, source_info: SourceInfo | None, target_info: TargetInfo | None
    ) -> tuple[SourceInfo | None, TargetInfo | None]:
        """
        Compute the source and target expressions for a query.
        """
        source_exprs: t.Sequence[exp.Expr] = []
        target_exprs: t.Sequence[exp.Expr] = []

        if source_info and source_info.type == SqlObjectType.SET and isinstance(source_info.expression, list):
            # UPDATE .. SET a = 1: the right-hand side is the source, the left-hand column is the target
            source_exprs = [eq.expression for eq in source_info.expression]
            target_exprs = [eq.this for eq in source_info.expression]
        elif source_info and source_info.type == SqlObjectType.SELECT and isinstance(source_info.expression, exp.Query):
            source_exprs = list(source_info.expression.selects)
        elif source_info and isinstance(source_info.expression, (exp.Values, exp.Tuple)):
            source_exprs = list(source_info.expression.expressions)

        # SET with a non-list expression (ON CONFLICT) and UPDATE's SET list are handled above
        if source_info and target_info and source_info.type != SqlObjectType.SET:
            if target_info.type == SqlObjectType.TABLE:
                target_exprs = self._get_table_column_copies(target_info.expression)
                if not target_exprs:
                    # INSERT INTO <cte>: the CTE's columns are the projections of its select
                    target_exprs = self._get_cte_column_defs(target_info.expression)
            if source_info.type == SqlObjectType.TABLE:
                source_exprs = self._get_table_column_copies(source_info.expression)

            # A side without columns of its own takes them from the table on the other side
            if SqlObjectType.type_has_no_column_defs(source_info.type) and target_info.type == SqlObjectType.TABLE:
                source_exprs = [col.copy() for col in target_exprs]

            if SqlObjectType.type_has_no_column_defs(target_info.type):
                if source_info.type == SqlObjectType.TABLE:
                    target_exprs = [col.copy() for col in source_exprs]
                elif source_info.type == SqlObjectType.SELECT:
                    # COPY (SELECT ..) TO file: the file's columns are the projections
                    target_exprs = [
                        exp.ColumnDef(this=exp.to_identifier(col.alias_or_name), kind=col.unalias().type)
                        for col in source_exprs
                    ]
            elif (
                target_info.type == SqlObjectType.TABLE
                and not target_exprs
                and source_info.type == SqlObjectType.SELECT
            ):
                # SELECT .. INTO <new table>: the new table's columns are the projections of the select
                target_exprs = [
                    exp.ColumnDef(this=exp.to_identifier(col.alias_or_name), kind=col.unalias().type)
                    for col in source_exprs
                ]

        source_info = source_info.replace(expressions=list(source_exprs)) if source_info else None
        target_info = target_info.replace(expressions=list(target_exprs)) if target_info else None
        return source_info, target_info

    def _get_table_column_copies(self, table: exp.Expr) -> list[exp.ColumnDef]:
        """
        Return copies of a table's columns, so that the object mapping is never aliased.
        # TODO: is this needed?
        """
        if isinstance(table, exp.Schema):
            # INSERT INTO <table>(<columns>)
            table = table.this

        if not isinstance(table, (exp.Table, exp.Var)):
            return []

        table_query = self.object_mapping.get_table_or_stage(table, raise_on_missing=False)
        if not table_query:
            return []

        return [col.copy() for col in table_query.get_column_defs(include_invisible=True)]

    def _get_cte_column_defs(self, table: exp.Expr) -> list[exp.ColumnDef]:
        """
        Return the columns of a CTE's expression for a given table.
        """
        cte = self.find_cte_for_updatable_target(table)
        if not cte or not isinstance(cte.this, exp.Select):
            return []

        return [
            exp.ColumnDef(this=exp.to_identifier(col.alias_or_name), kind=col.unalias().type)
            for col in cte.this.selects
        ]

    def find_cte_for_updatable_target(self, table: exp.Expr | None) -> exp.CTE | None:
        """
        Return the CTE that an INSERT target names. Only dialects that support updatable CTEs can write to one,
        so elsewhere the target always refers to a table, even when a CTE shares its name.

        Example: `WITH target AS (SELECT first_name FROM users) INSERT INTO target ...` writes to the table in Postgres.
        """
        if not self.object_mapping.dialect_config.SUPPORTS_UPDATABLE_CTES:
            return None

        return self.find_cte_for_table(table)

    def find_cte_for_table(self, table: exp.Expr | None) -> exp.CTE | None:
        """
        Return the CTE that a table name refers to, if any.
        """
        if isinstance(table, exp.Schema):
            table = table.this

        if not isinstance(table, exp.Table) or table.db:
            return None

        return next(
            (cte for cte in self.get_ctes() if cte.alias_or_name == table.name and isinstance(cte, exp.CTE)), None
        )

    def get_sources(self) -> list[exp.Expr]:
        """
        Return the source expressions.
        """
        return self.source_info.expressions if self.source_info else []

    def get_targets(self) -> list[exp.Expr]:
        """
        Return the target expressions.
        """
        return self.target_info.expressions if self.target_info else []

    def get_original_self(self) -> Query:
        assert self.holder is not None
        return self.holder.original

    def get_transformed_self(self) -> Query:
        assert self.holder is not None and self.holder.transformed is not None
        return self.holder.transformed

    def get_target_as_table(self) -> exp.Table:
        """
        For functions that only accept tables.
        """
        target_info = self.get_target_info()
        if not isinstance(target_info.expression, exp.Table):
            raise exception.InvalidQueryError(
                message=f"Expected the target object to be a table but it is a {str(target_info.type)}"
            )
        return target_info.expression

    @property
    def statement_index(self) -> str:
        """
        The position of this query in the list of all queries processed, including its parents' positions.
        For example, an index of '2:0:1' means 'the third query's first query's second query'.
        """
        parent_holder = self.holder.parent_holder if self.holder else None
        if parent_holder is None:
            return str(self._index)
        return f"{parent_holder.original.statement_index}:{self._index}"

    def get_ctes(self) -> list[exp.CTE]:
        return []

    def get_column_defs(self, include_system: bool = False, include_invisible: bool = False) -> list[exp.ColumnDef]:
        return self.column_defs

    def get_column_names_with_types(self, include_system: bool = False) -> dict[str, str]:
        """
        Used by sqlglot's MappingSchema
        """
        columns = {
            col.name: str(col.kind)
            for col in self.get_column_defs(include_system=include_system, include_invisible=True)
        }
        return columns

    @cached_property
    def id(self) -> str:
        return "query:" + helpers.short_sha256_hash(
            self.statement.sql(dialect=self.dialect) + ":" + str(self.statement_index)
        )

    def get_all_queries(self, types: tuple | None = None) -> list[Query]:
        """
        Collect all queries (self + children recursively), optionally filtered by type.
        """
        queries = [self]

        for child in self.child_queries:
            queries.extend(child.get_all_queries(types))

        if types:
            queries = [q for q in queries if isinstance(q, types)]

        return queries

    def to_dict(self) -> dict:
        result = {
            "id": self.id,
            "kind": self.kind,
            "statement": self.statement.sql(dialect=self.dialect),
            "statement_index": self.statement_index,
        }
        return result
