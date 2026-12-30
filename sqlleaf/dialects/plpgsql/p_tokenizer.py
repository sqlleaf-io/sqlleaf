from enum import IntEnum
from typing import Any, cast

from sqlglot import tokenizer_core
from sqlglot.tokens import TokenType as BaseTokenType

# Monkey patch sqlglot's tokenizer with PL/pgSQL keywords
tt = tokenizer_core.TokenType
PLPGSQL_CUSTOM_TOKEN_NAMES = (
    "ASSERT",
    "BY",
    "CLOSE",
    "CONTINUE",
    # Synthetic tokens (not keywords)
    "LABEL_BEGIN",  # <<
    "LABEL_END",    # >>
    "DDOT",
    "EXIT",
    "FOREACH",
    "IF",
    "LOOP",
    "MOVE",
    "OPEN",
    "PERFORM",
    "RAISE",
    "RETURN",
    "REVERSE",
    "WHILE",
)
PLPGSQL_KEYWORD_TOKEN_NAMES = (
    *(token for token in PLPGSQL_CUSTOM_TOKEN_NAMES if token not in {"DDOT", "LABEL_BEGIN", "LABEL_END"}),
    "DECLARE",
    "GET",
)
token_dict = {m.name: m.value for m in BaseTokenType}  # A different name avoids type errors

next_value = max(token_dict.values()) + 1
for token in PLPGSQL_CUSTOM_TOKEN_NAMES:
    token_dict[token] = next_value
    next_value += 1

TokenType = cast(Any, IntEnum)('TokenType', token_dict)  # Members are built at runtime, so mypy cannot see them
