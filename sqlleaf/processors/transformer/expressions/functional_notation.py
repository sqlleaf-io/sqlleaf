from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import traverse_scope

from sqlleaf.mappings import ObjectMapping
from sqlleaf.util.expression import build_row_field_access, find_enclosing, get_row_alias
from sqlleaf.util.type_resolver import get_row_type, is_system_function, lookup_type_fields, lookup_udf, resolve_expression_type


def rewrite_functional_notation_columns(statement: exp.Expr, mapping: ObjectMapping) -> None:
    """
    Resolve PostgreSQL's interchangeable field and function notation before star expansion.

    Examples:
        name(s) -> s.name              name(s.*) -> (s.*).name
        x(w.c) -> (w.c).x              (s.make_row).* -> (make_row(s.*)).*
    """
    if mapping.dialect != "postgres":
        return

    resolvers = {id(scope.expression): Resolver(scope, mapping) for scope in traverse_scope(statement)}
    for node in reversed(list(statement.find_all(exp.Anonymous, exp.Column))):
        if isinstance(node, exp.Anonymous):
            _rewrite_call_as_field_access(node, resolvers, mapping)
        elif node.table and not (node.is_star or node.db or node.catalog):
            _rewrite_column_as_function_call(node, resolvers, mapping)


def _rewrite_call_as_field_access(node: exp.Anonymous, resolvers: dict[int, Resolver], mapping: ObjectMapping) -> None:
    """
    Rewrite a single-argument call into field access when the argument is a composite.

    Example: name(s) -> s.name, x(w.c) -> (w.c).x
    """
    if len(node.expressions) != 1 or isinstance(node.parent, exp.Table) or (
        isinstance(node.parent, exp.Dot) and node.arg_key == "expression"
    ):
        return

    resolver = find_enclosing(node, resolvers)
    argument = node.expressions[0].unnest()
    field = node.this.copy() if isinstance(node.this, exp.Identifier) else exp.to_identifier(node.name.lower())
    row_alias = get_row_alias(argument, resolver)

    if row_alias is not None:
        if resolver.get_source_columns(row_alias.name).count(field.name) != 1:
            return
        argument_type = get_row_type(row_alias.name, resolver)
    else:
        argument_type = resolve_expression_type(argument, resolver, resolvers, mapping)
        if field.name not in lookup_type_fields(argument_type, mapping):
            return

    if is_system_function(field, mapping) or lookup_udf(node, argument_type, mapping):
        return

    if row_alias is not None and not argument.is_star:
        node.replace(build_row_field_access(argument, field, row_alias))
    else:
        node.replace(build_row_field_access(exp.Paren(this=argument.copy()), field, None))


def _rewrite_column_as_function_call(node: exp.Column, resolvers: dict[int, Resolver], mapping: ObjectMapping) -> None:
    """
    Rewrite a qualified column that is not a source column into a call taking the whole row.

    Example: s.name -> name(s.*) when `name` is not a column of `s`
    """
    resolver = find_enclosing(node, resolvers)
    if resolver is None or node.table not in resolver.scope.selected_sources:
        return

    columns = resolver.get_source_columns(node.table)
    if not columns or node.name in columns or "*" in columns:
        return

    argument = exp.Column(this=exp.Star(), table=node.args["table"].copy())
    call = exp.Anonymous(this=node.this.copy(), expressions=[argument])

    if is_system_function(node.this, mapping) or lookup_udf(call, get_row_type(node.table, resolver), mapping):
        node.replace(call)
