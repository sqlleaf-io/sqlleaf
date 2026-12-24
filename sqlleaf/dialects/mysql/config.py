import typing as t

from sqlglot import TokenType, exp
from sqlglot.dialects.mysql import MySQL

from sqlleaf.dialects.config import DialectConfig


class MySQLConfig(DialectConfig):
    DIALECT = "mysql"
    DEFAULT_PROCEDURE_LANGUAGE = "SQL"
    SUPPORTS_SELECT_INTO_TABLE = False

    def iter_default_column_names(self, elems: list[t.Any]) -> t.Generator[str]:
        """
        Generates the default column names of a VALUES list, which are 0-based in MySQL.

        Example: 2 elements -> `column_0, column_1`.
        """
        for i in range(len(elems)):
            yield f"column_{i}"


# Wrap a function parameter parser so that it also accepts IN, OUT, and INOUT parameter modes
def with_parameter_modes(parse_function_parameter: t.Callable) -> t.Callable:
    def _parse_function_parameter(self) -> exp.Expr | None:
        mode = self._match_texts(("INOUT", "IN", "OUT")) and self._prev.text.upper()
        parameter = parse_function_parameter(self)
        if mode and parameter:
            parameter.append(
                "constraints",
                exp.InOutColumnConstraint(input_=mode in ("IN", "INOUT"), output=mode in ("OUT", "INOUT")),
            )
        return parameter

    return _parse_function_parameter


# Monkeypatch sqlglot's MySQL parser so that MySQL procedure parameters also accept parameter modes
MySQL.Parser._parse_function_parameter = with_parameter_modes(MySQL.Parser._parse_function_parameter)


def _parse_user_defined_function_expression(self) -> exp.Block | exp.Expr | None:
    """
    Parse a MySQL function body that starts with BEGIN as a block, so that every statement is kept inside the function
    rather than only the first one.
    """
    if self._prev.token_type == TokenType.BEGIN:
        return self._parse_block()
    return _parse_user_defined_function_expression_default(self)


_parse_user_defined_function_expression_default = MySQL.Parser._parse_user_defined_function_expression
MySQL.Parser._parse_user_defined_function_expression = _parse_user_defined_function_expression

# Tokenize 'DECLARE' as a keyword so procedure variable declarations are parsed by sqlglot's declare parser rather than an exp.Column
MySQL.Tokenizer.KEYWORDS["DECLARE"] = TokenType.DECLARE

# MySQL supports 'SELECT ... INTO @var', so keep it as a SELECT rather than rewriting it to 'CREATE TABLE AS'
MySQL.Generator.SUPPORTS_SELECT_INTO = True
