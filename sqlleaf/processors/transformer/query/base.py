import logging

import sqlglot
from sqlglot import exp
from sqlglot.optimizer import RULES, optimize, qualify
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.merge_subqueries import merge_derived_tables

from sqlleaf import exception, util
from sqlleaf.dialects.base import DialectConfig
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models.query import Query, ViewQuery
from sqlleaf.processors.transformer.expressions import (
    add_parens_for_composite_field_access,
    normalize_values,
    rewrite_functional_notation_columns,
    rewrite_values_statement,
    simplify_operators,
    simplify_row,
)
from sqlleaf.typing import E, SqlObjectType

logger = logging.getLogger("sqlleaf")

EXCLUDE_OPTIMIZER_RULES = [
    "eliminate_ctes",  # Preserve CTEs
    "merge_subqueries",  # Preserve CTEs
    "qualify",  # We qualify when we need to
    "quote_identifiers",  # Preserve identifiers
    "eliminate_subqueries",  # Preserve subqueries
    "optimize_joins",  # Preserve join types (e.g. CROSS APPLY is not a CROSS JOIN)
]
LOG_TRANSFORMATIONS = True
SEQUENCE_FUNCTIONS = ["nextval", "currval", "setval"]


class BaseQueryTransformer:
    """
    Base class holding shared transformation helpers.
    Subclasses call these helpers from their transform() method.
    """
    _TRANSFORMERS = {}
    QUERY = ""

    def __init__(self, query: Query) -> None:
        self.query = query

    def __init_subclass__(cls, **kwargs) -> None:
        """Automatically registers subclasses when they are defined."""
        super().__init_subclass__(**kwargs)
        BaseQueryTransformer._TRANSFORMERS[cls.QUERY] = cls

    @classmethod
    def from_query(cls, query: Query) -> BaseQueryTransformer:
        """Instantiates a class from the registry by name."""
        target_class = cls._TRANSFORMERS.get(query.__class__)
        if not target_class:
            return BaseQueryTransformer(query)
        return target_class(query)

    def transform(self, statement: exp.Expr) -> exp.Expr:
        """
        Default transformation function that subclasses override to add query-type-specific logic.
        """
        return statement

    def preprocess(self, statement: E) -> E:
        """
        Run a set of transformations over every statement
        BEFORE the type-specific transformations.
        """
        # TODO: put this function and set_variables_in_scope() into a dedicated variable scope class
        self.replace_variables_in_expression(statement)
        self._expand_to_query(statement)
        self._convert_table_to_select(statement)
        self._rewrite_exclude_columns(statement)
        self._convert_identity_type_argument(statement)
        self._unwrap_union_operands(statement)
        self._redirect_updatable_view_target(statement)
        self._expand_output_star(statement)

        # Remove any FILTER clauses (not used for lineage)
        for filter_expr in statement.find_all(exp.Filter):
            filter_expr.replace(filter_expr.this)

        # Remove WHERE clauses (not used for lineage)
        for where_expr in statement.find_all(exp.Where):
            where_expr.pop()

        simplify_row(statement, self.query)
        simplify_operators(statement, dialect=self.query.dialect, schema=self.query.object_mapping.current_system_schema)

        if isinstance(statement, exp.Insert):
            self._convert_insert_defaults_to_values(statement)

        statement = normalize_values(self.query, statement)
        return statement

    def postprocess(self, statement: E) -> E:
        """
        Run a set of transformations over every statement
        AFTER the type-specific transformations.
        """
        statement = annotate_types(statement, dialect=self.query.dialect, schema=self.query.object_mapping, overwrite_types=False)

        validate_columns, exclusion_rules = self._get_validation_and_exclusion_rules(statement)

        self._qualify_sequence_names(statement)
        self._qualify_next_value_for_sequences(statement)
        self._add_aliases_to_udfs(statement)
        self._qualify_function_columns(statement)
        self._apply_qualify(statement, validate_columns)
        rewrite_functional_notation_columns(statement)
        self._add_aliases_to_pseudocolumns(statement)
        self._add_column_names_to_insert(statement)
        statement = self._apply_optimizations(statement, exclusion_rules)
        # statement = self._add_missing_table_alias_columns(statement)

        if statement.find(exp.Values):
            raise exception.InvalidQueryError(
                f"VALUES() found in expression but should have been transformed: {statement.sql(self.query.dialect)}"
            )
        return statement

    def replace_variables_in_expression(self, statement: exp.Expr) -> None:
        """
        Replace columns that reference variables in the variable stack.
        Two cases:
          1. a single variable, e.g. `my_name` -> variable value
          2. a field access, e.g. `src.name` -> (variable-query).name
        """
        def _as_subquery(expression: exp.Query) -> exp.Subquery:
            if isinstance(expression, exp.Subquery):
                return expression
            return expression.subquery(copy=False)

        # Skip replacement of variables *inside* inner block statements; these are done for each individual statement later.
        if isinstance(statement, (pgexp.PGBlock, pgexp.PGCase, pgexp.PGException, pgexp.PGIf, pgexp.PGLoop, exp.WhileBlock)):
            return

        if isinstance(statement, pgexp.PGForIn):
            for key in ("start", "end", "step", "query"):
                child = statement.args.get(key)
                if isinstance(child, exp.Expr):
                    self.replace_variables_in_expression(child)
            return

        # Skip replacement of variables inside cursor declarations; cursors are instantiated when OPEN is executed.
        # e.g. if 'key' is an existing variable in `curs CURSOR (key VARCHAR) FOR SELECT UPPER(key) as name;`
        if isinstance(statement, pgexp.PGDeclareItem) and (statement.args.get("cursor") or statement.args.get("cursor_args")):
            return

        for column in list(statement.find_all(exp.Column)):
            if column.parent is None:
                continue

            # If the column is on the LHS of an assignment or declaration, skip it.
            if isinstance(statement, (exp.PropertyEQ, pgexp.PGDeclareItem)):
                if column is statement.this or (
                    isinstance(statement.this, exp.Expr) and column in statement.this.find_all(exp.Column)
                ):
                    continue

            # If the column is after 'INTO', skip it.
            if isinstance(statement, pgexp.PGFetch):
                if column in statement.args.get("expressions", []):
                    continue

            table_name = column.table

            if table_name:
                table_query = self.query.object_mapping.lookup_table_query(
                    table=exp.to_table(table_name), raise_on_missing=False
                )
                if not table_query:
                    variable = self.query.object_mapping.variables.get_variable(table_name, raise_on_missing=False)
                    if variable is not None and isinstance(variable, exp.Query):
                        replacement = exp.Dot(this=_as_subquery(variable), expression=exp.to_identifier(column.name))
                        logger.debug(f"Replacing field access '{column.sql(self.query.dialect)}' with '{replacement.sql(self.query.dialect)}'")
                        column.replace(replacement)
                        continue

            if not table_name:
                variable = self.query.object_mapping.variables.get_variable(column.name, raise_on_missing=False)
                if variable is not None:
                    logger.debug(f"Replacing column '{column.name}' with variable '{str(variable)}'")
                    column.replace(variable.copy())

    def _expand_to_query(self, statement: exp.Expr) -> None:
        """
        Expand Snowflake TABLE(TO_QUERY(SQL => '...')) into an inline subquery.

        Transforms:
            SELECT * FROM TABLE(TO_QUERY(SQL => 'SELECT * FROM source'))
        Into:
            SELECT * FROM (SELECT * FROM source)
        """
        if self.query.dialect == "snowflake":
            for table_from_rows in statement.find_all(exp.TableFromRows):
                anon = table_from_rows.this
                if not (isinstance(anon, exp.Anonymous) and anon.name.upper() == "TO_QUERY"):
                    continue

                # Extract the SQL string - named arg (SQL => '...') or positional first arg
                sql_str = None
                for arg in anon.expressions:
                    if isinstance(arg, exp.Kwarg) and arg.this.name.upper() == "SQL":
                        sql_str = arg.expression.this  # Literal.this gives the string value
                        break
                    if isinstance(arg, exp.Literal) and arg.is_string:
                        sql_str = arg.this
                        break

                if sql_str is None:
                    continue

                # Parse the extracted SQL string
                inner_query = sqlglot.parse_one(sql_str, dialect=self.query.dialect)

                # Wrap as subquery and replace the TableFromRows
                subquery = inner_query.subquery()
                table_from_rows.replace(subquery)

    def _convert_table_to_select(self, statement: exp.Expr) -> None:
        """
        Convert the statement "TABLE x" to "SELECT * FROM x"
        """
        if self.query.dialect in ["mysql", "postgres"]:
            source = statement.args.get("source", None)
            if source:
                table = source.pop()
                statement.set("expression", exp.select("*").from_(table))

    def _convert_identity_type_argument(self, statement: exp.Expr) -> None:
        """
        Convert the data type argument of the T-SQL IDENTITY(type, seed, increment) function from a column into a
        data type, so that qualify() does not try to resolve it as a column.

        The argument 'INT' is parsed as Column(INT), and is converted into DataType(INT), which generates the same SQL.
        """
        for func in statement.find_all(exp.Anonymous):
            if func.name.upper() != "IDENTITY" or not func.expressions:
                continue
            type_arg = func.expressions[0]
            if isinstance(type_arg, exp.Column):
                type_arg.replace(exp.DataType.build(type_arg.name))

    def _rewrite_exclude_columns(self, statement: exp.Expr) -> None:
        """
        Rewrite the Athena exclude_columns table function into a star with an EXCEPT list, so that it is processed
        like a regular SELECT.

        Transforms:
            SELECT * FROM TABLE(exclude_columns(input => TABLE(db.tbl), columns => DESCRIPTOR(col1, col2)))
        Into:
            SELECT * EXCEPT (col1, col2) FROM db.tbl
        """
        for table in list(statement.find_all(exp.Table)):
            wrapper = table.this
            if not (isinstance(wrapper, exp.Anonymous) and wrapper.name.upper() == "TABLE" and wrapper.expressions):
                continue

            func = wrapper.expressions[0]
            if not (isinstance(func, exp.Anonymous) and func.name.lower() == "exclude_columns"):
                continue

            kwargs = {arg.this.name.lower(): arg.expression for arg in func.expressions if isinstance(arg, exp.Kwarg)}
            input_table = kwargs.get("input")
            descriptor = kwargs.get("columns")
            if not (isinstance(input_table, exp.Anonymous) and input_table.name.upper() == "TABLE"):
                continue
            if not (isinstance(descriptor, exp.Anonymous) and descriptor.name.upper() == "DESCRIPTOR"):
                continue

            select = table.find_ancestor(exp.Select)
            for star in select.expressions:
                if isinstance(star, exp.Star):
                    star.set("except_", [col.copy() for col in descriptor.expressions])

            source = exp.to_table(input_table.expressions[0].sql(dialect=self.query.dialect), dialect=self.query.dialect)
            table.replace(source)

    def _unwrap_union_operands(self, statement: exp.Expr) -> None:
        """
        Flatten parenthesised operands of a UNION, e.g. "(SELECT 1) UNION (SELECT 2)" -> "SELECT 1 UNION SELECT 2"
        """
        for union in list(statement.find_all(exp.Union)):
            for operand in (union.this, union.expression):
                if isinstance(operand, exp.Subquery) and not self._has_order_or_limit(operand):
                    operand.replace(operand.unnest())

    @staticmethod
    def _has_order_or_limit(operand: exp.Subquery) -> bool:
        """
        Whether a parenthesised UNION operand carries its own ORDER BY or LIMIT, in which case the brackets must be kept
        """
        inner = operand.unnest()
        return any(node.args.get(key) for node in (operand, inner) for key in ("order", "limit"))

    def _qualify_sequence_names(self, statement: exp.Expr) -> None:
        """
        Qualify the sequence name passed to a sequence function (e.g. nextval('my_seq')) with its schema, so that it
        can be looked up by its full name. A temporary sequence takes precedence over a permanent one, as in Postgres.
        """
        object_mapping = self.query.object_mapping
        for node in list(statement.find_all(exp.Anonymous)):
            schema, function = util.get_udf_name(node)
            if schema or function not in SEQUENCE_FUNCTIONS:
                continue

            args = node.expressions
            if not args or not args[0].is_string or "." in args[0].name:
                continue

            seq_name = args[0].name
            temporary_schema = object_mapping.temporary_schema
            if temporary_schema and object_mapping.lookup_sequence_query(
                table=exp.table_(seq_name, db=temporary_schema), raise_on_missing=True
            ):
                schema = temporary_schema
            elif object_mapping.lookup_sequence_query(
                table=exp.table_(seq_name, db=object_mapping.current_user_schema), raise_on_missing=True
            ):
                schema = object_mapping.current_user_schema

            args[0].replace(exp.Literal.string(f"{schema}.{seq_name}"))

    def _qualify_next_value_for_sequences(self, statement: exp.Expr) -> None:
        """
        Convert the sequence in 'NEXT VALUE FOR seq' from a column into a table, so that qualify() does not
        try to resolve it as a column of a table.
        """
        object_mapping = self.query.object_mapping
        for node in list(statement.find_all(exp.NextValueFor)):
            if not isinstance(node.this, exp.Column):
                continue

            column = node.this
            db = column.table or object_mapping.current_user_schema
            node.set("this", exp.table_(column.name, db=db, catalog=column.db or None))

    def _add_aliases_to_udfs(self, statement: exp.Expr) -> None:
        """
        Iterate over the query looking for UDFs and add an alias to them with the same name
        as the UDF if it doesn't already exist. This prevents sqlglot from adding its own
        custom aliases (_0, _1, etc).
        """
        # TODO: support other dialects; this logic is only for Postgres
        query = self.query
        for node in statement.find_all(exp.Anonymous):
            udf_query = query.object_mapping.lookup_udf_call(node)
            if not udf_query:
                continue

            # Get the name of the UDF to use as an alias
            name = node.this if isinstance(node.this, str) else node.this.name

            # The expression to be aliased
            to_alias = node
            if isinstance(node.parent, exp.Dot):
                to_alias = node.parent

            # If it's a Table's this (e.g. SELECT * FROM MY_UDF())
            if isinstance(to_alias.parent, exp.Table):
                table_node = to_alias.parent
                if not table_node.alias:
                    table_node.set("alias", exp.TableAlias(this=exp.to_identifier(name)))
                continue

            # If it's in a SELECT list and not already aliased
            if isinstance(to_alias.parent, exp.Select) and to_alias in to_alias.parent.expressions:
                # Wrap the expression in an Alias
                to_alias.replace(exp.alias_(to_alias.copy(), name))

    def _add_aliases_to_pseudocolumns(self, statement: exp.Expr) -> None:
        """
        Given a query:
            SELECT xmax FROM fruit.raw
        rename it to:
            SELECT raw.xmax FROM fruit.raw
        or use the table's alias instead.

        This requires that the tables and columns have run through qualify()
        """
        for pseudo in statement.find_all(exp.Pseudocolumn):
            if pseudo.table:
                continue

            if pseudo.parent_select and pseudo.parent_select.args.get("from_"):
                from_table_alias = pseudo.parent_select.args["from_"].alias_or_name
                pseudo.set("table", exp.to_identifier(from_table_alias))

    def _process_inner_ctes(self, statement: exp.Expr) -> None:
        """
        Transform any inner CTE statements.
        """
        if not isinstance(statement, (exp.Insert | exp.Merge | exp.Update | exp.Delete)):
            return

        for cte_expr in getattr(statement, "ctes", []):
            if isinstance(cte_expr.this, exp.Update):
                # Replace the inner UPDATE with an INSERT first.
                # The inner query is different from the child query, which is its own separate copy.
                inner_expr = self._convert_update_to_insert(cte_expr.this)
                cte_expr.this.replace(inner_expr)

            elif cte_expr.this.is_star:
                # VALUES() has already been transformed into SELECT * FROM (VALUES())
                from_ = cte_expr.this.args["from_"].this

                values_node = None
                if isinstance(from_, exp.Values):
                    values_node = from_
                elif isinstance(from_, exp.Subquery) and isinstance(from_.this, exp.Values):
                    values_node = from_.this

                if values_node is not None:
                    rewrite_values_statement(self.query, expression=values_node, statement=cte_expr)
                else:
                    normalize_values(self.query, cte_expr.this)

            # Rename the columns and replace the INSERT with the SELECT
            self._rename_returning_columns(statement=cte_expr, child_table=cte_expr.find(exp.Table))

    def _convert_insert_defaults_to_values(self, statement: exp.Insert) -> None:
        """
        Transform the query:
            INSERT INTO x DEFAULT VALUES
        into:
            INSERT INTO x VALUES (DEFAULT, DEFAULT)
        and then:
            INSERT INTO x VALUES (NULL, 42)
        according to the table's default column values.

        The column names are also added from the mapping.

        Promoted from InsertTransformer so it can run inside preprocess() before
        the unified normalize_values() pass, for every exp.Insert statement.
        """
        query = self.query
        is_default_values = statement.args.get("default", False)
        values = statement.expression

        if not (isinstance(values, exp.Values) or is_default_values):
            return

        child_table = query.get_target_as_table()
        table_query = query.object_mapping.lookup_table_query(table=child_table)
        if not table_query:
            return

        table_columns = table_query.get_column_defs()

        if is_default_values:
            # Transform 'DEFAULT VALUES' into 'VALUES (DEFAULT,)'
            values = exp.Values(expressions=[exp.Tuple(expressions=[exp.Var(this="DEFAULT") for _ in table_columns])])
            statement.set("expression", values)
            statement.set("default", False)

        named_columns = util.get_selected_column_names(statement)

        if not named_columns:
            # Use the associated column names from the mapping
            named_columns = list(table_columns)[: len(values.expressions[0].expressions)]
            named_columns = [n.name for n in named_columns]

        for value_expr in values.expressions:
            if isinstance(value_expr, exp.Tuple):
                for i, tuple_expr in enumerate(value_expr.expressions):
                    if isinstance(tuple_expr, exp.Var) and tuple_expr.name.upper() == "DEFAULT":
                        self._replace_default_with_value(
                            expression=tuple_expr,
                            column_name=named_columns[i],
                            table_columns=table_columns,
                        )

    def _replace_default_with_value(
        self,
        expression: exp.Expr,
        column_name: str,
        table_columns: list[exp.ColumnDef],
    ) -> None:
        """
        Replace a 'DEFAULT' expression with the column's default value or NULL.
        """
        col_def = [col for col in table_columns if col.name == column_name]
        if col_def:
            col_def = col_def[0]
            if default_constraint := util.get_column_constraint_expression(col_def):
                expression.replace(default_constraint.this.copy())
            else:
                expression.replace(exp.Null())

    def _optimizer_rules(self, exclude_rules: list[str]):
        """
        Return a list of sqlglot.optimizer rules to use.
        """
        return [r for r in RULES if getattr(r, "__name__", None) not in exclude_rules]

    def _qualify_function_columns(self, statement: exp.Expr) -> None:
        """
        Look for table functions used in FROM whose names are known
        and ensure they have a TableAlias with the correct default column list.

        This enables sqlglot.qualify() to expand '*' based on alias columns without
        rewriting the select list ourselves.

        For example,
            SELECT * FROM JSON_EACH_TEXT()
        ->
            SELECT * FROM JSON_EACH_TEXT() AS JSON_EACH_TEXT(key, value)
        """
        fn_columns_map: dict[str, list[str]] = DialectConfig(self.query.dialect).SYSTEM_FUNCTIONS

        # Iterate over SELECT statements and inspect their FROM/JOIN clauses
        for select in statement.find_all(exp.Select):
            from_clause = select.args.get("from_") or select.args.get("from")
            if not from_clause:
                continue

            # Collect tables nodes (e.g. FROM.this and any nested ones in JOIN/LATERAL)
            tables: list[exp.Table] = []
            root_tbl = getattr(from_clause, "this", None)
            if isinstance(root_tbl, exp.Table):
                tables.append(root_tbl)
            tables.extend(list(from_clause.find_all(exp.Table)))

            for tbl in tables:
                this_expr = tbl.this

                if isinstance(this_expr, exp.JSONTable):
                    # The output columns of JSON_TABLE are defined by its COLUMNS clause
                    function_name = "json_table"
                    cols = [col.name for col in this_expr.find_all(exp.JSONColumnDef)]
                elif isinstance(this_expr, exp.Anonymous):
                    function_name = str(this_expr.this).lower()
                    cols = fn_columns_map.get(function_name)
                else:
                    continue

                if not cols:
                    continue

                # Ensure there is a TableAlias with the correct column list
                alias: exp.TableAlias | None = tbl.args.get("alias")
                if alias is None:
                    tbl.set(
                        "alias",
                        exp.TableAlias(
                            this=exp.to_identifier(function_name),
                            columns=[exp.to_identifier(c) for c in cols],
                        ),
                    )
                elif not alias.columns:
                    alias.set("columns", [exp.to_identifier(c) for c in cols])

    def _get_validation_and_exclusion_rules(self, statement: E) -> tuple[bool, list[str]]:
        """
        Determine some settings used in the main transformer functions.
        """
        validate_columns = True
        exclude_rules = EXCLUDE_OPTIMIZER_RULES[:]

        # Do not validate the columns if the source is a non-table
        if not self.query.source_info or SqlObjectType.type_has_no_column_defs(self.query.source_info.type):
            validate_columns = False

        # Do not validate columns for SELECT statements with no FROM clause (e.g. UDF body inner queries
        # that have table-qualified columns from parameter substitution but no actual FROM tables).
        # For example, after substitution of 'MY_UDF(people.*)' with 'MY_UDF = SELECT $1.age AS age'
        if isinstance(statement, exp.Select) and not statement.args.get("from"):
            validate_columns = False

        if not validate_columns:
            # Prevent overwriting known types to 'UNKNOWN' (sqlglot can't resolve non-table sources)
            # This occurs when we've already added the types after the conversion from COPY into INSERT
            exclude_rules += ["annotate_types"]

        return validate_columns, exclude_rules

    def _apply_optimizations(self, statement: E, exclusion_rules: list[str]) -> E:
        """
        Call sqlglot's optimization functions, which simplify a range of expressions.
        """
        if statement.parent:
            # Allows changes to be isolated and ensures tree isn't modified before subsequent use
            statement = statement.copy()

        statement = optimize(
            expression=statement,
            dialect=self.query.dialect,
            schema=self.query.object_mapping,
            rules=self._optimizer_rules(exclusion_rules),
            copy=False,
        )

        # We don't want to merge the CTEs as they provide useful info to the user
        # so we skip merge_ctes() but call its sibling function below directly instead
        statement = merge_derived_tables(statement)

        # Add surrounding parens to some expressions (optimize() removes them)
        add_parens_for_composite_field_access(statement)

        return statement

    def _apply_qualify(self, statement: E, validate_columns: bool) -> None:
        """
        Run sqlglot's qualify() function against the statement for schema validation and naming/aliasing population.
        """
        dialect = self.query.dialect

        db = self.query.object_mapping.current_user_schema


        dc = DialectConfig(dialect)
        logger.debug(f"Qualifying statement using: TEMPORARY_CATALOG={dc.DEFAULT_TEMPORARY_CATALOG} TEMPORARY_SCHEMA={dc.DEFAULT_TEMPORARY_SCHEMA} SYSTEM_SCHEMA={dc.DEFAULT_SYSTEM_SCHEMA}")
        if dc.DEFAULT_TEMPORARY_CATALOG:
            self._qualify_temporary_tables_in_catalog(statement, dc.DEFAULT_TEMPORARY_CATALOG)
        if dc.DEFAULT_TEMPORARY_SCHEMA:
            self._qualify_tables_in_schema(statement, dc.DEFAULT_TEMPORARY_SCHEMA)
        if dc.DEFAULT_SYSTEM_SCHEMA:
            self._qualify_tables_in_schema(statement, dc.DEFAULT_SYSTEM_SCHEMA)

        qualify.qualify(
            statement,
            db=db,
            catalog=self.query.object_mapping.current_catalog,
            schema=self.query.object_mapping,
            dialect=self.query.dialect,
            isolate_tables=False,
            validate_qualify_columns=validate_columns,
            quote_identifiers=False,
        )

    def _qualify_temporary_tables_in_catalog(self, statement: E, catalog: str) -> None:
        """
        Temporary tables (prefixed with '#') live in the temporary catalog, so they are qualified with it.
        """
        for table in statement.find_all(exp.Table):
            if table.name.startswith("#") and not table.catalog:
                util.remove_temporary_catalog_from_schema(table, catalog)
                table.set("catalog", exp.to_identifier(catalog))
                if not table.db:
                    table.set("db", exp.to_identifier(self.query.object_mapping.current_user_schema))

    def _qualify_tables_in_schema(self, statement: E, schema: str) -> None:
        """
        The dialect searches the given schema before the user schema, so an unqualified table that exists in that schema resolves to it.
        """
        cte_names = {cte.alias for cte in statement.find_all(exp.CTE)}
        for table in statement.find_all(exp.Table):
            if table.db or not table.name or table.name in cte_names:
                continue

            schema_table = self.query.object_mapping.lookup_table_query(
                table=exp.table_(table.name, db=schema), raise_on_missing=False
            )
            if schema_table is not None:
                table.set("db", exp.to_identifier(schema))

    def _add_missing_table_alias_columns(self, statement: exp.Expr) -> None:
        """
        Populate any missing column lists on exp.TableAlias nodes by copying the
        output column names from the aliased expression (typically a Subquery).

        Example:
            FROM (SELECT 'x' AS column1, UPPER('y') AS column2) AS v
        becomes:
            FROM (SELECT 'x' AS column1, UPPER('y') AS column2) AS v(column1, column2)
        """

        def _in_from_join_lateral(node: exp.Expr | None) -> bool:
            """Return True if the node appears in a table position (FROM/JOIN/LATERAL).

            Scalar/value subqueries should return False so no alias column list is attached there.
            """
            p = node
            # Walk up until we hit a boundary that tells us our role
            while p is not None and not isinstance(p, (exp.Select, exp.From, exp.Join, exp.Lateral)):
                p = p.parent
            return isinstance(p, (exp.From, exp.Join, exp.Lateral))

        def _resolve_representative_select(inner: exp.Expr | None) -> exp.Select | None:
            """Given an inner derived expression, return a Select to read output names from.

            Handles Select, Subquery(Select/Union), and Union.
            """
            if inner is None:
                return None
            if isinstance(inner, exp.Select):
                return inner
            if isinstance(inner, exp.Subquery):
                return _resolve_representative_select(inner.this)
            if isinstance(inner, exp.Union):
                return inner.find(exp.Select)
            return None

        for tbl_alias in statement.find_all(exp.TableAlias):
            parent = tbl_alias.parent

            # Identify derived-table hosts we can read columns from
            inner: exp.Expr | None = None
            if isinstance(parent, exp.Subquery) and _in_from_join_lateral(parent):
                inner = parent.this
            elif isinstance(parent, exp.Lateral) and _in_from_join_lateral(parent):
                inner = parent.this
            else:
                # Not a derived table alias in FROM/JOIN/LATERAL position
                continue

            # Determine a representative SELECT to read output names from
            sel = _resolve_representative_select(inner)
            if not sel:
                continue

            projected_column_names = [s.alias_or_name for s in sel.selects]

            # Skip if columns already present; only append truly missing ones
            existing_cols = tbl_alias.columns
            existing_column_names = {str(c.name) for c in existing_cols}
            missing = [n for n in projected_column_names if n and n not in existing_column_names]
            if not missing:
                continue

            logger.debug(f"Adding missing columns to table alias {tbl_alias.name}: {missing}")
            # Append missing identifiers to the alias column list
            new_cols = existing_cols + [exp.to_identifier(n) for n in missing]
            tbl_alias.set("columns", new_cols)

    def _expand_output_star(self, statement: exp.Expr) -> None:
        """
        Expand the 'inserted.*' or 'deleted.*' star in a T-SQL 'OUTPUT .. INTO' clause into one column per
        column of the target table, so that the OUTPUT expressions are fully qualified.

        For example, the query:
            UPDATE t1 SET id = 2, val = 1 OUTPUT inserted.* INTO t2 (id, val) WHERE id = 1;

        is rewritten to:
            UPDATE t1 SET id = 2, val = 1 OUTPUT inserted.id, inserted.val INTO t2 (id, val) WHERE id = 1;
        """
        if not isinstance(statement, (exp.Insert, exp.Update, exp.Delete)):
            return

        returning = statement.args.get("returning")
        if not returning or not returning.args.get("into"):
            return

        table_query = self.query.object_mapping.lookup_table_query(table=self.query.get_target_as_table())
        if not table_query:
            return

        column_names = [c.name for c in table_query.get_column_defs()]
        returning.set("expressions", util.expand_output_star(returning.expressions, column_names))

    def _rename_returning_columns(self, statement: exp.CTE, child_table: exp.Table) -> None:
        """
        Given an (INSERT .. RETURNING *) statement, expand the star to the table's column names
        and add the correct column aliases.

        For example, the query:
            INSERT INTO fruit.raw (name)
            SELECT 'orange' AS name
            RETURNING UPPER(name)

        is rewritten to:
            SELECT UPPER(name)
            FROM fruit.raw

        Note that:
        MERGE RETURNING * returns all columns from source and target
        UPDATE RETURNING * returns all columns from target
        INSERT RETURNING * returns all columns from target
        DELETE RETURNING * returns all columns from target
        """
        returning_expr: exp.Returning = statement.this.args.get("returning", None)
        if not returning_expr:
            return

        for col_expr in returning_expr.expressions:
            if not isinstance(col_expr, (exp.Alias, exp.Column, exp.Star)):
                message = (
                    f"Non-column expression ({col_expr}) must have an alias inside RETURNING to prevent ambiguity."
                )
                raise exception.SqlLeafException(message=message)

        # Replace the OLD & NEW aliases with the table alias if it exists. Otherwise, remove it to be valid.
        returning_columns = list(returning_expr.find_all(exp.Column))
        for col in returning_columns:
            if col.table.lower() in ["old", "new"]:
                if child_table.alias:
                    col.set("table", exp.to_identifier(child_table.alias, quoted=False))
                else:
                    col.args["table"].pop()
                    if isinstance(col.this, exp.Star):
                        # optimize() needs Star(), not Column(Star())
                        col.replace(col.this)

        if isinstance(statement.this, exp.Merge):
            using = statement.this.args["using"]
            on = statement.this.args["on"]
            new_select = exp.select(*returning_expr.expressions).from_(child_table).join(using, on=on)
        else:
            new_select = exp.select(*returning_expr.expressions).from_(child_table)

        statement.set("this", new_select)

    @staticmethod
    def _extract_merge_context(statement: exp.Insert | exp.Update) -> dict | None:
        """
        Extract the shared preamble needed by both INSERT and UPDATE branches of
        _add_information_from_merge.  Returns None if the statement is not nested
        inside a MERGE expression.
        """
        merge_expr = statement.find_ancestor(exp.Merge)
        if not merge_expr:
            return None

        ctes = merge_expr.args["with_"].expressions if "with_" in merge_expr.args else []
        return {
            "merge_expr": merge_expr,
            "using": merge_expr.args["using"],
            "on": merge_expr.args["on"],
            "returning": merge_expr.args.get("returning"),
            "ctes": ctes,
        }

    @staticmethod
    def _extract_multitable_insert_context(statement: exp.Insert) -> dict | None:
        """
        Extract the shared source from the parent MultitableInserts statement.
        """
        multitable_insert = statement.find_ancestor(exp.MultitableInserts)
        if not multitable_insert:
            return None

        source = multitable_insert.args.get("source")
        return {
            "source": source,
        }

    def resolve_cte_target(self, target: exp.Table | exp.Schema) -> exp.Table | exp.Schema:
        """
        Resolve an INSERT target that names a CTE in the statement's WITH clause to the table the CTE selects from.
        The CTE itself stays in the statement; any other target is returned unchanged.
        """
        table = target.this if isinstance(target, exp.Schema) else target
        if not isinstance(table, exp.Table):
            return target

        cte = next((c for c in self.query.get_ctes() if c.alias_or_name == table.name), None)
        if cte is None or not isinstance(cte.this, exp.Select):
            return target

        from_ = cte.this.args.get("from_")
        if from_ and isinstance(from_.this, exp.Table):
            return self.resolve_cte_target(from_.this)
        return target

    def _add_column_names_to_insert(self, statement: exp.Expr) -> None:
        """
        Add aliases to SELECTs that are missing them by looking at the corresponding INSERT column.
        This prevents sqlglot from assigning its own generated names as aliases.
        This needs to run after qualify() as it expands stars and aliases.

        For example, given table:
            CREATE TABLE my.apple (a VARCHAR, b VARCHAR);
        the statement:
            INSERT INTO my.apple SELECT name, age FROM my.pear
        renames to:
            INSERT INTO my.apple (a,b) SELECT name as a, age as b FROM my.pear
        """
        query = self.query
        if not isinstance(statement, exp.Insert) or not statement.selects:
            return

        # Use the INSERT's own target, as it has been qualified by qualify(); target_info holds the original table
        child_table = statement.this.this if isinstance(statement.this, exp.Schema) else statement.this
        table_query = query.object_mapping.get_table_or_stage(self.resolve_cte_target(child_table))
        if not table_query:
            raise exception.SqlLeafException(message=f"Unknown target table: {str(exp.table_name(child_table))}")

        table_columns = [c.name for c in table_query.get_column_defs(include_system=True, include_invisible=True)]
        selects = statement.selects
        insert_columns = self._extract_insert_columns(statement, child_table, include_system=True)

        # Add the column names from the mapping to the INSERT's column names
        insert_columns = list(insert_columns)[: len(selects)]
        schema = exp.Schema(this=child_table, expressions=[exp.to_identifier(c) for c in insert_columns])
        statement.set("this", schema)

        unknown_columns = [col for col in insert_columns if col not in table_columns]
        if unknown_columns:
            raise exception.MappingError(
                message=f"Unknown columns used in SELECT: {list(unknown_columns)}",
            )

        if exp.Star() in selects:
            exception.raise_error(exception.InvalidQueryError,
                message=f"Statement has unresolved star column: {statement.sql(dialect=query.dialect)}",
            )

        if len(insert_columns) != len(statement.selects):
            message = "Mismatched column count: number of column names (%s) does not match selected columns (%s)" % (
                len(insert_columns),
                len(statement.selects),
            )
            raise exception.InvalidQueryError(message=message)

        aliases = util.get_selected_column_names(statement)
        if aliases != insert_columns:
            message = "Mismatched column names: column names (%s) do not match column aliases (%s)" % (
                ",".join(insert_columns),
                ",".join(aliases),
            )
            # logger.warning(message)

        # Collect every SELECT expression
        set_operation = statement.args.get("expression")
        if isinstance(set_operation, exp.SetOperation):
            selects = list(set_operation.iter_expressions())
        else:
            selects = [statement]

        for select in selects:
            for i, ins in enumerate(insert_columns):
                # Overwrite the aliases because sqlglot may have added incorrect ones
                select.selects[i] = select.selects[i].as_(ins)

    def _extract_insert_columns(
        self, statement: exp.Insert, target: exp.Table | exp.Schema, include_system: bool = False
    ) -> list[str]:
        """
        Returns a list of column names for an exp.Insert statement.
        If they are not found, fall back to the columns for table `target`.
        """
        if isinstance(statement.this, exp.Schema):
            return [s.name for s in statement.this.expressions]

        columns = []
        if isinstance(statement.this, exp.Table):
            columns = statement.this.alias_column_names
        elif isinstance(statement.this, exp.Tuple):
            columns = [s.alias_or_name for s in statement.this.expressions]

        if columns:
            return columns

        # Fall back to the table's definition in the mapping
        table_query = self.query.object_mapping.get_table_or_stage(self.resolve_cte_target(target))
        if not table_query:
            return []

        return [c.name for c in table_query.get_column_defs(include_system=include_system)]

    def _convert_update_to_insert(self, statement: exp.Update) -> exp.Insert:
        """
        Taken from extract_select_from_update() at datahub/metadata-ingestion/src/datahub/sql_parsing/sqlglotlineage.py

        This transforms an UPDATE statement into an INSERT statement so that it can be processed by the lineage functions.
        Subclasses (UpdateTransformer) may override this with a more specific implementation.
        """
        query = self.query
        _UPDATE_FROM_TABLE_ARGS_TO_MOVE = {"joins", "laterals", "pivot"}
        _UPDATE_ARGS_NOT_SUPPORTED_BY_SELECT: set[str] = set(exp.Update.arg_types.keys()) - set(
            exp.Select.arg_types.keys()
        )

        if where := statement.args.get("where", None):
            # WHERE statements aren't relevant to lineage
            where.pop()

        # The "SET" expressions need to be converted.
        # For the update command, it'll be a list of EQ expressions, but the select
        # should contain aliased columns.
        alias_names = []
        new_expressions = []
        subquery_from = None
        for expr in statement.expressions:
            if isinstance(expr, exp.EQ):
                if isinstance(expr.left, exp.Paren) and isinstance(expr.right, exp.Subquery):
                    # UPDATE x SET (a) = (SELECT a FROM ...)
                    column_names = [expr.left.this]
                    subquery = expr.right.this  # the inner SELECT
                    column_values = []
                    for col_expr in subquery.expressions:
                        column_values.append(col_expr.unalias())
                    subquery_from = subquery.args.get("from_")
                if isinstance(expr.left, exp.Tuple) and isinstance(expr.right, exp.Subquery):
                    # UPDATE x SET (a,b) = (SELECT a, b FROM ...)
                    column_names = expr.left.expressions
                    subquery = expr.right.this  # the inner SELECT
                    column_values = []
                    for col_expr in subquery.expressions:
                        column_values.append(col_expr.unalias())
                    subquery_from = subquery.args.get("from_")

                elif isinstance(expr.left, exp.Tuple):
                    # UPDATE x SET (a,b) = (1,2)
                    column_names = expr.left.expressions
                    column_values = expr.right.expressions

                elif isinstance(expr.left, exp.Column):
                    # UPDATE x SET a = 1
                    column_names = [expr.left]
                    column_values = [expr.right]

                new_columns = zip(column_names, column_values)
                for name_expr, value_expr in new_columns:
                    alias_names.append(name_expr.this)
                    new_expressions.append(
                        exp.Alias(
                            this=value_expr,
                            alias=name_expr.this,
                        )
                    )
            else:
                # If we don't know how to convert it, just leave it as-is. If this causes issues,
                # they'll get caught later.
                new_expressions.append(expr)

        # Special translation for the `from` clause.
        extra_args: dict = {}
        from_table = statement.args.get("from_")
        if from_table and isinstance(from_table, exp.Table):
            from_table = from_table.this
            # Move joins, laterals, and pivots from the Update->From->Table->field
            # to the top-level Select->field.

            for k in _UPDATE_FROM_TABLE_ARGS_TO_MOVE:
                if k in from_table.args:
                    # Mutate the from table clause in-place.
                    extra_args[k] = from_table.args.get(k)
                    from_table.set(k, None)

        # We need to add the CTEs to the insert, not as part of the select.
        # Otherwise the query will be ordered incorrectly (i.e. INSERT .. WITH () .. SELECT)
        with_ = statement.args.get("with_", None)
        if with_:
            with_.pop()

        select_statement = exp.Select(**{
            **{k: v for k, v in statement.args.items() if k not in _UPDATE_ARGS_NOT_SUPPORTED_BY_SELECT},
            **extra_args,
            "expressions": new_expressions,
        })

        into_table = util.get_table(statement)
        if subquery_from:
            # If the SET used a subquery, use its FROM clause
            select_statement = select_statement.from_(subquery_from.this)
        elif not from_table:
            # If the table is a self-reference
            select_statement = select_statement.from_(into_table)

        # Convert the statement into an insert
        insert_expr = exp.insert(
            expression=select_statement,
            columns=alias_names,
            into=into_table,
            returning=statement.args.get("returning", None),
            dialect=query.dialect,
        )
        if with_:
            insert_expr.set("with_", with_)

        statement.replace(insert_expr)
        return insert_expr

    def _redirect_updatable_view_target(self, statement: exp.Expr) -> None:
        """
        Rewrite an INSERT, UPDATE or DELETE on an automatically updatable view so that it targets the view's base table.
        """
        if not isinstance(statement, (exp.Insert, exp.Update, exp.Delete)):
            return

        target = statement.this
        view_table = target.this if isinstance(target, exp.Schema) else target
        if not isinstance(view_table, exp.Table):
            return

        view = self.query.object_mapping.lookup_table_query(table=view_table, raise_on_missing=False)
        if view is None:
            return
        if self.query.object_mapping.is_system_view(view.get_target_as_table()):
            exception.raise_error(
                exception.InvalidQueryError,
                f"System view '{view_table.sql()}' is not updatable",
            )
        if not isinstance(view, ViewQuery):
            return
        if not view.is_automatically_updatable_view():
            exception.raise_error(
                exception.InvalidQueryError,
                f"View '{view_table.sql()}' is not automatically updatable",
            )

        column_names = view.get_updatable_column_names()
        base_table = view.get_updatable_base_table()

        # Rewrite the view columns to the base columns
        if isinstance(statement, exp.Insert):
            view_columns = (
                [col.name for col in target.expressions] if isinstance(target, exp.Schema) else list(column_names)
            )
            base_columns = [
                exp.to_identifier(self._get_base_column_name(column_names, name, view_table)) for name in view_columns
            ]
            statement.set("this", exp.Schema(this=base_table, expressions=base_columns))
            statement.set("conflict", None)
        elif isinstance(statement, exp.Update):
            for eq in statement.expressions:
                if isinstance(eq.left, exp.Column):
                    self._get_base_column_name(column_names, eq.left.name, view_table)

            self._rename_view_columns(statement, column_names, view_table, base_table)
            statement.set("this", base_table)
        else:
            statement.set("this", base_table)

    @staticmethod
    def _get_base_column_name(column_names: dict[str, str | None], name: str, view_table: exp.Table) -> str:
        """
        Return the base table column that a view column maps to, raising an error if the view column is read-only.
        """
        base_name = column_names.get(name)
        if base_name is None:
            exception.raise_error(
                exception.InvalidQueryError,
                f"Column '{name}' of view '{view_table.sql()}' is not updatable",
            )
        return base_name

    @staticmethod
    def _rename_view_columns(
        expression: exp.Expr, column_names: dict[str, str | None], view_table: exp.Table, base_table: exp.Table
    ) -> None:
        """
        Rename the view's column references inside an expression to the matching base table columns.
        """
        for column in expression.find_all(exp.Column):
            base_name = column_names.get(column.name)
            if base_name is None:
                continue
            column.set("this", exp.to_identifier(base_name))
            if column.table == view_table.name:
                column.set("table", exp.to_identifier(base_table.name))
