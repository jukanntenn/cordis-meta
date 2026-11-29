"""Port of ``packages/core/src/fiber.ts``."""

from __future__ import annotations

import asyncio
import enum
from collections.abc import (
    AsyncIterable,
    Awaitable,
    Callable,
    Iterable,
    Iterator,
    Mapping,
    Sequence,
)
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from typing_extensions import TypeIs

from .utils import (
    DisposableList,
    call,
    completed,
    eager,
    ensure_task,
    get_traceable,
    is_awaitable,
    is_constructor,
    is_object,
    member,
    resolve,
    resolved,
    settle,
    then,
)

if TYPE_CHECKING:
    from .context import Context
    from .reflect import Impl
    from .registry import Runtime

__all__ = [
    "AsyncDisposable",
    "CordisError",
    "Disposable",
    "Effect",
    "EffectMeta",
    "EffectRunner",
    "Fiber",
    "FiberOptions",
    "FiberState",
    "Issue",
    "PathSegment",
    "StandardSchemaProps",
    "StandardSchemaResult",
    "StandardSchemaV1",
    "ValidationError",
    "invoke",
    "resolve_config",
    "settled",
]

type PropertyKey = str | int


class PathSegment(TypedDict):
    key: PropertyKey


class Issue(TypedDict):
    message: str
    path: NotRequired[Sequence[PropertyKey | PathSegment]]


class StandardSchemaResult(TypedDict):
    value: NotRequired[Any]
    issues: NotRequired[Sequence[Issue]]


class StandardSchemaProps(TypedDict):
    version: int
    vendor: str
    validate: Callable[[Any], StandardSchemaResult | Any]


# The Standard Schema V1 interface (<https://standardschema/dev>), keyed by `'~standard'`.
type StandardSchemaV1 = Mapping[str, StandardSchemaProps]


class ValidationError(TypeError):
    """Raised for a config that does not satisfy the schema of its component."""

    def __init__(self, issues: Sequence[Issue]) -> None:
        self.issues: Sequence[Issue] = issues
        super().__init__(
            "invalid config:\n"
            + "\n".join(
                f"  - {member(issue, 'message')} "
                f"(at {ValidationError.format_path(member(issue, 'path'))})"
                if member(issue, "path")
                else f"  - {member(issue, 'message')}"
                for issue in issues
            )
        )

    @staticmethod
    def is_(error: BaseException | None) -> TypeIs[ValidationError]:
        return isinstance(error, ValidationError)

    @staticmethod
    def normalize_path(
        path: Sequence[PropertyKey | PathSegment] | None = None,
    ) -> list[PropertyKey]:
        return [
            member(segment, "key") if is_object(segment) else segment for segment in (path or [])
        ]

    @staticmethod
    def format_path(path: Sequence[PropertyKey | PathSegment] | None) -> str:
        return ".".join(map(str, ValidationError.normalize_path(path)))


def resolve_config(runtime: Runtime, config: Any) -> Any:
    if not runtime.Config:
        return config
    # TODO: async validation
    result = member(member(runtime.Config, "~standard"), "validate")(config)
    if is_awaitable(result):
        raise TypeError("Async config validation is not supported")
    if member(result, "issues"):
        raise ValidationError(member(result, "issues"))
    return member(result, "value")


type Disposable[T] = Callable[[], T]

# What running a component or an effect may yield: a disposer, a promise of one, or a (sync or
# async) generator of them.
type Effect = (
    Disposable[Any]
    | Iterable[Disposable[Any]]
    | Awaitable[Disposable[Any] | None]
    | AsyncIterable[Disposable[Any]]
)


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


def invoke(dispose: Disposable) -> asyncio.Future[Any] | None:
    """Call a disposer on behalf of the framework: a promise when there is something to wait for,
    `None` otherwise (JS: the `void | Promise<void>` a disposer returns)."""
    if isinstance(dispose, AsyncDisposable):
        return dispose._call()
    return ensure_task(dispose())


