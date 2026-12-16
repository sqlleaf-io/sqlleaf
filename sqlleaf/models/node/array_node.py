from __future__ import annotations

from sqlleaf.models.node import NodeAttributes, NodeKind


class ArrayNode(NodeAttributes):
    """
    An array constructor, e.g. SELECT ARRAY[a, b] or SELECT ARRAY(SELECT a FROM t).
    """

    KIND = NodeKind.ARRAY
    WITH_POSITIONS = True

    def fields(self) -> dict[str, str]:
        return {"type": self.data_type}
