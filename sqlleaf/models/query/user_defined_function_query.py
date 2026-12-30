from __future__ import annotations

import typing as t
from dataclasses import dataclass

from sqlglot import exp

from sqlleaf.models.query.base_query import Query
from sqlleaf.registry import mappings
from sqlleaf.typing import TargetInfo
from sqlleaf.util import expression as ex
from sqlleaf.util import iterators, routines


@dataclass(frozen=True)
class UserDefinedFunctionParameters:
    schema_name: str | None
    function_name: str
    return_type: exp.DataType | None
    language: str | None
    parameters: list[FunctionParam]
    return_columns: list[exp.ColumnDef]
    inner_statements: list[exp.Expr]

    @classmethod
    def from_expression(cls, expr: exp.Create, object_mapping: mappings.ObjectMapping) -> UserDefinedFunctionParameters:
        """
        Collect the required information from the function DDL.
        """
        function_name, schema_name, parameters = _extract_function_info(expr)
        return_type, return_columns = _extract_return_info(expr, parameters, object_mapping)

        # Filter parameters to only include those that can be passed as input
        input_parameters = [p for p in parameters if p.is_input or p.is_variadic]

        language = ex.get_language_property(expr)

        body_expr = expr.args.get("expression")
        inner_statements: list[exp.Expr] = []

        if body_expr:
            inner_statements = _convert_return_statements(
                iterators.iter_inner_statements(body_expr, object_mapping.dialect_name, wrap=True)
            )
            routines.validate_query_is_not_recursive(expr, inner_statements)

        return cls(
            schema_name=schema_name,
            function_name=function_name,
            return_type=return_type,
            language=language,
            parameters=input_parameters,
            return_columns=return_columns,
            inner_statements=inner_statements,
        )


def _convert_return_statements(statements: t.Sequence[exp.Expr]) -> list[exp.Expr]:
    """
    MySQL parses `RETURN x` inside a function body as an alias on a column named RETURN, followed by an end marker.
    Convert the return into a SELECT of the returned value and drop the end marker.
    """
    converted: list[exp.Expr] = []
    for stmt in statements:
        if isinstance(stmt, exp.EndStatement):
            continue
        if isinstance(stmt, exp.Alias) and isinstance(stmt.this, exp.Column) and stmt.this.name.upper() == "RETURN":
            converted.append(exp.select(exp.column(stmt.alias)))
        else:
            converted.append(stmt)
    return converted


class UserDefinedFunctionQuery(Query[exp.Create]):
    KIND = "udf"

    def __init__(
        self,
        statement: exp.Create,
        dialect: str,
        object_mapping: mappings.ObjectMapping,
        statement_index: int,
    ) -> None:
        source = None
        target = statement.this.this

        target_type = self._determine_expression_type(target, dialect)

        super().__init__(
            dialect=dialect,
            statement=statement,
            statement_index=statement_index,
            object_mapping=object_mapping,
            source_info=source,
            target_info=TargetInfo(expression=target, type=target_type),
        )

        self.properties = self.get_params()
        self.column_defs = self.properties.return_columns

    @property
    def parameters(self) -> list[FunctionParam]:
        return self.properties.parameters

    @property
    def schema_name(self) -> str | None:
        return self.properties.schema_name

    @property
    def function_name(self) -> str:
        return self.properties.function_name

    @property
    def return_type(self) -> exp.DataType | None:
        return self.properties.return_type

    @property
    def language(self) -> str | None:
        return self.properties.language

    @property
    def return_columns(self) -> list[exp.ColumnDef]:
        return self.properties.return_columns

    @property
    def inner_statements(self) -> list[exp.Expr]:
        return self.properties.inner_statements

    @property
    def name(self) -> str:
        return ".".join([var for var in [self.schema_name, self.function_name] if var])

    def get_params(self) -> UserDefinedFunctionParameters:
        assert isinstance(self.statement, exp.Create)
        return UserDefinedFunctionParameters.from_expression(self.statement, self.object_mapping)


def get_user_defined_data_type(kind: str | exp.Identifier | exp.Dot | None = None) -> exp.DataType:
    if kind:
        if isinstance(kind, str):
            if "." in kind:
                parts = kind.split(".")
                kind = exp.Dot.build([exp.Identifier(this=p, quoted=False) for p in parts])
            else:
                kind = exp.Identifier(this=kind, quoted=False)
        return exp.DataType.build(kind, udt=True, dialect="postgres")
    return exp.DataType.build("USER-DEFINED", dialect="postgres")


@dataclass
class FunctionParam:
    """A parameter of a user-defined function or procedure."""

    name: str
    type: exp.DataType
    default: exp.Expression | None = None
    is_input: bool = True
    is_output: bool = False
    is_variadic: bool = False


