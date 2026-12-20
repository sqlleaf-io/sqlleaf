from __future__ import annotations

import typing as t

from sqlglot import exp, expressions
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import Scope

from sqlleaf import exception, util
from sqlleaf.typing import E

T = t.TypeVar("T")


def unwrap_expression(expr: exp.Expr) -> exp.Expr:
    """
    Extract the expression from underneath an Alias or a Paren.
    """
    ex = expr
    while isinstance(ex, (exp.Alias, exp.Paren)):
        ex = ex.unalias()
        if isinstance(ex, (exp.Subquery,)):
            break
        ex = ex.unnest()
    return ex


def copy_expression(expr: E) -> E:
    """
    Copy an expression.

    Unlike sqlglot's copy() method, this preserves the expression's parents.
    """
    for i, ex in enumerate(expr.root().walk()):
        if ex == expr:
            copy_expr = expr.root().copy()
            # Get the equivalent statement in the copy
            for j, new_ex in enumerate(copy_expr.walk()):
                if j == i:
                    return new_ex
    return expr


def calculate_function_name(expr: exp.Expr, dialect: str) -> str:
    """
    Remove everything from the first '(' to the last ')' from a string.
    We use this method because exp.Func.sql_name() includes the function's context in its name.
    """
    if isinstance(expr, exp.Unnest):
        # Some dialects (e.g. Redshift) cannot generate an UNNEST without arguments
        return expr.sql_name()

    try:
        # Get the name without its parameters
        name = expr.__class__().sql(dialect=dialect)
    except (TypeError, AttributeError, ValueError, KeyError):
        # Some classes can't be converted to SQL using this method (e.g. CONCAT() in Postgres)
        try:
            name = expr.__class__().sql()
        except AttributeError:
            # Occurs if expressions require arguments to be set
            return expr.sql_name()
        if not name:
            name = expr.sql(dialect=dialect)

    first_bracket = name.find("(")
    if first_bracket == -1:
        return name

    last_bracket = name.rfind(")")
    if last_bracket == -1:
        return name

    return name[:first_bracket] + name[last_bracket + 1 :]


def restore_temporary_prefix(statement: exp.Expr) -> exp.Expr:
    """
    Restore the '#' (local) or '##' (global) prefix to temporary table names. This occurs for T-SQL.
    sqlglot strips the prefix and records it as a flag on the identifier, or on the INTO clause for 'SELECT INTO'.
    """
    for identifier in statement.find_all(exp.Identifier):
        if identifier.args.get("temporary") or identifier.args.get("global_"):
            prefix = "##" if identifier.args.get("global_") else "#"
            identifier.set("this", prefix + identifier.this)
            identifier.set("temporary", None)
            identifier.set("global_", None)
    for into in statement.find_all(exp.Into):
        into.set("temporary", None)
    return statement


def find_property(statement: exp.Create, child_object: exp.Expr, dialect: str) -> str:
    """
    Get the table/view's property (e.g. TEMPORARY, EXTERNAL, RECURSIVE)
    """
    if dialect in ["redshift", "tsql"] and isinstance(child_object, exp.Table) and child_object.name.startswith("#"):
        return "temporary"

    properties = (exp.TemporaryProperty, exp.ExternalProperty, exp.MaterializedProperty)
    prop = ""
    if props := statement.args.get("properties"):
        prop = str(props.find(properties) or "").lower()
    return prop


def get_language_property(expression: exp.Create) -> str | None:
    """Extracts the language from a CREATE FUNCTION expression."""
    props = expression.args.get("properties", {})
    if props:
        for prop in props.expressions:
            if isinstance(prop, exp.LanguageProperty):
                return prop.this.sql().lower()
    return None


def get_location_property(expr: exp.Create, dialect: str) -> str | None:
    """
    Get the LOCATION value from a CREATE statement.
    """
    location = None
    if dialect in ["athena"]:
        if props := expr.args["properties"]:
            if location_expr := props.find(exp.LocationProperty):
                location = location_expr.name
    return location


def column_def_to_column(column_def: exp.ColumnDef, parent_table: exp.Table | None = None) -> exp.Column:
    """
    Convert an exp.ColumnDef to an exp.Column
    """
    if parent_table:
        table = parent_table
    elif isinstance(column_def.parent, exp.Schema):
        table: exp.Table = column_def.parent.this
    else:
        table = column_def.parent

    col = exp.column(
        column_def.name,
        table=table.name if table else None,
        db=table.db if table else None,
        catalog=table.catalog if table else None,
    )
    col.type = column_def.kind
    return col


