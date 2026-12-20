from __future__ import annotations

from sqlleaf.models.node import NodeAttributes, NodeKind


class RowNode(NodeAttributes):
    """
    A record constructor, e.g. ROW('a', ROW('b', 'c'))::val.
    """

    KIND = NodeKind.ROW
    WITH_POSITIONS = True

    def __init__(self, row_fields: tuple[tuple[str, str], ...] = (), data_type: str = "") -> None:
        super().__init__(data_type=data_type)
        self.row_fields = row_fields

    def fields(self) -> dict[str, str]:
        f = {"type": self.data_type}
        if self.row_fields:
            f["fields"] = ",".join(f"{n}:{t}" for n, t in self.row_fields)
        return f
