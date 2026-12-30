from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer import normalize_identifiers
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.scope import Scope

from sqlleaf.processors.qualifier import qualifier
from sqlleaf.processors.qualifier.functions import qualify_function_columns
from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.util.scope import find_source_scope

SourceColumnsCache = dict[tuple[int, str], list[str] | None]


def resolve_source_columns(
    alias: str, scope: Scope, object_mapping: ObjectMapping, cache: SourceColumnsCache | None = None
) -> list[str] | None:
    """
    Probe a FROM item's ordered columns without changing the original query.
    Return [] for a known empty source and None when names cannot safely be used.

    Example:
        SELECT j.* FROM (t JOIN u USING (a)) j yields ["a"] if both tables only have a.

    Pass a `cache` dict to reuse results for the same scope and alias.
    """
    source_scope = find_source_scope(alias, scope)
    if source_scope is None:
        return None

    key = (id(source_scope.expression), alias)
    if cache is not None and key in cache:
        return cache[key]

    columns = _probe_source_columns(alias, source_scope, object_mapping)
    if cache is not None:
        cache[key] = columns

    return columns


def _probe_source_columns(alias: str, scope: Scope, object_mapping: ObjectMapping) -> list[str] | None:
    """
    Run the probe query for one FROM item.

    Example: for alias `t` in `SELECT t.a FROM t`, returns ["a"] when `t` has only column a.
    """

    node, relation = scope.selected_sources[alias]
    node = node.parent if isinstance(node.parent, exp.Subquery) else node

    probe = _build_probe(alias, node, scope)
    _qualify_probe(probe, object_mapping)

    if (columns := _get_usable_names(probe)) is not None:
        return columns

    return [] if _is_known_empty(node, relation, object_mapping) else None


def _build_probe(alias: str, node: exp.Expr, scope: Scope) -> exp.Select:
    """Build `SELECT alias.*` over a copy of the scope's FROM, JOINs, LATERALs and visible CTEs.

    Example:
        For `SELECT j.* FROM t JOIN u ON ... AS j`, yields `SELECT j.* FROM t JOIN u ...` with the same CTEs.
    """
    alias_node = node.args.get("alias")

    if alias_node:
        identifier = alias_node.this
    elif isinstance(node, exp.Table):
        identifier = node.this
    else:
        identifier = None

    identifier = identifier.copy() if isinstance(identifier, exp.Identifier) else exp.to_identifier(alias)
    probe = exp.select(exp.Column(this=exp.Star(), table=identifier), copy=False)

    for key in ("from_", "joins", "laterals"):
        value = scope.expression.args.get(key)

        if isinstance(value, list):
            probe.set(key, [item.copy() for item in value])
        elif value is not None:
            probe.set(key, value.copy())

    parent_ctes = [source.expression.parent for source in scope.cte_sources.values()]
    ctes = _find_referenced_ctes(probe, [cte for cte in parent_ctes if isinstance(cte, exp.CTE)])

    if ctes:
        recursive = any(isinstance(cte.parent, exp.With) and cte.parent.args.get("recursive") for cte in ctes)
        probe.set("with_", exp.With(expressions=[cte.copy() for cte in ctes], recursive=recursive))

    return probe


def _find_referenced_ctes(probe: exp.Select, ctes: list[exp.CTE]) -> list[exp.CTE]:
    """Keep only the CTEs the probe reaches by name, including those reached through other kept CTEs.

    Names are compared case-insensitively so unquoted references are never missed; an extra match is harmless.

    Example:
        For `WITH a AS (...), b AS (SELECT * FROM a), c AS (...)` with a probe over `b`, keeps `a` and `b` only.
    """
    by_name = {cte.alias_or_name.lower(): cte for cte in ctes}
    referenced = set()
    pending: list[exp.Expr] = [probe]

    while pending:
        for table in pending.pop().find_all(exp.Table):
            name = table.name.lower()
            if name in by_name and name not in referenced:
                referenced.add(name)
                pending.append(by_name[name])

    return [cte for cte in ctes if cte.alias_or_name.lower() in referenced]


