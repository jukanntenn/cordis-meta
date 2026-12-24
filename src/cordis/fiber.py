"""Port of ``packages/core/src/fiber.ts``."""

from __future__ import annotations

import asyncio
import enum
import weakref
from collections.abc import (
    AsyncIterable,
    Awaitable,
    Callable,
    Generator,
    Iterable,
    Iterator,
    Sequence,
)
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, ClassVar, Generic, Literal, TypedDict, cast

from typing_extensions import ReadOnly, TypeIs, TypeVar

from .events import EventEmitter, EventEmitterOptions
from .utils import (
    SIGNALS,
    AbortController,
    AbortSignal,
    SuppressedError,
    ValidationError,
    call,
    completed,
    eager,
    ensure_task,
    get_traceable,
    is_awaitable,
    is_constructor,
    is_object,
    mark_handled,
    member,
    on_settled,
    promise,
    reject,
    rejected,
    resolve,
    resolved,
    settle,
)

if TYPE_CHECKING:
    from .component import InjectSpec, Runtime
    from .context import Context
    from .events import EventOptions
    from .reflect import Impl

__all__ = [
    "AsyncDisposable",
    "AsyncEffect",
    "Disposable",
    "Effect",
    "EffectMetadata",
    "EffectRunner",
    "Fiber",
    "FiberError",
    "FiberInertial",
    "FiberOptions",
    "FiberSettled",
    "FiberSnapshot",
    "FiberState",
    "SyncEffect",
    "Update",
    "UpdateSupersededError",
    "Validation",
    "invoke",
    "settled",
]

type Disposable[T] = Callable[[], T]

type SyncEffect[T] = Disposable[T] | Iterable[Disposable[T]]

# JS: `Promise<Disposable<T>>`; an async setup may as well resolve to nothing
type AsyncEffect[T] = Awaitable[Disposable[T] | None] | AsyncIterable[Disposable[T]]

# What running a component or an effect may yield: a disposer, a promise of one, or a (sync or
# async) generator of them.
type Effect[T] = SyncEffect[T] | AsyncEffect[T]


def settled[T](result: asyncio.Future[T] | None) -> asyncio.Future[T]:
    """JS: `void | Promise<void>`, in a form that can be awaited either way.

    A disposer that has nothing left to do returns `None`, and awaiting that is fine in JS. Here it
    becomes a fulfilled future instead: one on the running event loop if there is one, else a
    stand-in for the plain code that called the disposer and cannot await it anyway.
    """
    if result is not None:
        return result
    try:
        return cast("asyncio.Future[T]", resolved(None))
    except RuntimeError:  # no running event loop
        return cast("asyncio.Future[T]", completed(cast("T", None)))


def invoke(dispose: Disposable) -> Awaitable[Any] | None:
    """Call a disposer on behalf of the framework: a promise when there is something to wait for,
    `None` otherwise (JS: the `void | Promise<void>` a disposer returns)."""
    if isinstance(dispose, AsyncDisposable):
        return dispose._call()
    result = ensure_task(dispose())
    return result if is_awaitable(result) else None


class AsyncDisposable[T]:
    """The disposer returned by ``Fiber.effect``: calling it disposes, and awaiting it first
    waits for the effect to settle and then yields a handle to the very same disposal (JS: a
    function that is also a promise)."""

    __slots__ = ("__weakref__", "_call", "_settle")

    def __init__(
        self,
        call: Callable[[], asyncio.Future[T] | None],
        settle_: Callable[[], Awaitable[Any]] | None = None,
    ) -> None:
        self._call = call
        self._settle = settle_

    def __call__(self) -> asyncio.Future[T]:
        # JS: `void | Promise<void>`. Awaiting the void case is fine there, so settle it instead;
        # framework code calls `invoke()` to tell the two apart.
        return settled(self._call())

    def __await__(self) -> Generator[Any, Any, Any]:
        """JS: ``wrapper.then``: waiting for a disposer yields the handle that shares its disposal,
        once the effect has settled."""
        if self._settle is None:
            # JS: awaiting the shared handle, which is not a promise, yields the handle itself
            return completed(self).__await__()
        return self._settle().__await__()


@dataclass
class EffectMetadata:
    """JS: ``EffectMetadata``: an effect as ``Fiber.get_effects()`` reports it."""

    label: str | None = None
    children: list[EffectMetadata] = field(default_factory=list)


@dataclass
class EffectNode:
    """JS: ``EffectNode``: a registered effect, with the disposers collected under it."""

    dispose: Disposable
    children: list[Disposable]
    label: str | None = None


@dataclass
class EffectRunner[T]:
    epoch: T
    execute: Callable[..., Any]


class FiberState(enum.Enum):
    """JS: ``FiberState``."""

    #: Waiting for required services in `inject` to become ready.
    PENDING = "PENDING"
    #: Waiting for configuration validation before loading.
    VALIDATING = "VALIDATING"
    #: Executing the component and its initialization effect.
    LOADING = "LOADING"
    #: Loaded and providing its services.
    ACTIVE = "ACTIVE"
    #: Validating or applying a configuration update while continuing to provide its services.
    UPDATING = "UPDATING"
    #: Waiting for dependent fibers and active tasks, and then reverting registered effects.
    UNLOADING = "UNLOADING"
    #: Failed during configuration validation, loading or updating.
    FAILED = "FAILED"
    #: Permanently disposed.
    DISPOSED = "DISPOSED"


@dataclass(eq=False)
class Validation:
    """JS: ``Validation``: the state of validating a raw configuration."""

    status: Literal["pending", "fulfilled", "rejected"]
    raw: Any
    value: Any = None
    reason: BaseException | None = None


@dataclass(eq=False)
class Update:
    """JS: ``Update``: a config submitted to ``Fiber.update()``, with the promise its caller
    awaits."""

    promise: asyncio.Future[None]
    validation: Validation


