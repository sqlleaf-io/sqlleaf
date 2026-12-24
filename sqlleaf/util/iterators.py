import sqlglot
from sqlglot import exp

from sqlleaf import exception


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
        exception.raise_error(exception.UnsupportedFeatureError, message=f"Unsupported language for procedure/function: {lang}")

    if dialect == "postgres" and lang == "PLPGSQL":
        dialect = language

    if isinstance(stmt, (exp.Literal, exp.Heredoc)):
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
