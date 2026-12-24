"""Port of ``packages/core/src/events.ts``.

A dispatch may carry a `thisArg`, which JS passes as ``this``. Python functions have none, so the
`thisArg` becomes the first positional argument of every listener.

An ``EventEmitter`` is scoped to a context, which owns the listeners registered through it: they
are removed when the fiber of that context unloads. Other hosts (a fiber, the service registry, the
component registry, a service of the user's own) hold an emitter and forward part of the emitter's
methods to it (JS: ``EventEmitter.mixin()``).

The context itself is an emitter too, for the global events, whose methods are mixed onto
``Context`` (``ctx.on()``, ``ctx.emit()`` ...). Both are deprecated. So are the internal events,
whose listeners are forwarded to the host that dispatches them (JS: ``forwardInternal``):

- ``internal/fiber(fiber)``, ``internal/replace(fiber)``, ``internal/status(fiber, old_state)``:
  ``fiber``/``replace``/``status`` on ``ctx._components``
- ``internal/service(ctx, name, value)``, ``internal/get(ctx, name, error, next)``,
  ``internal/set(ctx, name, value, error, next)``: ``service``/``get``/``set`` on ``ctx._services``
- ``internal/update(fiber, config, next)``: ``update`` on the fiber itself
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from typing_extensions import deprecated

from .utils import (
    SIGNALS,
    Tracker,
    call,
    eager,
    ensure_task,
    get_filter,
    get_use_site,
    is_nullable,
    is_object,
    max_arity,
    on_settled,
    settle,
)

if TYPE_CHECKING:
    from .context import Context
    from .fiber import Disposable

__all__ = [
    "EventEmitter",
    "EventEmitterMethod",
    "EventEmitterOptions",
    "EventOptions",
    "Hook",
    "forward_internal",
]


def _aggregate(name: Any, errors: list[BaseException]) -> None:
    """JS: ``aggregate()``: the failures of the listeners of `name`, thrown together, if there are
    any."""
    if not errors:
        return
    label = f'"{name}"' if isinstance(name, str) else str(name)
    # JS: `new AggregateError(errors, ...)`, whatever its members: a `BaseExceptionGroup` is an
    # `ExceptionGroup` once every member is an `Exception`
    raise BaseExceptionGroup(f"one or more listeners of event {label} failed", errors)


type EventEmitterMethod = Literal[
    "on", "once", "emit", "emit_async", "bail", "bail_async", "cascade"
]


@dataclass(eq=False)
class EventOptions:
    prepend: bool | None = None
    global_: bool | None = None


@dataclass(eq=False)
class Hook:
    ctx: Context
    callback: Callable[..., Any]
    prepend: bool | None = None
    global_: bool | None = None
    removed: bool = False
    # the arguments the listener accepts, as JS would leave out the ones it does not declare
    arity: int | None = field(default=None, repr=False)


def arity_of(callback: Callable[..., Any]) -> int | None:
    """The arity of a listener, looked through the wrapper that traces its arguments."""
    return max_arity(getattr(callback, "__wrapped__", callback))


def apply_hook(hook: Hook, this_arg: Any, args: Sequence[Any]) -> Any:
    """JS: ``Reflect.apply(hook.callback, thisArg, args)``."""
    callback = hook.callback
    arity = hook.arity
    if this_arg is not None:
        args = (this_arg, *args)
    if arity is not None and arity < len(args):
        args = args[:arity]
    return ensure_task(callback(*args))


# JS: `next(listener?, options?) => Disposable<void>`, which registers with the default registration
type Register = Callable[
    [Context, Any, Callable[..., Any], EventOptions, Callable[..., Any]],
    "Disposable[Any]",
]


@dataclass(eq=False)
class EventEmitterOptions:
    """JS: ``EventEmitter.Options``. `register` receives the owner context as its first argument
    (JS: ``this``)."""

    label: str | None = None
    register: Register | None = None


class EventEmitter:
    """Typed event subscription and dispatch with automatic listener cleanup when a component
    unloads (JS: ``EventEmitter<E>``).

    When reached through a traced object (such as a service), the owner context is the use-site
    context; otherwise it is `ctx`.
    """

    def __init__(self, ctx: Context, options: EventEmitterOptions | None = None) -> None:
        self._hooks: dict[Any, list[Hook]] = {}
        self.options = options if options is not None else EventEmitterOptions()
        self.tracker = Tracker(property="ctx", no_shadow=True)
        # a service method passes a shadow, whose prototype is the use site
        self.ctx = get_use_site(ctx)

    @staticmethod
    def mixin(proto: type, property: str, methods: Sequence[EventEmitterMethod]) -> None:
        """Define `methods` on `proto`, each forwarding to the emitter held in `property` of
        the receiver.

        Throws if `proto` already defines one of `methods` (JS: ``EventEmitter.mixin``).
        """
        for key in methods:
            if hasattr(proto, key):
                raise RuntimeError(f'property "{key}" is already defined on the prototype')
            setattr(proto, key, _forward(key, property))

    def _resolve(self, args: list[Any]) -> tuple[Any, list[Hook], Any]:
        """JS: ``_resolve``: the `thisArg`, the matching listeners and the name of a dispatch."""
        this_arg: Any = None
        if args and (args[0] is None or is_object(args[0])):
            this_arg = args.pop(0)
        name = args.pop(0)
        filter = get_filter(this_arg)
        hooks = [
            hook
            for hook in self._hooks.get(name) or []
            if hook.global_ or filter is None or filter(hook.ctx)
        ]
        return this_arg, hooks, name

    def emit(self, *args: Any) -> None:
        """Dispatch an event synchronously to all matching listeners.

        Every matching listener still registered when reached runs even if an earlier listener
        throws. Thrown errors are collected and rethrown together as an ``AggregateError``.
        """
        args_ = list(args)
        this_arg, hooks, name = self._resolve(args_)
        errors: list[BaseException] = []
        for hook in hooks:
            if hook.removed:
                continue
            try:
                result = apply_hook(hook, this_arg, args_)
                if is_object(result):
                    # the failure of an async listener is reported with the context that
                    # registered it
                    on_settled(
                        result,
                        on_failure=lambda error, ctx=hook.ctx: ctx._components._report_error(
                            ctx.fiber, error
                        ),
                    )
            except BaseException as error:
                if isinstance(error, SIGNALS):
                    raise
                errors.append(error)
        _aggregate(name, errors)

    async def emit_async(self, *args: Any) -> None:
        """Dispatch an event asynchronously to all matching listeners concurrently.

        Every matching listener still registered when reached runs even if an earlier listener
        fails. Failures are collected and rejected together as an ``AggregateError`` after all
        listeners settle.
        """
        args_ = list(args)
        this_arg, hooks, name = self._resolve(args_)

        async def run(hook: Hook) -> Any:
            if not hook.removed:
                # a listener may be async: its promise is what gets settled here
                return await settle(apply_hook(hook, this_arg, args_))

        results = await settle(
            asyncio.gather(*(eager(run(hook)) for hook in hooks), return_exceptions=True)
        )
        errors = [result for result in results if isinstance(result, BaseException)]
        _aggregate(name, errors)

    def bail(self, *args: Any) -> Any:
        """Dispatch an event synchronously in order until a matching listener returns a non-nullish
        value: the first such value, or `None` if none bails."""
        args_ = list(args)
        this_arg, hooks, _ = self._resolve(args_)
        for hook in hooks:
            if hook.removed:
                continue
            result = apply_hook(hook, this_arg, args_)
            if not is_nullable(result):
                return result
        return None

    async def bail_async(self, *args: Any) -> Any:
        """Dispatch an event asynchronously in order, awaiting each matching listener until one
        returns a non-nullish value: the first such value, or `None` if none bails."""
        args_ = list(args)
        this_arg, hooks, _ = self._resolve(args_)
        for hook in hooks:
            if hook.removed:
                continue
            result = await settle(apply_hook(hook, this_arg, args_))
            if not is_nullable(result):
                return result
        return None

    def cascade(self, *args: Any) -> Any:
        """Dispatch an event whose final argument is a `next` continuation.

        Listeners wrap the remaining chain outermost-first; calling `next()` invokes the next
        listener and finally the supplied callback. Omitting `next()` short-circuits the remainder
        of the chain.
        """
        args_ = list(args)
        this_arg, hooks, _ = self._resolve(args_)
        inner = args_.pop()
        index = 0

        def dispatch() -> Any:
            nonlocal index
            while index < len(hooks) and hooks[index].removed:
                index += 1
            hook = hooks[index] if index < len(hooks) else None
            index += 1
            if hook is None:
                return inner()
            called = False

            def next() -> Any:
                nonlocal called
                if called:
                    raise RuntimeError("next() called multiple times")
                called = True
                return dispatch()

            return apply_hook(hook, this_arg, [*args_, next])

        return dispatch()

    @deprecated("Use `emit_async()` instead.")
    async def parallel(self, *args: Any) -> None:
        """JS: ``parallel``, deprecated."""
        return await self.emit_async(*args)

    @deprecated("Use `bail_async()` instead.")
    async def serial(self, *args: Any) -> Any:
        """JS: ``serial``, deprecated."""
        return await self.bail_async(*args)

    @deprecated("Use `cascade()` instead.")
    def waterfall(self, *args: Any) -> Any:
        """JS: ``waterfall``, deprecated."""
        return self.cascade(*args)

    def _register(
        self, label: str, name: Any, callback: Callable[..., Any], options: EventOptions
    ) -> Disposable[Any]:
        def effect() -> Callable[[], Any]:
            hooks = self._hooks.setdefault(name, [])
            hook = Hook(
                ctx=self.ctx,
                callback=callback,
                prepend=options.prepend,
                global_=options.global_,
                arity=arity_of(callback),
            )
            if options.prepend:
                hooks.insert(0, hook)
            else:
                hooks.append(hook)
            return lambda: self._unregister(name, hook)

        return self.ctx.fiber.effect(effect, label)

    def _unregister(self, name: Any, hook: Hook) -> bool | None:
        hook.removed = True
        hooks = self._hooks.get(name)
        if hooks is None:
            return None
        try:
            hooks.remove(hook)
        except ValueError:
            return None
        if not hooks:
            del self._hooks[name]
        return True

    def on(
        self, name: Any, listener: Callable[..., Any], options: EventOptions | None = None
    ) -> Disposable[Any]:
        """Register an event listener that is removed when the fiber of its owner context unloads.

        :return: a disposer that unregisters the listener.
        """
        if options is None:
            options = EventOptions()
        self.ctx.fiber.assert_live()
        listener = self.ctx._services._bind(listener)
        # JS: `${label ?? 'ctx'}.on(${name.toString() | JSON.stringify(name)})`
        label = self.options.label if self.options.label is not None else "ctx"
        label += f".on({json.dumps(name) if isinstance(name, str) else str(name)})"
        register = self.options.register

        def next(callback: Callable[..., Any] = listener, _options: EventOptions = options):
            return self._register(label, name, callback, _options)

        if register is None:
            return next()
        return register(self.ctx, name, listener, options, next)

    def once(
        self, name: Any, listener: Callable[..., Any], options: EventOptions | None = None
    ) -> Disposable[Any]:
        """Register an event listener that unregisters itself upon its first invocation.

        :return: a disposer that unregisters the listener before it fires.
        """
        called = False
        registering = True
        dispose: Disposable[Any]

        def wrapper(*args: Any) -> Any:
            nonlocal called
            if called:
                return None
            called = True
            if not registering:
                dispose()
            return call(listener, *args)

        dispose = self.on(name, wrapper, options)
        registering = False
        # the listener was called during registration, e.g. by a replay in `register`
        if called:
            dispose()
        return dispose


def _forward(key: str, property: str) -> Callable[..., Any]:
    """JS: the method ``EventEmitter.mixin()`` defines: a call of the emitter held in `property` of
    the receiver, read through it so that a traced receiver traces the emitter with the use site."""

    def method(self: Any, *args: Any) -> Any:
        return getattr(getattr(self, property), key)(*args)

    method.__name__ = key
    return method


# The host that dispatches a deprecated `internal/*` event, and the name of the event there
FORWARDED: dict[str, tuple[str, str]] = {
    "internal/update": ("fiber", "update"),
    "internal/fiber": ("_components", "fiber"),
    "internal/replace": ("_components", "replace"),
    "internal/status": ("_components", "status"),
    "internal/get": ("_services", "get"),
    "internal/set": ("_services", "set"),
    "internal/service": ("_services", "service"),
}


def forward_internal(
    ctx: Context,
    name: Any,
    listener: Callable[..., Any],
    options: EventOptions,
    next: Callable[..., Any],
) -> Disposable[Any]:
    """JS: ``forwardInternal``: a listener of a deprecated `internal/*` event is registered with the
    host that dispatches the event."""
    if not isinstance(name, str) or name not in FORWARDED:
        return next()
    host, event = FORWARDED[name]
    return getattr(ctx, host).on(event, listener, options)
