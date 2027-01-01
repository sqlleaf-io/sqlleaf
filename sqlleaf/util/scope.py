from __future__ import annotations

from sqlglot import Schema, exp
from sqlglot.optimizer import Scope
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import ScopeType, traverse_scope

# from sqlleaf.registry import mappings

# Scopes that can be nested inside another scope
NESTED_SCOPE_TYPES = frozenset({ScopeType.SUBQUERY, ScopeType.SET_OPERATION, ScopeType.DERIVED_TABLE, ScopeType.CTE})


def find_enclosing_source_name(scope: Scope, column_name: str, object_mapping: Schema) -> str | None:
    """
    Finds the name of the closest source of an enclosing query that has the column, as a CTE can read the columns
    of the query around it but sqlglot does not pass them down.

    Example:
        Given `SELECT (WITH c AS (SELECT x) SELECT x FROM c) FROM src`
        where `src` has `x`
        ->
        returns `src` for the `x` in `(SELECT x)`
    """
    child = scope
    parent = scope.parent

    while parent is not None:
        resolver = Resolver(parent, object_mapping)
        for name, source in parent.sources.items():
            if source is child:
                continue

            if column_name in resolver.get_source_columns(name):
                return name

        child = parent
        parent = parent.parent

    return None


def get_lateral_scope(scope: Scope, table: str) -> Scope | None:
    """
    Find the Scope of a derived table that a LATERAL query references from its outer query.

    For example, in `FROM (SELECT 1 AS a) AS x, LATERAL (SELECT x.a) AS s`, the scope of the
    inner `SELECT x.a` has no sources, but the enclosing lateral scope has `x` as a lateral source.
    """
    parent: Scope | None = scope
    while parent:
        if isinstance(source := dict(parent.lateral_sources).get(table), Scope):
            return source
        parent = parent.parent
    return None


def get_subquery_scope(scope: Scope, query: exp.Expr) -> Scope:
    """
    Find the Scope of a subquery, which may sit inside a table function such as UNNEST((SELECT ...)).

    For example, in `SELECT p.a FROM UNNEST((SELECT ARRAY_AGG(a) FROM items)) AS p(a)`, the subquery
    `SELECT ARRAY_AGG(a) FROM items` belongs to the UNNEST's scope, not to the outer SELECT's scope.
    """
    candidate_scopes = [*scope.subquery_scopes, *(s for udtf in scope.udtf_scopes for s in udtf.subquery_scopes)]
    return [s for s in candidate_scopes if s.expression == query][0]


def get_select_scopes(scope: Scope) -> list[Scope]:
    """
    Get the SELECT scopes that produce the rows of a query, descending through UNION branches.

    Example: for `SELECT a FROM x UNION ALL SELECT b FROM y`, returns the scopes of `SELECT a FROM x` and `SELECT b FROM y`.
    """
    if isinstance(scope.expression, exp.SetOperation):
        return [select for branch in scope.set_operation_scopes for select in get_select_scopes(branch)]
    return [scope]


def get_lateral_source(scope: Scope, name: str) -> exp.Expr | None:
    """
    Get the expression that a lateral scope can reference by alias, resolving derived tables
    (which sqlglot stores as a Scope) to their query, consistent with `scope.references`.

    For example, in `FROM (SELECT 1 AS a) AS x, LATERAL (SELECT x.a) AS s`, looking up 'x'
    in the lateral's scope returns the `SELECT 1 AS a` expression.
    """
    source = dict(scope.lateral_sources).get(name)
    return source.expression if isinstance(source, Scope) else source


def find_column_source(table: str, scope: Scope | None) -> exp.Expr | None:
    """
    Find the source (table, subquery, lateral, ...) that a column's qualifier refers to.

    Example: for `r.name` in `SELECT ((SELECT r.name)) FROM fruit.raw r`, `find_column_source("r", scope)`
    returns the table `fruit.raw r` by searching the parent scopes.
    """
    if not isinstance(scope, Scope):
        return None

    if scope.scope_type == ScopeType.UDTF and isinstance(scope.expression, exp.Lateral):
        # Lateral queries are processed differently
        return get_lateral_source(scope, table)

    source_table: exp.Expr | None = dict(scope.references).get(table)

    if not source_table and scope.scope_type in NESTED_SCOPE_TYPES:
        # Check the scope's parents recursively for the actual source, e.g. in a subquery,
        # in a set operation inside a lateral, or in a subquery inside a lateral
        ancestor = scope.parent
        while ancestor:
            source_table = dict(ancestor.references).get(table) or get_lateral_source(ancestor, table)

            if source_table or ancestor.scope_type not in NESTED_SCOPE_TYPES | {ScopeType.UDTF}:
                break
            ancestor = ancestor.parent

    return source_table


