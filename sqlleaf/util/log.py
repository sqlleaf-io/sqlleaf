import functools
import inspect
import logging
import os
import typing as t

from sqlglot import exp

logger = logging.getLogger("sqlleaf")

# Off by default as it is too heavy on the logs. Turn on, on demand, from the CLI, e.g.:
#   LOG_TRANSFORMATIONS=1 uv run pytest tests/postgres/test_x.py -vvv -o log_cli=true --log-level=DEBUG
LOG_TRANSFORMATIONS = os.environ.get("LOG_TRANSFORMATIONS", "").strip().lower() in ("1", "true", "yes", "on")

_STATEMENT_PARAMETERS = ("statement", "expr", "expression")
_DIALECT_HOLDERS = ("self", "query", "mapping", "object_mapping")


def transformation[F: t.Callable[..., t.Any]](func: F) -> F:
    """
    Log the SQL after a function that modifies the expression tree, but only if the function changed it.

    Does nothing unless `LOG_TRANSFORMATIONS` is set (environment variable `SQLLEAF_LOG_TRANSFORMATIONS`) and the
    "sqlleaf" logger is at DEBUG level. The function must take the expression as `statement`, `expr` or `expression`.
    It may mutate the expression in place or return a new one.

    Example:
        @transformation
        def convert_tuples_to_rows(statement: exp.Expr, dialect: str) -> None: ...

        # Log line: "Transformed by convert_tuples_to_rows: SELECT ROW(1, 2)"
    """
    signature = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args: t.Any, **kwargs: t.Any) -> t.Any:
        if not LOG_TRANSFORMATIONS or not logger.isEnabledFor(logging.DEBUG):
            return func(*args, **kwargs)

        arguments = signature.bind(*args, **kwargs).arguments
        statement = _get_statement(arguments)
        if statement is None:
            return func(*args, **kwargs)

        dialect = _get_dialect(arguments)
        before = statement.sql(dialect=dialect)
        result = func(*args, **kwargs)
        transformed = result if isinstance(result, exp.Expr) else statement
        after = transformed.sql(dialect=dialect)
        if before != after:
            logger.debug(f"Transformed by [{func.__qualname__}]: {after}")
        return result

    return wrapper


def _get_statement(arguments: dict[str, t.Any]) -> exp.Expr | None:
    """
    Return the expression a transformation function was called with.

    Example: `{"self": ..., "statement": Select(...)}` -> `Select(...)`
    """
    for name in _STATEMENT_PARAMETERS:
        if isinstance(arguments.get(name), exp.Expr):
            return arguments[name]
    return None


def _get_dialect(arguments: dict[str, t.Any]) -> str | None:
    """
    Return the dialect of the arguments a transformation function was called with.

    Example: `{"self": <BaseQueryTransformer>}` -> `"postgres"` (via `self.query.dialect`)
    """
    if isinstance(arguments.get("dialect"), str):
        return arguments["dialect"]
    for name in _DIALECT_HOLDERS:
        holder = arguments.get(name)
        holder = getattr(holder, "query", holder)
        if isinstance(dialect := getattr(holder, "dialect", None), str):
            return dialect
    return None
