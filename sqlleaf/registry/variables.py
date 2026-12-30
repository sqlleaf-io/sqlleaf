from __future__ import annotations

import logging
import typing as t
from dataclasses import dataclass, field

from sqlglot import exp

from sqlleaf import exception
from sqlleaf.dialects.plpgsql import pgexp
from sqlleaf.models import query as q

logger = logging.getLogger("sqlleaf")


@dataclass
class ParamBinding:
    """One parameter's binding for the lifetime of a single CALL."""

    value: exp.Expr
    mode: t.Literal["IN", "OUT", "INOUT"]
    arg_name: str | None = None

    @property
    def is_input(self) -> bool:
        return self.mode in ("IN", "INOUT")

    @property
    def is_output(self) -> bool:
        return self.mode in ("OUT", "INOUT")


@dataclass
class VariableScope:
    """Holds variables related to one CALL statement.

    The two are separated because they have different lifetimes:
    - blocks are created and destroyed along with a BEGIN block
    - bindings are kept across all blocks at its level and below
    """

    # A stack of DECLARE/BEGIN blocks. Holds variable names mapped to their current values.
    blocks: list[dict[str, exp.Expr]] = field(default_factory=lambda: [{}])
    # Parameters passed to a CALL(). Holds parameter names mapped to their bound values. Used for OUT/INOUT write-back
    bindings: dict[str, ParamBinding] = field(default_factory=dict)


class Variables:
    """
    Tracks the state of every variable currently available to SQL statements.
    """

    def __init__(self) -> None:
        # An initial scope exists for the top-level statements
        self.scopes: list[VariableScope] = [VariableScope()]

    @property
    def _active_blocks(self) -> list[dict[str, exp.Expr]]:
        return self.scopes[-1].blocks

    @property
    def _active_bindings(self) -> dict[str, ParamBinding]:
        return self.scopes[-1].bindings

    def push_block(self) -> None:
        """Enter a new DECLARE/BEGIN block."""
        self._active_blocks.append({})

    def pop_block(self) -> None:
        """Leave the current DECLARE/BEGIN block."""
        if self._active_blocks:
            self._active_blocks.pop()

    def push_scope(self, bindings: dict[str, ParamBinding]) -> None:
        """Enter a CALL boundary."""
        self.scopes.append(VariableScope(bindings=bindings))

    def pop_scope(self, write_back: bool = True) -> None:
        """Leave the current CALL boundary, optionally writing OUT/INOUT values back to the caller."""
        if len(self.scopes) == 1:
            raise exception.MappingError("Cannot pop the base variable scope")
        scope = self.scopes.pop()
        if write_back:
            for binding in scope.bindings.values():
                if binding.is_output and binding.arg_name is not None:
                    self.set_variable(binding.arg_name, binding.value)

    def declare_variable(self, name: str, value: exp.Expr | None = None) -> None:
        """Declare a variable in the current (innermost) block."""
        val = value if value is not None else exp.Null()
        self._active_blocks[-1][name] = val
        logger.debug(f"Declared variable: {name} := {val}")

    def set_variable(self, name: str, value: exp.Expr, declare: bool = False) -> None:
        """
        Assign a variable in the nearest block where it was declared.
        """
        for block in reversed(self._active_blocks):
            if name in block:
                block[name] = value
                logger.debug(f"Set variable value: {name} := {value}")
                return

        binding = self._active_bindings.get(name)
        if binding is not None:
            binding.value = value
            return

        if declare:
            self.declare_variable(name, value)
            return

        raise exception.MappingError(f'"{name}" is not a known variable')

    def get_variable(self, name: str, raise_on_missing: bool = True) -> exp.Expr | None:
        """Resolve a variable by searching from innermost block outward, then the call's bindings."""
        for block in reversed(self._active_blocks):
            if name in block:
                return block[name]

        binding = self._active_bindings.get(name)
        if binding is not None:
            return binding.value

        if raise_on_missing:
            raise exception.MappingError(f"Could not find value for variable: {name}")

        return None

    def get_variables(self) -> dict[str, exp.Expr]:
        """Get all variables currently visible."""
        return self.get_scope()

    def get_variables_for(self, expressions: list[exp.Expr]) -> list[exp.Expr]:
        """
        Given a list of expressions as keys, fetch their values from the variable scope if they exist.

        Example:
            expressions = [ Literal[42], Column[name] ]
            variable scope = { Column[name] -> Literal['john'] }
            ->
            [ Literal['john'] ]
        """
        resolved = []
        for expr in expressions:
            if isinstance(expr, exp.Column) and not expr.table:
                variable = self.get_variable(expr.name, raise_on_missing=False)

                if variable is not None:
                    resolved.append(variable.copy())
                    continue

            resolved.append(expr)
        return resolved

    def get_scope(self) -> dict[str, exp.Expr]:
        """Return the current block dict (innermost)."""
        return self._active_blocks[-1]



def set_variables_in_scope(query: q.Query) -> None:
    """
    Set variables for this scope in the variable stack (VS).
    """
    if isinstance(query, q.AssignmentQuery):
        # `my_var := 42`
        name = query.get_key()
        value = query.get_value()

        if query.is_declaration:
            query.object_mapping.variables.declare_variable(name=name, value=value)
        else:
            query.object_mapping.variables.set_variable(name=name, value=value)

    elif isinstance(query, q.SelectQuery):
        original_stmt = query.get_original_self().statement
        original_parent = original_stmt.parent

        if isinstance(original_parent, pgexp.PGForIn) and original_parent.args["query"] == original_stmt:
            # `FOR .. IN SELECT ..`
            name = original_parent.this.name
            value = query.statement
            query.object_mapping.variables.set_variable(name=name, value=value)

        elif isinstance(original_parent, pgexp.PGOpen) and original_parent.args.get("expression") == original_stmt:
            # `OPEN .. FOR SELECT ..`
            name = original_parent.this.name
            value = query.statement
            query.object_mapping.variables.set_variable(name=name, value=value)

    elif isinstance(query, q.SelectIntoQuery):
        # `SELECT expr INTO @var`
        original_stmt = query.get_original_self().statement
        name = original_stmt.args["into"].this.this.this.name
        value = query.statement.expressions[0].unalias()
        query.object_mapping.variables.set_variable(name=name, value=value, declare=True)

    elif isinstance(query, q.FetchQuery):
        # FETCH <source> INTO <target>;
        # Look up the value for the key and write it to the new key.
        # TODO: should we just substitute the query as the variable?
        var_key: exp.Identifier = query.statement.this
        var_val = query.object_mapping.variables.get_variable(name=var_key.name)
        assert var_val is not None
        targets = query.statement.args["expressions"]

        if len(targets) == 1:
            query.object_mapping.variables.set_variable(name=targets[0].name, value=var_val)
        else:
            source_columns = var_val.selects if isinstance(var_val, exp.Query) else []

            for i, target in enumerate(targets):
                if isinstance(var_val, exp.Query) and i < len(source_columns):
                    value = exp.Dot(
                        this=var_val.subquery(),
                        expression=exp.to_identifier(source_columns[i].alias_or_name),
                    )
                else:
                    value = var_val

                query.object_mapping.variables.set_variable(name=target.name, value=value)

    elif isinstance(query, q.OpenQuery):
        source = query.source()
        assert source is not None
        query.object_mapping.variables.set_variable(name=query.target().name, value=source)
