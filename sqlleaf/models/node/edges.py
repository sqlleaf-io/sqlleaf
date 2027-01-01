from __future__ import annotations

import logging
import typing as t
from dataclasses import dataclass
from enum import StrEnum, auto

logger = logging.getLogger("sqlleaf")


class EdgeType(StrEnum):
    """
    The types of edges between nodes.
    """

    DIRECT = auto()  # The input is part of the output value
    UNKNOWN = auto()


class EdgeSubtype(StrEnum):
    """
    The subtypes of edges.

    Examples:
    1. Given `SELECT SUBSTRING(a, b, c)`:
    we have a=TRANSFORM, b=CONTROL, c=CONTROL

    2. Given `SELECT a, MAX(b)
    we have a=IDENTITY, b=AGGREGATE
    """

    IDENTITY = auto()  # The value is copied as is
    TRANSFORM = auto()  # The value is changed row by row, e.g. by a function or expression
    AGGREGATE = auto()  # The value is aggregated over multiple input rows
    CONTROL = auto()  # The argument shapes the output but its content is not part of it
    UNKNOWN = auto()


class EdgeCategory(StrEnum):
    REGULAR = auto()  # A regular edge connecting two nodes
    MERGED = auto()  # An edge created from two or more edges


class EdgeState(StrEnum):
    ACTIVE = auto()  # Data flows across the edge normally
    INACTIVE = auto()  # Data has not yet flowed across it (e.g. an un-called procedure/view)
    DELETED = auto()  # Data can no longer travel across it (e.g. from a DROP TABLE)


class FieldOpKind(StrEnum):
    PUSH = auto()  # value enters a record: ROW argument i, or a stored leaf at field path p
    POP = auto()  # value leaves a record: field path p is selected (outermost first)
    CLEAR = auto()  # record is consumed by a function (any function, UDF or window function)


@dataclass(frozen=True)
class FieldOp:
    """
    One field operation on an edge. `path` is ordered outermost-first; None = unknown position.

    Given the expression `ROW('a','b','c')`,  it has paths `{ lit[a], lit[b], lit[c] } -> row[]`, a
    many-to-one relationship. Each of these literals are expressed as 'fields' inside the ROW.

    But when the row[] is loaded into a target, we get a Cartesian product of paths: every source loads
    into every target.

    To prevent this, we need to track which edges belong on which paths so that the correct paths are produced.

    During path traversal, we keep a stack of field positions, and each edge says how it changes the stack:
      - PUSH: value enters a record at a position (argument i of ROW(...)).
      - POP: value leaves a record via a field path, e.g. (expr).q.x.
      - CLEAR: a function consumes the record (any function, UDF or window function), so positions no longer apply.

    Example:
        INSERT INTO dest (v) SELECT ROW('a', ROW('b', 'c'))::val;
    where the type `val` is `(p text, q user(x text, y text))`, then:

    1. Set the indices in the stack
        a -> row1: push(0)
        b -> row2: push(0)
        c -> row2: push(1)
        row2 -> row1: push(1)

    2. Retrieve them
        row1 -> v:p: pop(0)
        row1 -> v:q.x: pop(1,0)
        row1 -> v:q.y: pop(1,1)

    'b' has stack [0, 1] at row1: pop(1,0) matches, so it reaches v:q.x; pop(0) mismatches, so it is pruned from v:p.

    Result: 3 correct paths (with the `row[]`s omitted)
        a -> v:p
        b -> v:q.x
        c -> v:q.y
    instead of 9 via cross-product.
    """

    kind: FieldOpKind
    path: tuple[int | None, ...] = ()

    def to_str(self) -> str:
        """Example: 'push(0)', 'pop(1,0)', 'clear'."""
        if self.kind == FieldOpKind.CLEAR:
            return "clear"
        return f"{self.kind}({','.join('?' if p is None else str(p) for p in self.path)})"


def resolve_subtype(*subtypes: EdgeSubtype | None) -> EdgeSubtype:
    """
    Combines the subtypes of chained edges into one subtype.
    Precedence: CONTROL > AGGREGATE > TRANSFORM > IDENTITY.
    None counts as TRANSFORM, like an unlabelled edge. Returns UNKNOWN if no subtype is known.
    """
    resolved = [EdgeSubtype.TRANSFORM if subtype is None else subtype for subtype in subtypes]
    for subtype in (
        EdgeSubtype.CONTROL,
        EdgeSubtype.AGGREGATE,
        EdgeSubtype.TRANSFORM,
        EdgeSubtype.IDENTITY,
    ):
        if subtype in resolved:
            return subtype
    return EdgeSubtype.UNKNOWN


@dataclass(frozen=True)
class FunctionToEdgeMap:
    """
    Maps every argument of every function in a dialect to a type of transformation.
    Used to determine which edges/arguments are related to a function's output.
    """

    name: str
    args: t.Sequence[EdgeSubtype]

    def get_arg(self, arg_index: int) -> EdgeSubtype:
        """
        Returns the registered argument type (edge type) of a function at the position of an edge.
        """
        if arg_index >= len(self.args):
            logger.debug(
                "Falling back to edge=UNKNOWN for function '%s' (requested arg=%s, max arg=%s)"
                % (self.name, arg_index, len(self.args))
            )
            return EdgeSubtype.UNKNOWN
        return self.args[arg_index]
