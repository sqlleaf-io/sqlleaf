import hashlib
import typing as t


def unique[T: t.Hashable](sequence: list[T]) -> list[T]:
    """
    Return a list of unique elements in a list while preserving insertion order.
    """
    seen = set()
    return [x for x in sequence if not (x in seen or seen.add(x))]


def flatten(lst: list[t.Any]) -> list[t.Any]:
    """
    Flatten a potentially nested list into a single list.
    For example,
        [a, 1, [b, c]]
    returns
        [a, 1, b, c]
    """
    result = []
    for item in lst:
        if isinstance(item, list):
            result.extend(flatten(item))
        else:
            result.append(item)
    return result


def chunks[T](lst: list[T], n: int) -> list[list[T]]:
    """
    Return successive n-sized chunks from lst.
    """
    return [lst[i : i + n] for i in range(0, len(lst), n)]


def pluralize(count: int, singular: str, plural: str = "") -> str:
    """
    Return the count followed by the noun in the form that matches it.

    Examples:
        pluralize(1, "node") -> "1 node"
        pluralize(2, "query", "queries") -> "2 queries"
    """
    noun = singular if count == 1 else (plural or f"{singular}s")
    return f"{count} {noun}"


def short_sha256_hash(text: str) -> str:
    return hashlib.sha3_256(text.encode()).hexdigest()[:16]


def long_sha256_hash(text: str) -> str:
    return hashlib.sha3_256(text.encode()).hexdigest()
