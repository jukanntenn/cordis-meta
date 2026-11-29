"""Port of ``packages/core/src/logger.ts``."""

from __future__ import annotations

import enum
import json
import math
import re
import time
import traceback
import weakref
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, fields, replace
from typing import TYPE_CHECKING, Any, Literal, NotRequired, TypedDict

from .fiber import AsyncDisposable
from .service import resolve_intercept
from .utils import Tracker, hyphenate, is_object, member, to_number, to_string

if TYPE_CHECKING:
    from .context import Context
    from .fiber import Fiber

__all__ = [
    "Exporter",
    "Formatter",
    "Intercept",
    "Logger",
    "LoggerLevel",
    "LoggerMethod",
    "LoggerOptions",
    "LoggerService",
    "LoggerType",
    "Message",
    "c16",
    "c256",
    "default_formatters",
]

type LoggerType = Literal["error", "info", "warn", "debug"]

type LoggerMethod = Callable[..., None]

# (value, exporter, message) -> the replacement of the placeholder
type Formatter = Callable[[Any, Exporter, Message], Any]


class LoggerLevel(enum.IntEnum):
    ERROR = 0
    WARN = 1
    INFO = 2
    DEBUG = 3


@dataclass
class Message:
    sn: int
    ts: int
    name: str
    type: LoggerType
    level: int
    args: list[Any]
    fiber: weakref.ReferenceType[Fiber] | None = None


@dataclass
class Exporter:
    """A log sink with its preferences (JS: ``Exporter``)."""

    export: Callable[[Message], None]
    colors: int | None = None
    max_length: int | None = None
    levels: dict[str, int] | None = None
    formatters: dict[str, Formatter] | None = None


class Intercept(TypedDict):
    """JS: ``LoggerService.Intercept``."""

    name: NotRequired[str]
    level: NotRequired[int]


@dataclass
class LoggerOptions:
    name: str
    meta: dict[str, Any] = field(default_factory=dict)
    level: int | None = None


def _stringify_object(pairs: Iterable[tuple[Any, Any]]) -> str:
    """JS: a JSON object; the members whose value is ``undefined`` are left out."""
    members = []
    for key, item in pairs:
        text = _stringify(item)
        if text is not None:
            members.append(f"{_stringify(str(key))}:{text}")
    return "{" + ",".join(members) + "}"


def _stringify(value: Any) -> str | None:
    """JS: ``JSON.stringify(value)``, or ``None`` where it yields ``undefined``."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, complex)):
        number = to_number(value)
        return "null" if math.isnan(number) or math.isinf(number) else to_string(number)
    if isinstance(value, str):
        return json.dumps(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_stringify(item) or "null" for item in value) + "]"
    if callable(value):
        return None
    if isinstance(value, dict):
        return _stringify_object(value.items())
    namespace = getattr(value, "__dict__", None)
    if namespace is None:
        return "{}"
    return _stringify_object(namespace.items())


def _trunc(value: Any, exporter: Exporter, message: Message) -> str:
    number = to_number(value)
    return "NaN" if math.isnan(number) else to_string(math.trunc(number))


def _number(value: Any, exporter: Exporter, message: Message) -> str:
    number = to_number(value)
    if math.isnan(number):
        return "NaN"
    if math.isinf(number):
        return "Infinity" if number > 0 else "-Infinity"
    return to_string(number)


def _json(value: Any, exporter: Exporter, message: Message) -> str:
    return to_string(_stringify(value))


default_formatters: dict[str, Formatter] = {
    "s": lambda value, exporter, message: to_string(value),
    "d": _trunc,
    "i": _trunc,
    "f": _number,
    "o": _json,
    "O": _json,
    "c": lambda value, exporter, message: "",
    "C": lambda value, exporter, message: Logger.color(
        exporter, Logger.code(message.name, exporter.colors), value
    ),
}


_MESSAGE_FIELDS = frozenset(item.name for item in fields(Message))


def aggregate_errors(error: BaseException) -> list[BaseException] | None:
    """The members of an aggregate error (JS: ``error.errors`` of an `AggregateError`), or ``None``
    if `error` aggregates nothing. Python's aggregate is the `ExceptionGroup`."""
    errors = getattr(error, "exceptions", None)
    return errors if isinstance(errors, (list, tuple)) else None