class AsyncDisposable[T]:
    """The disposer returned by ``Fiber.effect``: calling it disposes, and awaiting it first
    waits for the effect to settle (JS: a function that is also a promise)."""

    __slots__ = ("_call", "_effect", "_settle")

    def __init__(
        self,
        call: Callable[[], asyncio.Future[T] | None],
        settle_: Callable[[], Any],
        effect: EffectMeta,
    ) -> None:
        self._call = call
        self._settle = settle_
        self._effect = effect

    def __call__(self) -> asyncio.Future[T]:
        # JS: `void | Promise<void>`. Awaiting the void case is fine there, so settle it instead;
        # framework code calls `invoke()` to tell the two apart.
        return settled(self._call())

    def __await__(self) -> Any:
        """JS: ``wrapper.then``: waiting for a disposer yields the function that disposes, once the
        effect has settled."""
        return self._settle().__await__()


@dataclass
class EffectMeta:
    label: str
    children: list[EffectMeta] = field(default_factory=list)


@dataclass
class EffectRunner[T]:
    epoch: T
    execute: Callable[[], Any]
    collect: Callable[[Disposable], None]


class FiberState(enum.Enum):
    PENDING = 0
    LOADING = 1
    ACTIVE = 2
    FAILED = 3
    DISPOSED = 4
    UNLOADING = 5


class CordisError(Exception):
    def __init__(self, code: CordisError.Code, message: str | None = None) -> None:
        super().__init__(message if message is not None else code.value)
        self.code = code

    class Code(enum.Enum):
        INACTIVE_EFFECT = "cannot create effect on inactive context"


INACTIVE = "__INACTIVE__"


@dataclass
class FiberOptions:
    """JS: ``Fiber.Options``; the callbacks receive the fiber as their `this`."""

    config: Callable[[Fiber, Any, Callable[[Any], Any]], Any] | None = None
    commit: Callable[[Fiber, Any], None] | None = None
    dispose: Callable[[Fiber], None] | None = None


