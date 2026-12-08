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
    INACTIVE = auto()  # Data can no longer travel across it (e.g. from a DROP TABLE)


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
