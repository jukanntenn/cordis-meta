"""Port of ``packages/core/tests/utils.ts``."""

from __future__ import annotations

import asyncio
import enum
import functools
import gc
import inspect
from collections.abc import Awaitable, Callable, Coroutine
from typing import Any, NamedTuple

from cordis import Context, EventEmitter, Fiber, Service, Tracker

event = "custom-event"


def schema(validate: Any) -> dict[str, Any]:
    """`schema(validate)`: a Standard Schema V1 validator, for the tests."""
    return {"~standard": {"version": 1, "vendor": "test", "validate": validate}}


class Unhandled:
    """`process.on('unhandledRejection', ...)`: the failures that nobody asked for, as the event
    loop reports them.

    A rejected future is only reported once it is garbage collected, so `collect()` runs before a
    check on `calls`.
    """

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.loop = asyncio.get_running_loop()
        self.previous = self.loop.get_exception_handler()
        self.loop.set_exception_handler(lambda loop, context: self.calls.append(context))

    def collect(self) -> None:
        gc.collect()

    def off(self) -> None:
        self.loop.set_exception_handler(self.previous)


class Deferred:
    """`Promise.withResolvers()`: a future together with its resolve and reject."""

    def __init__(self) -> None:
        self.promise: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    def resolve(self, value: Any = None) -> None:
        if not self.promise.done():
            self.promise.set_result(value)

    def reject(self, error: BaseException) -> None:
        if not self.promise.done():
            self.promise.set_exception(error)


def eager[T](coro: Coroutine[Any, Any, T]) -> asyncio.Future[T]:
    """Start a coroutine at once, as a JS async function does when called."""
    return asyncio.eager_task_factory(asyncio.get_running_loop(), coro)


def then(task: Awaitable[Any], callback: Callable[[], Any]) -> asyncio.Future[Any]:
    """`Promise.resolve(task).then(() => callback())`."""

    async def chained() -> Any:
        await task
        return callback()

    return eager(chained())


def caught(task: Awaitable[Any]) -> asyncio.Future[Any]:
    """`Promise.resolve(task).then(() => {}, (reason) => reason)`: the reason of a failure, or
    `None` when `task` succeeds."""

    async def chain() -> Any:
        try:
            await task
        except Exception as reason:
            return reason
        return None

    return eager(chain())


async def race(*awaitables: Any) -> Any:
    """`Promise.race([...])`, which rejects with the first rejection."""
    tasks = [asyncio.ensure_future(awaitable) for awaitable in awaitables]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in done:
            if task.exception() is not None:
                raise task.exception()
        return next(iter(done)).result()
    finally:
        for task in tasks:
            task.cancel()


async def promise_all(*values: Any) -> list[Any]:
    """`Promise.all([...])`.

    `Promise.all` attaches to every value at once, and waiting for a fiber amounts to what its
    `inertia` is at that moment: a fiber that only begins to work afterwards is not waited for.
    The waiting has to start at the call for that, not a turn of the loop later as it does with
    `asyncio.gather()`.
    """
    promises = [value.then() if isinstance(value, Fiber) else value for value in values]
    return await asyncio.gather(*promises)


class SymbolType(enum.Enum):
    """The enum behind `Symbol`: its members print the way JS symbols do."""

    def __str__(self) -> str:
        return f"Symbol({self.value})"


class Symbol:
    """JS: a `Symbol`, i.e. an event name that is not a string. An `enum` member is what Python has
    in its place, and the framework treats one as a primitive, not as a dispatch `thisArg`."""

    def __new__(cls, description: str = "") -> SymbolType:
        return enum.Enum("Symbol", {description: description}, type=SymbolType)[description]


_probing = 0


async def flush() -> None:
    """Let every callback that is ready run.

    A macrotask boundary does as much in JS, so this is what `await sleep()` and
    `await setImmediate()` amount to.

    The loop is quiet once nothing but the probes of the flushes in flight is left in its queue, so
    that flushes nested in one another do not keep each other going.
    """
    global _probing
    loop = asyncio.get_running_loop()
    _probing += 1
    try:
        while len(loop._ready) > _probing - 1:  # ty: ignore[missing-attribute]
            await asyncio.sleep(0)
    finally:
        _probing -= 1


