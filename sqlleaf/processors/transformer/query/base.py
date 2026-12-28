from __future__ import annotations

import logging
from typing import Callable

import sqlglot
from sqlglot import exp
from sqlglot.optimizer import RULES, optimize
from sqlglot.optimizer.merge_subqueries import merge_derived_tables

from sqlleaf import exception
from sqlleaf.models.query import BlockQuery, Query, ViewQuery
from sqlleaf.processors.qualifier import expander, qualifier
from sqlleaf.processors.qualifier.functions import qualify_function_columns
from sqlleaf.processors.substitutor.variables import replace_variables_in_expression
from sqlleaf.processors.transformer.expressions import (
    add_parens_for_composite_field_access,
    inline_scalar_subqueries,
    normalize_values,
    rewrite_functional_notation_columns,
    rewrite_values_statement,
    simplify_operators,
    simplify_row,
    simplify_row_in_values,
    unnest_scalar_subqueries,
    unnest_values_inside_select,
)
from sqlleaf.processors.transformer.expressions.row import (
    convert_tuples_to_rows,
    expand_expression_stars,
    expand_whole_item_stars,
)
from sqlleaf.processors.transformer.expressions.whole_row import (
    rewrite_whole_row_arguments,
    rewrite_whole_row_field_access,
)
from sqlleaf.processors.typing.type_annotator import annotate_statement
from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.typing import SqlObjectType
from sqlleaf.util import column
from sqlleaf.util import expression as ex
from sqlleaf.util.log import transformation

logger = logging.getLogger("sqlleaf")

EXCLUDE_OPTIMIZER_RULES = [
    "eliminate_ctes",  # Preserve CTEs
    "merge_subqueries",  # Preserve CTEs
    "qualify",  # We qualify when we need to
    "quote_identifiers",  # Preserve identifiers
    "eliminate_subqueries",  # Preserve subqueries
    "optimize_joins",  # Preserve join types (e.g. CROSS APPLY is not a CROSS JOIN)
]


def annotate_rule(expr: exp.Expr, schema: ObjectMapping) -> exp.Expr:
    """
    Optimizer rule that annotates through sqlleaf's annotation pass, so known types are never reset to UNKNOWN.

    Example: `optimize(stmt, rules=[..., annotate_rule, canonicalize, simplify])`
    """
    annotate_statement(expr, schema, overwrite_types=True)
    return expr


