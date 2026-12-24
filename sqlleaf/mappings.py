from __future__ import annotations

import logging
import typing as t
from dataclasses import dataclass, field

from sqlglot import MappingSchema, exp, parse_one
from sqlglot.dialects.dialect import DialectType
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.schema import nested_set
from sqlglot.trie import new_trie

from sqlleaf import exception
from sqlleaf.util import expression
from sqlleaf.dialects.config import get_dialect_config
from sqlleaf.dialects.loader import get_system_objects
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import *
from sqlleaf.typing import TableFormat

ColumnMapping = dict | str | list

logger = logging.getLogger("sqlleaf")


@dataclass
class ParamBinding:
    """One parameter's binding for the lifetime of a single CALL."""

    value: exp.Expr
    mode: t.Literal["IN", "OUT", "INOUT"]
    arg_name: str | None = None

    @property
    def is_input(self) -> bool:
        return self.mode in ("IN", "INOUT")

    @property
    def is_output(self) -> bool:
        return self.mode in ("OUT", "INOUT")


@dataclass
class VariableScope:
    """Holds variables related to one CALL statement.

    The two are separated because they have different lifetimes:
    - blocks are created and destroyed along with a BEGIN block
    - bindings are kept across all blocks at its level and below
    """

    # A stack of DECLARE/BEGIN blocks. Holds variable names mapped to their current values.
    blocks: list[dict[str, exp.Expr]] = field(default_factory=lambda: [{}])
    # Parameters passed to a CALL(). Holds parameter names mapped to their bound values. Used for OUT/INOUT write-back
    bindings: dict[str, ParamBinding] = field(default_factory=dict)


