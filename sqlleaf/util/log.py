import functools
import inspect
import logging
import os
import typing as t

from sqlglot import exp

from sqlleaf.exception import SqlLeafException

logger = logging.getLogger("sqlleaf")

# Use via: LOG_TRANSFORMATIONS=1 uv run pytest tests/postgres/test_x.py -vvv -o log_cli=true --log-cli-level=DEBUG
LOG_TRANSFORMATIONS = os.environ.get("LOG_TRANSFORMATIONS", "").strip().lower() in ("1", "true", "yes", "on")

# Use via: CHECK_IDEMPOTENCY=1 uv run pytest tests/postgres/test_x.py
CHECK_IDEMPOTENCY = os.environ.get("CHECK_IDEMPOTENCY", "").strip().lower() in ("1", "true", "yes", "on")

_STATEMENT_PARAMETERS = ("statement", "expr")
_DIALECT_HOLDERS = ("self", "query", "mapping", "object_mapping")


def transformation[F: t.Callable[..., t.Any]](func: F) -> F:
    """
    Log the SQL after a function that modifies the expression tree, but only if the function changed it.

    Also checks idempotency.
    """
    signature = inspect.signature(func)

    @functools.wraps(func)
    def wrapper(*args: t.Any, **kwargs: t.Any) -> t.Any:
        log_transformations = LOG_TRANSFORMATIONS and logger.isEnabledFor(logging.DEBUG)
        if not log_transformations and not CHECK_IDEMPOTENCY:
            return func(*args, **kwargs)

        bound = signature.bind(*args, **kwargs)
        statement_name = _get_statement_name(bound.arguments)
        if statement_name is None:
            return func(*args, **kwargs)

        statement = bound.arguments[statement_name]
        dialect = _get_dialect(bound.arguments)
        before = _render_sql(statement, dialect)
        result = func(*args, **kwargs)
        after = _render_sql(statement, dialect)

        if log_transformations and before != after:
            logger.debug(f"Transformed by [{func.__qualname__}]: {after}")

        if not CHECK_IDEMPOTENCY:
            return result

        bound.arguments[statement_name] = statement
        second_result = func(*bound.args, **bound.kwargs)
        second_after = _render_sql(statement, dialect)

        if after != second_after:
            logger.error(f"[ONE]: {after}")
            logger.error(f"[TWO]: {second_after}")
            raise SqlLeafException(f"[{func.__qualname__}] is not idempotent.")

        return result

    return t.cast(F, wrapper)


def _get_statement_name(arguments: dict[str, t.Any]) -> str | None:
    """
    Return the name of the parameter holding the expression a transformation function was called with.
    """
    for name in _STATEMENT_PARAMETERS:
        if isinstance(arguments.get(name), exp.Expr):
            return name
    return None


def _render_sql(statement: exp.Expr, dialect: str | None) -> str:
    """
    Print a statement as SQL.
    """
    try:
        return statement.sql(dialect=dialect)
    except ValueError as error:
        if "Unsupported expression type" not in str(error):
            raise

        import sqlleaf.dialects.plpgsql.p_dialect  # Registers the plpgsql dialect with sqlglot

        return statement.sql(dialect="plpgsql")


def _get_dialect(arguments: dict[str, t.Any]) -> str | None:
    """
    Return the dialect of the arguments a transformation function was called with.
    """
    if isinstance(arguments.get("dialect"), str):
        return arguments["dialect"]

    for name in _DIALECT_HOLDERS:
        holder = arguments.get(name)
        holder = getattr(holder, "query", holder)
        if isinstance(dialect := getattr(holder, "dialect", None), str):
            return dialect
    return None
