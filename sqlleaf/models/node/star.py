from __future__ import annotations

from sqlleaf.models.node import NodeAttributes, NodeKind


class StarNode(NodeAttributes):
    KIND = NodeKind.STAR
    WITH_POSITIONS = True

    def __init__(self) -> None:
        super().__init__(name="*")

    def fields(self) -> dict[str, str]:
        return {}