def _qualify_probe(probe: exp.Select, object_mapping: ObjectMapping) -> None:
    """Normalize, annotate and qualify the probe in place so its star is expanded when the source is known.

    Example:
        `SELECT t.* FROM t` becomes `SELECT t.a AS a, t.b AS b FROM t` when `t` has columns a and b.
    """
    dialect = object_mapping.dialect_name

    normalize_identifiers.normalize_identifiers(probe, dialect=dialect)
    _preserve_output_names(probe, dialect)
    annotate_types(probe, dialect=dialect, schema=object_mapping, overwrite_types=False)
    qualify_function_columns(probe, object_mapping)
    qualifier.apply_qualify(probe, dialect, object_mapping, validate_columns=False)


def _get_usable_names(probe: exp.Select) -> list[str] | None:
    """Return the probe's output names if they are all plain, unique, named columns.

    Example:
        `SELECT t.a AS a, t.b AS b` yields ["a", "b"]; `SELECT t.a, t.a` and `SELECT t.*` yield None.
    """
    if not all(isinstance(projection.unalias(), exp.Column) and not projection.is_star for projection in probe.selects):
        return None

    columns = probe.named_selects
    if len(columns) == len(set(columns)) == len(probe.selects) and not {"", "?column?"}.intersection(columns):
        return columns

    return None


def _is_known_empty(node: exp.Expr, relation: exp.Expr | Scope, object_mapping: ObjectMapping) -> bool:
    """Check whether a FROM item is known to have no columns, as opposed to having unknown ones.

    Example:
        A table created with no column definitions is known empty; an unregistered table is not.
    """
    if isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
        if node.alias_column_names:
            return False

        query = object_mapping.lookup_table_query(relation, raise_on_missing=False)
        if query is not None and not query.get_column_defs():
            return True

        return object_mapping.find_columns_for_table(relation, raise_on_missing=False) == {}

    return (
        isinstance(relation, Scope) and isinstance(relation.expression, exp.Select) and not relation.expression.selects
    )


def _preserve_output_names(probe: exp.Select, dialect: str) -> None:
    """Keep PostgreSQL's implicit names in the probe, e.g. `?column?` instead of `_col_0`.

    Example:
        `SELECT (SELECT 1 + 2)` keeps the inner projection named `?column?`.
    """
    if dialect != "postgres":
        return

    for values in probe.find_all(exp.Values):
        alias = values.args.get("alias")

        if isinstance(values.parent, exp.Subquery) and isinstance(values.parent.parent, exp.Lateral):
            alias = values.parent.parent.args.get("alias")

        if alias and values.expressions:
            width = len(values.expressions[0].expressions)
            alias.set(
                "columns",
                alias.columns + [exp.to_identifier(f"column{i + 1}") for i in range(len(alias.columns), width)],
            )

    for select in probe.find_all(exp.Select):
        if select is probe:
            continue

        for projection in select.expressions[:]:
            value = projection.unnest()
            if isinstance(projection, exp.Alias) or value.is_star or isinstance(value, exp.Column):
                continue

            name = _get_implicit_projection_name(value) or exp.to_identifier("?column?", quoted=True)
            projection.replace(exp.Alias(this=projection.copy(), alias=name))


def _get_implicit_projection_name(value: exp.Expr) -> exp.Identifier | None:
    """Get an implicit PostgreSQL column name when known, e.g. `LOWER(x)` gives `lower`.

    Example:
        `LOWER(name)` yields the identifier `lower`.
    """
    while isinstance(value, exp.Cast):
        value = value.this.unnest()
    if isinstance(value, exp.Dot):
        value = value.expression
    if isinstance(value, exp.Identifier):
        return value.copy()
    if isinstance(value, exp.Column):
        return value.this.copy()
    if isinstance(value, exp.Anonymous):
        return value.this.copy() if isinstance(value.this, exp.Identifier) else exp.to_identifier(value.name)
    if isinstance(value, exp.Func):
        name, paren, _ = value.sql(dialect="postgres").partition("(")
        if paren and name.isidentifier():
            return exp.to_identifier(name.lower())
    return None
