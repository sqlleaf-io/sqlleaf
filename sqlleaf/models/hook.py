import typing as t

from sqlleaf.models.node import NodeAttributes


class Hook[N: NodeAttributes]:
    def __init__(self, name: str, kind: type[N], func: t.Callable[[N], N | None]) -> None:
        self.name = name
        self.kind = kind
        self.func = func
