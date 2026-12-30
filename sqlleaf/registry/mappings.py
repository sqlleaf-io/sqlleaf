from __future__ import annotations

import logging
import typing as t

from sqlglot import MappingSchema, exp, parse_one
from sqlglot.dialects.dialect import DialectType
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.schema import nested_set
from sqlglot.trie import new_trie

from sqlleaf import exception
from sqlleaf.dialects.config import get_dialect_config
from sqlleaf.dialects.loader import get_system_objects
from sqlleaf.models import query as q
from sqlleaf.registry.overloading import (
    _has_same_parameter_types,
    get_call_argument_value,
    resolve_overloaded_function,
    resolve_overloaded_procedure,
)
from sqlleaf.registry.variables import Variables
from sqlleaf.typing import TableFormat
from sqlleaf.util import expression
from sqlleaf.util.types import get_composite_table

ColumnMapping = dict | str | list

logger = logging.getLogger("sqlleaf")


class ObjectMapping(MappingSchema):
    """
    Contains all the objects that get created, such as tables, procedures, functions, and sequences.

    We extends sqlglot.MappingSchema to provide additional functionality related to tracking these objects,
    while still allowing optimizer inside sqlglot to work (as it needs a mapping of objects to perform functions
    like qualification and simplification).
    """

    def __init__(self, dialect: str):
        # Load the dialect first: this registers custom dialects (e.g. plpgsql) with sqlglot, which the super() call requires
        self.dialect_config = get_dialect_config(dialect)
        super().__init__(
            dialect=dialect, normalize=False
        )  # Set `normalize=False` to prevent an unnecessary second parse.
        self.kind_mapping: dict[q.QueryKind, dict] = {}
        self.kind_mapping_trie: dict = {}
        self.dialect_name: str = dialect
        # The catalog that user objects belong to, the schema that unqualified user objects are created in, and the schema holding system objects
        self.current_catalog: str = self.dialect_config.DEFAULT_CATALOG
        self.current_user_schema: str = self.dialect_config.DEFAULT_USER_SCHEMA
        self.current_system_schema: str = self.dialect_config.DEFAULT_SYSTEM_SCHEMA
        self.temporary_catalog: str = self.dialect_config.DEFAULT_TEMPORARY_CATALOG
        self.temporary_schema: str = self.dialect_config.DEFAULT_TEMPORARY_SCHEMA
        # The kind ('TABLE' or 'VIEW') of each system object, keyed by its (schema, name)
        self.system_objects: dict[tuple[str, str], str] = {}
        self.variables = Variables()
        # Nodes that have been added to the graph, indexed by class
        self._load_system_objects()

    def get_current_schema(self, statement: exp.Expr) -> str:
        """
        Get the schema an unqualified object is created in. Temporary objects live in the temporary schema, if there is one.
        """
        if self.temporary_schema and statement.find(exp.TemporaryProperty):
            return self.temporary_schema
        return self.current_user_schema

    def get_current_catalog(self, table: exp.Table) -> str:
        """
        Get the catalog an unqualified table is created in. Temporary tables (prefixed with '#') live in the temporary catalog, if there is one.
        """
        if self.temporary_catalog and table.name.startswith("#"):
            return self.temporary_catalog
        return self.current_catalog

    def add_query(self, query: q.Query, column_mapping: ColumnMapping | None = None) -> None:
        if isinstance(query, (q.CTASQuery | q.TableQuery | q.ViewQuery)):
            self._add_table_query(query=query, column_mapping=column_mapping)
        else:
            if self._is_duplicate_definition(query):
                return

            self._add_query(query=query, column_mapping=column_mapping, dialect=query.dialect)

    def _is_duplicate_definition(self, query: q.Query) -> bool:
        """
        Check whether a schema, sequence, type, function or procedure is already defined, raising unless
        'IF NOT EXISTS' or 'OR REPLACE' is used.
        """
        if query.kind not in (
            q.QueryKind.SCHEMA,
            q.QueryKind.SEQUENCE,
            q.QueryKind.TYPE,
            q.QueryKind.UDF,
            q.QueryKind.PROCEDURE,
        ):
            return False

        existing = self.try_lookup_query(kind=query.kind, obj=query.get_target_as_table())
        if existing is None:
            return False

        if query.kind in (q.QueryKind.UDF, q.QueryKind.PROCEDURE) and isinstance(
            query, (q.UserDefinedFunctionQuery, q.ProcedureQuery)
        ):
            if not any(_has_same_parameter_types(e, query) for e in existing):
                return False

        statement = query.statement
        if statement.args.get("replace"):
            return False

        if not statement.args.get("exists"):
            exception.raise_error(
                exception.MappingError,
                f"{query.kind.capitalize()} '{query.get_target_as_table().sql()}' already exists.",
            )

        return True

    def _check_column_types_exist(self, query: q.TableQuery) -> None:
        """
        Raise if a column uses a user-defined type that has not been defined.

        Example: `CREATE TABLE t (b missing_type)` raises a MappingError.
        """
        for column_def in query.get_column_defs():
            type_table = get_composite_table(column_def.args.get("kind"))
            if type_table is not None and type_table.name.lower() == "record":
                continue

            if type_table is not None and self.try_lookup_composite_query(type_table) is None:
                exception.raise_error(
                    exception.MappingError,
                    f"Could not find type '{type_table.sql()}'. Did you forget to define a 'CREATE TYPE' statement?",
                )

    def _add_table_query(
        self, query: q.CTASQuery | q.TableQuery | q.ViewQuery, column_mapping: ColumnMapping | None = None
    ) -> None:
        """
        Add a table, view or CTAS query to the mapping.
        """
        table = query.get_target_as_table()

        if isinstance(query, q.TableQuery):
            self._check_column_types_exist(query)

        if isinstance(query, (q.CTASQuery, q.TableQuery)):
            if self.try_lookup_query(kind=q.QueryKind.TABLE, obj=table) is not None:
                # A repeated 'CREATE TABLE' keeps the original definition; 'IF NOT EXISTS' prevents an error
                if not query.statement.args.get("exists"):
                    exception.raise_error(
                        exception.MappingError,
                        f"Table '{table.sql()}' already exists.",
                    )
                return

        elif isinstance(query, q.ViewQuery) and not query.statement.args.get("replace"):
            if self.try_lookup_query(kind=q.QueryKind.TABLE, obj=table) is not None:
                # A repeated 'CREATE VIEW' keeps the original definition; 'CREATE OR REPLACE VIEW' overwrites it
                exception.raise_error(
                    exception.MappingError,
                    f"View '{table.sql()}' already exists.",
                )
                return

        self._add_query(query=query, column_mapping=column_mapping, dialect=query.dialect, kind=q.QueryKind.TABLE)

    def _add_query(
        self,
        query: q.Query,
        column_mapping: ColumnMapping | None = None,
        dialect: DialectType = None,
        normalize: bool | None = None,
        match_depth: bool = False,
        kind: q.QueryKind | None = None,
    ) -> None:
        """
        Register or update a table. Updates are only performed if a new column mapping is provided.
        The added table must have the necessary number of qualifiers in its path to match the schema's nesting level.

        Args:
            kind: the expression's kind
            query: the query to store
            column_mapping: a column mapping that describes the structure of the table.
            dialect: the SQL dialect that will be used to parse `table` if it's a string.
            normalize: whether to normalize identifiers according to the dialect of interest.
            match_depth: whether to enforce that the table must match the schema's depth or not.
        """
        # Initialize the structures. These are required by sqlglot.
        if not kind:
            kind = query.kind

        if kind not in self.kind_mapping:
            self.kind_mapping[kind] = {}
            self.kind_mapping_trie[kind] = new_trie({})

        # Normalize the table parts (catalog.db.table.column)
        table = query.get_target_as_table()
        parts = list(self._normalize_table_parts(table, dialect=dialect, normalize=normalize))

        to_store: q.Query | t.Sequence[q.Query] = query
        if kind == q.QueryKind.UDF and isinstance(query, q.UserDefinedFunctionQuery):
            # Store the UDF with other UDFs of the same name
            udfs_with_same_name = self.try_lookup_query(kind=q.QueryKind.UDF, obj=table) or []
            to_store = [query] + udfs_with_same_name
        elif kind == q.QueryKind.PROCEDURE and isinstance(query, q.ProcedureQuery):
            # Store the procedure with other overloads of the same name, replacing an identical signature
            procedures_with_same_name = self.try_lookup_query(kind=q.QueryKind.PROCEDURE, obj=table) or []
            other_overloads = [p for p in procedures_with_same_name if not _has_same_parameter_types(p, query)]
            to_store = [query] + other_overloads

        # Store the object
        nested_set(self.kind_mapping[kind], tuple(reversed(parts)), to_store)
        new_trie([parts], self.kind_mapping_trie[kind])

        if kind in [q.QueryKind.TABLE, q.QueryKind.UDF] and column_mapping is not None:
            # Track the table's columns. UDFs are supported by sqlglot when qualifying columns
            # TODO: there is a bug here where multiple UDFs with the same name that have different return columns
            #  will have their column names overwritten (non-merged)
            self._add_columns_for_table(
                table=table,
                column_mapping=column_mapping,
                dialect=dialect,
                normalize=normalize,
                match_depth=match_depth,
            )
            if kind == q.QueryKind.TABLE:
                # Invisible columns are excluded from a bare star, but can still be referenced by name
                visible_columns = {col.name for col in query.get_column_defs(include_system=True)}
                nested_set(self.visible, tuple(reversed(parts)), visible_columns)

    def _add_columns_for_table(
        self,
        table: exp.Table,
        column_mapping: ColumnMapping | None = None,
        dialect: DialectType = None,
        normalize: bool | None = None,
        match_depth: bool = False,
    ) -> None:
        super().add_table(
            table=table,
            column_mapping=column_mapping,
            dialect=dialect,
            normalize=normalize,
            match_depth=match_depth,
        )

    def _load_system_objects(self) -> None:
        """
        Register every system table, view and schema, so that they can be resolved without reading from disk.
        """
        system_objects = get_system_objects(self.dialect_name)

        for schema in system_objects["schemas"]:
            create = parse_one(f"CREATE SCHEMA {schema}", dialect=self.dialect)
            if not isinstance(create, exp.Create):
                raise exception.MappingError(message=f"Could not create system schema: {schema}")

            self.add_query(
                q.SchemaQuery(statement=create, dialect=self.dialect_name, object_mapping=self, statement_index=0)
            )

        for qualified_name, obj in system_objects["objects"].items():
            schema, name = qualified_name.split(".")
            table = exp.table_(name, db=schema)
            self.system_objects[(schema, name)] = obj["kind"]
            self._add_columns_for_table(table=table, column_mapping=obj["columns"], dialect=self.dialect)

    def is_system_view(self, table: exp.Table) -> bool:
        return bool(table.db) and self.system_objects.get((table.db.lower(), table.name.lower())) == "VIEW"

    def _fallback_table_query(self, table: exp.Table) -> q.TableQuery | None:
        """
        Find a table that was not resolved by the object mapping, from the system objects or a metadata table.
        """
        if not table.db:
            return None

        if (table.db.lower(), table.name.lower()) in self.system_objects:
            return self._materialize_system_table(table)
        return self._materialize_metadata_table(table)

    def _materialize_system_table(self, table: exp.Table) -> q.TableQuery | None:
        """
        Register a system table or view from its columns in the column mapping.
        """
        columns = self.find_columns_for_table(table, raise_on_missing=False, ensure_data_types=True)
        if not columns:
            return None

        column_defs = [
            exp.ColumnDef(this=exp.to_identifier(name), kind=data_type) for name, data_type in columns.items()
        ]
        create = exp.Create(this=exp.Schema(this=table.copy(), expressions=column_defs), kind="TABLE")
        query = q.TableQuery(statement=create, dialect=self.dialect_name, object_mapping=self, statement_index=0)
        query.set_column_defs()
        self.add_query(query=query, column_mapping=query.get_column_names_with_types(include_system=True))
        query.refresh_source_and_target_info()
        return query

    def _materialize_metadata_table(self, table: exp.Table) -> q.TableQuery | None:
        """
        Creates and registers a metadata table (e.g. 'my_table$files'), only if its base table is an Iceberg table.
        """
        config = self.dialect_config
        field = config.get_metadata_field(table.name)
        if field is None:
            return None

        base_table = exp.table_(table=table.name[: -len(field)], db=table.db, catalog=table.catalog)
        base_query = self.try_lookup_table_query(base_table)
        if not (isinstance(base_query, (q.CTASQuery, q.TableQuery)) and base_query.table_format == TableFormat.ICEBERG):
            # Only Iceberg tables are supported
            return None

        schema = exp.Schema(this=table.copy(), expressions=config.get_metadata_field_column_defs(field))
        create = exp.Create(this=schema, kind="TABLE")
        query = q.TableQuery(
            statement=create, dialect=self.dialect_name, object_mapping=self, statement_index=0, metadata_field=field
        )
        query.set_column_defs()
        self.add_query(query=query, column_mapping=query.get_column_names_with_types(include_system=True))
        query.refresh_source_and_target_info()
        return query

    def column_names(
        self,
        table: exp.Table | str,
        only_visible: bool = False,
        dialect: DialectType = None,
        normalize: bool | None = None,
    ) -> list[str]:
        if isinstance(table, exp.Table):
            table = self._qualify_unqualified_table(table)
            self.try_lookup_table_query(table)
        return super().column_names(table, only_visible=only_visible, dialect=dialect, normalize=normalize)

    def _qualify_unqualified_table(self, table: exp.Table) -> exp.Table:
        """
        Qualify a table that has no schema with the first of the temporary and current user schemas that holds it,
        so a name that exists in several schemas is not ambiguous.

        Example: `users` with `public.users` and `app.users` while the current user schema is `app` -> `app.users`
        """
        if table.db or not isinstance(table.this, exp.Identifier):
            return table
        for schema in (self.temporary_schema, self.current_user_schema):
            if not schema:
                continue
            qualified = table.copy()
            qualified.set("db", exp.to_identifier(schema))
            if self.try_lookup_query(kind=q.QueryKind.TABLE, obj=qualified) is not None:
                return qualified
        return table

    def find_columns_for_table(
        self,
        table: exp.Table,
        raise_on_missing: bool = True,
        ensure_data_types: bool = False,
    ) -> t.Any | None:
        """
        A nicer name for the parent's function.
        """
        return super().find(
            table,
            raise_on_missing=raise_on_missing,
            ensure_data_types=ensure_data_types,
        )

    def get_column_types(self, table: exp.Table) -> dict[str, exp.DataType | None]:
        """
        Returns the declared type of each column of a table or view, in column order.
        The table's column definitions win; the mapping's known columns are used only if no table query exists.

        Example: `items` declared as `id INT, name TEXT` gives `{"id": INT, "name": TEXT}`.
        """
        query = self.try_lookup_table_query(table)
        if query is not None:
            return {column.name: column.kind for column in query.get_column_defs()}
        return self.find_columns_for_table(table, raise_on_missing=False, ensure_data_types=True) or {}

    def lookup_database_query(self, database: exp.Table) -> q.DatabaseQuery:
        return self._lookup_query(kind=q.QueryKind.DATABASE, obj=database)

    def lookup_prepare_query(self, table: exp.Table) -> q.PrepareQuery:
        return self._lookup_query(kind=q.QueryKind.PREPARE, obj=table)

    def lookup_procedure_query(self, table: exp.Table) -> list[q.ProcedureQuery]:
        # A procedure can be overloaded with different parameters, thus we return a list
        return self._lookup_query(kind=q.QueryKind.PROCEDURE, obj=table)

    def lookup_schema_query(self, schema: exp.Table) -> q.SchemaQuery:
        return self._lookup_query(kind=q.QueryKind.SCHEMA, obj=schema)

    def lookup_sequence_query(self, table: exp.Table) -> q.SequenceQuery:
        return self._lookup_query(kind=q.QueryKind.SEQUENCE, obj=table)

    def lookup_stage_query(self, table: exp.Table) -> q.StageQuery:
        return self._lookup_query(kind=q.QueryKind.STAGE, obj=table)

    def lookup_table_query(self, table: exp.Table) -> q.CTASQuery | q.TableQuery | q.ViewQuery:
        """
        Look up a table's query, then fall back to the metadata tables, then fail.
        """
        query = self.try_lookup_table_query(table)
        if query is None:
            # Raises the missing-object error
            return self._lookup_query(kind=q.QueryKind.TABLE, obj=table)
        return query

    def try_lookup_table_query(self, table: exp.Table) -> q.CTASQuery | q.TableQuery | q.ViewQuery | None:
        """
        Looks up a table, view or CTAS query, falling back to system and metadata tables. Returns None if missing.

        Example: `public.users` gives its `CREATE TABLE` query, or None if it was never defined.
        """
        query = self.try_lookup_query(kind=q.QueryKind.TABLE, obj=table)
        if query is None:
            query = self._fallback_table_query(table)
        return query

    def lookup_trigger_query(self, table: exp.Table) -> q.TriggerQuery:
        return self._lookup_query(kind=q.QueryKind.TRIGGER, obj=table)

    def lookup_type_query(self, table: exp.Table) -> q.TypeQuery:
        return self._lookup_query(kind=q.QueryKind.TYPE, obj=table)

    def try_lookup_composite_query(
        self, table: exp.Table
    ) -> q.CTASQuery | q.TableQuery | q.ViewQuery | q.TypeQuery | None:
        """
        Looks up the query defining a composite, preferring a type over a table of the same name.
        Returns None if neither exists.

        Example: `pair` gives the `CREATE TYPE pair` query, or else the `CREATE TABLE pair` query.
        """
        return self.try_lookup_query(kind=q.QueryKind.TYPE, obj=table) or self.try_lookup_table_query(table)

    def lookup_udf_query(self, table: exp.Table) -> list[q.UserDefinedFunctionQuery]:
        # A UDF can have multiple names but different types, thus we return a list
        return self._lookup_query(kind=q.QueryKind.UDF, obj=table)

    def _lookup_query(self, kind: q.QueryKind, obj: exp.Table) -> t.Any:
        """
        Returns the q.Query for a given object kind and exp.Table. Raises if the object is missing.

        This is different from the MappingSchema's find(), which returns the column mappings.

        Example: kind="table", obj=`public.users` gives its `CREATE TABLE` query, or raises a MappingError.
        """
        result = self.try_lookup_query(kind=kind, obj=obj)
        if result is None:
            if kind == q.QueryKind.PREPARE:
                knd = "PREPARE"
            else:
                knd = "CREATE " + {q.QueryKind.UDF: "FUNCTION"}.get(kind, kind).upper()

            raise exception.MappingError(
                f"Could not find {kind} '{obj.this}'. Did you forget to define a '{knd}' statement?"
            )
        return result

    def try_lookup_query(self, kind: q.QueryKind, obj: exp.Table) -> t.Any | None:
        """
        Returns the q.Query for a given object kind and exp.Table, or None if the object is missing. Never raises.

        Example: kind="table", obj=`public.users` gives its `CREATE TABLE` query, or None.
        """
        if kind not in self.kind_mapping:
            return None

        parts = self.table_parts(obj)[0 : len(self.supported_table_args)]
        resolved_parts = self._find_in_trie(parts, self.kind_mapping_trie[kind], False)

        if resolved_parts is None:
            return None

        result = self.nested_get(resolved_parts, self.kind_mapping[kind], raise_on_missing=False)
        if not result:
            return None
        elif isinstance(result, dict):
            # The mapping object has varying depth if some objects use a catalog and others don't
            return result.get(obj.name)
        else:
            # Must be a q.Query
            return result

    # Override sqlglot's property. It seems to be buggy when using different dict sizes (catalog, schema, etc)
    @property
    def supported_table_args(self) -> tuple[str, ...]:
        return exp.TABLE_PARTS

    def get_table_or_stage(
        self, table: exp.Table | exp.Var, raise_on_missing: bool = True
    ) -> q.CTASQuery | q.TableQuery | q.ViewQuery | q.StageQuery | None:
        """
        Get the 'CREATE' query for a table or stage.
        """
        table_expr = table
        if isinstance(table_expr, exp.Var):
            table_expr = exp.Table(this=table)

        child_object_query: q.CTASQuery | q.TableQuery | q.ViewQuery | q.StageQuery | None
        if str(table_expr).startswith("@"):
            child_object_query = self.try_lookup_query(kind=q.QueryKind.STAGE, obj=table_expr)
        else:
            child_object_query = (
                self.lookup_table_query(table=table_expr)
                if raise_on_missing
                else self.try_lookup_table_query(table_expr)
            )

        if not child_object_query and raise_on_missing:
            raise exception.MappingError(message=f"Unknown table: {str(table_expr)}")

        return child_object_query

    def lookup_udf_call(
        self,
        node: exp.Expr,
        raise_on_missing: bool = True,
        strict: bool = False,
    ) -> q.UserDefinedFunctionQuery | None:
        """
        Looks up the UDF definition for a single exp.Anonymous node.
        Returns the matched UDF definition, or None if the node is not a call or no UDF with that name exists.
        If UDFs with that name exist but none matches the arguments, raises unless `raise_on_missing` is False.

        Example: `make_pair(1, 2)` gives the UDF `make_pair(INT, INT)`, while `make_pair('a')` raises or gives None.
        """
        if not isinstance(node, exp.Anonymous):
            return None

        function_schema, function_name = expression.get_udf_name(node)
        udf_object = exp.table_(table=function_name, db=function_schema)
        candidates = self.try_lookup_query(kind=q.QueryKind.UDF, obj=udf_object)
        if not candidates:
            return None

        udf = resolve_overloaded_function(node, candidates, strict)
        if udf is None and raise_on_missing:
            raise exception.MappingError(f"No matching function signatures found for args: {node.expressions}")
        return udf

    def lookup_procedure_call(self, node: q.CallQuery, args: list[exp.Expr] | None = None) -> q.ProcedureQuery | None:
        """
        Looks up the procedure definition for a CALL statement.
        Returns the matched procedure definition, or None if no procedure with that name exists.
        """
        procedure_table = exp.table_(table=node.procedure, db=node.schema)
        candidates = self.try_lookup_query(kind=q.QueryKind.PROCEDURE, obj=procedure_table)
        if not candidates:
            return None

        # TODO: remove this
        # Annotate copies so the call's own expressions are left untouched
        call_args = [arg.copy() for arg in (args if args is not None else node.args)]
        for arg in call_args:
            annotate_types(get_call_argument_value(arg), dialect=self.dialect, schema=self)

        return resolve_overloaded_procedure(call_args, candidates)