def str_to_column_def(name: str) -> exp.ColumnDef:
    """
    Convert a string into a ColumnDef.
    """
    return exp.ColumnDef(this=exp.to_identifier(name), kind=exp.DType.UNKNOWN.into_expr())


def get_table(expr: exp.Expr) -> exp.Table:
    table = expr.find(exp.Table)
    if table is None:
        raise exception.InvalidQueryError(message=f"Could not find an exp.Table in expression: {expr.sql()}")
    return table


def get_udf_name(expr: exp.Anonymous) -> tuple[str, str]:
    """
    Get the schema and function name of a UDF (e.g. from SELECT my.func())
    """
    if isinstance(expr.parent, (exp.Dot,)):
        schema = str(expr.parent.left.name)
        function = str(expr.parent.right.name)
    else:
        # A function without a schema
        schema = ""
        function = expr.name

    return schema, function


def get_function_args(expr: exp.Func) -> list[exp.Expr]:
    """
    Get all the argument expressions inside a function.
    Example: "a, b, c" in "SELECT my.func(a,b,c)"
    """
    function_args = list(expr.args.values())
    function_args = util.flatten(function_args)
    exclude = (exp.TableAlias,)  # SELECT FROM UNNEST() AS u
    result = []
    for arg in function_args:
        if arg and isinstance(arg, exp.Expr) and not isinstance(arg, exclude):
            if isinstance(arg, exp.Order):
                # STRING_AGG(Order(Column)) -> Column
                result.append(arg.this)
            else:
                result.append(arg)
    return result


def rename_if_stage(source: exp.Expr, target: exp.Expr) -> None:
    """
    Normalize (uppercase) the name if we are a Snowflake stage.
    sqlglot only normalizes columns - see comments in `sqlglot.optimizer.normalize_identifiers()`
    """
    if str(source).startswith("@"):
        if not str(source).startswith('@"'):
            if isinstance(source, exp.Var):
                source.set("this", str(source).upper())
            else:
                source.this.set("this", str(source).upper())

    elif str(target).startswith("@"):
        if not str(target).startswith('@"'):
            if isinstance(target, exp.Var):
                target.set("this", str(target).upper())
            else:
                target.this.set("this", str(target).upper())


def get_selected_column_names(statement: exp.Expr) -> list[str]:
    if isinstance(statement.expression, exp.Values):
        return [s.name for s in statement.this.expressions]
    return [s.alias_or_name for s in statement.selects]


def is_row_function(expr: exp.Expr) -> bool:
    """
    Returns True if the given expression is the ROW() function.
    """
    return isinstance(expr, exp.Anonymous) and expr.name.upper() == "ROW"


def get_expression_for_column(column: exp.Column | int, expr: exp.Expr) -> tuple[exp.Expr, int]:
    """
    Get the expression that matches the given column name, along with its index (position) in the SELECT.
    For example, given "SELECT 1 AS a, 2 AS b", column 'b' maps to expression 2.
    """
    if isinstance(column, int):
        # The index of the query in "SELECT 1 UNION SELECT 2"
        select = getattr(expr, "selects")[column]
        idx = column
    else:
        if isinstance(expr, exp.Lateral):
            selects = [(expr, 0)]
        else:
            # Common path
            selects = [
                (select, idx)
                for idx, select in enumerate(getattr(expr, "selects"))
                if select.alias_or_name == column.name
            ]

        if len(selects) > 1:
            message = f"Column reference '{column}' is ambiguous ({len(selects)} possible options)"
            raise exception.MappingError(message)

        if selects:
            select, idx = selects[0]
        else:
            select = expr
            idx = -1
    return select, idx


def get_column_index(column: exp.Column | int, expr: exp.Expr) -> int:
    """
    Return the positional index of a column within a SELECT list.
    Raises if the column cannot be found.
    """
    index = (
        column
        if isinstance(column, int)
        else next(
            (i for i, sel in enumerate(getattr(expr, "selects")) if sel.alias_or_name == column.name),
            -1,  # a negative index should never be returned on success
        )
    )
    if index == -1:
        col_name = column if isinstance(column, int) else column.name
        raise exception.MappingError(message=f"Could not find {col_name} in {expr}")
    return index


def get_column_constraint_expression(expr: exp.ColumnDef) -> exp.ColumnConstraintKind | None:
    """
    Get the DEFAULT or GENERATED expression for this column, if it exists.
    There is only one, but this
    """
    types = (exp.DefaultColumnConstraint, exp.ComputedColumnConstraint)
    constraints = [
        c.kind for c in expr.constraints if isinstance(c, exp.ColumnConstraint) and isinstance(c.kind, types)
    ]
    return t.cast(exp.ColumnConstraintKind, constraints[0]) if constraints else None


