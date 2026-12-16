from __future__ import annotations

from sqlleaf.models.node import NodeAttributes, NodeKind


class StarNode(NodeAttributes):
    KIND = NodeKind.STAR
    WITH_POSITIONS = True

    def __init__(self, source: str = "") -> None:
        super().__init__(name="*")
        self.source = source

    def fields(self) -> dict[str, str]:
        return {"source": self.source} if self.source else {}

    @property
    def friendly_name(self) -> str:
        """Show the relation alias for a qualified star."""
        return self.wrap(self.source or self.name)
