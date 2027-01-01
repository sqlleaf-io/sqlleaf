from __future__ import annotations

from sqlglot import exp

from sqlleaf.processors.transformer.expressions.source_columns import SourceColumnsCache, resolve_source_columns
from sqlleaf.processors.typing.type_annotator import CompositeTypeAnnotator
from sqlleaf.processors.typing.type_resolver import lookup_type_fields, lookup_udf
from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.util.expression import build_row_field_access, find_enclosing, get_row_alias
from sqlleaf.util.log import transformation
from sqlleaf.util.types import get_row_type


@transformation
def rewrite_functional_notation_columns(statement: exp.Expr, mapping: ObjectMapping) -> None:
    """
    Resolve PostgreSQL's interchangeable field and function notation before star expansion.

    Examples:
        name(s) -> s.name
        name(s.*) -> (s.*).name
        x(w.c) -> (w.c).x
        (s.make_row).* -> (make_row(s.*)).*
    """
    if mapping.dialect != "postgres":
        return

    annotator = CompositeTypeAnnotator(statement, mapping)
    cache: SourceColumnsCache = {}
    for node in reversed(list(statement.find_all(exp.Anonymous, exp.Column))):
        if isinstance(node, exp.Anonymous):
            if not _rewrite_returning_target_call(node, mapping):
                _rewrite_call_as_field_access(node, annotator, cache)

        elif isinstance(node, exp.Column) and node.table and not (node.is_star or node.db or node.catalog):
            _rewrite_column_as_function_call(node, annotator, cache)


def _rewrite_returning_target_call(node: exp.Anonymous, mapping: ObjectMapping) -> bool:
    """
    Rewrite a single-argument call on the DML target of a RETURNING clause into a qualified column.

    The target is outside any SELECT scope, so its alias is not a selected source and the call is not resolved there.

    Example: INSERT INTO target AS t ... RETURNING first_name(t) -> t.first_name
    """
    returning = node.find_ancestor(exp.Returning)
    if returning is None or not isinstance(returning.parent, (exp.Insert, exp.Delete)):
        return False

    if len(node.expressions) != 1 or not isinstance(node.expressions[0], exp.Column):
        return False

    dml = returning.parent
    target = dml.this.this if isinstance(dml.this, exp.Schema) else dml.this
    argument = node.expressions[0]
    if argument.table or argument.name != target.alias_or_name:
        return False

    field = exp.to_identifier(node.name.lower())
    if mapping.dialect_config.has_function(field.name, 1) or field.name not in mapping.get_column_types(target):
        return False

    node.replace(exp.Column(this=field, table=argument.this.copy()))
    return True


def _rewrite_call_as_field_access(
    node: exp.Anonymous, annotator: CompositeTypeAnnotator, cache: SourceColumnsCache
) -> None:
    """
    Rewrite a single-argument call into field access when the argument is a composite.

    Example: name(s) -> s.name, x(w.c) -> (w.c).x
    """
    if (
        len(node.expressions) != 1
        or isinstance(node.parent, exp.Table)
        or (isinstance(node.parent, exp.Dot) and node.arg_key == "expression")
    ):
        return

    mapping = annotator.mapping
    resolver = find_enclosing(node, annotator.resolvers)
    argument = node.expressions[0].unnest()
    field = exp.to_identifier(node.name.lower())
    row_alias = get_row_alias(argument, resolver)

    if resolver is not None and row_alias is not None:
        columns = resolve_source_columns(row_alias.name, resolver.scope, mapping, cache)
        if columns is None or columns.count(field.name) != 1:
            return
        argument_type = get_row_type(row_alias.name, resolver)
    else:
        argument_type = annotator.type_of(argument, resolver)
        if field.name not in lookup_type_fields(argument_type, mapping):
            return

    if mapping.dialect_config.has_function(field.name, 1) or lookup_udf(node, argument_type, mapping):
        return

    if row_alias is not None and not argument.is_star:
        node.replace(build_row_field_access(argument, field, row_alias))
    else:
        node.replace(build_row_field_access(exp.Paren(this=argument.copy()), field, None))


def _rewrite_column_as_function_call(
    node: exp.Column, annotator: CompositeTypeAnnotator, cache: SourceColumnsCache
) -> None:
    """
    Rewrite a qualified column that is not a source column into a call taking the whole row.

    Example: s.name -> name(s.*) when `name` is not a column of `s`
    """
    mapping = annotator.mapping
    resolver = find_enclosing(node, annotator.resolvers)
    if resolver is None or node.table not in resolver.scope.selected_sources:
        return

    argument = exp.Column(this=exp.Star(), table=node.args["table"].copy())
    call = exp.Anonymous(this=node.this.copy(), expressions=[argument])

    # Cheap function check first: probing the source's columns is expensive
    if not (
        mapping.dialect_config.has_function(node.this.name, 1)
        or lookup_udf(call, get_row_type(node.table, resolver), mapping)
    ):
        return

    columns = resolve_source_columns(node.table, resolver.scope, mapping, cache)
    if not columns or node.name in columns:
        return

    node.replace(call)
