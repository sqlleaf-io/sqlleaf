from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer import Scope
from sqlglot.optimizer.resolver import Resolver

from sqlleaf import exception
from sqlleaf.dialects.config import get_dialect_config
from sqlleaf.util import helpers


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


def unwrap_relation(source: exp.Expr | Scope | None) -> exp.Expr | None:
    """
    Get the relation behind a Scope and a LATERAL.

    Example: the Scope of `LATERAL UNNEST(t.arr) AS u(x)` -> `UNNEST(t.arr)`
    """
    relation: exp.Expr | None = source.expression if isinstance(source, Scope) else source
    if isinstance(relation, exp.Lateral):
        relation = relation.this
    return relation


def get_unnest(source: exp.Expr | None, include_rows_from: bool = False) -> exp.Unnest | None:
    """
    Get the UNNEST behind a relation, looking through a Scope and a LATERAL, or None if it isn't one.

    With `include_rows_from`, a table holding a single `ROWS FROM (UNNEST(..))` function also counts.

    Example: `LATERAL UNNEST(t.arr) AS u(x)` (or the Scope of it) -> `UNNEST(t.arr)`
    """
    source = unwrap_relation(source)

    if include_rows_from and isinstance(source, exp.Table):
        rows_from = source.args.get("rows_from") or []
        source = rows_from[0] if len(rows_from) == 1 else None

    return source if isinstance(source, exp.Unnest) else None


def is_table_position(node: exp.Expr) -> bool:
    """
    Check if a node is the relation of a FROM, JOIN or LATERAL, as opposed to a scalar expression or a condition.

    Examples:
        `FROM (SELECT 1) AS s` -> True for the subquery
        `SELECT (SELECT 1) AS s` -> False for the subquery
        `JOIN t ON t.a IN (SELECT 1)` -> False for the subquery, as it sits in the `on` argument
    """
    child = node
    while (parent := child.parent) is not None:
        if isinstance(parent, (exp.From, exp.Join, exp.Lateral)):
            return child.arg_key == "this"
        if isinstance(parent, exp.Select):
            return child.arg_key == "laterals"
        child = parent
    return False


def copy_expression[E: exp.Expr](expr: E) -> E | exp.Expr:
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
    except TypeError, AttributeError, ValueError, KeyError:
        # Some classes can't be converted to SQL using this method (e.g. CONCAT() in Postgres)
        try:
            name = expr.__class__().sql()
        except AttributeError:
            # Occurs if expressions require arguments to be set
            if isinstance(expr, exp.Func):
                return expr.sql_name()
            raise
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
    temporary_prefix = get_dialect_config(dialect).TEMPORARY_TABLE_PREFIX
    if temporary_prefix and isinstance(child_object, exp.Table) and child_object.name.startswith(temporary_prefix):
        return "temporary"

    properties = (exp.TemporaryProperty, exp.ExternalProperty, exp.MaterializedProperty)
    prop = ""
    if props := statement.args.get("properties"):
        prop = str(props.find(properties) or "").lower()
    return prop


def get_language_property(expr: exp.Create) -> str | None:
    """Extracts the language from a CREATE FUNCTION expression."""
    props = expr.args.get("properties", {})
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


def get_table(expr: exp.Expr) -> exp.Table:
    table = expr.find(exp.Table)
    if table is None:
        raise exception.InvalidQueryError(message=f"Could not find an exp.Table in expression: {expr.sql()}")
    return table


def get_udf_name(expr: exp.Expr) -> tuple[str, str]:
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
    function_args = helpers.flatten(function_args)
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


def is_row_function(expr: exp.Expr) -> bool:
    """
    Returns True if the given expression is the ROW() function.
    """
    return isinstance(expr, exp.Anonymous) and expr.name.upper() == "ROW"


def is_qualified_star(column: exp.Column) -> bool:
    """Check whether a column is a star qualified by a table alias only, such as `p.*`.

    Example:
        `p.*` matches; `*`, `s.p.*` and `db.s.p.*` do not.
    """
    return isinstance(column.this, exp.Star) and bool(column.table) and not (column.db or column.catalog)


def is_whole_row_argument(column: exp.Column) -> bool:
    """Distinguish qualified scalar stars from projection, row-item, and array stars.

    Example:
        `COUNT(DISTINCT p.*)` has a whole-row argument; `COUNT(*)` and `ROW(p.*)` do not.
    """
    if not is_qualified_star(column):
        return False

    if isinstance(column.find_ancestor(exp.Array, exp.Query), exp.Array):
        return False

    parent = column.parent
    while parent is not None:
        if isinstance(parent, (exp.Query, exp.Tuple, exp.Values, exp.Dot, exp.Join)):
            return False

        if isinstance(parent, exp.Func):
            return not is_row_function(parent)

        if isinstance(parent, (exp.Filter, exp.WithinGroup)):
            return True

        parent = parent.parent
    return False


def is_array_element_star(column: exp.Column) -> bool:
    """Check whether a qualified star is one whole-row element of an `ARRAY[...]` constructor.

    PostgreSQL keeps `p.*` inside `ARRAY[...]` as a single element, so it must stay one node.
    Unlike a `SELECT` list, where `p.*` expands to one output per column, here it is the whole row of `p`
    as one composite value; a bare `*` has no such value meaning.

    Example:
        `ARRAY[p.*]` matches; `ARRAY[s.p.*]` and `ARRAY[*]` do not.
    """
    return is_qualified_star(column) and isinstance(column.parent, exp.Array)


