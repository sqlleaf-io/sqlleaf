import json
from functools import cache
from pathlib import Path


@cache
def get_system_objects(dialect: str) -> dict:
    """
    Read the static mapping of system schemas, and of system objects (tables and views) to their kind and column data types.
    """
    path = Path(__file__).parent / dialect / "system_objects" / "columns.json"
    if not path.exists():
        return {"schemas": [], "objects": {}}
    return json.loads(path.read_text())
