"""Port of ``packages/logger/src/index.ts``, the ``@cordisjs/logger`` package.

Upstream publishes the logger apart from core; here it is a module of the same distribution. Like
upstream it is not part of a bare context: it is a component, and a context logs once it has been
loaded with ``await ctx.use(LoggerService)``, which provides the service ``std:logger``.
"""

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
from .service import Service
from .utils import (
    SIGNALS,
    SuppressedError,
    hyphenate,
    is_object,
    member,
    on_settled,
    to_number,
    to_string,
)

if TYPE_CHECKING:
    from collections.abc import Iterator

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


@dataclass(eq=False)
class Exporter:
    """A log sink with its preferences (JS: ``Exporter``).

    An object in JS, which is equal to itself only; that also lets the logger keep a state per
    exporter object.
    """

    export: Callable[[Message], Any]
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


def _stringify_object(pairs: Iterable[tuple[Any, Any]], ancestors: list[Any], holder: Any) -> str:
    """JS: a JSON object; the members whose value is ``undefined`` are left out."""
    members = []
    for key, item in pairs:
        text = _stringify(item, ancestors, holder)
        if text is not None:
            members.append(f"{_stringify(str(key))}:{text}")
    return "{" + ",".join(members) + "}"


def _stringify(value: Any, ancestors: list[Any] | None = None, holder: Any = None) -> str | None:
    """JS: ``JSON.stringify(value)`` with the replacer of upstream, or ``None`` where it yields
    ``undefined``.

    Circular references are serialized rather than rejected: a value that is already on the path
    being serialized becomes ``"[Circular]"``, while one that is merely shared is serialized again.
    `holder` is the object that holds `value` (JS: the `this` of the replacer).
    """
    if ancestors is None:
        ancestors = []
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float, complex)):
        number = to_number(value)
        return "null" if math.isnan(number) or math.isinf(number) else to_string(number)
    if isinstance(value, str):
        return json.dumps(value)
    if callable(value):
        return None
    # the ancestors after the holder are no longer on the path
    while ancestors and ancestors[-1] is not holder:
        ancestors.pop()
    if any(ancestor is value for ancestor in ancestors):
        return '"[Circular]"'
    ancestors.append(value)
    if isinstance(value, (list, tuple)):
        return "[" + ",".join(_stringify(item, ancestors, value) or "null" for item in value) + "]"
    if isinstance(value, dict):
        return _stringify_object(value.items(), ancestors, value)
    namespace = getattr(value, "__dict__", None)
    if namespace is None:
        return "{}"
    return _stringify_object(namespace.items(), ancestors, value)


def _safe_format(value: Any, format: Callable[[], Any], reveal: bool) -> str:
    """Format a value without throwing. A failed formatter falls back to the text of the value
    only if `reveal` is set, since a formatter provided by an exporter may exist to hide the
    value."""
    try:
        return to_string(format())
    except BaseException as error:
        if isinstance(error, SIGNALS):
            raise
    if reveal:
        try:
            return to_string(value)
        except BaseException as error:
            if isinstance(error, SIGNALS):
                raise
    return "[unformattable]"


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