def _extract_function_info(expression: exp.Create) -> tuple[str, str | None, list[FunctionParam]]:
    """Extracts the name, schema, and parameters from a CREATE FUNCTION expression."""
    target = expression.this
    parameters = []

    # Process the function definition which includes name and parameters
    if isinstance(target, exp.UserDefinedFunction):
        function_expr = target.this
        # Iterate through column definitions to find parameters
        for i, col_def in enumerate(target.expressions):
            if isinstance(col_def, exp.ColumnDef):
                param_name = col_def.this.name
                param_type = col_def.kind
                param_default = None
                is_input = True
                is_output = False
                is_variadic = False

                # Determine the parameter types (IN, OUT, etc)
                constraints = col_def.args.get("constraints")
                if constraints:
                    for constraint in constraints:
                        kind = constraint.args.get("kind")
                        if isinstance(kind, exp.DefaultColumnConstraint):
                            param_default = kind.this
                        elif isinstance(constraint, exp.InOutColumnConstraint):
                            is_input = bool(constraint.args.get("input_"))
                            is_output = bool(constraint.args.get("output"))
                            is_variadic = bool(constraint.args.get("variadic"))

                # Unnamed parameter logic inside ColumnDef (e.g., VARIADIC numeric[])
                if param_name.upper() == "VARIADIC":
                    is_variadic = True
                    param_name = f"${i + 1}"
                    # The type might be stored in a way that includes the rest of the definition
                    # In Postgres unnamed VARIADIC, sqlglot might parse it such that 'variadic' is the name
                    # and the type is numeric[]

                # Handle special keywords used as parameter names by assigning positional placeholders
                if param_name.upper() in ("IN", "OUT", "INOUT"):
                    if param_name.upper() == "OUT":
                        is_input = False
                        is_output = True
                    elif param_name.upper() == "INOUT":
                        is_input = True
                        is_output = True
                    param_name = f"${i + 1}"
                assert param_type is not None
                parameters.append(
                    FunctionParam(
                        name=param_name,
                        type=param_type,
                        default=param_default,
                        is_input=is_input,
                        is_output=is_output,
                        is_variadic=is_variadic,
                    )
                )
            elif _is_unnamed_parameter(col_def):
                # Handle unnamed parameters like CREATE FUNCTION hello(TEXT) or (VARIADIC numeric[])
                param_name = f"${i + 1}"
                is_variadic = False

                type_node = col_def
                if isinstance(col_def, exp.UserDefinedFunction):
                    is_variadic = col_def.sql().upper().startswith("variadic")
                    type_node = col_def.this

                type_sql = type_node.this.lower()

                if type_sql in ("anyelement", "anyarray"):
                    param_type = get_user_defined_data_type(kind=type_sql)
                else:
                    try:
                        param_type = exp.DataType.build(type_node.this, dialect="postgres")
                    except Exception:
                        # e.g. for tables as parameters - CREATE FUNCTION hello(people), where 'people' is a table
                        param_type = get_user_defined_data_type(kind=type_node.this)

                parameters.append(FunctionParam(name=param_name, type=param_type, is_variadic=is_variadic))
    else:
        function_expr = target.this

    # Determine function name and schema from the table-like expression structure
    if isinstance(function_expr, exp.Table):
        name = function_expr.name
        db = function_expr.args.get("db")
        schema = db.this if db else None
    else:
        name = function_expr.sql()
        schema = None

    return name, schema, parameters


def _is_unnamed_parameter(col_def: exp.ColumnDef) -> bool:
    return isinstance(col_def, exp.Identifier) or (
        isinstance(col_def, exp.UserDefinedFunction) and isinstance(col_def.this, exp.Identifier)
    )


def _extract_return_info(
    expression: exp.Create, parameters: list[FunctionParam], object_mapping: mappings.ObjectMapping
) -> tuple[exp.DataType | None, list[exp.ColumnDef]]:
    """Extracts return type and return columns from a CREATE FUNCTION expression."""
    return_type = None
    return_columns = []

    # Check for OUT/INOUT parameters that determine the return structure
    out_params: list[FunctionParam] = [p for p in parameters if p.is_output]

    if out_params:
        if len(out_params) == 1:
            return_type = out_params[0].type
        else:
            return_type = get_user_defined_data_type()
            for param in out_params:
                col_name = param.name
                if col_name.startswith("$"):
                    col_name = f"column{col_name[1:]}"
                return_columns.append(exp.ColumnDef(this=exp.to_identifier(col_name), kind=param.type))

    # Loop through properties to find the RETURNS clause
    for prop in expression.args.get("properties", {}).expressions:
        if isinstance(prop, exp.ReturnsProperty):
            if prop.this is None:
                continue

            # Check if it's a RETURNS TABLE(...) with multiple columns
            if isinstance(prop.this, exp.Schema):
                return_type = get_user_defined_data_type()
                # Extract individual column definitions for table-returning functions
                for col_def in prop.this.expressions:
                    if isinstance(col_def, exp.ColumnDef):
                        return_columns.append(col_def)
            else:
                # Standard return type (e.g., RETURNS TEXT, RETURNS person, RETURNS TABLE_NAME)
                return_type_sql = prop.this.sql().lower()
                return_type = prop.this

                if return_type_sql == "void":
                    return_type = exp.DataType.build("NULL")
                else:
                    target_table = exp.to_table(return_type_sql)
                    found_query: Query | None = object_mapping.lookup_type_query(target_table, raise_on_missing=False)
                    if not found_query:
                        found_query = object_mapping.lookup_table_query(target_table, raise_on_missing=False)

                    if found_query:
                        return_columns = found_query.get_column_defs()

    return return_type, return_columns
