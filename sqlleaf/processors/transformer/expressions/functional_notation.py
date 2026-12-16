from __future__ import annotations

from sqlglot import exp
from sqlglot.optimizer.resolver import Resolver
from sqlglot.optimizer.scope import Scope, traverse_scope

from sqlleaf import exception
from sqlleaf.mappings import ObjectMapping, match_callable_arguments
from sqlleaf.models.query import UserDefinedFunctionQuery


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
            if len(node.expressions) != 1 or isinstance(node.parent, exp.Table) or (
                isinstance(node.parent, exp.Dot) and node.arg_key == "expression"
            ):
                continue

            resolver = _find_resolver(node, resolvers)
            argument = node.expressions[0].unnest()
            field = node.this.copy() if isinstance(node.this, exp.Identifier) else exp.to_identifier(node.name.lower())
            row_alias = _get_row_alias(argument, resolver)
            if row_alias is not None:
                if resolver.get_source_columns(row_alias.name).count(field.name) != 1:
                    continue
                argument_type = _get_row_type(row_alias.name, resolver)
            else:
                argument_type = _get_expression_type(argument, resolver, mapping)
                if field.name not in _lookup_type_fields(argument_type, mapping):
                    continue

            if _is_system_function(field, mapping) or _lookup_udf(node, argument_type, mapping):
                continue
            if row_alias is not None and not argument.is_star:
                node.replace(exp.Column(this=field, table=row_alias.copy()))
            else:
                node.replace(exp.Dot(this=exp.Paren(this=argument.copy()), expression=field))

        elif node.table and not (node.is_star or node.db or node.catalog):
            resolver = _find_resolver(node, resolvers)
            if resolver is None or node.table not in resolver.scope.selected_sources:
                continue
            columns = resolver.get_source_columns(node.table)
            if not columns or node.name in columns or "*" in columns:
                continue
            argument = exp.Column(this=exp.Star(), table=node.args["table"].copy())
            call = exp.Anonymous(this=node.this.copy(), expressions=[argument])
            if _is_system_function(node.this, mapping) or _lookup_udf(call, _get_row_type(node.table, resolver), mapping):
                node.replace(call)

    parenthesize_function_stars(statement)


def rewrite_whole_row_field_access(statement: exp.Expr) -> None:
    """Lower a normalized `(p.*).b` field selection to `p.b` for qualification."""
    for dot in list(statement.find_all(exp.Dot)):
        row = dot.this.unnest()
        if isinstance(row, exp.Column) and row.is_star and row.table and isinstance(dot.expression, exp.Identifier):
            column = row.copy()
            column.set("this", dot.expression.copy())
            dot.replace(column)


def parenthesize_function_stars(statement: exp.Expr) -> None:
    """Keep `(f(...)).*` valid after optimization removes parentheses."""
    for dot in statement.find_all(exp.Dot):
        left = dot.this
        if isinstance(dot.expression, exp.Star) and (
            isinstance(left, exp.Func) or isinstance(left, exp.Dot) and isinstance(left.expression, exp.Func)
        ):
            dot.set("this", exp.Paren(this=left.copy()))


def _find_resolver(node: exp.Expr | None, resolvers: dict[int, Resolver]) -> Resolver | None:
    while node is not None:
        if id(node) in resolvers:
            return resolvers[id(node)]
        node = node.parent
    return None


def _get_row_alias(argument: exp.Expr, resolver: Resolver | None) -> exp.Identifier | None:
    if resolver is None:
        return None
    if isinstance(argument, exp.TableColumn):
        alias = argument.this
    elif isinstance(argument, exp.Column) and argument.is_star:
        alias = argument.args.get("table")
    elif isinstance(argument, exp.Column) and not argument.table:
        if (
            argument.name not in resolver.scope.selected_sources
            or argument.name in resolver.all_columns
            or resolver.has_unknown_sources
        ):
            return None
        alias = argument.this
    else:
        return None
    return alias if alias is not None and alias.name in resolver.scope.selected_sources else None


def _get_row_type(alias: str, resolver: Resolver) -> exp.DataType | None:
    _, source = resolver.scope.selected_sources[alias]
    if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
        return _build_composite_type(source)
    return None


def _get_expression_type(
    expression: exp.Expr, resolver: Resolver | None, mapping: ObjectMapping
) -> exp.DataType | None:
    expression = expression.unnest()
    if isinstance(expression, exp.Cast):
        return expression.to
    if isinstance(expression.type, exp.DataType) and expression.type.this == exp.DType.USERDEFINED:
        return expression.type
    if isinstance(expression, exp.Column) and resolver is not None and not expression.is_star:
        table = expression.args.get("table") or resolver.get_table(expression)
        if table is not None and table.name in resolver.scope.selected_sources:
            node, source = resolver.scope.selected_sources[table.name]
            if isinstance(source, exp.Table) and isinstance(source.this, exp.Identifier):
                columns = mapping.find_columns_for_table(source, raise_on_missing=False, ensure_data_types=True) or {}
                renamed = dict(zip(node.alias_column_names, columns))
                return columns.get(renamed.get(expression.name, expression.name))
            if isinstance(source, Scope):
                outputs = resolver.get_source_columns(table.name)
                if outputs.count(expression.name) == 1:
                    index = outputs.index(expression.name)
                    if index < len(source.expression.selects):
                        projection = source.expression.selects[index].unalias()
                        return projection.type if not isinstance(projection, exp.Cast) else projection.to
    return expression.type


def _lookup_type_fields(data_type: exp.DataType | None, mapping: ObjectMapping) -> set[str]:
    table = _get_composite_table(data_type)
    if table is None:
        return set()
    query = mapping.lookup_type_query(table, raise_on_missing=False) or mapping.lookup_table_query(
        table, raise_on_missing=False
    )
    return {column.name for column in query.get_column_defs()} if query else set()


def _get_composite_table(data_type: exp.DataType | None) -> exp.Table | None:
    if isinstance(data_type, exp.DataType) and data_type.this == exp.DType.USERDEFINED:
        return exp.to_table(data_type.sql(dialect="postgres"), dialect="postgres")
    return None


def _build_composite_type(table: exp.Table) -> exp.DataType:
    parts = [part.copy() for part in table.parts]
    kind = exp.Dot.build(parts) if len(parts) > 1 else parts[0]
    return exp.DataType.build(kind, udt=True)


def _is_system_function(name: exp.Identifier, mapping: ObjectMapping) -> bool:
    return mapping.dialect_config.has_function(name.name, 1)


def _lookup_udf(
    call: exp.Anonymous, argument_type: exp.DataType | None, mapping: ObjectMapping
) -> UserDefinedFunctionQuery | None:
    probe = call.copy()
    argument_types = [argument_type]
    if table := _get_composite_table(argument_type):
        # Column mappings can store a UDT's name as a string, while signatures use identifiers.
        argument_types = [_build_composite_type(table)]
        if table.db == mapping.current_user_schema:
            table.set("db", None)
            argument_types.append(_build_composite_type(table))
        elif not table.db:
            table.set("db", exp.to_identifier(mapping.current_user_schema))
            argument_types.append(_build_composite_type(table))

    for data_type in argument_types:
        probe.expressions[0].type = data_type
        try:
            udf = mapping.lookup_udf_call(probe)
        except exception.MappingError:
            continue
        if udf and match_callable_arguments(probe.expressions, udf.parameters):
            return udf
    return None
