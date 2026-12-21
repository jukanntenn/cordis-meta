"""Port of ``packages/core/src/events.ts``.

A dispatch may carry a `thisArg`, which JS passes as ``this``. Python functions have none, so the
`thisArg` becomes the first positional argument of every listener. The internal events always carry
one:

- ``internal/plugin(fiber)``, ``internal/replace(fiber)``, ``internal/status(fiber, old_state)``
- ``internal/service(ctx, name, value)``
- ``internal/update(fiber, resolved_config, next)``
- ``internal/config(fiber, next)``
- ``internal/get(ctx, name, error, next)``, ``internal/set(ctx, name, value, error, next)``
- ``internal/listener(ctx, name, listener, options)``
- ``internal/dispatch(mode, name, args, this_arg)``
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from typing_extensions import deprecated

from .fiber import Disposable, Fiber, resolve_config
from .utils import (
    SIGNALS,
    DisposableList,
    Tracker,
    call,
    eager,
    ensure_task,
    get_filter,
    is_nullable,
    is_object,
    max_arity,
    on_settled,
    settle,
)

if TYPE_CHECKING:
    from .context import Context

__all__ = ["DispatchMode", "EventOptions", "EventsService", "Hook"]


def _aggregate(name: Any, errors: list[BaseException]) -> None:
    """JS: ``aggregate()``: the failures of the listeners of `name`, thrown together, if there are
    any."""
    if not errors:
        return
    label = f'"{name}"' if isinstance(name, str) else str(name)
    # JS: `new AggregateError(errors, ...)`, whatever its members: a `BaseExceptionGroup` is an
    # `ExceptionGroup` once every member is an `Exception`
    raise BaseExceptionGroup(f"one or more listeners of event {label} failed", errors)


type DispatchMode = Literal["emit", "parallel", "serial", "bail", "waterfall"]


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


class EventsService:
    def __init__(self, ctx: Context) -> None:
        self._hooks: dict[Any, list[Hook]] = {}
        self.ctx = ctx
        self.tracker = Tracker(property="ctx", no_shadow=True)

        def on_listener(
            this: Context, name: Any, listener: Callable[..., Any], options: EventOptions
        ) -> Any:
            if name == "internal/update" and not options.global_:
                hooks = this.fiber._hooks.setdefault("internal/update", DisposableList())
                method = hooks.unshift if options.prepend else hooks.push

                def effect() -> Callable[[], Any]:
                    removed = False

                    def hook(fiber: Fiber, config: Any, next: Callable[[], Any]) -> Any:
                        return next() if removed else call(listener, fiber, config, next)

                    dispose = method(hook)

                    def dispose_() -> Any:
                        nonlocal removed
                        removed = True
                        return dispose()

                    return dispose_

                return this.fiber.effect(effect, 'ctx.on("internal/update")')
            return None

        self.on("internal/listener", on_listener)

        def on_update(this: Fiber, config: Any, next: Callable[[], Any]) -> Any:
            cbs: list[Callable[..., Any]] = list(this._hooks.get("internal/update", []))

            def _next() -> Any:
                if not cbs:
                    return next()
                return cbs.pop(0)(this, config, _next)

            return _next()

        self.on("internal/update", on_update, EventOptions(global_=True, prepend=True))

        self.on("internal/config", lambda fiber, next: resolve_config(fiber.runtime, next()))

    def _resolve(self, type: DispatchMode, args: list[Any]) -> tuple[Any, list[Hook], Any]:
        this_arg: Any = None
        if args and (args[0] is None or is_object(args[0])):
            this_arg = args.pop(0)
        name = args.pop(0)
        if (not isinstance(name, str) or not name.startswith("internal/")) and self._hooks.get(
            "internal/dispatch"
        ):
            self.emit("internal/dispatch", type, name, args, this_arg)
        filter = get_filter(this_arg)
        hooks = [
            hook
            for hook in (self._hooks.get(name) or [])
            if hook.global_ or filter is None or filter(hook.ctx)
        ]
        return this_arg, hooks, name

    @deprecated("dispatch() is deprecated.")
    def dispatch(self, type: DispatchMode, args: Sequence[Any]) -> list[Callable[..., Any]]:
        this_arg, hooks, _ = self._resolve(type, list(args))

        def make(hook: Hook) -> Callable[..., Any]:
            def invoke(*args: Any) -> Any:
                if hook.removed:
                    if type == "waterfall":
                        return args[-1]()
                    return None
                return apply_hook(hook, this_arg, args)

            return invoke

        return [make(hook) for hook in hooks]

    async def parallel(self, *args: Any) -> None:
        args_ = list(args)
        this_arg, hooks, name = self._resolve("parallel", args_)

        async def run(hook: Hook) -> Any:
            if not hook.removed:
                # a listener may be async: its promise is what gets settled here
                return await settle(apply_hook(hook, this_arg, args_))

        results = await settle(
            asyncio.gather(*(eager(run(hook)) for hook in hooks), return_exceptions=True)
        )
        errors = [result for result in results if isinstance(result, BaseException)]
        _aggregate(name, errors)

    def emit(self, *args: Any) -> None:
        args_ = list(args)
        this_arg, hooks, name = self._resolve("emit", args_)
        errors: list[BaseException] = []
        for hook in hooks:
            if hook.removed:
                continue
            try:
                result = apply_hook(hook, this_arg, args_)
                if is_object(result):
                    # the failure of an async listener is logged with the context that registered it
                    on_settled(
                        result, on_failure=lambda error, ctx=hook.ctx: ctx.logger.error(error)
                    )
            except BaseException as error:
                if isinstance(error, SIGNALS):
                    raise
                errors.append(error)
        _aggregate(name, errors)

    async def serial(self, *args: Any) -> Any:
        args_ = list(args)
        this_arg, hooks, _ = self._resolve("serial", args_)
        for hook in hooks:
            if hook.removed:
                continue
            result = await settle(apply_hook(hook, this_arg, args_))
            if not is_nullable(result):
                return result
        return None

    def bail(self, *args: Any) -> Any:
        args_ = list(args)
        this_arg, hooks, _ = self._resolve("bail", args_)
        for hook in hooks:
            if hook.removed:
                continue
            result = apply_hook(hook, this_arg, args_)
            if not is_nullable(result):
                return result
        return None

    def waterfall(self, *args: Any) -> Any:
        args_ = list(args)
        this_arg, hooks, _ = self._resolve("waterfall", args_)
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

    def register(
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
            return lambda: self.unregister(name, hook)

        return self.ctx.fiber.effect(effect, label)

    def unregister(self, name: Any, hook: Hook) -> bool | None:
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
        self,
        name: Any,
        listener: Callable[..., Any],
        options: bool | EventOptions | None = None,
    ) -> Disposable[Any]:
        if not isinstance(options, EventOptions):
            options = EventOptions(prepend=options)

        # handle special events
        self.ctx.fiber.assert_active()
        listener = self.ctx.reflect.bind(listener)
        result = self.bail(self.ctx, "internal/listener", name, listener, options)
        if result:
            return result
        label = f"ctx.on({json.dumps(name) if isinstance(name, str) else str(name)})"
        return self.register(label, name, listener, options)

    def once(
        self,
        name: Any,
        listener: Callable[..., Any],
        options: bool | EventOptions | None = None,
    ) -> Disposable[Any]:
        def wrapper(*args: Any) -> Any:
            dispose()
            return call(listener, *args)

        dispose = self.on(name, wrapper, options)
        return dispose