def _optimizer_rules(exclude_rules: list[str]) -> list[Callable[..., exp.Expr]]:
    """
    Return a list of sqlglot.optimizer rules to use.
    """
    rules = [r for r in RULES if getattr(r, "__name__", None) not in exclude_rules]
    return [annotate_rule if getattr(r, "__name__", None) == "annotate_types" else r for r in rules]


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

    def preprocess(self, statement: exp.Expr) -> exp.Expr:
        """
        Run a set of transformations over every statement
        BEFORE the type-specific transformations.
        """
        replace_variables_in_expression(statement, self.query)
        convert_tuples_to_rows(statement, self.query.dialect)
        simplify_row_in_values(statement, dialect=self.query.dialect)
        unnest_values_inside_select(statement)
        unnest_scalar_subqueries(statement)
        self._unnest_to_query_to_select(statement)
        self._convert_table_to_select(statement)
        self._convert_exclude_columns_to_except(statement)
        self._convert_identity_type_argument(statement)
        self._convert_no_paren_function_columns(statement)
        self._convert_match_recognize_to_subquery(statement)
        self._unwrap_union_operands(statement)
        self._redirect_updatable_view_target(statement)
        self._transform_inner_ctes(statement)
        rewrite_functional_notation_columns(statement, self.query.object_mapping)
        rewrite_whole_row_arguments(statement, self.query.object_mapping)
        expander.expand_output_star(self.query, statement)

        # Remove any FILTER clauses (not used for lineage)
        for filter_expr in statement.find_all(exp.Filter):
            filter_expr.replace(filter_expr.this)

        # Remove WHERE clauses (not used for lineage)
        for where_expr in statement.find_all(exp.Where):
            if self.query.dialect == "postgres" and (subquery := where_expr.find_ancestor(exp.Subquery)):
                if subquery.find_ancestor(exp.Dot) is not None:
                    continue
            where_expr.pop()

        expand_whole_item_stars(statement, self.query.object_mapping)
        expand_expression_stars(statement, self.query.object_mapping)
        annotate_statement(statement, self.query.object_mapping)
        simplify_row(statement, self.query)
        simplify_operators(
            statement, dialect=self.query.dialect, schema=self.query.object_mapping.current_system_schema
        )

        if isinstance(statement, exp.Insert):
            self._replace_insert_defaults_with_values(statement)

        statement = normalize_values(self.query, statement)
        return statement

    def postprocess(self, statement: exp.Expr) -> exp.Expr:
        """
        Run a set of transformations over every statement
        AFTER the type-specific transformations.
        """
        if self.query.dialect == "postgres":
            rewrite_whole_row_field_access(statement)

        validate_columns, exclusion_rules = self._get_validation_and_exclusion_rules(statement)

        qualifier.qualify_sequence_names(statement, self.query.object_mapping)
        qualifier.qualify_next_value_for_sequences(statement, self.query.object_mapping)
        self._add_aliases_to_udfs(statement)
        qualify_function_columns(statement, self.query.object_mapping)
        expand_expression_stars(statement, self.query.object_mapping)
        qualifier.rename_duplicate_star_source_columns(statement)
        qualifier.expand_outer_table_stars_inside_lateral_subquery(statement, self.query.object_mapping)
        qualifier.apply_qualify(statement, self.query.dialect, self.query.object_mapping, validate_columns)
        self._add_aliases_to_pseudocolumns(statement)
        self._add_column_names_to_insert(statement)
        statement = self._apply_optimizations(statement, exclusion_rules)
        inline_scalar_subqueries(statement)
        # statement = self._add_missing_table_alias_columns(statement)

        if statement.find(exp.Values):
            raise exception.InvalidQueryError(
                f"VALUES() found in expression but should have been transformed: {statement.sql(self.query.dialect)}"
            )

        self._validate_functions_are_recognised(statement)
        return statement

    def _validate_functions_are_recognised(self, statement: exp.Expr) -> None:
        """
        Raise if a function is neither in the dialect's function registry nor a user-defined function in the mapping.


        Example:
            SELECT my_unknown_func(a) FROM source -> raises InvalidQueryError
        """
        if self.query.dialect != "postgres":
            # Only Postgres has a function registry for now.
            return

        # SQL constructs with their own generator handlers, rather than a function node
        constructs = (
            exp.Array,
            exp.Case,
            exp.Cast,
            exp.Connector,
            exp.If,
            exp.JSONBExtract,
            exp.JSONExtract,
            exp.JSONExtractScalar,
            exp.TryCast,
        )
        for func in statement.find_all(exp.Func):
            if isinstance(func, constructs):
                continue
            if isinstance(func, exp.Anonymous):
                if self.query.object_mapping.lookup_udf_call(func, raise_on_missing=False):
                    continue
                name = ex.get_udf_name(func)[1].lower()
            else:
                name = ex.calculate_function_name(func, self.query.dialect).lower()

            arity = len(list(func.iter_expressions()))
            if not self.query.object_mapping.dialect_config.is_registered_function(name, arity):
                raise exception.InvalidQueryError(
                    f"Function '{name}' with {arity} args is not in the function registry or object mapping: {statement.sql(self.query.dialect)}"
                )

    @transformation
    def _unnest_to_query_to_select(self, statement: exp.Expr) -> None:
        """
        Convert Snowflake's TABLE(TO_QUERY(SQL => '...')) into an inline subquery.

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

    @transformation
    def _convert_table_to_select(self, statement: exp.Expr) -> None:
        """
        Convert the statement "TABLE x" to "SELECT * FROM x"
        """
        if self.query.dialect in ["mysql", "postgres"]:
            source = statement.args.get("source", None)
            if source:
                table = source.pop()
                statement.set("expression", exp.select("*").from_(table))

    @transformation
    def _convert_match_recognize_to_subquery(self, statement: exp.Expr) -> None:
        """
        Transform a MATCH_RECOGNIZE() into a subquery over the outputs and columns it exposes.

        Example:
        Transforms:
            FROM events MATCH_RECOGNIZE (PARTITION BY user_id MEASURES FIRST(A.ts) AS start_ts ...) AS mr
        Into:
            FROM (SELECT user_id, ts AS start_ts FROM events) AS mr

        Trino docs:
        - `ONE ROW PER MATCH`. Output consists of PARTITION BY columns and measures. Default option.
        - `ALL ROWS PER MATCH`. Output consists of PARTITION BY columns, ORDER BY columns, MEASURE and remaining columns from the input table.
        """
        for match_recognize in list(statement.find_all(exp.MatchRecognize)):
            rows = match_recognize.args.get("rows")

            if rows and rows.name.upper().startswith("ALL ROWS"):
                selections = [exp.Star()]
            else:
                selections = [column.copy() for column in match_recognize.args.get("partition_by") or []]

            for measure in match_recognize.args.get("measures") or []:
                measure_expr = measure.this.copy()

                for col in measure_expr.find_all(exp.Column):
                    col.set("table", None)

                for navigation in list(measure_expr.find_all(exp.First, exp.Last)):
                    navigation.replace(navigation.this)

                selections.append(measure_expr)

            alias = match_recognize.args.get("alias")
            select = exp.select(*selections).from_(match_recognize.this.copy())
            match_recognize.replace(select.subquery(alias=alias.name if alias else None))

    @transformation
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

    @transformation
    def _convert_no_paren_function_columns(self, statement: exp.Expr) -> None:
        """
        Convert a bare zero-argument function name in a FROM-less SELECT from a column into a var, so that qualify()
        does not try to resolve it as a column. The generator emits the var as a function.

        Transforms:
            SELECT system_user (exp.Column)
        Into:
            SELECT system_user (exp.Var)
        """
        dialect_config = self.query.object_mapping.dialect_config
        for col in list(statement.find_all(exp.Column)):
            if col.table or col.db or col.catalog or not dialect_config.has_function(col.name.lower(), 0):
                continue

            select = col.find_ancestor(exp.Select)
            if select is None or select.args.get("from"):
                continue

            col.replace(exp.Var(this=col.name))

    @transformation
    def _convert_exclude_columns_to_except(self, statement: exp.Expr) -> None:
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

            source = exp.to_table(
                input_table.expressions[0].sql(dialect=self.query.dialect), dialect=self.query.dialect
            )
            table.replace(source)

    @transformation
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

    @transformation
    def _add_aliases_to_udfs(self, statement: exp.Expr) -> None:
        """
        Iterate over the query looking for UDFs and add an alias to them with the same name
        as the UDF if it doesn't already exist. This prevents sqlglot from adding its own
        custom aliases (_0, _1, etc).
        """
        # TODO: support other dialects; this logic is only for Postgres
        query = self.query
        for node in statement.find_all(exp.Anonymous):
            udf_query = query.object_mapping.lookup_udf_call(node, raise_on_missing=False)
            if not udf_query:
                continue

            # Get the name of the UDF to use as an alias
            name = node.this if isinstance(node.this, str) else node.this.name

            # The expression to be aliased
            to_alias: exp.Expr = node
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

    @transformation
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

    @transformation
    def _transform_inner_ctes(self, statement: exp.Expr) -> None:
        """
        Prepare the CTEs of an outer INSERT/MERGE/UPDATE/DELETE so that writable CTEs can be processed as two queries.

        A writable CTE (a CTE whose body is INSERT/UPDATE/DELETE/MERGE .. RETURNING ..) is split into:
          - the inner query: the DML statement itself. The collector (`_collect_writable_cte_queries`) copies it
            before this function runs and attaches it as a child of the outer query. It is transformed and
            processed independently, and it writes to its own target table.
          - the outer query: the statement that contains the CTE. Here, the CTE's DML statement is replaced
            by `SELECT <RETURNING expressions> FROM <target table>`, so the outer query reads the CTE like any
            ordinary SELECT CTE, and its columns resolve to the RETURNING columns.

        For example, the query:
            WITH ins AS (
                INSERT INTO fruit.raw (name) SELECT 'orange' AS name RETURNING id, name
            )
            INSERT INTO fruit.clean (id, name) SELECT id, name FROM ins

        becomes the inner query:
            INSERT INTO fruit.raw (name) SELECT 'orange' AS name

        and the outer query:
            WITH ins AS (
                SELECT id, name FROM fruit.raw
            )
            INSERT INTO fruit.clean (id, name) SELECT id, name FROM ins
        """
        if not isinstance(statement, (exp.Insert | exp.Merge | exp.Update | exp.Delete)):
            return

        with_ = statement.args.get("with_")
        for cte_expr in with_.expressions if with_ else []:
            if isinstance(cte_expr.this, exp.Update):
                # Replace the inner UPDATE with an INSERT first.
                # The inner query is different from the child query, which is its own separate copy.
                inner_expr = self._convert_update_to_insert(cte_expr.this)
                cte_expr.this.replace(inner_expr)

            elif isinstance(cte_expr.this, exp.Select) and cte_expr.this.is_star:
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

            # Replace the DML statement with a SELECT of its RETURNING expressions
            self._convert_writable_cte_to_select(statement=cte_expr, child_table=cte_expr.find(exp.Table))

    @transformation
    def _convert_writable_cte_to_select(self, statement: exp.CTE, child_table: exp.Table) -> None:
        """
        Given a writable CTE (INSERT/UPDATE/DELETE/MERGE .. RETURNING ..), replace the whole DML statement with a
        SELECT of its RETURNING expressions from the target table. The stars are first expanded in place by the
        expander, as sqlglot's qualify() cannot expand them.
        See _transform_inner_ctes for details.

        For example, the query:
            INSERT INTO fruit.raw (name)
            SELECT 'orange' AS name
            RETURNING UPPER(name) AS name

        is rewritten to:
            SELECT UPPER(name) AS name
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

        expander.expand_returning_stars(statement.this, child_table, self.query.object_mapping)

        for col_expr in returning_expr.expressions:
            if not isinstance(col_expr, (exp.Alias, exp.Column, exp.Star)):
                message = f"Non-column expression ({col_expr}) must have an alias inside RETURNING to prevent ambiguity."
                raise exception.SqlLeafException(message=message)

        # Replace the OLD & NEW aliases with the table alias if it exists. Otherwise, remove it to be valid.
        for col in list(returning_expr.find_all(exp.Column)):
            if col.table.lower() in ["old", "new"]:
                if child_table.alias:
                    col.set("table", exp.to_identifier(child_table.alias, quoted=False))
                else:
                    col.args["table"].pop()
                    if isinstance(col.this, exp.Star):
                        # optimize() needs Star(), not Column(Star())
                        col.replace(col.this)

        # Move the (already mutated) RETURNING expressions into the SELECT rather than copying them
        returning_expressions = [col_expr.pop() for col_expr in list(returning_expr.expressions)]
        new_select = exp.Select(expressions=returning_expressions).from_(child_table)
        if isinstance(statement.this, exp.Merge):
            new_select = new_select.join(statement.this.args["using"], on=statement.this.args["on"])

        statement.set("this", new_select)

    @transformation
    def _replace_insert_defaults_with_values(self, statement: exp.Insert) -> None:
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

        named_columns = column.get_selected_column_names(statement)

        if not named_columns:
            # Use the associated column names from the mapping
            named_columns = [col.name for col in list(table_columns)[: len(values.expressions[0].expressions)]]

        for value_expr in values.expressions:
            if isinstance(value_expr, exp.Tuple):
                for i, tuple_expr in enumerate(value_expr.expressions):
                    if isinstance(tuple_expr, exp.Var) and tuple_expr.name.upper() == "DEFAULT":
                        self._replace_default_with_value(
                            expr=tuple_expr,
                            column_name=named_columns[i],
                            table_columns=table_columns,
                        )

    def _replace_default_with_value(
        self,
        expr: exp.Expr,
        column_name: str,
        table_columns: list[exp.ColumnDef],
    ) -> None:
        """
        Replace a 'DEFAULT' expression with the column's default value or NULL.
        """
        col_def = [col for col in table_columns if col.name == column_name]
        if col_def:
            expr.replace(column.get_column_default_expression(col_def[0]))

    def _get_validation_and_exclusion_rules(self, statement: exp.Expr) -> tuple[bool, list[str]]:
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

        return validate_columns, exclude_rules

    @transformation
    def _apply_optimizations(self, statement: exp.Expr, exclusion_rules: list[str]) -> exp.Expr:
        """
        Call sqlglot's optimization functions, which simplify a range of expressions.
        """
        if isinstance(self.query, BlockQuery):
            return statement

        if statement.parent:
            # Allows changes to be isolated and ensures tree isn't modified before subsequent use
            statement = statement.copy()

        statement = optimize(
            expression=statement,
            dialect=self.query.dialect,
            schema=self.query.object_mapping,
            rules=_optimizer_rules(exclusion_rules),
            copy=False,
        )

        # We don't want to merge the CTEs as they provide useful info to the user
        # so we skip merge_ctes() but call its sibling function below directly instead
        statement = merge_derived_tables(statement)

        # Add surrounding parens to some expressions (optimize() removes them)
        add_parens_for_composite_field_access(statement, self.query.dialect)

        return statement

    @transformation
    def _add_missing_table_alias_columns(self, statement: exp.Expr) -> None:
        """
        Populate any missing column lists on exp.TableAlias nodes by copying the
        output column names from the aliased expression (typically a Subquery).

        Example:
            FROM (SELECT 'x' AS column1, UPPER('y') AS column2) AS v
        becomes:
            FROM (SELECT 'x' AS column1, UPPER('y') AS column2) AS v(column1, column2)
        """

        def _resolve_representative_select(inner: exp.Expr | None) -> exp.Select | None:
            """Given an inner derived expression, return a Select to read output names from.

            Handles Select, Subquery(Select/SetOperation), and SetOperation (UNION, INTERSECT, EXCEPT).
            """
            if inner is None:
                return None
            if isinstance(inner, exp.Select):
                return inner
            if isinstance(inner, exp.Subquery):
                return _resolve_representative_select(inner.this)
            if isinstance(inner, exp.SetOperation):
                return inner.find(exp.Select)
            return None

        for tbl_alias in statement.find_all(exp.TableAlias):
            parent = tbl_alias.parent

            # Identify derived-table hosts we can read columns from
            inner: exp.Expr | None = None
            if isinstance(parent, (exp.Subquery, exp.Lateral)) and ex.is_table_position(parent):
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

    @transformation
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
            exception.raise_error(
                exception.InvalidQueryError,
                message=f"Statement has unresolved star column: {statement.sql(dialect=query.dialect)}",
            )

        if len(insert_columns) != len(statement.selects):
            message = "Mismatched column count: number of column names (%s) does not match selected columns (%s)" % (
                len(insert_columns),
                len(statement.selects),
            )
            raise exception.InvalidQueryError(message=message)

        aliases = column.get_selected_column_names(statement)
        if aliases != insert_columns:
            message = "Mismatched column names: column names (%s) do not match column aliases (%s)" % (
                ",".join(insert_columns),
                ",".join(aliases),
            )
            # logger.warning(message)

        # Collect every SELECT expression
        set_operation = statement.args.get("expression")
        if isinstance(set_operation, exp.SetOperation):
            selects = [branch for branch in set_operation.iter_expressions() if not isinstance(branch, exp.With)]
        else:
            selects = [statement]

        for select in selects:
            for i, ins in enumerate(insert_columns):
                # Overwrite the aliases because sqlglot may have added incorrect ones
                projection = select.selects[i]
                projection.replace(projection.as_(ins))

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

    @transformation
    def _convert_update_to_insert(self, statement: exp.Update) -> exp.Insert:
        """
        Convert an UPDATE statement into an INSERT statement so that it can be processed by the lineage functions.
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
        subquery_joins = None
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
                    subquery_joins = subquery.args.get("joins")
                elif isinstance(expr.left, exp.Tuple) and isinstance(expr.right, exp.Subquery):
                    # UPDATE x SET (a,b) = (SELECT a, b FROM ...)
                    column_names = expr.left.expressions
                    subquery = expr.right.this  # the inner SELECT
                    column_values = []
                    for col_expr in subquery.expressions:
                        column_values.append(col_expr.unalias())
                    subquery_from = subquery.args.get("from_")
                    subquery_joins = subquery.args.get("joins")

                elif isinstance(expr.left, exp.Tuple):
                    # UPDATE x SET (a,b) = (1,2)
                    column_names = expr.left.expressions
                    column_values = expr.right.expressions

                elif isinstance(expr.left, exp.Column):
                    # UPDATE x SET a = 1
                    column_names = [expr.left]
                    column_values = [expr.right]

                else:
                    raise exception.UnsupportedFeatureError(f"Unsupported SET assignment: {expr.sql()}")

                if any(value.is_star or isinstance(value, exp.Star) for value in column_values):
                    # A star stands for several columns, so keep it unaliased and let the INSERT's column list
                    # name them, e.g. SET (a, b) = (SELECT s.* ...) -> INSERT (a, b) SELECT s.* ...
                    alias_names.extend(name_expr.this for name_expr in column_names)
                    new_expressions.extend(column_values)
                    continue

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

        into_table = ex.get_table(statement)
        if subquery_from:
            # If the SET used a subquery, use its FROM clause
            select_statement = select_statement.from_(subquery_from.this)
            if subquery_joins:
                select_statement.set("joins", [join.copy() for join in subquery_joins])
        elif not from_table:
            # If the table is a self-reference
            select_statement = select_statement.from_(into_table)
        elif self._references_table_in_expressions(new_expressions, into_table):
            # The SET refers to the target's own columns alongside a FROM clause, so the target must be in scope
            select_statement = select_statement.join(into_table, join_type="cross")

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

    @staticmethod
    def _references_table_in_expressions(expressions: list[exp.Expr], table: exp.Table) -> bool:
        """
        Return True if any column in the expressions is unqualified or qualified by the table's name or alias.

        Example:
            For `fruit.processed AS t`, the column `t.kind` in `SET kind = t.kind` returns True.
        """
        names = {table.name, table.alias_or_name}
        return any(not col.table or col.table in names for expr in expressions for col in expr.find_all(exp.Column))

    @transformation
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
    def _get_base_column_name(column_names: dict[str, str | None], name: str, view_table: exp.Table) -> str | None:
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
        expr: exp.Expr, column_names: dict[str, str | None], view_table: exp.Table, base_table: exp.Table
    ) -> None:
        """
        Rename the view's column references inside an expression to the matching base table columns.
        """
        for col in expr.find_all(exp.Column):
            base_name = column_names.get(col.name)
            if base_name is None:
                continue

            col.set("this", exp.to_identifier(base_name))
            if col.table == view_table.name:
                col.set("table", exp.to_identifier(base_table.name))