def build_row_scopes(statement: exp.Expr) -> dict[int, Scope]:
    """Resolve SELECT scopes and build a probe for DML row expressions.

    Example: `UPDATE t SET (a, b) = ROW((p).*) FROM items p` sees both `t` and `p`.
    """
    scopes = {id(scope.expression): scope for scope in traverse_scope(statement)}
    merge = statement if isinstance(statement, exp.Merge) else statement.find_ancestor(exp.Merge)
    dml: exp.Expr | None

    if merge is not None:
        dml, source = merge, merge.args["using"]
    elif isinstance(statement, exp.Update):
        dml, source = statement, statement.this
    else:
        dml = source = None

    if dml is not None:
        # sqlglot only scopes the FROM/USING relation, not the assignment or action.
        probe = exp.select().from_(source.copy(), copy=False)

        if isinstance(dml, exp.Update) and (from_ := dml.args.get("from_")):
            probe.set("joins", [exp.Join(this=from_.this.copy())])

        if with_ := dml.args.get("with_"):
            probe.set("with_", with_.copy())

        scopes[id(dml)] = traverse_scope(probe)[-1]

    return scopes


def find_source_scope(alias: str, scope: Scope) -> Scope | None:
    """Find the scope exposing a FROM source alias, walking out through correlated parent scopes.

    Example: in `SELECT (SELECT p.x) FROM items p`, the alias `p` is found on the outer scope.
    """
    while alias not in scope.selected_sources:
        if not scope.can_be_correlated or scope.parent is None:
            return None
        scope = scope.parent
    return scope


def is_null_extended(alias: str, scope: Scope) -> bool:
    """Check whether the visible source can be null-extended by an outer join.

    A source is null-extended when an outer join can produce rows where all of its columns are NULL:
    the right side of a LEFT join, the left side of a RIGHT join, or either side of a FULL join.
    Only the join structure is considered; WHERE filters and inner joins do not null-extend.

    Examples:
        In `FROM t q LEFT JOIN t p ON FALSE`, `p` is null-extended and `q` is not.
        In `FROM t q RIGHT JOIN t p ON FALSE`, `q` is null-extended and `p` is not.
        In `FROM t q FULL JOIN t p ON FALSE`, both `q` and `p` are null-extended.
        In `FROM t q JOIN t p ON TRUE`, neither `q` nor `p` is null-extended.
        In `FROM t q, t p LEFT JOIN t r ON TRUE`, only `r` is null-extended; the comma binds looser than the LEFT join, so `q` and `p` are not.
        In `FROM t q LEFT JOIN (t p FULL JOIN t r ON TRUE) ON FALSE`, `p` and `r` are null-extended, while `q` is not.
    """
    source_scope = find_source_scope(alias, scope)
    if source_scope is None:
        return False

    _, nullable = get_join_sources(source_scope.expression)
    return alias in nullable


def get_join_sources(expr: exp.Expr) -> tuple[set[str], set[str]]:
    """Collect visible aliases and nullable aliases from a FROM join tree.

    Example:
        `a LEFT JOIN (b FULL JOIN c ON TRUE) ON FALSE` null-extends `b` and `c`.
    """
    aliases: set[str] = set()
    nullable: set[str] = set()
    if isinstance(expr, exp.Select):
        if from_ := expr.args.get("from_"):
            aliases, nullable = get_join_sources(from_.this)

    elif isinstance(expr, exp.Subquery) and not expr.alias:
        aliases, nullable = get_join_sources(expr.this)
    elif alias := expr.alias_or_name:
        aliases.add(alias)

    left = aliases.copy()
    for join in expr.args.get("joins") or []:
        right, right_nullable = get_join_sources(join.this)
        nullable.update(right_nullable)

        if join.side in ("RIGHT", "FULL"):
            nullable.update(left)
        if join.side in ("LEFT", "FULL"):
            nullable.update(right)

        aliases.update(right)

        if not (join.side or join.kind or join.method or join.args.get("on") or join.args.get("using")):
            left = right
        else:
            left.update(right)

    return aliases, nullable


def resolve_cte_target_table(table: exp.Table, statement: exp.Expr) -> exp.Table | None:
    """
    Resolve a table named by a statement to the base table that a CTE of the statement's WITH clause reads from.

    A name that is not a CTE is returned unchanged, while a CTE that does not read from a single base table resolves to None.
    The probe SELECT lets sqlglot decide whether the name refers to a CTE, so a schema-qualified name never matches a CTE.

    Example: for `WITH x AS (SELECT * FROM t) INSERT INTO x SELECT 1`, `x` resolves to the table `t`.
    """
    probe = exp.select("*").from_(table.copy(), copy=False)
    if with_ := statement.args.get("with_"):
        probe.set("with_", with_.copy())

    _, source = traverse_scope(probe)[-1].selected_sources[table.alias_or_name]
    return _find_base_table(source)


def _find_base_table(source: exp.Table | Scope) -> exp.Table | None:
    """
    Find the base table behind a source, following CTE bodies and derived tables until a real table is reached.

    Example: for the CTE body `SELECT * FROM c1`, where `c1` is `SELECT * FROM t`, returns the table `t`.
    """
    if isinstance(source, exp.Table):
        return source

    selects = get_select_scopes(source)
    if len(selects) != 1 or not (from_ := selects[0].expression.args.get("from_")):
        return None
    if (entry := selects[0].selected_sources.get(from_.this.alias_or_name)) is None:
        return None
    return _find_base_table(entry[1])