_default_formatters: dict[str, Formatter] = {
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


def expand_error(value: Any, visited: set[BaseException] | None = None) -> Iterator[Any]:
    """The values to log in place of `value` (JS: ``expandError``).

    An error with a cause is logged after its cause, an aggregate after its members and a
    ``SuppressedError`` after what it suppressed, and each error once, which also ends a cyclic
    chain. Only an error of one of those kinds is unfolded: a plain error that merely carries an
    ``exceptions``, ``error`` or ``suppressed`` attribute is logged as it is. So is a value that
    cannot be inspected.
    """
    if visited is None:
        visited = set()
    try:
        if not isinstance(value, BaseException):
            yield value
            return
        # each error is logged once, which also terminates a cyclic chain
        if value in visited:
            return
        visited.add(value)
        cause = value.__cause__
        if cause:
            yield from expand_error(cause, visited)
            yield value
            return
        # JS walks the prototype chain in search of a class named `AggregateError` or
        # `SuppressedError`
        for cls in type(value).__mro__:
            if cls is BaseExceptionGroup:
                for error in value.exceptions:
                    yield from expand_error(error, visited)
                return
            if cls is SuppressedError:
                yield from expand_error(value.suppressed, visited)
                yield from expand_error(value.error, visited)
                return
    except BaseException as error:
        if isinstance(error, SIGNALS):
            raise
    yield value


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
        colors = [] if not level else _c256 if level >= 2 else _c16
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
            custom = (member(exporter, "formatters") or {}).get(char)
            formatter = custom if custom is not None else _default_formatters.get(char)
            if callable(formatter):
                value = args.pop(0) if args else None
                return _safe_format(
                    value, lambda: formatter(value, exporter, message), custom is None
                )
            return match.group(0)

        format = re.sub(r"%([a-zA-Z%])", replace, format)

        custom_o = (member(exporter, "formatters") or {}).get("o")
        o_formatter = custom_o if custom_o is not None else _default_formatters["o"]
        for arg in args:
            # JS: `typeof arg === 'object' && arg`
            if is_object(arg):
                arg = _safe_format(
                    arg, lambda arg=arg: o_formatter(arg, exporter, message), custom_o is None
                )
            else:
                arg = _safe_format(arg, lambda arg=arg: arg, True)
            format += " " + arg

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
            # `expand_error()` decides whether a single object is an error, since the check itself
            # may throw
            if len(args) == 1 and is_object(args[0]):
                for value in expand_error(args[0]):
                    self._dispatch(type, level, [value], False)
            else:
                self._dispatch(type, level, list(args), False)

        return method

    def _dispatch(self, type: LoggerType, level: int, args: list[Any], report: bool) -> None:
        """Deliver a message to every exporter. A failure of one exporter does not affect the
        others, and is reported after the message has been delivered to all exporters. A failed
        report is dropped."""
        service = self.service
        states = service._states
        service._sn_message += 1
        sn = service._sn_message
        ts = int(time.time() * 1000)

        def state_of(exporter: Exporter) -> _State:
            state = states.get(exporter)
            if state is None:
                state = _State()
                states[exporter] = state
            return state

        def delivered(exporter: Exporter) -> None:
            if report:
                return
            state = state_of(exporter)
            state.success = max(state.success, sn)

        def unreported(exporter: Exporter) -> bool:
            """Whether a failure of `exporter` on this message is to be reported.

            Consecutive failures of an exporter are reported once: a later failure is reported
            only if the exporter has delivered an ordinary message since the reported one.
            Messages are ordered by `sn`, not by when an asynchronous export settles, and a
            failure that settles late is merged into the reported one.
            """
            if report:
                return False
            state = state_of(exporter)
            success, reported = state.success, state.reported
            if reported is not None and not reported < success < sn:
                return False
            state.reported = sn
            return True

        errors: list[BaseException] = []
        for exporter in service.exporters.values():
            try:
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
                result = member(exporter, "export")(message)
                # a non-thenable object also settles asynchronously, which is harmless since
                # messages are ordered by `sn`
                if is_object(result):
                    on_settled(
                        result,
                        on_success=lambda _, exporter=exporter: delivered(exporter),
                        on_failure=lambda error, exporter=exporter: (
                            self._report(error) if unreported(exporter) else None
                        ),
                    )
                else:
                    delivered(exporter)
            except BaseException as error:
                if isinstance(error, SIGNALS):
                    raise
                if unreported(exporter):
                    errors.append(error)
        for error in errors:
            self._report(error)

    def _report(self, error: BaseException) -> None:
        logger = self.service("logger")
        for value in expand_error(error):
            logger._dispatch("error", LoggerLevel.ERROR, [value], True)


_c16 = [6, 2, 3, 4, 5, 1]
_c256 = [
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


@dataclass
class _State:
    """What an exporter has delivered so far (JS: a value of ``LoggerService._states``): the serial
    numbers of the latest ordinary message it delivered and of the latest failure reported."""

    success: int = 0
    reported: int | None = None


class LoggerService(Service[Intercept]):
    """Logging service provided as ``std:logger``.

    - Callable to create a named ``Logger``, and exposes ``error``, ``warn``, ``info`` and ``debug``
      directly using the caller fiber's derived name.
    - Logs the errors that the component registry reports for the fibers in its isolation realm.
    """

    def __init__(self, ctx: Context) -> None:
        """The component constructor of the ``std:logger`` service."""
        super().__init__(ctx, "std:logger")
        self.buffer_size = 1000
        self.buffer: list[Message] = []
        self._sn_message = 0
        self._sn_exporter = 0
        # for each exporter, the serial numbers of the latest ordinary message it delivered and of
        # the latest failure reported
        self._states: weakref.WeakKeyDictionary[Exporter, _State] = weakref.WeakKeyDictionary()
        self.exporters: dict[int, Exporter] = {}

        self.exporter(Exporter(colors=3, export=self._push))

        ctx._components.on("error", self._log_reported)

    def _log_reported(self, fiber: Fiber, error: BaseException) -> None:
        """Log the errors the component registry reports in the isolation realm of this logger."""
        if fiber.ctx._isolate.get("std:logger") is not self.ctx._isolate.get("std:logger"):
            return
        logger = fiber.ctx.get("std:logger")
        if logger is not None:
            logger.error(error)

    def _push(self, message: Message) -> None:
        self.buffer.append(message)
        # for better performance
        overflow = len(self.buffer) - self.buffer_size
        if overflow == 1:
            self.buffer.pop(0)
        elif overflow > 1:
            del self.buffer[:overflow]

    def exporter(self, exporter: Exporter) -> AsyncDisposable[None]:
        """Register a log exporter that is removed on unload.

        :return: a disposer that removes the exporter.
        """

        def effect() -> Callable[[], bool]:
            self._sn_exporter += 1
            id = self._sn_exporter
            self.exporters[id] = exporter
            return lambda: self.exporters.pop(id, None) is not None

        return self.ctx.effect(effect, "logger.exporter()")

    def __call__(self, name: str | None = None) -> Logger:
        """JS: ``Service.invoke``: create a ``Logger`` with `name`, defaulting to the intercepted
        name or the hyphenated fiber name of the caller."""
        caller = getattr(self, "caller", None)
        config = self.resolve_intercept()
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