class Fiber:
    def __init__(
        self,
        parent: Context,
        config: Any,
        inject: dict[str, Any],
        runtime: Runtime | None,
        options: FiberOptions | None = None,
    ) -> None:
        self.options = options if options is not None else FiberOptions()

        def collect(dispose: Disposable) -> None:
            self._disposables.push(dispose)

        # field initializers
        self.uid: int | None
        self.ctx: Context
        self.state = FiberState.PENDING
        self.dispose: AsyncDisposable[None] | Callable[[], asyncio.Future[None]]
        self.committed: dict[str, Impl] | None = None
        self.provisions: set[Impl] = set()
        self.inertia: asyncio.Future[None] | None = None
        self._hooks: dict[str, DisposableList[Callable[..., Any]]] = {}
        self._disposables: DisposableList[Disposable] = DisposableList()
        # Same as `self.ctx`, but with a more specific type.
        self.context: Context
        self._error: BaseException | None = None
        self._revision = 0
        self._runner: EffectRunner[Any]
        self._store: dict[str, Impl] = {}
        self._release: asyncio.Future[None] | None = None
        self._remove: Callable[[], bool] | None = None

        self.parent = parent
        self.config = config
        self.inject = inject
        self.runtime = runtime

        if runtime is not None:
            self.uid = parent.registry.counter
            self.ctx = self.context = parent.extend({"fiber": self})

            def execute() -> Any:
                callback = cast("Runtime", self.runtime).callback
                config_ = self._resolve(self.config)
                if is_constructor(callback):
                    from .registry import init_hooks

                    instance = call(callback, self.ctx, config_)
                    for hook in init_hooks(instance):
                        hook()
                    init = getattr(instance, "init", None)
                    return call(init) if init is not None else None
                return call(callback, self.ctx, config_)

            self._runner = EffectRunner(epoch=INACTIVE, execute=execute, collect=collect)

            self.context.emit("internal/plugin", self)

            for name in self.inject:
                self._check_impl(name)

            def use_effect() -> Callable[[], Any]:
                self._remove = runtime.fibers.push(self)
                try:
                    self._refresh()
                except Exception as error:
                    self.ctx.logger.error(error)
                    self._error = error
                return dispose_use

            async def dispose_use() -> None:
                self.uid = None
                self.context.emit("internal/plugin", self)
                if self.options.dispose is not None:
                    call(self.options.dispose, self)
                cast("Callable[[], bool]", self._remove)()
                runtime_ = self.runtime
                if runtime_ is not None and not runtime_.fibers.length:
                    self.ctx.registry._unregister(runtime_)
                self._set_epoch(INACTIVE)
                # `inertia` never rejects: `_reload` and `_unload` both log their
                # own work errors. A rejection here would mean the logger itself
                # failed, so let it propagate.
                while self.inertia is not None:
                    await settle(self.inertia)
                # `_set_epoch()` above returns early for a fiber that was not ACTIVE,
                # so the cached state is not refreshed. Re-derive it now that
                # `uid` is None; the empty callback falls through to `_get_state()`.
                self._update_state(lambda: None)

            self.dispose = parent.fiber.effect(use_effect, "ctx.use()")
        else:
            self.uid = 0
            self.ctx = self.context = parent
            self.state = FiberState.ACTIVE
            self.committed = {}
            self._runner = EffectRunner(epoch="0", execute=lambda: None, collect=collect)
            self.dispose = lambda: self.restart()

    def __await__(self) -> Any:
        return self.await_().__await__()

    def __repr__(self) -> str:
        return f"<Fiber {self.name} {self.state.name}>"

    def leak(self, dispose: Disposable) -> bool:
        """Stop disposing `dispose` with this fiber, so that the caller becomes responsible for
        calling it.

        :return: whether `dispose` was registered on this fiber
        """
        return self.ctx.fiber._disposables.delete(dispose)

    @property
    def name(self) -> str:
        fiber: Fiber = self
        while True:
            if fiber.runtime is not None and fiber.runtime.name:
                return fiber.runtime.name
            fiber = fiber.parent.fiber
            if fiber is fiber.parent.fiber:
                return "root"

    def assert_active(self) -> None:
        if self.uid is not None:
            return
        raise CordisError(CordisError.Code.INACTIVE_EFFECT)

    def _resolve(self, config: Any) -> Any:
        def resolve_(config: Any) -> Any:
            return self.context.waterfall("internal/config", self, lambda: config)

        if self.options.config is not None:
            return call(self.options.config, self, config, resolve_)
        return resolve_(config)

    def _execute(self, runner: EffectRunner[Any]) -> asyncio.Future[None] | None:
        old_epoch = runner.epoch

        def safe_collect(dispose: Any) -> None:
            if callable(dispose):
                runner.collect(dispose)
            elif dispose is not None:
                raise TypeError("Invalid effect")

        effect: Any = runner.execute()
        if callable(effect):
            return runner.collect(effect)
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

    def effect(self, execute: Callable[[], Any], label: str = "anonymous") -> AsyncDisposable[None]:
        self.assert_active()

        disposables: list[Disposable] = []

        def dispose_all() -> asyncio.Future[None] | None:
            task: asyncio.Future[None] | None = None
            items = disposables[:]
            disposables.clear()
            for dispose in reversed(items):
                if task is not None:
                    task = then(task, dispose)
                else:
                    result = invoke(dispose)
                    if is_awaitable(result):
                        task = result
            return task

        meta = EffectMeta(label=label)

        def collect(dispose: Disposable) -> None:
            disposables.append(dispose)
            self._disposables.delete(dispose)
            child = getattr(dispose, "_effect", None)
            if child is not None:
                meta.children.append(child)

        runner = EffectRunner(epoch=True, execute=execute, collect=collect)

        try:
            task = self._execute(runner)
        except BaseException:
            dispose_all()
            raise

        # prevent unhandled rejections, both from `task` itself and from the
        # disposer chain if it fails to settle cleanly
        if task is not None:

            def report(finished: asyncio.Future[Any]) -> None:
                if not finished.cancelled() and finished.exception() is not None:
                    self.ctx.logger.error(finished.exception())

            def on_settled(finished: asyncio.Future[Any]) -> None:
                if finished.cancelled() or finished.exception() is None:
                    return
                try:
                    result = dispose_all()
                except Exception as error:
                    self.ctx.logger.error(error)
                    return
                if result is not None:
                    result.add_done_callback(report)

            task.add_done_callback(on_settled)

        def call() -> asyncio.Future[None] | None:
            if not runner.epoch:
                return None
            runner.epoch = False
            return then(task, dispose_all) if task is not None else dispose_all()

        def dispose_async() -> asyncio.Future[None] | None:
            if not runner.epoch:
                return None
            runner.epoch = False
            return dispose_all()

        def dispose_later() -> asyncio.Future[None]:
            return settled(dispose_async())

        async def settle_() -> Callable[[], asyncio.Future[None]]:
            if task is not None:
                await settle(task)
            return dispose_later

        wrapper = AsyncDisposable(call, settle_, meta)
        disposables.append(self._disposables.push(wrapper))
        return wrapper

    def get_effects(self) -> list[EffectMeta]:
        return [
            meta
            for meta in (getattr(dispose, "_effect", None) for dispose in self._disposables)
            if meta is not None
        ]

    def _get_state(self) -> FiberState:
        if self.uid is None:
            return FiberState.DISPOSED
        if self._error is not None:
            return FiberState.FAILED
        if self._runner.epoch != INACTIVE:
            return FiberState.ACTIVE
        return FiberState.PENDING

    def _update_state(self, callback: Callable[[], FiberState | None]) -> None:
        old_state = self.state
        result = callback()
        self.state = result if result is not None else self._get_state()
        if old_state == self.state:
            return
        # FIXME internal/fiber-info
        self.context.emit("internal/status", self, old_state)

        # only notify changes between ACTIVE and NON-ACTIVE states
        if old_state != FiberState.ACTIVE and self.state != FiberState.ACTIVE:
            return
        for impl in self.provisions:
            if self.ctx.reflect.store.get(impl.isolate) is not impl:
                continue
            self.ctx.isolate(impl.name, impl.isolate).reflect.notify([impl.name])

    def _check_impl(self, name: str) -> None:
        impl = self.ctx.reflect._get_impl(name, True)
        if impl is None:
            self._store.pop(name, None)
            return
        try:
            if impl.check is not None and not call(impl.check, get_traceable(self.ctx, impl.value)):
                self._store.pop(name, None)
                return
        except Exception as error:
            impl.ctx.logger.error(error)
            self._store.pop(name, None)
            return
        self._store[name] = impl

    def _replace(self, runtime: Runtime, inject: dict[str, Any]) -> None:
        if runtime is not self.runtime:
            cast("Callable[[], bool]", self._remove)()
            self._remove = runtime.fibers.push(self)
            self.runtime = runtime
        self.inject = inject
        self.context.emit("internal/replace", self)
        self._store = {}
        for name in self.inject:
            self._check_impl(name)
        self._error = None
        self._revision += 1
        self._refresh()

    def _refresh(self) -> None:
        if self.uid is None:
            return
        epoch = str(self._revision)
        for name in self.inject:
            impl = self._store.get(name)
            if impl is None:
                epoch = INACTIVE
                break
            epoch += ":" + str(impl.uid)
        self._set_epoch(epoch)

    def _set_epoch(self, epoch: str) -> None:
        old_epoch = self._runner.epoch
        if epoch == old_epoch:
            return
        # a failed fiber only recovers through update(), which clears _error
        if self._error is not None:
            return
        self._runner.epoch = epoch
        if self.inertia is not None:
            return

        def update() -> FiberState:
            if epoch != INACTIVE and old_epoch == INACTIVE:
                self.inertia = eager(self._reload())
                return FiberState.LOADING
            self.inertia = eager(self._unload())
            return FiberState.UNLOADING

        self._update_state(update)

    async def _reload(self) -> None:
        self.committed = dict(self._store)
        for impl in self.committed.values():
            if impl.ctx.fiber is self:
                continue
            impl.dependents.add(self)
        old_epoch = self._runner.epoch
        try:
            await asyncio.sleep(0)
            if self._runner.epoch == old_epoch:
                await settle(self._execute(self._runner))
        except Exception as reason:
            # impl guarantees that the error is non-null (?)
            self.ctx.logger.error(reason)
            # A superseded load still needs cleanup, but cannot fail the new target.
            if self._runner.epoch == old_epoch:
                self._error = reason
                self._runner.epoch = INACTIVE

        def update() -> FiberState | None:
            if self._runner.epoch == old_epoch:
                self.inertia = None
                return None
            self.inertia = eager(self._unload())
            return FiberState.UNLOADING

        self._update_state(update)

    async def _dispose_fiber(self, dispose: Disposable) -> None:
        try:
            await asyncio.sleep(0)
            await settle(invoke(dispose))
        except Exception as reason:
            self.ctx.logger.error(reason)

    async def _unload(self) -> None:
        # Dependents are notified when this fiber leaves ACTIVE, but may still
        # access its services during their own teardown, so the effects of this
        # fiber are only disposed after every dependent has unloaded.
        while any(impl.dependents for impl in list(self.provisions)):
            future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
            self._release = future
            await settle(future)
        self._release = None
        # Disposers are started in the reverse order of registration and run
        # concurrently; the order does not make one teardown wait for another.
        # Effects that depend on one another use an effect iterator or a service.
        await settle(
            asyncio.gather(
                *(
                    eager(self._dispose_fiber(dispose))
                    for dispose in reversed(self._disposables.clear())
                )
            )
        )
        # release the providers waiting for this fiber to unload
        for impl in list((self.committed or {}).values()):
            if self not in impl.dependents:
                continue
            impl.dependents.discard(self)
            if impl.dependents:
                continue
            resolve(impl.release)
            resolve(impl.ctx.fiber._release)
        self.committed = None

        def update() -> FiberState | None:
            if self._runner.epoch == INACTIVE:
                self.inertia = None
                return None
            self.inertia = eager(self._reload())
            return FiberState.LOADING

        self._update_state(update)

    async def _await(self) -> Fiber:
        while self.inertia is not None:
            await settle(self.inertia)
        if self._error is not None:
            raise self._error
        return self

    def await_(self) -> asyncio.Future[Fiber]:
        """JS: ``async await()``."""
        return eager(self._await())

    async def _restart(self) -> None:
        fiber = self.ctx.fiber
        fiber.assert_active()
        fiber._revision += 1
        fiber._refresh()
        await settle(fiber.await_())

    def restart(self) -> asyncio.Future[None]:
        """JS: ``async restart()``."""
        return eager(self._restart())

    def update(self, config: Any, no_save: bool = False) -> asyncio.Future[Any]:
        fiber = self.ctx.fiber
        fiber.assert_active()
        loaded = fiber._runner.epoch != INACTIVE
        resolved_ = fiber._resolve(config) if loaded else None
        if not no_save and fiber.options.commit is not None:
            call(fiber.options.commit, fiber, config)
        fiber.config = config
        fiber._error = None

        def restart() -> asyncio.Future[None]:
            return fiber.restart()

        result = (
            fiber.context.waterfall(fiber, "internal/update", resolved_, restart)
            if loaded
            else restart()
        )
        # a listener may veto the restart, in which case there is nothing to await
        task = ensure_task(result)
        if not is_awaitable(task):
            return resolved(task)
        # the failure is already reported by the fiber, so mark it handled here:
        # a caller that drops the result cannot turn it into an unhandled
        # rejection, while `await update()` still observes it
        task.add_done_callback(
            lambda finished: None if finished.cancelled() else finished.exception()
        )
        return task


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
