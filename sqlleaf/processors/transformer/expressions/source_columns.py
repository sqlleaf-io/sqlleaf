from __future__ import annotations

from sqlglot import exp
from sqlglot.errors import OptimizeError, SchemaError
from sqlglot.optimizer import normalize_identifiers
from sqlglot.optimizer.annotate_types import annotate_types
from sqlglot.optimizer.scope import Scope

from sqlleaf.mappings import ObjectMapping
from sqlleaf.processors.transformer import expander


def resolve_source_columns(alias: str, scope: Scope, object_mapping: ObjectMapping) -> list[str] | None:
    """
    Probe a FROM item's ordered columns without changing the original query.
    Return [] for a known empty source and None when names cannot safely be used.

    Example:
        SELECT j.* FROM (t JOIN u USING (a)) j yields ["a"] if both tables only have a.
    """
    try:
        while not (source := scope.selected_sources.get(alias)):
            if not scope.can_be_correlated or scope.parent is None:
                return None
            scope = scope.parent

        node, relation = source
        node = node.parent if isinstance(node.parent, exp.Subquery) else node
        identifier = node.args.get("alias")
        identifier = identifier.this if identifier else node.this if isinstance(node, exp.Table) else None
        identifier = identifier.copy() if isinstance(identifier, exp.Identifier) else exp.to_identifier(alias)
        probe = exp.select(exp.Column(this=exp.Star(), table=identifier), copy=False)
        for key in ("from_", "joins", "laterals"):
            value = scope.expression.args.get(key)
            if isinstance(value, list):
                probe.set(key, [item.copy() for item in value])
            elif value is not None:
                probe.set(key, value.copy())
        ctes = [source.expression.parent for source in scope.cte_sources.values()]
        ctes = [cte for cte in ctes if isinstance(cte, exp.CTE)]
        if ctes:
            recursive = any(cte.parent.args.get("recursive") for cte in ctes)
            probe.set("with_", exp.With(expressions=[cte.copy() for cte in ctes], recursive=recursive))

        dialect = object_mapping.dialect
        normalize_identifiers.normalize_identifiers(probe, dialect=dialect)
        _preserve_output_names(probe, dialect)
        annotate_types(probe, dialect=dialect, schema=object_mapping, overwrite_types=False)
        expander.qualify_function_columns(probe, object_mapping)
        expander.apply_qualify(probe, dialect, object_mapping, validate_columns=False)
    except (OptimizeError, SchemaError, ValueError):
        return None

    if all(isinstance(projection.unalias(), exp.Column) and not projection.is_star for projection in probe.selects):
        columns = probe.named_selects
        if len(columns) == len(set(columns)) == len(probe.selects) and not {"", "?column?"}.intersection(columns):
            return columns
    elif isinstance(relation, exp.Table) and isinstance(relation.this, exp.Identifier):
        query = object_mapping.lookup_table_query(relation, raise_on_missing=False)
        if query is not None and not query.get_column_defs() and not node.alias_column_names:
            return []
        if object_mapping.find_columns_for_table(relation, raise_on_missing=False) == {} and not node.alias_column_names:
            return []
    elif isinstance(relation, Scope) and isinstance(relation.expression, exp.Select) and not relation.expression.selects:
        return []
    return None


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
            alias.set("columns", alias.columns + [
                exp.to_identifier(f"column{i + 1}") for i in range(len(alias.columns), width)
            ])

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