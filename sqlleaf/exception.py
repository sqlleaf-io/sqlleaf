import logging
import os
import sys
from enum import StrEnum, auto
from types import TracebackType

logger = logging.getLogger("sqlleaf")


class ErrorLevel(StrEnum):
    ERROR = auto()
    WARN = auto()


ERROR_LEVEL = ErrorLevel.ERROR


def raise_error(cls: type, message: str) -> None:
    """
    Raise a custom exception based on the error level.
    """
    if ERROR_LEVEL == ErrorLevel.ERROR:
        raise cls(message).with_traceback(None)
    elif ERROR_LEVEL == ErrorLevel.WARN:
        logger.error(message)


def set_error_action(action: str) -> None:
    """
    Set the error level for exceptions ('error' or 'warn').
    """
    if action not in {level.value for level in ErrorLevel}:
        raise ValueError("The error action must be 'error' or 'warn'.")

    global ERROR_LEVEL
    ERROR_LEVEL = ErrorLevel(action)


class SqlGlotException(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)

        self.message = message

    def __str__(self) -> str:
        return "%s" % (self.message,)


class SqlLeafException(Exception):
    def __init__(self, message: str) -> None:
        super().__init__(message)

        self.message = message

    def __str__(self) -> str:
        return "%s" % (self.message,)


class InvalidQueryError(SqlLeafException):
    pass


class UnsupportedFeatureError(SqlLeafException):
    pass


class MappingError(SqlLeafException):
    pass


class GeneratorError(SqlLeafException):
    pass


class GraphError(SqlLeafException):
    pass


PRINT_FULL_EXCEPTION = False


def set_print_full_exception(enabled: bool) -> None:
    """
    Set whether uncaught exceptions print the full traceback instead of only the error type and message.
    """
    global PRINT_FULL_EXCEPTION
    PRINT_FULL_EXCEPTION = enabled


# ANSI escape codes for colored output
ANSI_RED = "\033[31m"
ANSI_RESET = "\033[0m"


def red_text(text: str) -> str:
    """
    Wrap text in ANSI red codes when stdout is a terminal.
    """
    if not sys.stdout.isatty():
        return text
    if os.name == "nt":
        # An empty shell command enables ANSI escape processing in Windows consoles
        os.system("")
    return f"{ANSI_RED}{text}{ANSI_RESET}"


def suppress_exception_message(kind: type[BaseException], message: BaseException, traceback: TracebackType | None) -> None:
    if not PRINT_FULL_EXCEPTION and SqlLeafException in kind.__bases__:
        # Short form
        print(red_text("{0}: {1}".format(kind.__name__, message)))
    else:
        # Regular form
        sys.__excepthook__(kind, message, traceback)


sys.excepthook = suppress_exception_message