def _create_update(raw: Any) -> Update:
    update = Update(asyncio.get_running_loop().create_future(), Validation("pending", raw))
    # a caller that drops the result cannot turn it into an unhandled rejection,
    # while `await update()` still observes it
    mark_handled(update.promise)
    return update


class FiberError(Exception):
    """JS: ``FiberError``: an operation cannot complete in the fiber's current lifecycle state."""

    class Code(enum.Enum):
        NOT_LIVE = "NOT_LIVE"
        DISPOSED = "DISPOSED"
        PENDING = "PENDING"

    messages: ClassVar[dict[Code, str]] = {
        Code.NOT_LIVE: "fiber is not live",
        Code.DISPOSED: "fiber has been disposed",
        Code.PENDING: "fiber is pending",
    }

    def __init__(
        self,
        code: FiberError.Code,
        message: str | None = None,
        missing: Sequence[str] | None = None,
    ) -> None:
        """`missing`: the services unavailable when an awaited fiber settled in ``PENDING``."""
        text = FiberError.messages[code] if message is None else message
        if missing is not None:
            text = f"{text}: missing {', '.join(missing)}"
        super().__init__(text)
        self.code = code
        self.missing = missing

    @staticmethod
    def is_(error: BaseException | None) -> TypeIs[FiberError]:
        """JS: ``FiberError.is``."""
        return isinstance(error, FiberError)


class UpdateSupersededError(Exception):
    """JS: ``UpdateSupersededError``: a configuration update was superseded by a newer valid update
    before it was accepted."""

    def __init__(self) -> None:
        super().__init__("update superseded before it was accepted")

    @staticmethod
    def is_(error: BaseException | None) -> TypeIs[UpdateSupersededError]:
        """JS: ``UpdateSupersededError.is``."""
        return isinstance(error, UpdateSupersededError)


# The snapshots are read-only: they describe a state at a moment and are not meant to be changed.
# That also keeps `T` covariant, which the fiber otherwise only hands out.


class PendingSnapshot(TypedDict):
    state: ReadOnly[FiberState]
    missing: ReadOnly[list[str]]


class ActiveSnapshot[T](TypedDict):
    state: ReadOnly[FiberState]
    value: ReadOnly[T]


class FailedSnapshot(TypedDict):
    state: ReadOnly[FiberState]
    reason: ReadOnly[BaseException]


class DisposedSnapshot(TypedDict):
    state: ReadOnly[FiberState]


class LoadingSnapshot(TypedDict):
    state: ReadOnly[FiberState]
    inertia: ReadOnly[asyncio.Future[None]]


class UpdatingSnapshot[T](TypedDict):
    state: ReadOnly[FiberState]
    value: ReadOnly[T]
    inertia: ReadOnly[asyncio.Future[None]]


class UnloadingSnapshot(TypedDict):
    state: ReadOnly[FiberState]
    inertia: ReadOnly[asyncio.Future[None]]


class ValidatingSnapshot(TypedDict):
    state: ReadOnly[FiberState]
    inertia: ReadOnly[asyncio.Future[None]]


# JS: `Fiber.Settled<T>`: a fiber in a settled state, with the data that state carries
type FiberSettled[T] = PendingSnapshot | ActiveSnapshot[T] | FailedSnapshot | DisposedSnapshot

# JS: `Fiber.Inertial<T>`: a fiber in an inertial state, with the promise of the phase in progress
type FiberInertial[T] = (
    LoadingSnapshot | UpdatingSnapshot[T] | UnloadingSnapshot | ValidatingSnapshot
)

# JS: `Fiber.Snapshot<T>`
type FiberSnapshot[T] = FiberSettled[T] | FiberInertial[T]


@dataclass
class FiberOptions:
    """JS: ``Fiber.Options``; the callbacks receive the fiber as their first argument.

    `commit` and `dispose` are typed to return nothing in JS as well, and may all the same return
    a promise: a failure of either is only reported, whether it comes at once or later.
    """

    #: A custom configuration validator wrapping the default validation step, which must call
    #: `validate` on the config it means to accept.
    config: Callable[[Fiber, Any, Callable[[Any], Awaitable[Any]]], Awaitable[Any]] | None = None
    commit: Callable[..., Any] | None = None
    dispose: Callable[..., Any] | None = None


def drain(disposables: list[Disposable]) -> asyncio.Future[None] | None:
    """JS: ``drain()``: run the disposers of an effect in reverse order, one at a time.

    Every disposer runs even if an earlier one fails. The failures are folded into one error: the
    first one as it is when it is alone, else the latest as the `error` of a ``SuppressedError``
    chain whose `suppressed` end is the earliest.

    :return: the promise to wait for when a disposer is asynchronous, else `None` (JS:
        ``void | Promise<void>``)
    """
    if not disposables:
        return None
    error: BaseException | None = None

    def record(reason: BaseException) -> None:
        nonlocal error
        if error is not None:
            error = SuppressedError(reason, error, "An error was suppressed during disposal")
        else:
            error = reason

    async def drain_async(first: Awaitable[Any]) -> None:
        nonlocal error
        try:
            await settle(first)
        except BaseException as reason:
            if isinstance(reason, SIGNALS):
                raise
            record(reason)
        while disposables:
            dispose = disposables.pop()
            try:
                await settle(invoke(dispose))
            except BaseException as reason:
                if isinstance(reason, SIGNALS):
                    raise
                record(reason)
        if error is not None:
            raise error

    while disposables:
        dispose = disposables.pop()
        try:
            result = invoke(dispose)
            # `invoke()` answers with a promise only when there is something to wait for
            if result is not None:
                return eager(drain_async(result))
        except BaseException as reason:
            if isinstance(reason, SIGNALS):
                raise
            record(reason)
    if error is not None:
        raise error
    return None