async def sleep(ms: float = 0) -> None:
    """`setTimeout(resolve, ms)`."""
    await flush()
    if ms:
        await asyncio.sleep(ms / 1000)


async def set_immediate() -> None:
    await flush()


async def advance(ms: float) -> None:
    """`vi.advanceTimersByTimeAsync(ms)`: run under `@pytest.mark.looptime`."""
    await asyncio.sleep(ms / 1000)
    await flush()


class Reported(NamedTuple):
    fiber: Fiber
    error: Any


def capture_errors(ctx: Context) -> list[Reported]:
    """`captureErrors(ctx)`: collect the errors that the component registry of `ctx` reports."""
    errors: list[Reported] = []
    ctx._components.on("error", lambda fiber, error: errors.append(Reported(fiber, error)))
    return errors


@functools.cache
def _max_arity(callback: Any) -> int | None:
    try:
        parameters = inspect.signature(callback).parameters.values()
    except (TypeError, ValueError):
        return None
    count = 0
    for parameter in parameters:
        if parameter.kind == inspect.Parameter.VAR_POSITIONAL:
            return None
        if parameter.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            count += 1
    return count


class Call(NamedTuple):
    args: tuple[Any, ...]
    kwargs: dict[str, Any]


class Fn:
    """`mock.fn()`: a recording function.

    It is a plain callable on purpose: a `Mock` invents a value for any attribute, including the
    `name`, `inject` and `Config` that make a component, and it cannot stand in for hooks that the
    framework calls without arguments.
    """

    def __init__(self, implementation: Any = None) -> None:
        # the name of the mocks of the JS suite
        self.__name__ = "original"
        self.calls: list[Call] = []
        self.results: list[Any] = []
        self._implementation = implementation
        self._once: list[Any] = []

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        self.calls.append(Call(args, kwargs))
        implementation = self._once.pop(0) if self._once else self._implementation
        if implementation is None:
            return None
        # JS leaves out the arguments the implementation does not declare
        arity = _max_arity(implementation)
        if arity is not None and arity < len(args):
            args = args[:arity]
        result = implementation(*args, **kwargs)
        self.results.append(result)
        return result

    @property
    def call_count(self) -> int:
        return len(self.calls)

    @property
    def call_args_list(self) -> list[Call]:
        return self.calls

    def reset_mock(self) -> None:
        self.calls.clear()
        self.results.clear()

    def mock_implementation(self, implementation: Any) -> None:
        self._implementation = implementation

    def mock_implementation_once(self, implementation: Any) -> None:
        self._once.append(implementation)


def mock(implementation: Any = None) -> Fn:
    """`mock.fn(implementation)`."""
    return Fn(implementation)


class Session:
    def __init__(self, flag: bool) -> None:
        self.flag = flag

    def filter(self, context: Context) -> bool:
        if not context.filter:
            return True
        return context.filter(self)


class Filter:
    def __init__(self, flag: bool) -> None:
        self.flag = flag

        def filter(session: Session) -> bool:
            # basic parity check
            return session.flag == flag

        self.filter = filter


class Counter:
    tracker = Tracker(associate="counter", property="ctx")

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.value = 0

    def increase(self) -> Any:
        def effect() -> Any:
            self.value += 1

            def dispose() -> None:
                self.value -= 1

            return dispose

        return self.ctx.effect(effect)


# The events of the test service `ctx.events` (JS: `Events`), unrelated to the deprecated global
# events:
#
# - ``event()``
# - ``test/value(value) -> number``
# - ``test/cascade(value, next) -> number``
# - ``test/async-cascade(value, next) -> Promise<number>``
# - ``__proto__()``, ``toString()``, ``constructor()``


class EventService(Service):
    """A test service that hosts `Events` through the methods of an `EventEmitter` (JS:
    `EventService`)."""

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx, "events")
        self._events = EventEmitter(ctx)


EventEmitter.mixin(
    EventService,
    "_events",
    ["on", "once", "emit", "emit_async", "bail", "bail_async", "cascade"],
)
