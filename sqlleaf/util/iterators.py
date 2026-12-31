import typing as t

import sqlglot
from sqlglot import exp

from sqlleaf import exception
from sqlleaf.util import routines


def default_column_index_iterator(dialect: str, elems: list[t.Any]) -> t.Generator[str]:
    """
    Generates default columns defined for a specific SQL dialect.

    Example: 2 elements -> `column_0, column_1` for mysql, `column1, column2` otherwise.
    """
    for i in range(len(elems)):
        yield f"column_{i}" if dialect == "mysql" else f"column{i + 1}"


SUPPORTED_LANGUAGES = [
    "SQL",
    "PLPGSQL",
]


def iter_inner_statements(stmt: exp.Expr, dialect: str, wrap: bool = False, language: str = "SQL") -> list[exp.Expr]:
    """
    Iterate over the inner statements of a given expression.
    """
    lang = language.upper()
    if language.upper() not in SUPPORTED_LANGUAGES:
        exception.raise_error(
            exception.UnsupportedFeatureError, message=f"Unsupported language for procedure/function: {lang}"
        )

    if dialect == "postgres" and lang == "PLPGSQL":
        dialect = language

    if routines.is_sql_text_expression(stmt):
        body_text = stmt.this.strip()
        parsed = sqlglot.parse(body_text, dialect=dialect)
        return [p for p in parsed if p is not None]
    if isinstance(stmt, exp.Block):
        return stmt.expressions
    if isinstance(stmt, exp.Return):
        return [exp.select(stmt.this)]

    if wrap:
        return [exp.select(stmt)]
    return [stmt]