class Logger:
    @staticmethod
    def color(exporter: Exporter, code: int, value: Any, decoration: str = "") -> str:
        colors = member(exporter, "colors")
        if not colors:
            return "" + to_string(value)
        color = to_string(code) if code < 8 else "8;5;" + to_string(code)
        decoration = decoration if colors >= 2 else ""
        return f"\u001b[3{color}{decoration}m{to_string(value)}\u001b[0m"

    @staticmethod
    def code(name: str, level: int | None = None) -> int:
        hash_ = 0
        for char in name:
            hash_ = ((hash_ << 3) - hash_ + ord(char) + 13) & 0xFFFFFFFF
            if hash_ >= 0x80000000:
                hash_ -= 0x100000000
        colors = [] if not level else c256 if level >= 2 else c16
        return colors[abs(hash_) % len(colors)]

    @staticmethod
    def format(exporter: Exporter, message: Message) -> str:
        args = list(message.args)
        if args and isinstance(args[0], BaseException):
            args[0] = "".join(traceback.format_exception(args[0])) or str(args[0])
            args.insert(0, "%s")
        elif not args or not isinstance(args[0], str):
            args.insert(0, "%o")

        format = args.pop(0)

        def replace(match: re.Match[str]) -> str:
            if match.group(0) == "%%":
                return "%"
            char = match.group(1)
            formatter = (member(exporter, "formatters") or {}).get(char) or default_formatters.get(
                char
            )
            if formatter is not None:
                value = args.pop(0) if args else None
                return to_string(formatter(value, exporter, message))
            return match.group(0)

        format = re.sub(r"%([a-zA-Z%])", replace, format)

        o_formatter = (member(exporter, "formatters") or {}).get("o") or default_formatters["o"]
        for arg in args:
            if is_object(arg):
                arg = o_formatter(arg, exporter, message)
            format += " " + to_string(arg)

        max_length = member(exporter, "max_length", None)
        max_length = 10240 if max_length is None else max_length
        lines = re.split(r"\r?\n", format)
        return "\n".join(
            line[:max_length] + ("..." if len(line) > max_length else "") for line in lines
        )

    def __init__(self, options: LoggerOptions, service: LoggerService) -> None:
        self.name = options.name
        self.meta = options.meta
        self.level = options.level
        self.service = service
        self.error = self._method("error", LoggerLevel.ERROR)
        self.info = self._method("info", LoggerLevel.INFO)
        self.warn = self._method("warn", LoggerLevel.WARN)
        self.debug = self._method("debug", LoggerLevel.DEBUG)

    def _method(self, type: LoggerType, level: int) -> LoggerMethod:
        def method(*args: Any) -> None:
            if len(args) == 1 and isinstance(args[0], BaseException):
                if args[0].__cause__ is not None:
                    getattr(self, type)(args[0].__cause__)
                elif errors := aggregate_errors(args[0]):
                    # An aggregate with no members has nothing to flatten; it is logged
                    # as itself, like any other error.
                    for error in errors:
                        getattr(self, type)(error)
                    return

            self.service._sn_message += 1
            sn = self.service._sn_message
            ts = int(time.time() * 1000)
            for exporter in self.service.exporters.values():
                # `exporter.levels?.[name] ?? exporter.levels?.default ?? level ?? INFO`
                target_level: int = self.level if self.level is not None else LoggerLevel.INFO
                levels = member(exporter, "levels")
                if isinstance(levels, Mapping):
                    for key in (self.name, "default"):
                        if levels.get(key) is not None:
                            target_level = levels[key]
                            break
                if target_level < level:
                    continue
                message = Message(sn, ts, self.name, type, level, list(args))
                # `{ sn, ts, type, level, name, ...meta, args }`: the meta may override any field
                if self.meta:
                    overrides = {
                        key: value for key, value in self.meta.items() if key in _MESSAGE_FIELDS
                    }
                    message = replace(message, **overrides)
                member(exporter, "export")(message)

        return method


c16 = [6, 2, 3, 4, 5, 1]
c256 = [
    20,
    21,
    26,
    27,
    32,
    33,
    38,
    39,
    40,
    41,
    42,
    43,
    44,
    45,
    56,
    57,
    62,
    63,
    68,
    69,
    74,
    75,
    76,
    77,
    78,
    79,
    80,
    81,
    92,
    93,
    98,
    99,
    112,
    113,
    129,
    134,
    135,
    148,
    149,
    160,
    161,
    162,
    163,
    164,
    165,
    166,
    167,
    168,
    169,
    170,
    171,
    172,
    173,
    178,
    179,
    184,
    185,
    196,
    197,
    198,
    199,
    200,
    201,
    202,
    203,
    204,
    205,
    206,
    207,
    208,
    209,
    214,
    215,
    220,
    221,
]


class LoggerService:
    def __init__(self, ctx: Context) -> None:
        self.buffer_size = 1000
        self.buffer: list[Message] = []
        self.ctx = ctx
        self._sn_message = 0
        self._sn_exporter = 0
        self.exporters: dict[int, Exporter] = {}
        self.tracker = Tracker(property="ctx", no_shadow=True)
        # JS: `createCallable('logger', ...)` names the callable after the service
        self.name = "logger"

        self.exporter(Exporter(colors=3, export=self._push))

    def _push(self, message: Message) -> None:
        self.buffer.append(message)
        # for better performance
        overflow = len(self.buffer) - self.buffer_size
        if overflow == 1:
            self.buffer.pop(0)
        elif overflow > 1:
            del self.buffer[:overflow]

    def exporter(self, exporter: Exporter) -> AsyncDisposable[None]:
        def effect() -> Callable[[], bool]:
            self._sn_exporter += 1
            id = self._sn_exporter
            self.exporters[id] = exporter
            return lambda: self.exporters.pop(id, None) is not None

        return self.ctx.effect(effect, "ctx.logger.exporter()")

    def __call__(self, name: str | None = None) -> Logger:
        """JS: ``symbols.invoke``: the logger of the caller, optionally renamed."""
        caller = getattr(self, "caller", None)
        config = resolve_intercept(self)
        fiber = (caller if caller is not None else self.ctx).fiber
        if name is None:
            name = member(config, "name")
        if name is None:
            name = hyphenate(fiber.name)
        return Logger(
            LoggerOptions(name, {"fiber": weakref.ref(fiber)}, member(config, "level")),
            self,
        )

    def error(self, *args: Any) -> None:
        return self().error(*args)

    def info(self, *args: Any) -> None:
        return self().info(*args)

    def warn(self, *args: Any) -> None:
        return self().warn(*args)

    def debug(self, *args: Any) -> None:
        return self().debug(*args)
