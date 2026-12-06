from __future__ import annotations

from sqlleaf.models.node import NodeAttributes, NodeKind


class SequenceNode(NodeAttributes):
    KIND = NodeKind.SEQUENCE

    def __init__(self, name: str, schema: str = "", catalog: str = "", subkind: str = "", data_type: str = ""):
        super().__init__(name=name, data_type=data_type)
        self.catalog = catalog
        self.schema = schema
        self.subkind = subkind

    @property
    def friendly_name(self) -> str:
        tokens = [self.catalog, self.schema, self.name]
        return self.wrap(".".join([tok for tok in tokens if tok]))

    def fields(self) -> dict[str, str]:
        f = {"type": self.data_type, "schema": self.schema, "catalog": self.catalog}
        if self.subkind:
            f["subkind"] = self.subkind
        return f
