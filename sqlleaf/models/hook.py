import typing as t

from sqlleaf.models.node import NodeAttributes


class Hook:
    def __init__[N: NodeAttributes](self, name: str, kind: type[N], func: t.Callable[[N], N | None]) -> None:
        self.name = name
        self.kind = kind
        self.func = func
