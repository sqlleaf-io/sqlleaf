from __future__ import annotations

import typing as t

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
    Get the relation behind a Scope and a LATERAL. A relation is a source of rows.

    Example: the Scope of `LATERAL UNNEST(t.arr) AS u(x)` -> `UNNEST(t.arr)`
    """
    if isinstance(source, Scope):
        source = source.expression
    if isinstance(source, exp.Lateral):
        source = source.this
    return source


def get_unnest(source: exp.Expr | Scope | None, include_rows_from: bool = False) -> exp.Unnest | None:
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


def copy_expression[E: exp.Expr](expr: E) -> E:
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
            raise exception.InvalidQueryError(message="'external_location' is not supported for ICEBERG tables")
        if is_external_flag := options.get("is_external"):
            if is_external_flag.args["value"].this:
                raise exception.InvalidQueryError(message="'is_external' must be false for ICEBERG tables")

        if not any(isinstance(p, exp.LocationProperty) for p in expressions):
            raise exception.InvalidQueryError(message="'location' is required for ICEBERG CTAS tables")


def find_cte_index(ctes: list[exp.Expr], name: str) -> int | None:
    """Find the position of the CTE called `name` in a WITH list.

    Example: `find_cte_index(with_.expressions, "c")` is 1 for `WITH a AS (..), c AS (..)`.
    """
    return next((i for i, cte in enumerate(ctes) if isinstance(cte, exp.CTE) and cte.alias_or_name == name), None)


def find_enclosing_scope[T: Resolver | Scope](node: exp.Expr | None, by_id: dict[int, T]) -> T | None:
    """Walk up from a node, inclusive, to the nearest ancestor registered in `by_id` by its identity.

    Example: `find_enclosing(column, {id(select): scope})` returns `scope` when `column` sits inside `select`.
    """
    while node is not None:
        if id(node) in by_id:
            return by_id[id(node)]
        node = node.parent
    return None


def build_row_field_access(operand: exp.Expr, field: exp.Identifier, row_alias: exp.Identifier | None) -> exp.Expr:
    """Build a field access, preferring a relation alias over a dot on the given operand.

    Example: a resolved alias `p` yields `p.x`; otherwise `(make_pair()).x` given a parenthesized operand.
    """
    if row_alias is not None:
        return exp.Column(this=field.copy(), table=row_alias.copy())
    return exp.Dot(this=operand, expression=field.copy())


def attach_derived_table(select: exp.Select, derived: exp.Select, name: str) -> str:
    """
    Adds `derived` as a source of `select` and returns its alias, reusing an existing source with the same body.

    Example:
        `attach_derived_table(SELECT 1, SELECT ROW(1) AS r, "get_pairs")` -> "get_pairs"
        Attaching the same body again returns "get_pairs"; a different body returns "get_pairs_2".
    """
    sources = [select.args["from_"].this] if select.args.get("from_") else []
    sources += [join.this for join in select.args.get("joins") or []]
    existing = {source.alias: source for source in sources if isinstance(source, exp.Subquery)}
    alias, count = name, 1

    while alias in existing and existing[alias].this != derived:
        count += 1
        alias = f"{name}_{count}"

    if alias in existing:
        return alias

    alias = create_fresh_alias(select, alias)
    subquery = derived.subquery(alias, copy=False)

    if select.args.get("from_"):
        select.join(subquery, join_type="cross", copy=False)
    else:
        select.from_(subquery, copy=False)
    return alias


def get_declared_names(expr: exp.Expr) -> set[str]:
    """
    Returns the lower-cased names of every table, CTE, alias and column qualifier in the whole tree containing `expr`.

    Example:
        `get_declared_names(SELECT a.x FROM src AS a)` -> {"src", "a"}
    """
    root = expr.root()
    names: set[str] = set()
    for node in root.find_all(exp.Table, exp.TableAlias, exp.CTE, exp.Subquery, exp.Column):
        if isinstance(node, exp.Column):
            if node.table:
                names.add(node.table.lower())
        elif isinstance(node, exp.Table):
            names.add(node.name.lower())
            if node.alias:
                names.add(node.alias.lower())
        elif node.alias_or_name:
            names.add(node.alias_or_name.lower())
    return names


def create_fresh_alias(scope_root: exp.Expr, base: str, reserved: t.Iterable[str] = ()) -> str:
    """
    Returns `base`, or `base_2`, `base_3`, ... so that it clashes with no name declared anywhere in the tree of
    `scope_root` (tables, CTEs, aliases, outer scopes) nor with `reserved`.

    Example:
        `create_fresh_alias(SELECT 1 FROM t, "t")` -> "t_2"
    """
    taken = get_declared_names(scope_root) | {name.lower() for name in reserved}
    alias, count = base, 1
    while alias.lower() in taken:
        count += 1
        alias = f"{base}_{count}"
    return alias


def rename_source_alias(scope_root: exp.Expr, old: str, new: str) -> None:
    """
    Renames every source aliased `old` under `scope_root` to `new`, together with the columns qualified by it.

    Example:
        `rename_source_alias(SELECT s.b FROM other AS s, "s", "s_2")` -> `SELECT s_2.b FROM other AS s_2`
    """
    for node in scope_root.find_all(exp.Table, exp.Subquery, exp.Lateral, exp.Unnest, exp.Values):
        alias = node.args.get("alias")
        if alias is not None and alias.name == old:
            alias.set("this", exp.to_identifier(new))

    for column in scope_root.find_all(exp.Column):
        if column.table == old:
            column.set("table", exp.to_identifier(new))


def is_named_table(source: exp.Expr | Scope | None) -> bool:
    """
    Whether an expression is a named table.

    Example: `items` in `SELECT FROM items`
    """
    return isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier)


def is_table_function(source: exp.Expr | Scope | None) -> bool:
    """
    Whether an expression table function call.

    Example: `generate_series` in `SELECT FROM generate_series(1, 3) g` is a table function
    """
    return isinstance(source, exp.Table) and not isinstance(source.this, exp.Identifier)
