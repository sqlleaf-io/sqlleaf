from __future__ import annotations

from sqlglot import exp

from sqlleaf.util.log import transformation
from sqlleaf.mappings import ObjectMapping
from sqlleaf.processors.binder import RelationBinder
from sqlleaf.util.expression import build_row_field_access, find_enclosing_scope
from sqlleaf.processors.typing.type_annotator import CompositeTypeAnnotator
from sqlleaf.processors.typing.type_resolver import get_row_type, is_system_function, lookup_type_fields, lookup_udf


@transformation
def rewrite_functional_notation_columns(statement: exp.Expr, mapping: ObjectMapping, binder: RelationBinder | None = None) -> None:
    """
    Rewrite PostgreSQL's interchangeable field and function notation before star expansion.

    Convert 'column(table)' -> 'table.column'
    Convert 'table.function' -> 'function(table')

    Examples:
        name(s) -> s.name
        name(s.*) -> (s.*).name
        x(w.c) -> (w.c).x
        (s.make_row).* -> (make_row(s.*)).*
    """
    if mapping.dialect != "postgres":
        return

    binder = binder or RelationBinder(statement, mapping)
    annotator = CompositeTypeAnnotator(statement, mapping, binder)

    for node in reversed(list(statement.find_all(exp.Anonymous, exp.Column))):
        if isinstance(node, exp.Anonymous):
            _rewrite_call_as_field_access(node, annotator, binder)
        elif node.table and not (node.is_star or node.db or node.catalog):
            _rewrite_column_as_function_call(node, annotator, binder)


def _rewrite_call_as_field_access(node: exp.Anonymous, annotator: CompositeTypeAnnotator, binder: RelationBinder) -> None:
    """
    Rewrite a single-argument call into field access when the argument is a composite.

    Example: name(s) -> s.name, x(w.c) -> (w.c).x
    """
    if len(node.expressions) != 1 or isinstance(node.parent, exp.Table) or (
        isinstance(node.parent, exp.Dot) and node.arg_key == "expression"
    ):
        return

    mapping = annotator.mapping
    resolver = find_enclosing_scope(node, annotator.resolvers)
    argument = node.expressions[0].unnest()
    field = node.this.copy() if isinstance(node.this, exp.Identifier) else exp.to_identifier(node.name.lower())
    row_source = binder.find_whole_row_reference(argument, resolver.scope) if resolver is not None else None
    row_alias = None

    if row_source is not None:
        row_alias, symbol = row_source
        if symbol.columns is None or symbol.columns.count(field.name) != 1:
            return
        argument_type = get_row_type(symbol)
    else:
        argument_type = annotator.type_of(argument, resolver)
        if field.name not in lookup_type_fields(argument_type, mapping):
            return

    if is_system_function(field, mapping) or lookup_udf(node, argument_type, mapping):
        return

    if row_alias is not None and not argument.is_star:
        node.replace(build_row_field_access(argument, field, row_alias))
    else:
        node.replace(build_row_field_access(exp.Paren(this=argument.copy()), field, None))


def _rewrite_column_as_function_call(node: exp.Column, annotator: CompositeTypeAnnotator, binder: RelationBinder) -> None:
    """
    Rewrite a qualified column that is not a source column into a call taking the whole row.

    Example: s.name -> name(s.*) when `name` is not a column of `s`
    """
    mapping = annotator.mapping
    resolver = find_enclosing_scope(node, annotator.resolvers)
    symbol = binder.symbol_for_alias(node.table, resolver.scope) if resolver is not None else None
    if symbol is None:
        return

    argument = exp.Column(this=exp.Star(), table=node.args["table"].copy())
    call = exp.Anonymous(this=node.this.copy(), expressions=[argument])

    # Cheap function check first: probing the source's columns is expensive
    if not (is_system_function(node.this, mapping) or lookup_udf(call, get_row_type(symbol), mapping)):
        return

    columns = symbol.columns
    if not columns or node.name in columns or "*" in columns:
        return

    node.replace(call)
