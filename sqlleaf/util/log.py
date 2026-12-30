import functools
import inspect
import logging
import os
import typing as t

from sqlglot import exp

logger = logging.getLogger("sqlleaf")

# Use via: LOG_TRANSFORMATIONS=1 uv run pytest tests/postgres/test_x.py -vvv -o log_cli=true --log-cli-level=DEBUG
LOG_TRANSFORMATIONS = os.environ.get("LOG_TRANSFORMATIONS", "").strip().lower() in ("1", "true", "yes", "on")

_STATEMENT_PARAMETERS = ("statement", "expr")
_DIALECT_HOLDERS = ("self", "query", "mapping", "object_mapping")


def transformation[F: t.Callable[..., t.Any]](func: F) -> F:
    """
    Log the SQL after a function that modifies the expression tree, but only if the function changed it.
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
        before = _render_sql(statement, dialect)
        result = func(*args, **kwargs)
        transformed = result if isinstance(result, exp.Expr) else statement
        after = _render_sql(transformed, dialect)

        if before != after:
            logger.debug(f"Transformed by [{func.__qualname__}]: {after}")

        return result

    return t.cast(F, wrapper)


def _get_statement(arguments: dict[str, t.Any]) -> exp.Expr | None:
    """
    Return the expression a transformation function was called with.
    """
    for name in _STATEMENT_PARAMETERS:
        if isinstance(arguments.get(name), exp.Expr):
            return arguments[name]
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
