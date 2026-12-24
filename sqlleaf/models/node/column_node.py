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
from sqlleaf.typing import TableOrScopeType, TableSubtype, TableType
from sqlleaf.util.expression import unwrap_relation

if t.TYPE_CHECKING:
    from sqlleaf.processors.binder import RelationSymbol

logger = logging.getLogger("sqlleaf")


def _quote_if_spaced(token: str) -> str:
    return f"'{token}'" if any(c.isspace() for c in token) else token


class ColumnNode(NodeAttributes):
    KIND = NodeKind.COLUMN

    def __init__(
        self,
        column: str,
        table: str = "",
        schema: str = "",
        catalog: str = "",
        kind: str = "",
        subkind: str = "",
        data_type: str = "",
        source: TableOrScopeType | exp.Select | exp.Subquery | exp.Lateral | None = None,
        symbol: RelationSymbol | None = None,
    ) -> None:
        super().__init__(name=column, data_type=data_type)
        self.catalog = catalog
        self.schema = schema
        self.table = table
        self.member = ""

        self.parent_kind: str = kind
        self.parent_subkind: str = subkind
        self.metadata_field: str | None = None
        self.source_scope: TableOrScopeType | exp.Selectable | None = None
        self._source = source
        # The relation the binder found for the column, or None for a column the generator built itself
        self._symbol = symbol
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

    def _apply_rename(self, source: exp.Table | exp.Select | exp.Lateral, dialect: str) -> None:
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

            self.expr = column
            self.catalog = column.catalog
            self.schema = column.db
            self.table = column.table

    def set_table_properties(
        self,
        catalog: str,
        schema: str,
        table: str,
        gen_ctx: GeneratorContext,
        source: TableOrScopeType | exp.Select | exp.Subquery | exp.Lateral | None = None,
    ) -> None:
        """
        Figure out the table's kind (view, table, etc) and its subkind (temp, recursive, etc) by
        inspecting the query's scope and the table mapping.
        """
        scope = gen_ctx.scope
        alias = table

        # logical_source is what we use to determine CTE/UDTF etc.
        logical_source = source
        if owner := self._find_owner_scope(scope):
            # The binder says which relation the column reads, and the scope that exposes it
            scope, alias = owner, self._symbol.name
            logical_source = scope.sources.get(alias) or source

        if isinstance(scope, Scope) and not logical_source:
            # Nested 'rows_from' queries have their aliases in 'references'
            logical_source = dict(scope.references).get(alias)

        self.source_scope = logical_source

        # If it's in references but NOT in sources, it's a derived table (e.g. ROWS FROM)
        if (
            logical_source is not None
            and isinstance(scope, Scope)
            and alias not in scope.sources
        ):
            self.parent_kind = TableType.DERIVED_TABLE
            return

        # Determine logical properties (CTE, UDTF, Derived Table)
        if self._set_kind_of_derived_table(logical_source):
            return

        # Determine physical properties (TABLE, VIEW, etc.)
        self._set_kind_of_physical_table(catalog, schema, table, source or logical_source, gen_ctx)

    def _find_owner_scope(self, scope: Scope | None) -> Scope | None:
        """
        Find the generator's scope that exposes the relation the binder found for the column, which is
        `scope` or one of its parents. Returns None when the column has no binder relation.

        Example: for `SELECT (SELECT r.x) FROM items r`, the owner of `r.x` is the outer SELECT's scope.
        """
        if self._symbol is None:
            return None

        while isinstance(scope, Scope):
            if scope.expression is self._symbol.scope.expression:
                return scope

            scope = scope.parent
        return None

    def _set_kind_of_derived_table(
        self,
        source: TableOrScopeType | exp.Select | exp.Subquery | exp.Lateral | None,
    ) -> bool:
        """
        Identify if the source is a logical entity such as a CTE, UDTF, or derived table and set its properties.
        """
        if isinstance(source, Scope):
            if source.scope_type == ScopeType.CTE:
                self._set_cte_properties()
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

    def _set_cte_properties(self) -> None:
        """
        Resolve and set properties specific to Common Table Expressions, including recursive and materialized status.
        The CTE is the definition of the relation that the binder found for the column.

        Example: for `WITH RECURSIVE c AS (..) SELECT c.v FROM c`, the column `c.v` gets the subkind `recursive`.
        """
        self.parent_kind = TableType.CTE
        logger.debug("Set node to be a CTE.")

        cte = None if self._symbol is None else self._symbol.definition
        if not isinstance(cte, exp.CTE):
            # A recursive CTE's read of itself binds to the first branch of its UNION, which has no definition
            raise exception.InvalidQueryError(message=f"Cannot find the definition of the CTE '{self.table}'.")

        if cte.args.get("materialized"):
            self.parent_subkind = TableSubtype.MATERIALIZED
        elif isinstance(cte.parent, exp.With) and cte.parent.recursive:
            logger.debug("Set node to be a recursive CTE.")
            self.parent_subkind = TableSubtype.RECURSIVE

    def _set_kind_of_physical_table(
        self,
        catalog: str,
        schema: str,
        table: str,
        source: TableOrScopeType | exp.Select | exp.Subquery | exp.Lateral | None,
        gen_ctx: GeneratorContext,
    ) -> None:
        """
        Determine the physical type of the table, such as a base table or view, by resolving its name against the object mapping.
        """
        if isinstance(source, exp.Table):
            tab = source.copy()
        else:
            if not any([catalog, schema, table]):
                self.parent_kind = TableType.TABLE
                return
            tab = exp.table_(table=table, db=schema, catalog=catalog)

        # An INSERT target naming a CTE in the statement's WITH clause is not in the mapping
        if gen_ctx.query.find_cte_for_table(tab):
            self.parent_kind = TableType.CTE
            return

        # Get the table type from the mapping
        query = gen_ctx.query.object_mapping.get_table_or_stage(table=tab, raise_on_missing=True)

        if not query or query.kind in ("ctas", "select_into"):
            self.parent_kind = TableType.TABLE
        else:
            self.parent_kind = TableType(query.kind)

        if query and query.property:
            self.parent_subkind = TableSubtype(query.property)

        if query and query.kind == "table":
            self.metadata_field = query.metadata_field

    def is_object(self) -> bool:
        """
        Whether the column belongs to an actual object, not a derived one.
        """
        return self.parent_kind in (TableType.TABLE, TableType.VIEW)

    def get_name(self):
        tokens = [self.catalog, self.schema, self.table, self.name]
        name = ".".join([_quote_if_spaced(tok) for tok in tokens if tok])
        if self.field_path:
            name += ":" + ".".join(self.field_path)
        return name

    @property
    def full_name(self) -> str:
        position = None
        if self._has_statement_position and self.ctx:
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
        return self.parent_kind in [TableType.CTE, TableType.DERIVED_TABLE] and self.ctx is not None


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