def is_whole_row_reference(column: exp.Column) -> bool:
    """Check whether a qualified star is a whole-row function argument or array element.

    Example:
        `COUNT(p.*)` and `ARRAY[p.*]` match; `SELECT p.*` and `ROW(p.*)` do not.
    """
    return is_whole_row_argument(column) or is_array_element_star(column)


def validate_athena_table_options(expr: exp.Create, dialect: str, is_ctas: bool) -> None:
    """
    Reject Athena table options that are not allowed, based on the AWS docs for CREATE TABLE and CTAS.
    """
    # TODO: move to DialectConfig with a guard on dialect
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
            raise exception.InvalidQueryError(message="'external_location' is not supported for ICEBERG tables")

        if is_external_flag := options.get("is_external"):
            if is_external_flag.args["value"].this:
                raise exception.InvalidQueryError(message="'is_external' must be false for ICEBERG tables")

        if not any(isinstance(p, exp.LocationProperty) for p in expressions):
            raise exception.InvalidQueryError(message="'location' is required for ICEBERG CTAS tables")


def get_row_alias(argument: exp.Expr, resolver: Resolver | None) -> exp.Identifier | None:
    """
    Returns the relation alias that a row-like argument refers to.

    Handles table-column references (`p.col`), star references (`p.*`) and bare columns that resolve to a single
    selected source. Bare columns that are ambiguous, or whose name is not a selected source, return None.

    Example:
        `get_row_alias(p.*, resolver)` -> `p` when `p` is a selected source of the scope, otherwise None.
    """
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

    if alias is not None and alias.name in resolver.scope.selected_sources:
        return alias
    return None


def is_ambiguous_column(name: str, resolver: Resolver) -> bool:
    """Check whether a bare identifier's source can't be conclusively determined.

    Example: `total` is ambiguous when two FROM sources both expose a `total` column.
    """
    return name in resolver.all_columns or resolver.has_unknown_sources


def find_enclosing[T](node: exp.Expr | None, by_id: dict[int, T]) -> T | None:
    """Walk up from a node, inclusive, to the nearest ancestor registered in `by_id` by its identity.

    Example: `find_enclosing(column, {id(select): scope})` returns `scope` when `column` sits inside `select`.
    """
    while node is not None:
        if id(node) in by_id:
            return by_id[id(node)]

        node = node.parent
    return None


def build_row_field_access(operand: exp.Expr, field: exp.Identifier, row_alias: exp.Identifier | None) -> exp.Expr:
    """Build the expression for reading `field` from a composite value, preferring a resolved relation alias.

    When `row_alias` is given, the result is the qualified column `row_alias.field` and `operand` is not used.
    Otherwise the result is `operand.field` as a `Dot`, so the caller must pass an operand that is already
    parenthesized (e.g. `exp.Paren`) or a subquery/bracket, so that the composite access stays valid SQL.
    The `field` identifier is copied; `operand` is attached to the new node as-is, without copying.

    Examples:
        `build_row_field_access(Paren(make_pair()), x, p)` -> `p.x`
        `build_row_field_access(Paren(make_pair()), x, None)` -> `(make_pair()).x`
    """
    if row_alias is not None:
        return exp.Column(this=field.copy(), table=row_alias.copy())
    return exp.Dot(this=operand, expression=field.copy())


def get_derived_sources(select: exp.Select) -> list[exp.Subquery]:
    """
    Returns the derived tables read by a select, in FROM then JOIN order.

    Example:
        `SELECT 1 FROM (SELECT 2) AS a JOIN (SELECT 3) AS b` -> [`(SELECT 2) AS a`, `(SELECT 3) AS b`]
    """
    sources = [select.args["from_"].this] if select.args.get("from_") else []
    sources += [join.this for join in select.args.get("joins") or []]
    return [source for source in sources if isinstance(source, exp.Subquery)]


def attach_derived_table(select: exp.Select, derived: exp.Select, alias: str) -> None:
    """
    Adds `derived` as a source of `select` under the given alias.

    Example:
        `attach_derived_table(SELECT 1, SELECT ROW(1) AS _r, "get_pairs")`
            -> `SELECT 1 FROM (SELECT ROW(1) AS _r) AS get_pairs`
    """
    subquery = derived.subquery(alias, copy=False)
    if select.args.get("from_"):
        select.join(subquery, join_type="cross", copy=False)
    else:
        select.from_(subquery, copy=False)


def build_field_name(index: int) -> str:
    """
    Returns the positional name Postgres gives a field of an anonymous record, counting from 1.

    Example: `build_field_name(2)` -> "f2"
    """
    return f"f{index}"


def is_inside_unnest_or_array(node: exp.Expr) -> bool:
    """
    Check if a node is nested inside an UNNEST or ARRAY expression.

    Examples:
        `UNNEST(ARRAY(SELECT ROW(a)::t FROM t1))` -> True
    """
    return node.find_ancestor(exp.Unnest, exp.Array) is not None
