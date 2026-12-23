from sqlleaf.core import Lineage as Lineage


def lineage(sql: str, dialect: str) -> Lineage:
    """
    Return the lineage of one or more SQL statements in a single Lineage holder.

    To incrementally add statements over multiple calls, instantiate Lineage() and call add().

    Example:
        lineage("INSERT INTO b SELECT a FROM c", dialect="postgres")
    """
    return Lineage().add(sql=sql, dialect=dialect, on_error="error")