def get_identity_constraint(expr: exp.ColumnDef) -> exp.GeneratedAsIdentityColumnConstraint | None:
    """
    Get the GENERATED ... AS IDENTITY constraint for this column, if it exists.
    """
    constraints = [
        c.kind
        for c in expr.constraints
        if isinstance(c, exp.ColumnConstraint) and isinstance(c.kind, exp.GeneratedAsIdentityColumnConstraint)
    ]
    return constraints[0] if constraints else None


def validate_athena_table_options(expr: exp.Create, dialect: str, is_ctas: bool) -> None:
    """
    Reject Athena table options that are not allowed, based on the AWS docs for CREATE TABLE and CTAS.
    """
    if dialect != "athena":
        return

    properties = expr.args.get("properties")
    expressions = properties.expressions if properties else []
    options = {p.name.lower(): p for p in expressions if isinstance(p, exp.Property)}

    table_type = options.get("table_type")
    is_iceberg = table_type is not None and table_type.text("value").upper() == "ICEBERG"
    if not is_iceberg:
        return

    is_external = any(isinstance(p, exp.ExternalProperty) for p in expressions)
    if is_external:
        raise exception.InvalidQueryError(message="'EXTERNAL' is not supported for ICEBERG tables")

    if is_ctas:
        if "external_location" in options:
            raise exception.InvalidQueryError(
                message="'external_location' is not supported for ICEBERG tables"
            )
        if is_external_flag := options.get("is_external"):
            if is_external_flag.args["value"].this:
                raise exception.InvalidQueryError(message="'is_external' must be false for ICEBERG tables")

        if not any(isinstance(p, exp.LocationProperty) for p in expressions):
            raise exception.InvalidQueryError(message="'location' is required for ICEBERG CTAS tables")


def get_declared_type(expr: exp.Expr) -> exp.DataType | None:
    """Return a cast's target type, or the expression's annotated type otherwise.

    Example:
        `CAST(x AS pair)` gives `pair`, while a column annotated as `INT` gives `INT`.
    """
    return expr.to if isinstance(expr, exp.Cast) else expr.type


def get_row_alias(argument: exp.Expr, resolver: Resolver | None) -> exp.Identifier | None:
    if resolver is None:
        return None
    if isinstance(argument, exp.TableColumn):
        alias = argument.this
    elif isinstance(argument, exp.Column) and argument.is_star:
        alias = argument.args.get("table")
    elif isinstance(argument, exp.Column) and not argument.table:
        if argument.name not in resolver.scope.selected_sources or argument.name in resolver.all_columns:
            return None
        alias = argument.this
    else:
        return None
    return alias if alias is not None and alias.name in resolver.scope.selected_sources else None


def get_column_table_name(column: exp.Column, resolver: Resolver) -> str:
    """Return a column's table name, as written or else as resolved by the resolver, or "" if unknown.

    Example: `p.items` gives `p`; a bare `items` over `FROM items_t p` gives `p`.
    """
    if column.table:
        return column.table
    identifier = resolver.get_table(column)
    return identifier.name if identifier is not None else ""


def is_ambiguous_column(name: str, resolver: Resolver) -> bool:
    """Check whether a bare identifier's source can't be conclusively determined.

    Example: `total` is ambiguous when two FROM sources both expose a `total` column.
    """
    return name in resolver.all_columns or resolver.has_unknown_sources


def find_enclosing(node: exp.Expr | None, by_id: dict[int, T]) -> T | None:
    """Walk up from a node, inclusive, to the nearest ancestor registered in `by_id` by its identity.

    Example: `find_enclosing(column, {id(select): scope})` returns `scope` when `column` sits inside `select`.
    """
    while node is not None:
        if id(node) in by_id:
            return by_id[id(node)]
        node = node.parent
    return None


def find_source_scope(alias: str, scope: Scope) -> Scope | None:
    """Find the scope exposing a FROM source alias, walking out through correlated parent scopes.

    Example: in `SELECT (SELECT p.x) FROM items p`, the alias `p` is found on the outer scope.
    """
    while alias not in scope.selected_sources:
        if not scope.can_be_correlated or scope.parent is None:
            return None
        scope = scope.parent
    return scope


def build_row_field_access(operand: exp.Expr, field: exp.Identifier, row_alias: exp.Identifier | None) -> exp.Expr:
    """Build a field access, preferring a relation alias over a dot on the given operand.

    Example: a resolved alias `p` yields `p.x`; otherwise `(make_pair()).x` given a parenthesized operand.
    """
    if row_alias is not None:
        return exp.Column(this=field.copy(), table=row_alias.copy())
    return exp.Dot(this=operand, expression=field.copy())
