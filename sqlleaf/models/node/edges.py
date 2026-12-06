from __future__ import annotations

import logging
import typing as t
from dataclasses import dataclass
from enum import StrEnum

logger = logging.getLogger("sqlleaf")


class EdgeType(StrEnum):
    DIRECT = "DIRECT"  # The input is part of the output value
    INDIRECT = "INDIRECT"  # The input affects the output value but isn't part of it


class EdgeSubtype(StrEnum):
    """The subtypes of DIRECT and INDIRECT edges."""

    # DIRECT
    IDENTITY = "IDENTITY"  # The value is copied as is
    TRANSFORM = "TRANSFORMATION"  # The value is changed row by row, e.g. by a function or expression
    AGG = "AGGREGATION"  # The value is aggregated over multiple input rows

    # INDIRECT
    JOIN = "JOIN"  # The input is used in a join condition
    FILTER = "FILTER"  # The input is used in WHERE or HAVING
    GROUP_BY = "GROUP_BY"  # The output is aggregated based on the input
    SORT = "SORT"  # The output is ordered by the input
    WINDOW = "WINDOW"  # The input is used in PARTITION BY or ORDER BY of a window
    CONDITIONAL = "CONDITIONAL"  # The input is used in IF, CASE WHEN or COALESCE

    # UNKNOWN
    UNKNOWN = "UNKNOWN"


@dataclass(frozen=True)
class FunctionToEdgeMap:
    """
    Maps every argument of every function in a dialect to a type of transformation.
    Used to determine which edges/arguments are related to a function's output.
    """

    name: str
    args: t.Sequence[EdgeSubtype | None]

    def get_arg(self, arg_index: int) -> EdgeSubtype | None:
        """
        Returns the registered argument type (edge type) of a function at the position of an edge.
        """
        if arg_index >= len(self.args) or self.args[arg_index] is None:
            logger.debug(
                "Falling back to edge=TRANSFORM for function '%s' (requested arg=%s, max arg=%s)"
                % (self.name, arg_index, len(self.args))
            )
            return EdgeSubtype.TRANSFORM
        return self.args[arg_index]
