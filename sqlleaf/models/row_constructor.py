from __future__ import annotations

from dataclasses import dataclass, field

from sqlglot import exp
from sqlglot.optimizer.annotate_types import annotate_types

from sqlleaf import exception
from sqlleaf.processors.typing import type_resolver as ts
from sqlleaf.registry.mappings import ObjectMapping
from sqlleaf.util import expression
from sqlleaf.util.types import is_composite_type


@dataclass
class RowConstructor:
    """A record constructor `ROW(...)` or `(a, b)`, optionally cast to a named composite type.

    This wraps the live AST node rather than copying it, so the tree stays the source of truth. Only the composite
    type lookup is cached.

    Example:
        `ROW(a, b)::my_type` -> RowConstructor(node=ROW(a, b), cast=CAST(ROW(a, b) AS my_type))
    """

    node: exp.Anonymous | exp.Tuple
    mapping: ObjectMapping
    cast: exp.Cast | None = None
    _field_defs: list[exp.ColumnDef] | None = field(default=None, init=False, repr=False)

    @staticmethod
    def is_row(expr: exp.Expr | None) -> bool:
        """Whether the expression is a `ROW(...)` function or a tuple.

        Example: `ROW(1, 2)` -> True, `(1, 2)` -> True, `p.x` -> False
        """
        return isinstance(expr, exp.Tuple) or (expr is not None and expression.is_row_function(expr))

    @classmethod
    def from_expression(cls, expr: exp.Expr, mapping: ObjectMapping) -> RowConstructor | None:
        """Wrap a ROW, a tuple or a cast of either, ignoring parentheses.

        Example: `((ROW(1)::t))` -> RowConstructor(ROW(1), cast=CAST(ROW(1) AS t)), `p.x` -> None
        """
        expr = expr.unnest()
        cast = expr if isinstance(expr, exp.Cast) else None
        node = expr.this.unnest() if cast is not None else expr
        if isinstance(node, (exp.Anonymous, exp.Tuple)) and cls.is_row(node):
            return cls(node, mapping, cast)
        return None

    @property
    def items(self) -> list[exp.Expr]:
        """The constructor's arguments."""
        return self.node.expressions

    @items.setter
    def items(self, items: list[exp.Expr]) -> None:
        """Set the items, using `ROW(7)` rather than `(7)` for a one-field record.

        Example: setting `[7]` on the tuple `(1, 2)` -> `ROW(7)`
        """
        node = self.node
        if isinstance(node, exp.Tuple) and len(items) < 2 and not isinstance(node.parent, (exp.Values, exp.Insert)):
            self.node = node.replace(exp.Anonymous(this="ROW", expressions=items))
        else:
            node.set("expressions", items)

    @property
    def has_star(self) -> bool:
        """Whether any item is a star, e.g. `ROW(p.*)`."""
        return any(item.unnest().is_star for item in self.items)

    @property
    def is_function(self) -> bool:
        """Whether the node is a `ROW(...)` function rather than a tuple.

        Examples:
            `ROW(1, 2)` -> True,
            `(1, 2)` -> False
        """
        return isinstance(self.node, exp.Anonymous)

    @property
    def is_typed(self) -> bool:
        """Whether this is `ROW(..)::user_type`."""
        return self.cast is not None and self.is_function and is_composite_type(self.cast.to)

    @property
    def is_complete(self) -> bool:
        """Whether this is `ROW(..)::user_type` with no star items, so its fields can be read directly.

        Example: `ROW(a, b)::t` -> True, `ROW(p.*)::t` -> False, `ROW(a, b)` -> False
        """
        return self.is_typed and not self.has_star

    @property
    def field_defs(self) -> list[exp.ColumnDef]:
        """The cast type's declared fields, looked up once; empty when uncast or unknown."""
        if self._field_defs is None:
            to = self.cast.to if self.cast is not None else None
            if to is None:
                self._field_defs = []
            else:
                self._field_defs = ts.lookup_composite_fields(to, self.mapping) or []
        return self._field_defs

    @property
    def field_names(self) -> list[str]:
        """The declared field names, or Postgres' `f1..fn` for an uncast record.

        Example: `ROW(a, b)` -> `["f1", "f2"]`; `ROW(a, b)::t` with `t(x, y)` -> `["x", "y"]`
        """
        if self.cast is None:
            return [expression.build_field_name(i + 1) for i in range(len(self.items))]
        return [field_def.name for field_def in self.field_defs]

    def get_field_index(self, name: str) -> int:
        """Find the position of a field.

        Example: given `ROW(a, b)::t` with `t(x, y)`: `"y"` -> 1, `"z"` -> None
        """
        names = self.field_names
        if name not in names:
            if self.cast is not None and not self.field_defs:
                exception.raise_error(
                    exception.MappingError,
                    f"Could not find type '{self.cast.to.sql()}'. Did you forget to define a 'CREATE TYPE' statement?",
                )
            exception.raise_error(exception.MappingError, f"Field '{name}' not found in '{self.node.sql()}'.")
        return names.index(name)

    def extract_field(self, index: int) -> exp.Expr:
        """Copy the item at `index`, cast to its field's declared type when the row is cast.

        Example: given `ROW(1.5, 'a')::t` with `t(x INT, y TEXT)`: `0` -> `CAST(1.5 AS INT)`
        """
        item = self.items[index].copy()
        if self.cast is not None and index < len(self.field_defs):
            item = _cast_to_field_type(item, self.field_defs[index])
        return item

    def extract_fields(self) -> list[exp.Expr]:
        """Copy every item, each cast to its field's type, e.g. for `(ROW(a, b)::t).*`.

        Example: given `ROW(1.5, 'a')::t` with `t(x INT, y TEXT)` -> `[CAST(1.5 AS INT), 'a']`
        """
        return [self.extract_field(i) for i in range(min(len(self.items), len(self.field_names)))]


def _cast_to_field_type(item: exp.Expr, field_def: exp.ColumnDef) -> exp.Expr:
    """Wrap a ROW() item in a cast to the declared type of the field it populates.

    `ROW(..)::t` converts every item to its field's type, so `(ROW(1.5)::t).x` is `2` when `x` is an INT. The cast is
    omitted only when the item is NULL or its type is known to already match.

    Examples:
        Given `CREATE TYPE t AS (x INT, y TEXT)`:
        `1.5` for field `x` -> `CAST(1.5 AS INT)`
        `25` for field `x` -> `25`
        `a` (type unknown) for field `x` -> `CAST(a AS INT)`
    """
    kind = field_def.args.get("kind")
    if not isinstance(kind, exp.DataType) or isinstance(item.unnest(), exp.Null):
        return item

    if isinstance(item, exp.Cast) and item.to == kind:
        return item

    item_type = annotate_types(item.copy(), dialect="postgres").type

    if item_type is not None and not item_type.is_type(exp.DType.UNKNOWN):
        both_text = item_type.this in exp.DataType.TEXT_TYPES and kind.this in exp.DataType.TEXT_TYPES
        if both_text or item_type.is_type(kind):
            return item

    return exp.Cast(this=item, to=kind.copy())