# JS: `Fiber<T = unknown>`; covariant, as the fiber only ever hands out an instance of `T`
T = TypeVar("T", default=object, covariant=True)


class Fiber(Generic[T]):
    """JS: ``Fiber``: an instantiation of a component, managing its lifecycle, effects,
    configuration updates and active tasks.

    Its own event is ``update`` (JS: ``Fiber.Events``), dispatched as a cascade to a listener
    ``update(fiber, config, next)``:

    - Calling `next()` marks the execution for restart; omitting `next()` applies the update in
      place.
    - Listeners are removed when the current execution of this fiber unloads.
    """

    def __init__(
        self,
        parent: Context,
        config: Any,
        inject: dict[str, Any],
        runtime: Runtime | None,
        options: FiberOptions | None = None,
    ) -> None:
        self.options = options if options is not None else FiberOptions()

        # Identity and registration
        self.id: int
        self.ctx: Context
        self.dispose: AsyncDisposable[None] | Callable[[], Awaitable[None]]
        self._events: EventEmitter

        # Lifecycle
        self._disposed = False
        self._state = FiberState.PENDING
        self._inertia: asyncio.Future[None] | None = None
        self._interrupt: Callable[[], None] | None = None
        self._failure: BaseException | None = None
        self._runner: EffectRunner[int]
        self._instance: T | None = None

        # Configuration
        self._validation: Validation
        self._pending_updates: list[Update] = []

        # Injected services
        self._inject: dict[str, Any] = {}
        # Available implementations of the declared services, shared with `_committed` until the
        # first change
        self._staged: dict[str, Impl] = {}
        # Implementations held by this execution until its next commit or unload
        self._committed: dict[str, Impl] | None = None

        # Provided services
        # JS: a `Set`, iterated in the order of insertion like every one below
        self._provisions: dict[Impl, None] = {}
        self._release: asyncio.Future[None] | None = None

        # Effects and tasks
        self._disposables: dict[Disposable, None] = {}
        self._effects: weakref.WeakKeyDictionary[Disposable, EffectNode] = (
            weakref.WeakKeyDictionary()
        )
        self._controller: AbortController | None = None
        self._tasks: dict[asyncio.Future[Any], None] | None = None

        self.parent = parent
        self.runtime = runtime

        if runtime is not None:
            self._validation = Validation("pending", config)
            self.id = parent._components._allocate_id()
            self.ctx = parent.extend({"fiber": self})
            self._events = EventEmitter(self.ctx, EventEmitterOptions(label="ctx.fiber"))

            def execute(config: Any) -> Any:
                callback = cast("Runtime", self.runtime).callback
                self._instance = None
                if is_constructor(callback):
                    from .component import init_hooks

                    instance = self._instance = call(callback, self.ctx, config)
                    for hook in init_hooks(instance):
                        hook()
                    init = getattr(instance, "init", None)
                    return call(init) if init is not None else None
                return call(callback, self.ctx, config)

            self._runner = EffectRunner(epoch=0, execute=execute)

            def use_effect() -> Callable[[], Any]:
                runtime.fibers[self] = None
                self._set_inject(inject)
                self._callback(lambda: self.ctx._components._events.emit("fiber", self))
                eager(self._validate_config())
                self._advance_inactive()
                return dispose_use

            async def dispose_use() -> None:
                self._disposed = True
                # a later update is rejected by `update()`, so the stack stays empty
                for update in self._pending_updates:
                    reject(update.promise, FiberError(FiberError.Code.DISPOSED))
                self._pending_updates.clear()
                runtime.fibers.pop(self, None)
                for name in self._inject:
                    self.ctx._services._untrack(self, name)
                if not runtime.fibers:
                    self.ctx._components._unregister(runtime)
                self._callback(lambda: self.ctx._components._events.emit("fiber", self))
                self._bump()
                self._callback(self.options.dispose)
                # `_load`, `_update` and `_unload` report their own work errors
                # instead of rejecting `_inertia`.
                while self._inertia is not None:
                    await settle(self._inertia)
                self._failure = None

            self.dispose = parent.fiber.effect(use_effect, "ctx.use()")
        else:
            self._validation = Validation("fulfilled", config, value=config)
            self.id = 0
            self.ctx = parent
            self._events = EventEmitter(self.ctx, EventEmitterOptions(label="ctx.fiber"))
            self._state = FiberState.ACTIVE
            self._committed = self._staged
            self._runner = EffectRunner(epoch=0, execute=lambda config=None: None)

            async def dispose_root() -> None:
                self.restart()
                await self._await()

            def dispose() -> asyncio.Future[None]:
                # a promise, unlike a coroutine, can be awaited more than once
                return eager(dispose_root())

            self.dispose = dispose

    def __await__(self) -> Generator[Any, Any, T]:
        """JS: ``await fiber``: wait for all inertial phases to finish, then the instance of the
        component if it is a class and the fiber is ``ACTIVE``; rejected otherwise."""
        return eager(self._await()).__await__()

    def __repr__(self) -> str:
        return f"<Fiber {self.name} {self.state.name}>"

    @property
    def name(self) -> str:
        """Display name inherited from the nearest named ancestor fiber, or ``'root'``."""
        fiber: Fiber = self
        while True:
            if fiber.runtime is not None and fiber.runtime.name:
                return fiber.runtime.name
            fiber = fiber.parent.fiber
            if fiber is fiber.parent.fiber:
                return "root"

    @property
    def inject(self) -> dict[str, Any]:
        """Normalized dependency map from the names of required services to their interception
        metadata."""
        return self._inject

    @property
    def state(self) -> FiberState:
        """Current lifecycle state of this fiber."""
        return self._state

    @property
    def config(self) -> Any:
        """Raw configuration retained for the fiber. Assigning it does not validate or apply an
        update.

        A component writing back a change must also update its validated configuration in place.
        """
        return self._validation.raw

    @config.setter
    def config(self, value: Any) -> None:
        self._validation.raw = value

    @property
    def snapshot(self) -> FiberSnapshot[T]:
        """Snapshot of the current lifecycle state of this fiber and its associated data:

        - ``PENDING``: `missing` lists the required services that are currently unavailable;
        - ``VALIDATING``, ``LOADING`` and ``UNLOADING``: `inertia` is the promise for the current
          inertial phase;
        - ``ACTIVE``: `value` is the instance of the current execution, if the component is a
          class;
        - ``UPDATING``: both `value` and `inertia`;
        - ``FAILED``: `reason` is the failure;
        - ``DISPOSED``: no further information.
        """
        # in every state but the settled ones, the inertia of the phase in progress is under way
        inertia = cast("asyncio.Future[None]", self._inertia)
        state = self._state
        if state == FiberState.PENDING:
            return PendingSnapshot(
                state=state, missing=[n for n in self._inject if n not in self._staged]
            )
        if state == FiberState.VALIDATING:
            return ValidatingSnapshot(state=state, inertia=inertia)
        if state == FiberState.LOADING:
            return LoadingSnapshot(state=state, inertia=inertia)
        if state == FiberState.ACTIVE:
            return ActiveSnapshot(state=state, value=cast("T", self._instance))
        if state == FiberState.UPDATING:
            return UpdatingSnapshot(state=state, value=cast("T", self._instance), inertia=inertia)
        if state == FiberState.FAILED:
            return FailedSnapshot(state=state, reason=cast("BaseException", self._get_failure()))
        if state == FiberState.UNLOADING:
            return UnloadingSnapshot(state=state, inertia=inertia)
        return DisposedSnapshot(state=state)

    @property
    def inertia(self) -> asyncio.Future[None] | None:
        """Promise for the current inertial phase, or `None` when settled."""
        return self._inertia

    @property
    def is_live(self) -> bool:
        """Whether this fiber accepts new effects and tasks (``LOADING``, ``ACTIVE`` or
        ``UPDATING``)."""
        return self._state in (FiberState.LOADING, FiberState.ACTIVE, FiberState.UPDATING)

    @property
    def is_ready(self) -> bool:
        """Whether this fiber provides its services (``ACTIVE`` or ``UPDATING``)."""
        return self._state in (FiberState.ACTIVE, FiberState.UPDATING)

    @property
    def is_disposed(self) -> bool:
        """Whether this fiber has been disposed. Set immediately when disposal starts, before
        ``state`` reaches ``DISPOSED``."""
        return self._disposed

    def assert_live(self) -> None:
        """Raise a ``FiberError`` with code ``NOT_LIVE`` if this fiber is not live."""
        if self.is_live:
            return
        raise FiberError(FiberError.Code.NOT_LIVE)

    async def settle(self) -> FiberSettled[T]:
        """Wait for all inertial phases to finish and return the settled snapshot.

        Does not wait for missing services, even if configuration validation is still running.
        Unlike ``then()``, resolves to the snapshot in every settled state.
        """
        while self._inertia is not None:
            await settle(self._inertia)
        return self.snapshot

    async def _await(self) -> T:
        snapshot = await self.settle()
        if snapshot["state"] == FiberState.ACTIVE:
            value = cast("ActiveSnapshot[T]", snapshot)["value"]
            # JS: a thenable instance is adopted by the promise `await fiber` resolves
            while is_awaitable(value):
                value = await value
            return cast("T", value)
        raise self._reason(snapshot)

    def _reason(self, snapshot: FiberSettled[Any]) -> BaseException:
        """What a settled fiber that is not ``ACTIVE`` is rejected with (JS: the tail of
        ``then()``)."""
        if snapshot["state"] == FiberState.FAILED:
            return cast("FailedSnapshot", snapshot)["reason"]
        if snapshot["state"] == FiberState.PENDING:
            return FiberError(
                FiberError.Code.PENDING, missing=cast("PendingSnapshot", snapshot)["missing"]
            )
        return FiberError(FiberError.Code.DISPOSED)

    def then[R](
        self,
        on_fulfilled: Callable[[T], R | Awaitable[R]] | None = None,
        on_rejected: Callable[[BaseException], R | Awaitable[R]] | None = None,
    ) -> asyncio.Future[R]:
        """Wait until the fiber settles, then call:

        - `on_fulfilled` with the class instance or `None` for a non-class component if
          ``ACTIVE``;
        - `on_rejected` with the original reason if ``FAILED``;
        - `on_rejected` with a ``FiberError`` with code ``PENDING`` if ``PENDING``;
        - `on_rejected` with a ``FiberError`` with code ``DISPOSED`` if ``DISPOSED``.

        `on_fulfilled` receives a thenable instance as is; without `on_fulfilled` the instance is
        unwrapped, as ``await fiber`` does.
        """

        async def run() -> R:
            snapshot = await self.settle()
            if snapshot["state"] == FiberState.ACTIVE:
                value = cast("ActiveSnapshot[T]", snapshot)["value"]
                if on_fulfilled is None:
                    # JS: the promise adopts a thenable value
                    while is_awaitable(value):
                        value = await value
                    return cast("R", value)
                return await settle(call(on_fulfilled, value))
            reason = self._reason(snapshot)
            if on_rejected is None:
                raise reason
            return await settle(call(on_rejected, reason))

        return eager(run())

    def on(self, name: Any, listener: Callable[..., Any], options: EventOptions | None = None):
        """JS: mixed in by ``EventEmitter.mixin(this.prototype, '_events', ['on'])``."""
        return self._events.on(name, listener, options)

    def restart(self) -> None:
        """Schedule a reload of this fiber with its current configuration.

        Raises a ``FiberError`` with code ``DISPOSED`` if disposed.
        """
        fiber = self.ctx.fiber
        if fiber._disposed:
            raise FiberError(FiberError.Code.DISPOSED)
        fiber._failure = None
        fiber._bump()

    def update(self, config: Any) -> asyncio.Future[None]:
        """Queue a configuration update for this fiber and return a promise that settles when the
        update is accepted or rejected.

        - Requests are validated concurrently. The latest valid update supersedes earlier pending
          updates, which reject with an ``UpdateSupersededError``.
        - Rejects with a ``FiberError`` with code ``DISPOSED`` if the fiber is disposed before
          acceptance, or with any configuration validation error.
        - Accepting an update dispatches the ``update`` event on an active fiber or reloads a
          failed fiber.
        """
        fiber = self.ctx.fiber
        update = _create_update(config)
        if fiber._disposed:
            reject(update.promise, FiberError(FiberError.Code.DISPOSED))
            return update.promise
        fiber._pending_updates.append(update)
        eager(fiber._validate_update(update))
        fiber._advance()
        return update.promise

    def set_inject(self, inject: InjectSpec) -> None:
        """Replace the dependency declaration of this fiber.

        - If every required service still resolves to the implementation held by the current
          execution, the execution is kept and releases the removed services once its current
          load or update ends.
        - Otherwise, the execution unloads, and the fiber loads again once all required services
          are available.

        A failed fiber remains failed. Raises a ``FiberError`` with code ``DISPOSED`` if disposed.
        """
        from .component import Inject

        if self._disposed:
            raise FiberError(FiberError.Code.DISPOSED)
        self._set_inject(Inject.resolve(inject))
        self._advance()

    def _replace(self, runtime: Runtime, inject: dict[str, Any]) -> None:
        """JS: ``_replace``: move this fiber to the runtime of a replacement component."""
        if runtime is not self.runtime:
            cast("Runtime", self.runtime).fibers.pop(self, None)
            runtime.fibers[self] = None
            self.runtime = runtime
        self._set_inject(inject)
        self._callback(lambda: self.ctx._components._events.emit("replace", self))
        self._validation = Validation("pending", self.config)
        eager(self._validate_config())
        for update in self._pending_updates:
            update.validation = Validation("pending", update.validation.raw)
            eager(self._validate_update(update))
        self._failure = None
        self._bump()

    def _bump(self) -> None:
        """Invalidate the current execution and advance the lifecycle."""
        old_epoch = self._runner.epoch
        self._runner.epoch += 1
        self._advance(old_epoch)

    def _advance(self, epoch: int | None = None) -> None:
        """Advance the lifecycle. Only validation can be interrupted before the current phase
        completes (JS: ``_advance``)."""
        if self._inertia is not None and self._interrupt is None:
            return
        if self._committed is not None:
            self._advance_active(self._runner.epoch if epoch is None else epoch)
        else:
            self._advance_inactive()

    def _enter_validating(self, state: FiberState) -> None:
        """Keep the same phase while the fiber is waiting for a configuration decision (JS:
        ``_enterValidating``)."""
        if self._interrupt is not None:
            return
        # UPDATING can also be finishing a non-interruptible update chain.

        def update() -> FiberState:
            self._inertia, interrupt = _with_resolvers()
            self._interrupt = interrupt
            return state

        self._update_state(update)

    def _settle(self) -> None:
        def settled() -> None:
            self._inertia = None

        self._update_state(settled)

    def _advance_active(self, epoch: int) -> None:
        """Advance the lifecycle with an existing execution."""
        if self._runner.epoch != epoch or self._failure is not None or not self._committable():

            def unload() -> FiberState:
                self._inertia = eager(self._unload())
                return FiberState.UNLOADING

            self._update_state(unload)
            return

        self._commit(self._staged)
        if self._accept_update():
            self._update()
        elif self._pending_updates:
            self._enter_validating(FiberState.UPDATING)
        else:
            self._settle()

    def _advance_inactive(self) -> None:
        """Advance the lifecycle without an existing execution."""
        if self._accept_update():
            self._failure = None

        validation = self._validation
        if self._disposed or not self._committable():
            self._settle()
        elif self._pending_updates or validation.status == "pending":
            self._enter_validating(FiberState.VALIDATING)
        elif self._failure is not None or validation.status == "rejected":
            self._settle()
        else:
            self._commit(self._staged)

            def load() -> FiberState:
                self._inertia = eager(self._load(validation.value))
                return FiberState.LOADING

            self._update_state(load)

    def _update_state(self, callback: Callable[[], FiberState | None]) -> None:
        old_state = self._state
        was_ready = self.is_ready
        interrupt = self._interrupt
        self._interrupt = None
        result = callback()
        self._state = result if result is not None else self._get_state()
        if interrupt is not None:
            interrupt()
        if old_state == self._state:
            return
        # a listener cannot interrupt the transition that published the state
        self._callback(lambda: self.ctx._components._events.emit("status", self, old_state))

        # only notify changes of readiness
        if was_ready == self.is_ready:
            return
        for impl in list(self._provisions):
            if self.ctx._services.store.get(impl.isolate) is not impl:
                continue
            self.ctx.isolate(impl.name, impl.isolate)._services.notify([impl.name])

    def _get_failure(self) -> BaseException | None:
        """JS: ``_getFailure``: the failure of the execution, or of the configuration."""
        if self._failure is not None:
            return self._failure
        if self._validation.status == "rejected":
            return self._validation.reason
        return None

    def _get_state(self) -> FiberState:
        if self._disposed:
            return FiberState.DISPOSED
        if self._get_failure() is not None:
            return FiberState.FAILED
        if self._committed is not None:
            return FiberState.ACTIVE
        return FiberState.PENDING

    async def _load(self, config: Any) -> None:
        old_epoch = self._runner.epoch
        try:
            await asyncio.sleep(0)
            if self._runner.epoch == old_epoch and self.runtime is not None:
                node: EffectNode | None = None

                def collect(dispose: Disposable) -> None:
                    nonlocal node
                    if node is None:
                        children: list[Disposable] = []
                        node = self._register_effect(lambda: drain(children), children, "apply")
                    self._collect(node.children, dispose)

                await settle(self._execute(self._runner, collect, config))
        except BaseException as reason:
            if isinstance(reason, SIGNALS):
                raise
            self._report_error(reason)
            # A superseded load still needs cleanup, but cannot fail the new target.
            if self._runner.epoch == old_epoch:
                self._failure = reason
        self._advance_active(old_epoch)

    async def _unload(self) -> None:
        self._instance = None
        # An effect setup that triggered this unload must register its disposer
        # or pending rollback before taking the snapshot.
        await asyncio.sleep(0)
        controller = self._controller
        tasks = self._tasks
        self._controller = None
        self._tasks = None
        # aborted after the transition completes, so that abort listeners may change the state
        if controller is not None:
            controller.abort()
        # Dependents are notified when this fiber leaves ACTIVE, but may still
        # access its services during their own teardown, so the effects of this
        # fiber are only disposed after every dependent has unloaded.
        while any(impl.dependents for impl in list(self._provisions)):
            future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._release = future
            await settle(future)
        self._release = None
        # Tasks may still use the effects and required services of this fiber.
        # No task is registered once the fiber starts unloading, so the set only shrinks.
        if tasks is not None:
            # JS: `Promise.allSettled(tasks)`
            await settle(asyncio.gather(*tasks, return_exceptions=True))
        # Disposers are started in the reverse order of registration and run
        # concurrently; the order does not make one teardown wait for another.
        # Effects that depend on one another use an effect iterator or a service.
        disposables = list(self._disposables)
        disposables.reverse()
        self._disposables.clear()
        await settle(
            asyncio.gather(*(eager(self._dispose_fiber(dispose)) for dispose in disposables))
        )
        self._commit(None)
        self._advance_inactive()

    async def _dispose_fiber(self, dispose: Disposable) -> None:
        try:
            # force async stack trace
            await asyncio.sleep(0)
            await settle(invoke(dispose))
        except BaseException as reason:
            if isinstance(reason, SIGNALS):
                raise
            self._report_error(reason)

    def _update(self) -> None:
        """Dispatch an accepted update to the current execution."""
        result = self._validation
        epoch = self._runner.epoch
        phase: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def updating() -> FiberState:
            self._inertia = phase
            return FiberState.UPDATING

        self._update_state(updating)
        try:
            # the default tail restarts the execution, which is then unloaded after the chain
            task: Any = ensure_task(
                self._events.cascade(
                    self,
                    "update",
                    result.value,
                    lambda: self._bump() if self._runner.epoch == epoch else None,
                )
            )
        except BaseException as error:
            if isinstance(error, SIGNALS):
                raise
            task = rejected(error)

        def settled(reason: BaseException | None) -> None:
            try:
                if reason is None:
                    self._advance_active(epoch)
                else:
                    self._report_error(reason)
                    # a failure after the execution is superseded cannot fail the new target
                    if self._runner.epoch == epoch:
                        self._failure = reason
                    self._advance_active(epoch)
            except BaseException as error:
                if isinstance(error, SIGNALS):
                    raise
                # keep `_inertia` from rejecting
                self._report_error(error)
            finally:
                resolve(phase)

        on_settled(task, on_success=lambda _: settled(None), on_failure=settled)

    def _accept_update(self) -> bool:
        """Accept the latest request, if it validated. Only the last request can win; earlier
        successes remain available until then."""
        queue = self._pending_updates
        update = queue[-1] if queue else None
        if update is None or update.validation.status != "fulfilled":
            return False
        queue.pop()
        for earlier in queue:
            reject(earlier.promise, UpdateSupersededError())
        queue.clear()
        self._validation = update.validation
        self._callback(self.options.commit, self.config)
        resolve(update.promise)
        return True

    async def _validate_config(self) -> None:
        validation = self._validation
        result = await self._validate_raw(validation.raw)
        if self._disposed or self._validation is not validation:
            return
        self._validation = result
        if result.status == "rejected":
            self._report_error(cast("BaseException", result.reason))
        self._advance()

    async def _validate_update(self, update: Update) -> None:
        validation = update.validation
        result = await self._validate_raw(validation.raw)
        if self._disposed or update.validation is not validation:
            return
        queue = self._pending_updates
        if update not in queue:
            return
        if result.status == "rejected":
            queue.remove(update)
            reject(update.promise, cast("BaseException", result.reason))
        else:
            update.validation = result
        self._advance()

    async def _validate_raw(self, raw: Any) -> Validation:
        """Validate a raw configuration: through the schema of the component, wrapped in the
        custom validator of the options if there is one. Never raises."""
        try:
            if self.runtime is None:
                return Validation("fulfilled", raw, value=raw)
            # A custom validator may call validate() after the component has been replaced.
            schema = self.runtime.Config

            async def validate(config: Any) -> Any:
                # JS: `if (!schema)`: only a missing schema skips validation, an invalid one fails
                if schema is None:
                    return config
                standard = member(schema, "~standard")
                validate_ = member(standard, "validate") if is_object(standard) else None
                if not callable(validate_):
                    raise TypeError("component Config must implement Standard Schema V1")
                result = await settle(promise(validate_(config)))
                if member(result, "issues"):
                    raise ValidationError(member(result, "issues"))
                return member(result, "value")

            # `promise()`: awaiting validates at once, and what it awaits always yields a turn,
            # as an await does in JS even when nothing asynchronous is going on
            value = await settle(
                promise(
                    call(self.options.config, self, raw, validate)
                    if self.options.config is not None
                    else validate(raw)
                )
            )
            return Validation("fulfilled", raw, value=value)
        except BaseException as reason:
            if isinstance(reason, SIGNALS):
                raise
            return Validation("rejected", raw, reason=reason)

    def _set_inject(self, inject: dict[str, Any]) -> None:
        prev_inject = self._inject
        self._inject = inject
        services = self.ctx._services
        for name in prev_inject:
            if name not in inject:
                services._untrack(self, name)
        self._staged = {}
        for name in inject:
            if name not in prev_inject:
                services._track(self, name)
            self._stage(name)

    def _notify(self, names: Sequence[str], filter: Callable[[Context, str], bool]) -> None:
        """JS: ``_notify``: re-resolve the services of `names` this fiber declares, in the realms
        `filter` admits."""
        if self._disposed:
            return
        changed = False
        for name in names:
            if name not in self._inject or not filter(self.ctx, name):
                continue
            if self._stage(name):
                changed = True
        if changed:
            self._advance()

    def _stage(self, name: str) -> bool:
        """Record the implementation `name` currently resolves to, if it changed."""
        impl = self._resolve_impl(name)
        if impl is self._staged.get(name):
            return False
        if self._staged is self._committed:
            self._staged = dict(self._staged)
        if impl is not None:
            self._staged[name] = impl
        else:
            self._staged.pop(name, None)
        return True

    def _resolve_impl(self, name: str) -> Impl | None:
        impl = self.ctx._services._get_impl(name, True)
        if impl is None:
            return None
        try:
            if impl.check is not None and not call(impl.check, get_traceable(self.ctx, impl.value)):
                return None
        except BaseException as error:
            if isinstance(error, SIGNALS):
                raise
            impl.ctx._components._report_error(impl.ctx.fiber, error)
            return None
        return impl

    def _committable(self) -> bool:
        """An existing execution can only commit a subset of its current bindings."""
        if self._staged is self._committed:
            return True
        for name in self._inject:
            impl = self._staged.get(name)
            if impl is None or (
                self._committed is not None and self._committed.get(name) is not impl
            ):
                return False
        return True

    def _commit(self, next: dict[str, Impl] | None) -> None:
        prev = self._committed
        if prev is next:
            return
        self._committed = next
        if prev is not None:
            for name in list(prev):
                impl = prev[name]
                if next is not None and next.get(name) is impl:
                    continue
                if self not in impl.dependents:
                    continue
                impl.dependents.discard(self)
                if impl.dependents:
                    continue
                resolve(impl.release)
                resolve(impl.ctx.fiber._release)
            # Only a new execution can acquire implementations.
            return
        if next is not None:
            for impl in next.values():
                if impl.ctx.fiber is not self:
                    impl.dependents.add(self)

    def effect(self, setup: Callable[[], Any], label: str | None = None) -> AsyncDisposable[None]:
        """Register a revertible effect on this fiber. Raises a ``FiberError`` with code
        ``NOT_LIVE`` if the fiber is not live.

        :param setup: what acquires the effect. It may return a teardown function, a promise of
            one, or yield several from a (sync or async) generator.
        :param label: diagnostic label identifying the effect.
        :return: a handle that reverts the effect; for an asynchronous setup, it can also be
            awaited until setup settles, and yields a handle to the same disposal.
        """
        self.assert_live()

        disposables: list[Disposable] = []

        def collect(dispose: Disposable) -> None:
            self._collect(disposables, dispose)

        runner = EffectRunner(epoch=True, execute=setup)

        task: asyncio.Future[None] | None = None
        try:
            task = self._execute(runner, collect)
        except BaseException as reason:
            if isinstance(reason, SIGNALS):
                raise
            if disposables:
                rollback: asyncio.Future[None] = asyncio.get_running_loop().create_future()

                def wait() -> asyncio.Future[None]:
                    return rollback

                self._disposables[wait] = None

                async def roll_back() -> None:
                    try:
                        result = drain(disposables)
                        if result is not None:
                            await result
                    except BaseException as error:
                        if isinstance(error, SIGNALS):
                            raise
                        self._report_error(error)
                    finally:
                        self._disposables.pop(wait, None)
                        resolve(rollback)

                eager(roll_back())
            raise reason

        # All callers share one teardown. Keep the default registration until it
        # settles so that unloading the fiber also waits for a manual teardown.
        teardown: asyncio.Future[None] | None = None

        def finalize() -> None:
            self._disposables.pop(wrapper, None)

        def run() -> asyncio.Future[None] | None:
            try:
                result = drain(disposables)
                if result is not None:
                    return eager(_finally(result, finalize))
                finalize()
                return None
            except BaseException as reason:
                finalize()
                raise reason

        def settle_() -> asyncio.Future[None] | None:
            nonlocal teardown
            if not runner.epoch:
                return teardown
            runner.epoch = False
            # JS: `task ? task.then(run, run) : run()`
            teardown = eager(after_task(task)) if task is not None else run()
            return teardown

        async def after_task(pending: asyncio.Future[None]) -> None:
            # `run` is also the rejection handler: the setup error is not rethrown
            try:
                await settle(pending)
            except BaseException as reason:
                if isinstance(reason, SIGNALS):
                    if pending.cancelled():
                        return None
                    raise
            return await settle(run())

        def on_task_failed(error: BaseException) -> None:
            # If an async setup fails before disposal starts, roll back the collected
            # disposers as the teardown of the effect.
            if runner.epoch:
                try:
                    result = settle_()
                except BaseException as error:
                    if isinstance(error, SIGNALS):
                        raise
                    self._report_error(error)
                    return
                if result is not None:
                    on_settled(result, on_failure=self._report_error)

        if task is not None:
            on_settled(task, on_failure=on_task_failed)

        async def settle_handle() -> AsyncDisposable[None]:
            if task is not None:
                try:
                    await settle(task)
                except BaseException:
                    # JS: `wrapper.then` passes a failure through one promise more than the task
                    # itself, so that the teardown started on the failure is under way once the
                    # waiter resumes
                    await asyncio.sleep(0)
                    raise
            return handle

        # JS: `settle`, the function an awaited handle resolves to
        handle = AsyncDisposable[None](settle_)
        wrapper = AsyncDisposable[None](settle_, settle_handle)
        node = self._register_effect(wrapper, disposables, label)
        self._effects[handle] = node
        return wrapper

    def leak(self, dispose: Disposable) -> None:
        """Detach an effect disposer created by ``Fiber.effect`` from this fiber's automatic
        disposal, leaving the caller responsible for calling it. Does not remove the disposer from
        a component or enclosing effect that returned or yielded it."""
        try:
            node = self._effects.get(dispose)
        except TypeError:  # not weak-referenceable, hence never registered
            return
        if node is not None:
            self._disposables.pop(node.dispose, None)

    def get_effects(self) -> list[EffectMetadata]:
        """The diagnostic ``EffectMetadata`` trees of all effects currently registered on this
        fiber."""
        return self._collect_metadata(self._disposables)

    def _collect_metadata(self, disposables: Iterable[Disposable]) -> list[EffectMetadata]:
        result: list[EffectMetadata] = []
        for dispose in disposables:
            node = self._effects.get(dispose)
            if node is None:
                continue
            result.append(EffectMetadata(node.label, self._collect_metadata(node.children)))
        return result

    def _execute(
        self, runner: EffectRunner[Any], collect: Callable[[Disposable], None], *args: Any
    ) -> asyncio.Future[None] | None:
        old_epoch = runner.epoch

        def safe_collect(dispose: Any) -> None:
            if callable(dispose):
                collect(dispose)
            elif dispose is not None:
                raise TypeError("Invalid effect")

        effect: Any = runner.execute(*args)
        if callable(effect):
            collect(effect)
            return None
        if effect is None:
            return None
        if not is_object(effect):
            raise TypeError("Invalid effect")

        async def collect_later() -> None:
            dispose = await settle(effect)
            safe_collect(dispose)

        if is_awaitable(effect):
            return eager(collect_later())
        if hasattr(effect, "__iter__"):
            iterator: Iterator[Any] = iter(effect)
            while True:
                try:
                    value = next(iterator)
                except StopIteration as stop:
                    done = True
                    value = stop.value
                else:
                    done = False
                safe_collect(value)
                if done:
                    return None
        if hasattr(effect, "__aiter__"):
            iterator_ = effect.__aiter__()
            return eager(consume_async(iterator_, runner, old_epoch, safe_collect))
        raise TypeError("Invalid effect")

    def _register_effect(
        self, dispose: Disposable, children: list[Disposable], label: str | None
    ) -> EffectNode:
        self._disposables[dispose] = None
        node = EffectNode(dispose, children, label)
        self._effects[dispose] = node
        return node

    def _collect(self, disposables: list[Disposable], dispose: Disposable) -> None:
        self.leak(dispose)
        disposables.append(dispose)

    @property
    def signal(self) -> AbortSignal:
        """Abort signal for the current execution of this fiber, aborted as soon as the fiber
        starts unloading. A new signal is created each time the fiber enters ``LOADING``."""
        if not self.is_live:
            return AbortSignal.abort()
        if self._controller is None:
            self._controller = AbortController()
        return self._controller.signal

    def task[R](self, callback: Callable[[], Awaitable[R]]) -> asyncio.Future[R]:
        """Run `callback` as an active task on this fiber, delaying effect disposal during
        unloading until the task settles. Raises a ``FiberError`` with code ``NOT_LIVE`` if the
        fiber is not live.
        """
        self.assert_live()
        tasks = self._tasks
        if tasks is None:
            tasks = self._tasks = {}
        source = promise(callback())

        async def tracked() -> R:
            return await settle(source)

        task = eager(tracked())
        tasks[task] = None
        task.add_done_callback(tasks.pop)
        return task

    def _callback(self, callback: Callable[..., Any] | None, *args: Any) -> None:
        """Call a callback whose failure is only reported."""
        try:
            result = call(callback, self, *args) if callback is not None else None
            if is_object(result):
                on_settled(result, on_failure=self._report_error)
        except BaseException as error:
            if isinstance(error, SIGNALS):
                raise
            self._report_error(error)

    def _report_error(self, error: BaseException) -> None:
        """JS: ``_reportError``: hand an error that cannot be thrown to a caller to the component
        registry, which dispatches it as its ``error`` event."""
        self.ctx._components._report_error(self, error)


async def consume_async(
    iterator: Any,
    runner: EffectRunner[Any],
    old_epoch: Any,
    safe_collect: Callable[[Any], None],
) -> None:
    # force async stack trace
    await asyncio.sleep(0)
    done = False
    try:
        while runner.epoch == old_epoch:
            try:
                value = await iterator.__anext__()
            except StopAsyncIteration as stop:
                done = True
                value = getattr(stop, "value", None)
            # JS: `await iter.next()` yields a turn even when the generator yields at once
            await asyncio.sleep(0)
            safe_collect(value)
            if done:
                return
    finally:
        # close the iterator so that its finally blocks run
        if not done:
            await settle(iterator.aclose())


async def _finally(awaitable: Awaitable[Any], callback: Callable[[], None]) -> None:
    """JS: ``Promise.resolve(awaitable).finally(callback)``."""
    try:
        await settle(awaitable)
    finally:
        callback()


def _with_resolvers() -> tuple[asyncio.Future[None], Callable[[], None]]:
    """JS: ``Promise.withResolvers<void>()``."""
    future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
    return future, lambda: resolve(future)
