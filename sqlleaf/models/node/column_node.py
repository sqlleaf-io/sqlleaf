from __future__ import annotations

import copy
import logging
import typing as t

from sqlglot import exp
from sqlglot.optimizer import Scope
from sqlglot.optimizer.scope import ScopeType

from sqlleaf import exception
from sqlleaf.models.context import GeneratorContext
from sqlleaf.models.node import NodeAttributes, NodeKind
from sqlleaf.typing import TableSubtype, TableType
from sqlleaf.util.expression import unwrap_relation
from sqlleaf.util.scope import get_lateral_scope

logger = logging.getLogger("sqlleaf")


def _quote_if_spaced(token: str) -> str:
    return f"'{token}'" if any(c.isspace() for c in token) else token


class ColumnNode(NodeAttributes):
    KIND = NodeKind.COLUMN
    expr: exp.ColumnDef

    def __init__(
        self,
        column: str,
        table: str = "",
        schema: str = "",
        catalog: str = "",
        kind: str = "",
        subkind: str = "",
        data_type: str = "",
        source: exp.Expr | Scope | None = None,
    ) -> None:
        super().__init__(name=column, data_type=data_type)
        self.catalog = catalog
        self.schema = schema
        self.table = table
        self.member = ""

        self.parent_kind: str = kind
        self.parent_subkind: str = subkind
        self.metadata_field: str | None = None
        self.source_scope: exp.Expr | Scope | None = None
        self._source = source
        # The names of the field of a stored composite column that this node stands for, e.g. ('q', 'x') for `v:q.x`
        self.field_path: tuple[str, ...] = ()

    def with_context(self, gen_ctx: GeneratorContext) -> t.Self:
        super().with_context(gen_ctx)

        self.set_table_properties(self.catalog, self.schema, self.table, gen_ctx, source=self._source)
        if self._source is not None and not isinstance(self._source, (exp.Subquery, Scope)):
            self._apply_rename(self._source, gen_ctx.query.dialect)

        # TODO: new algorithm
        # if table_type == "cte":
        #     self.member = gen_ctx.node.recursive_cte_member_kind
        return self

    def to_dict(self) -> dict:
        d = super().to_dict()
        d.update({
            "catalog": self.catalog,
            "schema": self.schema,
            "table": self.table,
        })
        if self.metadata_field:
            d["metadata"] = self.metadata_field
        if self.field_path:
            d["field_path"] = list(self.field_path)
        return d

    def with_field(self, field_path: tuple[str, ...], data_type: str) -> ColumnNode:
        """
        Return a copy of this composite column that stands for one of its fields.

        Example: column[dest.v].with_field(('q', 'x'), 'text') -> column[dest.v:q.x]
        """
        leaf = copy.copy(self)
        leaf.__dict__.pop("id", None)  # The cached id belongs to the original
        leaf.field_path = field_path
        leaf.data_type = data_type
        return leaf

    def is_ordinality_column(self) -> bool:
        """
        The column appended by 'WITH ORDINALITY' is the last alias column, or 'ordinality' if unaliased.
        """
        source = unwrap_relation(self.source_scope)

        if isinstance(source, exp.Unnest):
            offset = source.args.get("offset")
            return isinstance(offset, exp.Identifier) and self.name == offset.name

        if not isinstance(source, exp.Table) or not source.args.get("ordinality"):
            return False

        alias = source.args.get("alias")
        ordinal_name = alias.columns[-1].name if alias and alias.columns else "ordinality"
        return self.name == ordinal_name

    def _apply_rename(self, source: exp.Expr, dialect: str) -> None:
        """
        Change the column's source table to be its fully qualified name, not its alias,
        so that the ColumnNode is provided complete information.
        """
        if isinstance(self.expr, exp.TableColumn):
            if isinstance(source, exp.Table):
                self.catalog, self.schema, self.table = source.catalog, source.db, source.name
                if dialect == "postgres":
                    self.name = "*"
            return

        column = t.cast(exp.Column, self.expr)
        _c = column.copy()

        if isinstance(source, exp.Table) and source.alias_column_names and self.parent_kind == TableType.CTE:
            # The alias list of a CTE reference renames its columns, so the column keeps the alias as its table
            return

        if isinstance(source, exp.Table):
            if source.catalog:
                column.set("catalog", exp.to_identifier(source.catalog))
            if source.db:
                column.set("db", exp.to_identifier(source.db))
            if source.name:
                if dialect == "snowflake":
                    if source.this.args.get("quoted", False):  # exp.Identifier
                        column.set("table", exp.to_identifier(source.name))
                else:
                    column.set("table", exp.to_identifier(source.name))
            if _c != column:
                logger.debug(f"Renamed node {_c.sql()} to {column.sql()}")

            self.catalog = column.catalog
            self.schema = column.db
            self.table = column.table

    def set_table_properties(
        self,
        catalog: str,
        schema: str,
        table: str,
        gen_ctx: GeneratorContext,
        source: exp.Expr | Scope | None = None,
    ) -> None:
        """
        Figure out the table's kind (view, table, etc) and its subkind (temp, recursive, etc) by
        inspecting the query's scope and the table mapping.
        """
        scope = gen_ctx.scope

        # logical_source is what we use to determine CTE/UDTF etc.
        logical_source = source
        if isinstance(scope, Scope):
            # Always try to get the Scope from sources if it exists for this alias
            logical_source = scope.sources.get(table) or source

            if (
                not isinstance(logical_source, Scope)
                and scope.parent is not None
                and (lateral_scope := get_lateral_scope(scope.parent, table))
            ):
                logical_source = lateral_scope

            if not logical_source:
                # Nested 'rows_from' queries have their aliases in 'references'
                logical_source = dict(scope.references).get(table)

        self.source_scope = logical_source

        # If it's in references but NOT in sources, it's a derived table (e.g. ROWS FROM)
        if (
            logical_source is not None
            and isinstance(scope, Scope)
            and table not in scope.sources
            and table in dict(scope.references)
        ):
            self.parent_kind = TableType.DERIVED_TABLE
            return

        # Determine logical properties (CTE, UDTF, Derived Table)
        if self._set_kind_of_derived_table(logical_source, table, gen_ctx):
            return

        # Determine physical properties (TABLE, VIEW, etc.)
        self._set_kind_of_physical_table(catalog, schema, table, source or logical_source, gen_ctx)

    def _set_kind_of_derived_table(
        self,
        source: exp.Expr | Scope | None,
        table: str,
        gen_ctx: GeneratorContext,
    ) -> bool:
        """
        Identify if the source is a logical entity such as a CTE, UDTF, or derived table and set its properties.
        """
        if isinstance(source, Scope):
            if source.scope_type == ScopeType.CTE:
                self._set_cte_properties(source, table, gen_ctx)
                return True

            if source.scope_type == ScopeType.DERIVED_TABLE:
                self.parent_kind = TableType.DERIVED_TABLE
                return True

            if source.scope_type == ScopeType.UDTF:
                self.parent_kind = TableType.UDTF
                return True

        if isinstance(source, exp.Table) and "rows_from" in source.args:
            self.parent_kind = TableType.DERIVED_TABLE
            return True

        if isinstance(source, exp.Table) and isinstance(
            source.this, (exp.Anonymous, exp.GenerateSeries, exp.JSONTable)
        ):
            # Table function, e.g. SELECT * FROM FUNCTION(), SELECT * FROM JSON_TABLE() or SELECT * FROM GENERATE_SERIES()
            self.parent_kind = TableType.UDTF
            return True

        if isinstance(source, (exp.Select, exp.Subquery)):
            self.parent_kind = TableType.DERIVED_TABLE
            return True

        return False

    def _set_cte_properties(self, source: Scope, table: str, gen_ctx: GeneratorContext) -> None:
        """
        Resolve and set properties specific to Common Table Expressions, including recursive and materialized status.
        """
        self.parent_kind = TableType.CTE
        logger.debug("Set node to be a CTE.")

        # Check if it's recursive or materialized
        if not source.parent:
            return

        scope = gen_ctx.scope
        if not isinstance(scope, Scope):
            return

        selected_table, _ = scope.selected_sources.get(table, (None, None))
        if not selected_table:
            # Try the regular sources; may occur when column nested inside subquery references a CTE outside itself
            # In this case, skip it.
            selected_source = scope.sources.get(table)
            if isinstance(selected_source, Scope) and selected_source.scope_type == ScopeType.CTE:
                cte = selected_source.expression.parent
                if isinstance(cte, exp.CTE):
                    self._set_cte_subkind(cte)

                return
            else:
                message = f"Table '{table}' is referenced but there is no FROM containing it."
                raise exception.MappingError(message=message)

        for cte in source.parent.ctes:
            if cte.alias_or_name == selected_table.name:
                self._set_cte_subkind(cte)
                break

    def _set_cte_subkind(self, cte: exp.CTE) -> None:
        """
        Set the subkind of a CTE column: materialized or recursive.
        """
        if cte.args.get("materialized"):
            self.parent_subkind = TableSubtype.MATERIALIZED
            return

        with_ = cte.parent
        if isinstance(with_, exp.With) and with_.recursive:
            logger.debug("Set node to be a recursive CTE.")
            self.parent_subkind = TableSubtype.RECURSIVE

    def _set_kind_of_physical_table(
        self,
        catalog: str,
        schema: str,
        table: str,
        source: exp.Expr | Scope | None,
        gen_ctx: GeneratorContext,
    ) -> None:
        """
        Determine the physical type of the table, such as a base table or view, by resolving its name against the object mapping.
        """
        from sqlleaf.models.query import StageQuery, TableQuery

        if isinstance(source, exp.Table):
            tab = source.copy()
        else:
            if not any([catalog, schema, table]):
                self.parent_kind = TableType.TABLE
                return
            tab = exp.table_(table=table, db=schema, catalog=catalog)

        # A table named like a CTE in the statement's WITH clause is not in the mapping
        if gen_ctx.query.find_cte_for_table(tab):
            self.parent_kind = TableType.CTE
            return

        # Get the table type from the mapping
        query = gen_ctx.query.object_mapping.get_table_or_stage(table=tab, raise_on_missing=True)

        if not query or query.kind in ("ctas", "select_into"):
            self.parent_kind = TableType.TABLE
        else:
            self.parent_kind = TableType(query.kind)

        if query and not isinstance(query, StageQuery) and query.property:
            self.parent_subkind = TableSubtype(query.property)

        if isinstance(query, TableQuery):
            self.metadata_field = query.metadata_field

    def is_object(self) -> bool:
        """
        Whether the column belongs to an actual object, not a derived one.
        """
        return self.parent_kind in (TableType.TABLE, TableType.VIEW)

    def get_name(self) -> str:
        tokens = [self.catalog, self.schema, self.table, self.name]
        name = ".".join([_quote_if_spaced(tok) for tok in tokens if tok])
        if self.field_path:
            name += ":" + ".".join(self.field_path)
        return name

    @property
    def full_name(self) -> str:
        position = None
        if self._has_statement_position and self.ctx.is_initialised:
            position = f"statement={self.ctx.statement_index}"
        return self._build_name(self.fields(), name=_quote_if_spaced(self.name), position=position)

    def as_table(self) -> exp.Table:
        return exp.table_(catalog=self.catalog, db=self.schema, table=self.table)

    def fields(self) -> dict[str, str]:
        f = {"kind": self.parent_kind}
        if self.parent_subkind:
            f["subkind"] = self.parent_subkind

        table = self.table.removesuffix(self.metadata_field) if self.metadata_field else self.table
        f |= {
            "table": _quote_if_spaced(table),
            "schema": _quote_if_spaced(self.schema),
            "catalog": _quote_if_spaced(self.catalog),
            "type": self.data_type,
        }

        if self.metadata_field:
            f["metadata"] = self.metadata_field

        if self.field_path:
            f["field"] = ".".join(self.field_path)

        if self.parent_kind == TableType.CTE and self.parent_subkind == TableSubtype.RECURSIVE:
            f["member"] = self.member

        return f

    @property
    def _has_statement_position(self) -> bool:
        # Unique per statement
        return self.parent_kind in [TableType.CTE, TableType.DERIVED_TABLE] and self.ctx.is_initialised


