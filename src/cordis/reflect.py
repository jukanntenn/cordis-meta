"""Port of ``packages/core/src/reflect.ts``.

The proxy handler that guards attribute access on a context (JS: ``ReflectService.handler``) is the
attribute protocol of ``cordis.Context`` itself: ``__getattribute__``, ``__setattr__`` and
``__contains__``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .fiber import Disposable, Fiber
from .utils import (
    SIGNALS,
    Tracker,
    _reflect_get,
    _reflect_set,
    get_traceable,
    is_nullable,
    settle,
)

if TYPE_CHECKING:
    from .context import Context

__all__ = ["Impl", "Property", "ReflectService", "locate"]

# JS: the access error is built lazily and its stack is spliced so that the caller of the access
# comes first. A Python exception raised where the access happens carries exactly that traceback.
RESERVED_WORDS = ("prototype", "then")


def _is_number_string(prop: str) -> bool:
    """JS: ``parseInt(prop).toString() === prop``, which holds for a plain decimal integer."""
    try:
        number = int(prop)
    except ValueError:
        return False
    # JS prints integers of 1e21 and above in exponential notation
    return abs(number) < 10**21 and str(number) == prop


def is_special_property(prop: str) -> bool:
    """Whether a property bypasses the access checks.

    - is a symbol: in Python, a name the framework keeps to itself, i.e. one starting with ``_``
    - is a reserved word (prototype, then)
    - is a number string (0, 1, 2, ...)
    - starts with ``_``
    """
    return prop.startswith("_") or prop in RESERVED_WORDS or _is_number_string(prop)


class Namespace:
    """Exposes the properties of a context that share a prefix as plain attributes (JS: a proxy over
    a frozen, empty target)."""

    __slots__ = ("_Namespace__ctx", "_Namespace__prefix", "original")

    def __init__(self, ctx: Context, prefix: str, target: object) -> None:
        object.__setattr__(self, "_Namespace__ctx", ctx)
        object.__setattr__(self, "_Namespace__prefix", prefix)
        # `original` unwraps the view, so that every view of a namespace reports the same target.
        object.__setattr__(self, "original", target)

    def __getattribute__(self, name: str) -> Any:
        get = object.__getattribute__
        if name.startswith("_Namespace__"):
            return get(self, name)
        if name == "original":
            return get(self, "original")
        if is_special_property(name):
            try:
                return get(self, name)
            except AttributeError:
                return None
        return getattr(get(self, "_Namespace__ctx"), get(self, "_Namespace__prefix") + name)

    def __setattr__(self, name: str, value: Any) -> None:
        if is_special_property(name):
            raise AttributeError(f'cannot set attribute "{name}" of a namespace')
        setattr(
            object.__getattribute__(self, "_Namespace__ctx"),
            object.__getattribute__(self, "_Namespace__prefix") + name,
            value,
        )

    def __contains__(self, name: str) -> bool:
        if is_special_property(name):
            return False
        prefix = object.__getattribute__(self, "_Namespace__prefix")
        return prefix + name in object.__getattribute__(self, "_Namespace__ctx")


class Property:
    """How a name is resolved on a context: as a service or through an accessor."""

    class Service:
        type = "service"

    class Accessor:
        type = "accessor"

        def __init__(
            self,
            get: Callable[[Context, Any, BaseException], Any],
            set: Callable[[Context, Any, Any, BaseException], bool] | None = None,
        ) -> None:
            self.get = get
            self.set = set


type PropertyDef = Property.Service | Property.Accessor


@dataclass(eq=False)
class Impl:
    uid: int
    name: str
    ctx: Context
    # Actual isolation symbol; may differ from the provider context after a blocked transfer.
    isolate: Any
    value: Any = None
    check: Callable[[Any], bool] | None = None
    release: asyncio.Future[None] | None = None
    dependents: set[Fiber] = field(default_factory=set)


def locate(ctx: Context, name: str) -> tuple[Fiber | None, Impl | None] | None:
    """Resolve an access to service `name` from the def site `ctx` by walking up its fibers.

    - ``(None, impl)``: a fiber provides the impl itself in the same isolation.
    - ``(fiber, impl)``: the impl comes from the committed view of `fiber`.
    - ``(fiber, None)``: `fiber` declares the service but is inactive.
    - ``None``: no fiber declares the service, or the walk reaches a context that isolates
      `name` again.
    """
    key = ctx._isolate.get(name)
    table: Any = ctx._isolate
    fiber = ctx.fiber
    while True:
        impl: Impl | None = None
        for provision in fiber.provisions:
            if provision.name == name and provision.ctx._isolate.get(name) is key:
                impl = provision
        if impl is not None:
            return None, impl
        while table is not fiber.ctx._isolate:
            if table is None or name in table.maps[0]:
                return None
            # JS: `Object.getPrototypeOf(table)`. An isolation made by `Context.isolate()` keeps
            # the table it derives from as its second layer; `ChainMap.parents` would only copy it.
            table = table.maps[1] if len(table.maps) > 1 else None
        impl = (fiber.committed or {}).get(name)
        if impl is not None or name in fiber.inject:
            return fiber, impl
        if fiber.runtime is None:
            return None
        fiber = fiber.parent.fiber


def _label(value: Any) -> str:
    """JS: ``JSON.stringify(value)``, for the label of an effect."""
    try:
        return json.dumps(value, separators=(",", ":"), default=lambda item: vars(item))
    except (TypeError, ValueError):
        return "{}"


class Bound:
    """A listener whose `this` and arguments are traced for the context it was registered with
    (JS: the proxy made by ``ReflectService.bind``, which traces on apply)."""

    __slots__ = ("__wrapped__", "callback", "trace")

    def __init__(self, callback: Callable[..., Any], trace: Callable[[Any], Any]) -> None:
        self.callback = callback
        self.trace = trace
        # the listener itself, for what it declares about its arguments
        self.__wrapped__ = callback

    def __call__(self, *args: Any) -> Any:
        return self.callback(*[self.trace(arg) for arg in args])


class ReflectService:
    def __init__(self, ctx: Context) -> None:
        self.store: dict[Any, Impl] = {}
        self.props: dict[str, PropertyDef] = {}
        self._impl_counter = 0
        self.ctx = ctx
        self.tracker = Tracker(property="ctx", no_shadow=True)

        self.mixin("reflect", ["get", "set", "provide", "accessor", "mixin"])
        self.mixin("fiber", ["runtime", "effect"])
        self.mixin("registry", ["inject", "use", "plugin"])
        self.mixin("events", ["on", "once", "parallel", "emit", "serial", "bail", "waterfall"])

    def get(self, name: str, strict: bool = True) -> Any:
        impl = self._get_impl(name, strict)
        return get_traceable(self.ctx, impl.value if impl is not None else None)

    def _get_impl(self, name: str, strict: bool = True) -> Impl | None:
        key = self.ctx._isolate.get(name)
        impl = self.store.get(key) if key is not None else None
        if impl is None:
            return None
        if strict and not Fiber._is_available(impl.ctx.fiber.state):
            return None
        return impl

    def set(self, name: str, value: Any, error: BaseException | None = None) -> bool:
        key = self.ctx._isolate.get(name)
        impl = self.store.get(key)
        if impl is None:
            raise RuntimeError(f'cannot set property "{name}" without provide')
        if impl.ctx.fiber is not self.ctx.fiber:
            raise RuntimeError(f'cannot set property "{name}" in multiple fibers')
        impl.value = value
        return True

    def provide(
        self,
        name: str,
        value: Any = None,
        check: Callable[[Any], bool] | None = None,
    ) -> Disposable[Any]:
        def effect() -> Callable[[], Any]:
            if name in self.props and self.props[name].type != "service":
                raise RuntimeError(
                    f'property "{name}" is already declared as {self.props[name].type}'
                )
            self.props[name] = Property.Service()

            root_isolate = self.ctx._root._isolate
            if root_isolate.maps[0].get(name) is None:
                root_isolate.maps[0][name] = object()
            key = self.ctx._isolate.get(name)
            self._impl_counter += 1
            impl = Impl(
                uid=self._impl_counter,
                name=name,
                value=value,
                ctx=self.ctx,
                check=check,
                isolate=key,
            )
            if self.store.get(key) is not None:
                raise RuntimeError(
                    f'service "{name}" has been registered at <{self.store[key].ctx.fiber.name}>'
                )
            self.store[key] = impl
            self.ctx.fiber.provisions.add(impl)
            if Fiber._is_available(self.ctx.fiber.state):
                self.notify([name])

            async def withdraw() -> None:
                if self.store.get(impl.isolate) is impl:
                    del self.store[impl.isolate]
                self.ctx.isolate(name, impl.isolate).reflect.notify([name])
                # Retired bindings cannot gain new dependents. Wait only for their
                # cleanup, even if a fiber has left the registry or starts a new load.
                # Yield even without direct dependents so child cleanup can still
                # access the inherited service before its provision is removed.
                future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                impl.release = future
                if not impl.dependents:
                    future.set_result(None)
                await settle(future)
                impl.release = None
                # ensure self access before dependencies cleanup
                self.ctx.fiber.provisions.discard(impl)

            return withdraw

        return self.ctx.fiber.effect(effect, f"ctx.provide({_label(name)})")

    def notify(
        self,
        names: Sequence[str],
        filter: Callable[[Context, str], bool] | None = None,
    ) -> None:
        if filter is None:

            def filter(ctx: Context, name: str) -> bool:
                return ctx._isolate.get(name) is self.ctx._isolate.get(name)

        for runtime in list(self.ctx.registry.values()):
            for fiber in list(runtime.fibers):
                has_update = False
                for name in names:
                    if name not in fiber.inject:
                        continue
                    if not filter(fiber.ctx, name):
                        continue
                    has_update = True
                    fiber._check_impl(name)
                if not has_update:
                    continue
                fiber._refresh()
        for name in names:

            def predicate(target: Context, _name: str = name) -> bool:
                return filter(target, _name)

            self_ = self.ctx._child(self.ctx, {"_filter": predicate})
            impl = self._get_impl(name, False)
            try:
                self.ctx.events.emit(
                    self_, "internal/service", name, impl.value if impl is not None else None
                )
            except BaseException as error:
                if isinstance(error, SIGNALS):
                    raise
                self.ctx.logger.error(error)

    def accessor(self, name: str, options: Property.Accessor) -> Disposable[None]:
        def effect() -> Callable[[], Any]:
            if name in self.props:
                raise RuntimeError(
                    f'property "{name}" is already declared as {self.props[name].type}'
                )
            self.props[name] = options
            return lambda: self.props.pop(name, None)

        return self.ctx.fiber.effect(effect, f"ctx.accessor({_label(name)})")

    def namespace(self, name: str) -> Disposable[None]:
        """Expose `name:key` as `ctx[name][key]` in the accessing context."""
        target = object()
        prefix = name + ":"

        def get(ctx: Context, receiver: Any, error: BaseException) -> Namespace:
            return Namespace(ctx, prefix, target)

        return self.accessor(name, Property.Accessor(get=get))

    def mixin(self, source: Any, mixins: Sequence[str] | Mapping[str, str]) -> Disposable[None]:
        self_ = self

        def effect() -> Iterator[Disposable]:
            entries: list[tuple[str, str]]
            if isinstance(mixins, Mapping):
                entries = list(mixins.items())
            else:
                entries = [(key, key) for key in mixins]

            def get_target(ctx: Context, error: BaseException) -> Any:
                # TODO enhance error message
                return getattr(ctx, source if isinstance(source, str) else str(source))

            for key, value in entries:

                def get(ctx: Context, receiver: Any, error: BaseException, _key: str = key) -> Any:
                    service = get_target(ctx, error)
                    if is_nullable(service):
                        return service
                    # JS: `receiver ? withProps(receiver, service) : service`
                    mixin = receiver if receiver else service
                    return _reflect_get(service, _key, mixin)

                def set_(
                    ctx: Context,
                    value: Any,
                    receiver: Any,
                    error: BaseException,
                    _key: str = key,
                ) -> bool:
                    service = get_target(ctx, error)
                    mixin = receiver if receiver else service
                    _reflect_set(service, _key, value, mixin)
                    return True

                yield self_.accessor(value, Property.Accessor(get=get, set=set_))

        return self.ctx.fiber.effect(effect, f"ctx.mixin({_label(source)})")

    def trace[T](self, value: T) -> T:
        return get_traceable(self.ctx, value)

    def bind(self, callback: Callable[..., Any]) -> Bound:
        return Bound(callback, lambda arg: get_traceable(self.ctx, arg))