class Variables:
    """
    Tracks the state of every variable currently available to SQL statements.
    """

    def __init__(self) -> None:
        # An initial scope exists for the top-level statements
        self.scopes: list[VariableScope] = [VariableScope()]

    @property
    def _active_blocks(self) -> list[dict[str, exp.Expr]]:
        return self.scopes[-1].blocks

    @property
    def _active_bindings(self) -> dict[str, ParamBinding]:
        return self.scopes[-1].bindings

    def push_block(self) -> None:
        """Enter a new DECLARE/BEGIN block."""
        self._active_blocks.append({})

    def pop_block(self) -> None:
        """Leave the current DECLARE/BEGIN block."""
        if self._active_blocks:
            self._active_blocks.pop()

    def push_scope(self, bindings: dict[str, ParamBinding]) -> None:
        """Enter a CALL boundary."""
        self.scopes.append(VariableScope(bindings=bindings))

    def pop_scope(self, write_back: bool = True) -> None:
        """Leave the current CALL boundary, optionally writing OUT/INOUT values back to the caller."""
        if len(self.scopes) == 1:
            raise exception.MappingError("Cannot pop the base variable scope")
        scope = self.scopes.pop()
        if write_back:
            for binding in scope.bindings.values():
                if binding.is_output and binding.arg_name is not None:
                    self.set_variable(binding.arg_name, binding.value)

    def declare_variable(self, name: str, value: exp.Expr | None = None) -> None:
        """Declare a variable in the current (innermost) block."""
        val = value if value is not None else exp.Null()
        self._active_blocks[-1][name] = val
        logger.debug(f"Declared variable: {name} := {val}")

    def set_variable(self, name: str, value: exp.Expr, declare: bool = False) -> None:
        """
        Assign a variable in the nearest block where it was declared.
        """
        for block in reversed(self._active_blocks):
            if name in block:
                block[name] = value
                logger.debug(f"Set variable value: {name} := {value}")
                return

        binding = self._active_bindings.get(name)
        if binding is not None:
            binding.value = value
            return

        if declare:
            self.declare_variable(name, value)
            return

        raise exception.MappingError(f'"{name}" is not a known variable')

    def get_variable(self, name: str, raise_on_missing: bool = True) -> exp.Expr | None:
        """Resolve a variable by searching from innermost block outward, then the call's bindings."""
        for block in reversed(self._active_blocks):
            if name in block:
                return block[name]
        binding = self._active_bindings.get(name)
        if binding is not None:
            return binding.value
        if raise_on_missing:
            raise exception.MappingError(f"Could not find value for variable: {name}")
        return None

    def get_variables(self) -> dict[str, exp.Expr]:
        """Get all variables currently visible."""
        return self.get_scope()

    def get_variables_for(self, expressions: list[exp.Expr]) -> list[exp.Expr]:
        """
        Given a list of expressions as keys, fetch their values from the variable scope if they exist.

        Example:
            expressions = [ Literal[42], Column[name] ]
            variable scope = { Column[name] -> Literal['john'] }
            ->
            [ Literal['john'] ]
        """
        resolved = []
        for expr in expressions:
            if isinstance(expr, exp.Column) and not expr.table:
                variable = self.get_variable(expr.name, raise_on_missing=False)
                if variable is not None:
                    resolved.append(variable.copy())
                    continue
            resolved.append(expr)
        return resolved

    def get_scope(self) -> dict[str, exp.Expr]:
        """Return the current block dict (innermost)."""
        return self._active_blocks[-1]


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
        self.kind_mapping: dict[str, dict] = {}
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

    def add_query(self, query: Query, column_mapping: ColumnMapping | None = None) -> None:
        if isinstance(query, (TableQuery, ViewQuery, CTASQuery)):
            self._add_table_query(query=query, column_mapping=column_mapping)
        else:
            self._add_query(query=query, column_mapping=column_mapping, dialect=query.dialect)

    def _add_table_query(
        self, query: TableQuery | ViewQuery | CTASQuery, column_mapping: ColumnMapping | None = None
    ) -> None:
        if isinstance(query, TableQuery):
            table = query.get_target_as_table()
            if self._lookup_query(kind="table", obj=table, raise_on_missing=False) is not None:
                # A repeated 'CREATE TABLE' keeps the original definition; 'IF NOT EXISTS' prevents an error
                if not query.statement.args.get("exists"):
                    exception.raise_error(
                        exception.MappingError,
                        f"Table '{table.sql()}' already exists.",
                    )
                return
        elif isinstance(query, ViewQuery) and not query.statement.args.get("replace"):
            table = query.get_target_as_table()
            if self._lookup_query(kind="table", obj=table, raise_on_missing=False) is not None:
                # A repeated 'CREATE VIEW' keeps the original definition; 'CREATE OR REPLACE VIEW' overwrites it
                exception.raise_error(
                    exception.MappingError,
                    f"View '{table.sql()}' already exists.",
                )
                return

        self._add_query(query=query, column_mapping=column_mapping, dialect=query.dialect, kind="table")

    def _add_query(
        self,
        query: Query,
        column_mapping: ColumnMapping | None = None,
        dialect: DialectType = None,
        normalize: bool | None = None,
        match_depth: bool = False,
        kind: str = "",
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

        to_store: Query | t.Sequence[Query] = query
        if kind == "udf" and isinstance(query, UserDefinedFunctionQuery):
            # Store the UDF with other UDFs of the same name
            udfs_with_same_name = self.lookup_udf_query(table, raise_on_missing=False) or []
            to_store = [query] + udfs_with_same_name
        elif kind == "procedure" and isinstance(query, ProcedureQuery):
            # Store the procedure with other overloads of the same name, replacing an identical signature
            procedures_with_same_name = self.lookup_procedure_query(table, raise_on_missing=False) or []
            other_overloads = [p for p in procedures_with_same_name if not _has_same_parameter_types(p, query)]
            to_store = [query] + other_overloads

        # Store the object
        nested_set(self.kind_mapping[kind], tuple(reversed(parts)), to_store)
        new_trie([parts], self.kind_mapping_trie[kind])

        if kind in ["table", "udf"] and column_mapping is not None:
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
            if kind == "table":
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
            self.add_query(SchemaQuery(statement=create, dialect=self.dialect, object_mapping=self, statement_index=0))

        for qualified_name, obj in system_objects["objects"].items():
            schema, name = qualified_name.split(".")
            table = exp.table_(name, db=schema)
            self.system_objects[(schema, name)] = obj["kind"]
            self._add_columns_for_table(table=table, column_mapping=obj["columns"], dialect=self.dialect)

    def is_system_view(self, table: exp.Table) -> bool:
        return bool(table.db) and self.system_objects.get((table.db.lower(), table.name.lower())) == "VIEW"

    def _fallback_table_query(self, table: exp.Table) -> TableQuery | None:
        """
        Find a table that was not resolved by the object mapping, from the system objects or a metadata table.
        """
        if not table.db:
            return None

        if (table.db.lower(), table.name.lower()) in self.system_objects:
            return self._materialize_system_table(table)
        return self._materialize_metadata_table(table)

    def _materialize_system_table(self, table: exp.Table) -> TableQuery | None:
        """
        Register a system table or view from its columns in the column mapping.
        """
        columns = self.find_columns_for_table(table, raise_on_missing=False, ensure_data_types=True)
        if not columns:
            return None

        column_defs = [exp.ColumnDef(this=exp.to_identifier(name), kind=data_type) for name, data_type in columns.items()]
        create = exp.Create(this=exp.Schema(this=table.copy(), expressions=column_defs), kind="TABLE")
        query = TableQuery(statement=create, dialect=self.dialect, object_mapping=self, statement_index=0)
        query.set_column_defs()
        self.add_query(query=query, column_mapping=query.get_column_names_with_types(include_system=True))
        query.refresh_source_and_target_info()
        return query

    def _materialize_metadata_table(self, table: exp.Table) -> TableQuery | None:
        """
        Creates and registers a metadata table (e.g. 'my_table$files'), only if its base table is an Iceberg table.
        """
        config = self.dialect_config
        field = config.get_metadata_field(table.name)
        if field is None:
            return None

        base_table = exp.table_(table=table.name[: -len(field)], db=table.db, catalog=table.catalog)
        base_query = self.lookup_table_query(base_table, raise_on_missing=False)
        if not base_query or base_query.table_format != TableFormat.ICEBERG:
            return None

        schema = exp.Schema(this=table.copy(), expressions=config.get_metadata_field_column_defs(field))
        create = exp.Create(this=schema, kind="TABLE")
        query = TableQuery(
            statement=create, dialect=self.dialect, object_mapping=self, statement_index=0, metadata_field=field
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
            self.lookup_table_query(table, raise_on_missing=False)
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
            if self._lookup_query(kind="table", obj=qualified, raise_on_missing=False) is not None:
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

    def lookup_database_query(self, database: exp.Table, raise_on_missing: bool = True) -> DatabaseQuery | None:
        return self._lookup_query(kind="database", obj=database, raise_on_missing=raise_on_missing)

    def lookup_prepare_query(self, table: exp.Table, raise_on_missing: bool = True) -> PrepareQuery | None:
        return self._lookup_query(kind="prepare", obj=table, raise_on_missing=raise_on_missing)

    def lookup_procedure_query(self, table: exp.Table, raise_on_missing: bool = True) -> list[ProcedureQuery] | None:
        # A procedure can be overloaded with different parameters, thus we return a list
        return self._lookup_query(kind="procedure", obj=table, raise_on_missing=raise_on_missing)

    def lookup_schema_query(self, schema: exp.Table, raise_on_missing: bool = True) -> SchemaQuery | None:
        return self._lookup_query(kind="schema", obj=schema, raise_on_missing=raise_on_missing)

    def lookup_sequence_query(self, table: exp.Table, raise_on_missing: bool = True) -> SequenceQuery | None:
        return self._lookup_query(kind="sequence", obj=table, raise_on_missing=raise_on_missing)

    def lookup_stage_query(self, table: exp.Table, raise_on_missing: bool = True) -> StageQuery | None:
        return self._lookup_query(kind="stage", obj=table, raise_on_missing=raise_on_missing)

    def lookup_table_query(self, table: exp.Table, raise_on_missing: bool = True) -> TableQuery | None:
        query = self._lookup_query(kind="table", obj=table, raise_on_missing=False)
        if query is None:
            query = self._fallback_table_query(table)
        if query is None:
            return self._lookup_query(kind="table", obj=table, raise_on_missing=raise_on_missing)
        return query

    def lookup_trigger_query(self, table: exp.Table, raise_on_missing: bool = True) -> TriggerQuery | None:
        return self._lookup_query(kind="trigger", obj=table, raise_on_missing=raise_on_missing)

    def lookup_type_query(self, table: exp.Table, raise_on_missing: bool = True) -> TypeQuery | None:
        return self._lookup_query(kind="type", obj=table, raise_on_missing=raise_on_missing)

    def lookup_udf_query(
        self, table: exp.Table, raise_on_missing: bool = True
    ) -> list[UserDefinedFunctionQuery] | None:
        # A UDF can have multiple names but different types, thus we return a list
        return self._lookup_query(kind="udf", obj=table, raise_on_missing=raise_on_missing)

    def _lookup_query(
        self,
        kind: str,
        obj: exp.Table,
        raise_on_missing: bool,
    ) -> t.Any | None:
        """
        Returns the Query for a given object kind and exp.Table.

        This is different from the MappingSchema's find(), which returns the column mappings.
        This returns an exp.Table.

        Args:
            kind: the expression's kind
            obj: the target object.
            raise_on_missing: whether to raise in case the schema is not found.

        Returns:
            The schema of the target object.
        """
        if kind not in self.kind_mapping:
            if raise_on_missing:
                if kind == "prepare":
                    knd = "PREPARE"
                else:
                    knd = "CREATE " + {"udf": "FUNCTION"}.get(kind, kind).upper()

                raise exception.raise_error(
                    exception.MappingError,
                    f"Could not find {kind} '{obj.this}'. Did you forget to define a '{knd}' statement?",
                )
            return None

        parts = self.table_parts(obj)[0 : len(self.supported_table_args)]
        resolved_parts = self._find_in_trie(parts, self.kind_mapping_trie[kind], raise_on_missing)

        if resolved_parts is None:
            return None

        result = self.nested_get(resolved_parts, self.kind_mapping[kind], raise_on_missing=raise_on_missing)
        if not result:
            return None
        elif isinstance(result, dict):
            # The mapping object has varying depth if some objects use a catalog and others don't
            if obj.name in result:
                return result[obj.name]
            else:
                return None
        else:
            # Must be a Query
            return result

    # Override sqlglot's property. It seems to be buggy when using different dict sizes (catalog, schema, etc)
    @property
    def supported_table_args(self) -> tuple[str, ...]:
        return exp.TABLE_PARTS

    def get_table_or_stage(
        self, table: exp.Table | exp.Var, raise_on_missing: bool = True
    ) -> TableQuery | StageQuery | None:
        """
        Get the 'CREATE' query for a table or stage.
        """
        table_expr = table
        if isinstance(table_expr, exp.Var):
            table_expr = exp.Table(this=table)

        if str(table_expr).startswith("@"):
            child_object_query = self.lookup_stage_query(table=table_expr, raise_on_missing=False)
        else:
            child_object_query = self.lookup_table_query(table=table_expr, raise_on_missing=raise_on_missing)

        if not child_object_query and raise_on_missing:
            raise exception.MappingError(message=f"Unknown table: {str(table_expr)}")

        return child_object_query

    def lookup_udf_call(
        self,
        node: exp.Anonymous,
    ) -> UserDefinedFunctionQuery | None:
        """
        Looks up the UDF definition for a single exp.Anonymous node.
        Returns the matched UDF definition, or None if not found.
        """
        function_schema, function_name = expression.get_udf_name(node)
        udf_object = exp.table_(table=function_name, db=function_schema)
        candidates = self.lookup_udf_query(table=udf_object, raise_on_missing=False)
        if not candidates:
            return None

        return resolve_overloaded_function(node, candidates)

    def lookup_procedure_call(self, node: CallQuery, args: list[exp.Expr] | None = None) -> ProcedureQuery | None:
        """
        Looks up the procedure definition for a CALL statement.
        Returns the matched procedure definition, or None if no procedure with that name exists.
        """
        procedure_table = exp.table_(table=node.procedure, db=node.schema)
        candidates = self.lookup_procedure_query(table=procedure_table, raise_on_missing=False)
        if not candidates:
            return None

        # Annotate copies so the call's own expressions are left untouched
        call_args = [arg.copy() for arg in (args if args is not None else node.args)]
        for arg in call_args:
            annotate_types(_get_call_arg_value(arg), dialect=self.dialect, schema=self)

        return resolve_overloaded_procedure(call_args, candidates)

    def match_callable_arguments_wrapper(self, args: list[exp.Expr], params: list[FunctionParam]) -> bool:
        """
        A wrapper to a function to avoid circular imports.
        """
        return match_callable_arguments(args, params)


def resolve_overloaded_function(
    node: exp.Anonymous, candidates: list[UserDefinedFunctionQuery]
) -> UserDefinedFunctionQuery | None:
    """
    Resolves the best function candidate for an overloaded function call.
    Applies some precedence rules (e.g., type matching, or non-variadic > variadic) but many are currently
    excluded due to the complexity of the rules.
    """
    if len(candidates) == 1:
        return candidates[0]

    # Function overloading: find the best match based on arguments
    args = node.expressions
    matches = match_overloads(args, candidates, lambda a, c: match_callable_arguments(a, c.parameters), "function")

    if len(matches) == 1:
        return matches[0]

    # Preference rule: non-variadic is preferred over variadic
    non_variadic_matches = [m for m in matches if not any(p.is_variadic for p in m.parameters)]
    if non_variadic_matches:
        # Prefer more specific non-variadic matches over polymorphic ones
        specific_matches = [
            m
            for m in non_variadic_matches
            if not any(str(p.type).lower() in ("anyelement", "anyarray") for p in m.parameters)
        ]
        if specific_matches:
            return specific_matches[0]

        # If we only have polymorphic matches, prefer anyarray for array arguments
        if all(arg.type and arg.type.is_type(exp.DataType.Type.ARRAY) for arg in args):
            anyarray_matches = [
                m for m in non_variadic_matches if any(str(p.type).lower() == "anyarray" for p in m.parameters)
            ]
            if anyarray_matches:
                return anyarray_matches[0]

        return non_variadic_matches[0]

    return matches[0]


def _has_same_parameter_types(left: ProcedureQuery, right: ProcedureQuery) -> bool:
    """
    Compare the parameter types of two procedures.
    """
    return [str(p.type) for p in left.parameters] == [str(p.type) for p in right.parameters]


def match_overloads[Q: ProcedureQuery | UserDefinedFunctionQuery](
    args: list[exp.Expr],
    candidates: list[Q],
    matcher: t.Callable[[list[exp.Expr], Q], bool],
    kind: str,
) -> list[Q]:
    """
    Returns the candidates whose signature matches the arguments.
    Raises if no candidate matches.
    """
    matches = [candidate for candidate in candidates if matcher(args, candidate)]
    if not matches:
        raise exception.MappingError(f"No matching {kind} signatures found for args: {args}")

    return matches


def resolve_overloaded_procedure(args: list[exp.Expr], candidates: list[ProcedureQuery]) -> ProcedureQuery:
    """
    Resolves the procedure overload that the CALL arguments bind to.
    Raises if no overload matches.

    Example:
        args = [annotate_types(exp.Literal.number(42))]  # type INT
        candidates = [p_text_proc, p_int_proc]
        # p_text_proc: ProcedureQuery for process_order(a TEXT)
        # p_int_proc:  ProcedureQuery for process_order(a INT)
        resolve_overloaded_procedure(args, candidates)
        -> p_int_proc  # process_order(a INT), even though the TEXT candidate is listed first
    """
    matches = match_overloads(args, candidates, lambda a, c: match_callable_arguments(a, c.parameters), "procedure")
    if len(matches) > 1 and any(_has_unknown_type(_get_call_arg_value(arg)) for arg in args):
        raise exception.MappingError(f"Ambiguous procedure signatures for args with unknown types: {args}")
    return matches[0]


def _has_unknown_type(value: exp.Expr) -> bool:
    """
    Whether an argument's type could not be inferred. NULL matches any type, so it is not unknown.

    Example:
        _has_unknown_type(exp.column("c", "t"))  # un-annotated column
        -> True
    """
    if isinstance(value, exp.Null):
        return False
    return not value.type or value.type.is_type(exp.DataType.Type.UNKNOWN)


def _get_call_arg_value(arg: exp.Expr) -> exp.Expr:
    """Returns the value of a CALL argument, unwrapping named notation (`name => value`)."""
    if isinstance(arg, exp.Kwarg):
        return arg.expression
    if isinstance(arg, exp.PropertyEQ):
        return arg.right
    return arg


def match_callable_arguments(args: list[exp.Expr], params: list[FunctionParam]) -> bool:
    """
    Checks if the call arguments bind to the parameters of a UDF or procedure.
    Positional arguments bind in order, named arguments bind by name, and any unbound parameter must have a default.
    A trailing variadic parameter absorbs the remaining positional arguments.
    Bound input parameters are type-checked, while OUT parameters and NULL arguments match any type.
    """
    # Split positional arguments from named ones (`name => value`)
    positional = [arg for arg in args if not isinstance(arg, (exp.Kwarg, exp.PropertyEQ))]
    named = [arg for arg in args if isinstance(arg, (exp.Kwarg, exp.PropertyEQ))]

    # Parameters that take exactly one positional argument, excluding a trailing variadic one
    has_variadic = bool(params) and params[-1].is_variadic
    fixed_count = len(params) - 1 if has_variadic else len(params)
    # Positional arguments beyond the fixed parameters are absorbed by the variadic parameter
    absorbed = [_get_call_arg_value(arg) for arg in positional[fixed_count:]]
    if absorbed and not has_variadic:
        return False

    # Bind positional arguments in order and track which parameter indexes are already taken
    bound = {i: _get_call_arg_value(arg) for i, arg in enumerate(positional[:fixed_count])}
    taken = set(bound)
    if absorbed:
        taken.add(fixed_count)

    # Bind named arguments by parameter name; unknown or already-bound names fail the match
    for arg in named:
        arg_key = arg.this if isinstance(arg, exp.Kwarg) else arg.left
        index = next((i for i, p in enumerate(params) if p.name.lower() == arg_key.name.lower()), None)
        if index is None or index in taken:
            return False
        taken.add(index)
        bound[index] = _get_call_arg_value(arg)

    # Validate each parameter against its binding
    for i, param in enumerate(params):
        # Variadic slot: type-check all absorbed arguments together
        if absorbed and i == fixed_count:
            if not _match_variadic_arguments(absorbed, param.type):
                return False

        # Unbound parameter is only valid if it has a default (or is variadic)
        elif i not in bound:
            if param.default is None and not param.is_variadic:
                return False

        # Type-check bound input parameters; NULL arguments match any type
        elif param.is_input and not isinstance(bound[i], exp.Null):
            # Unqualified column in an OUT parameter is a placeholder and is not type-checked
            if param.is_output and isinstance(bound[i], exp.Column) and not bound[i].table:
                continue

            if not _match_argument(bound[i], param.type):
                return False

    return True


def _match_argument(value: exp.Expr, target_type: exp.DataType) -> bool:
    # Mirror match_type's VARCHAR -> TEXT normalization, which is only applied to the argument side
    if target_type.is_type(exp.DataType.Type.VARCHAR):
        target_type = exp.DataType.build("TEXT")
    return match_type(value, target_type)


def _match_variadic_arguments(values: list[exp.Expr], array_type: exp.DataType) -> bool:
    """
    Checks the arguments absorbed by a variadic parameter. A single array argument (`VARIADIC arr`) is matched
    against the whole array type, otherwise each argument is matched against the array's element type.

    Example:
        # Each INT value matches the element type of INT[]
        values = [annotate_types(exp.Literal.number(1)), annotate_types(exp.Literal.number(2))]
        _match_variadic_arguments(values, exp.DataType.build("INT[]"))
        -> True
        # A string (VARCHAR) does not match INT
        values_fail = [annotate_types(exp.Literal.string("a"))]
        _match_variadic_arguments(values_fail, exp.DataType.build("INT[]"))
        -> False
    """
    if len(values) == 1 and values[0].type and values[0].type.is_type(exp.DataType.Type.ARRAY):
        return _match_argument(values[0], array_type)

    element_type = array_type.expressions[0] if array_type.is_type(exp.DataType.Type.ARRAY) else array_type
    return all(isinstance(value, exp.Null) or _match_argument(value, element_type) for value in values)


def match_type(arg: exp.Expr, target_type: exp.DataType) -> bool:
    """Matches an argument expression to a target data type."""
    arg_type = arg.type
    if not arg_type or arg_type.is_type(exp.DataType.Type.UNKNOWN):
        # An unknown argument type can match any parameter; resolve_overloaded_procedure rejects the ambiguity
        return True

    if arg_type.this == exp.DataType.Type.VARCHAR:
        arg_type = exp.DataType.build("TEXT")

    target_type_name = target_type.sql().lower()

    if target_type_name == "anyelement":
        return True
    if target_type_name == "anyarray":
        return arg_type.is_type(exp.DataType.Type.ARRAY)

    # If target is DECIMAL but arg is TEXT, they don't match
    if target_type.is_type(exp.DataType.Type.DECIMAL) and arg_type.is_type(exp.DataType.Type.TEXT):
        return False

    # Handle numeric type matching - Postgres allows implicit cast from literal to numeric
    if target_type.is_type(exp.DataType.Type.DECIMAL):
        if arg_type.is_type(exp.DataType.Type.DOUBLE, exp.DataType.Type.FLOAT, exp.DataType.Type.DECIMAL):
            return True
        # Literals often come as DOUBLE but should match NUMERIC
        if isinstance(arg, (exp.Literal, exp.Cast)):
            return True

    # A composite's kind may be stored as a str or an Identifier, so compare the names rather than the nodes
    if arg_type.this == exp.DType.USERDEFINED and target_type.this == exp.DType.USERDEFINED:
        return arg_type.sql().lower() == target_type.sql().lower()
    return exp.DataType.is_type(arg_type, target_type)


def set_variables_in_scope(query: Query) -> None:
    """
    Set variables for this scope in the variable stack (VS).
    """
    if isinstance(query, AssignmentQuery):
        # `my_var := 42`
        name = query.get_key()
        value = query.get_value()
        if query.is_declaration:
            query.object_mapping.variables.declare_variable(name=name, value=value)
        else:
            query.object_mapping.variables.set_variable(name=name, value=value)

    elif isinstance(query, SelectQuery):
        original_stmt = query.holder.original.statement
        original_parent = original_stmt.parent

        if isinstance(original_parent, pgexp.PGForIn) and original_parent.args["query"] == original_stmt:
            # `FOR .. IN SELECT ..`
            name = original_parent.this.name
            value = query.statement
            query.object_mapping.variables.set_variable(name=name, value=value)

        elif isinstance(original_parent, pgexp.PGOpen) and original_parent.args.get("expression") == original_stmt:
            # `OPEN .. FOR SELECT ..`
            name = original_parent.this.name
            value = query.statement
            query.object_mapping.variables.set_variable(name=name, value=value)

    elif isinstance(query, SelectIntoQuery):
        # `SELECT expr INTO @var`
        original_stmt = query.holder.original.statement
        name = original_stmt.args["into"].this.this.this.name
        value = query.statement.expressions[0].unalias()
        query.object_mapping.variables.set_variable(name=name, value=value, declare=True)

    elif isinstance(query, FetchQuery):
        # FETCH <source> INTO <target>;
        # Look up the value for the key and write it to the new key.
        # TODO: should we just substitute the query as the variable?
        var_key: exp.Identifier = query.statement.this
        var_val = query.object_mapping.variables.get_variable(name=var_key.name)
        targets = query.statement.args["expressions"]

        if len(targets) == 1:
            query.object_mapping.variables.set_variable(name=targets[0].name, value=var_val)
        else:
            source_columns = var_val.selects if isinstance(var_val, exp.Query) else []
            for i, target in enumerate(targets):
                if i < len(source_columns):
                    value = exp.Dot(
                        this=var_val.subquery(),
                        expression=exp.to_identifier(source_columns[i].alias_or_name),
                    )
                else:
                    value = var_val
                query.object_mapping.variables.set_variable(name=target.name, value=value)

    elif isinstance(query, OpenQuery):
        query.object_mapping.variables.set_variable(name=query.target().name, value=query.source())