class FileColumnNode(NodeAttributes):
    KIND = NodeKind.COLUMN

    def __init__(
        self,
        column: str,
        path: str,
        file_format: str = "",
        data_type: str = "",
    ) -> None:
        super().__init__(name=column, data_type=data_type)
        self.file_format = file_format
        self.file_path = path

    def to_dict(self) -> dict:
        d = super().to_dict()
        d.update({
            "format": self.file_format,
            "path": self.file_path,
        })
        return d

    def fields(self) -> dict[str, str]:
        return {
            "type": self.data_type,
            "kind": "file",
            "format": self.file_format,
            "path": self.file_path,
        }

    def friendly_fields(self) -> dict[str, str]:
        return {"path": self.file_path}


class StageColumnNode(NodeAttributes):
    KIND = NodeKind.COLUMN

    def __init__(
        self,
        column: str,
        stage: str,
        path: str = "",
        data_type: str = "",
    ) -> None:
        super().__init__(name=column, data_type=data_type)
        self.stage = stage
        self.path = path

    def to_dict(self) -> dict:
        d = super().to_dict()
        d.update({
            "stage": self.stage,
            "path": self.path,
        })
        return d

    def fields(self) -> dict[str, str]:
        return {
            "type": self.data_type,
            "kind": "stage",
            "stage": self.stage,
            "path": self.path,
        }

    def friendly_fields(self) -> dict[str, str]:
        return {
            "stage": self.stage,
            "path": self.path,
        }
