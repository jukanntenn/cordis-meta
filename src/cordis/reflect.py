"""Port of ``packages/core/src/reflect.ts``.

The proxy handler that guards attribute access on a context (JS: ``ServiceRegistry._handler``) is
the attribute protocol of ``cordis.Context`` itself: ``__getattribute__``, ``__setattr__`` and
``__contains__``.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from .events import EventEmitter, EventEmitterOptions
from .utils import (
    _MISSING,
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
    from .fiber import Disposable, Fiber

__all__ = ["Impl", "Property", "ServiceRegistry", "locate"]

# JS: the access error is built lazily and its stack is spliced so that the caller of the access
# comes first. A Python exception raised where the access happens carries exactly that traceback.
RESERVED_WORDS = ("prototype", "then")

# symbol-keyed properties whose values are traced like string-keyed ones
INTERNAL_SERVICES = ("_events", "_services", "_components")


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
    """JS: ``Impl``: an active service implementation record, kept in ``ServiceRegistry.store``."""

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

    - ``(None, impl)``: a fiber provides the impl itself in the same isolation realm.
    - ``(fiber, impl)``: the impl comes from the committed view of `fiber`.
    - ``(fiber, None)``: `fiber` declares the service but has no execution.
    - ``None``: no fiber declares the service, or the walk reaches a context that isolates
      `name` again.
    """
    key = ctx._isolate.get(name)
    table: Any = ctx._isolate
    fiber = ctx.fiber
    while True:
        impl: Impl | None = None
        for provision in fiber._provisions:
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
        # the committed view holds exactly the names granted to the execution,
        # which may differ from the current `inject`
        committed = fiber._committed
        if name in (committed if committed is not None else fiber.inject):
            return fiber, committed.get(name) if committed is not None else None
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


class ServiceRegistry:
    """JS: ``ServiceRegistry``, installed as ``ctx._services``: manages service registration,
    resolution and notifications.

    Its events (JS: ``ServiceRegistry.Events``) are ``service(ctx, name, value)``, dispatched with
    ``emit``, and the cascades ``get(ctx, name, error, next)`` and ``set(ctx, name, value, error,
    next)``.
    """

    def __init__(self, ctx: Context) -> None:
        #: Map from isolation realm symbols to active service implementation records.
        self.store: dict[Any, Impl] = {}
        self.props: dict[str, PropertyDef] = {}
        #: Registered fibers, indexed by the names of the services they declare.
        self._dependents: dict[str, dict[Fiber, None]] = {}
        self._events: EventEmitter = EventEmitter(
            ctx, EventEmitterOptions(label="ctx[Context.services]")
        )
        self.ctx = ctx
        self.tracker = Tracker(property="ctx", no_shadow=True)

        self.mixin("_services", ["get", "set", "provide"])
        self.mixin("fiber", ["runtime", "effect"])
        self.mixin("_components", ["inject", "use", "plugin"])
        self.mixin("_events", ["on", "once", "emit", "parallel", "bail", "serial", "waterfall"])

    def on(self, name: Any, listener: Callable[..., Any], options: Any = None):
        """JS: mixed in by ``EventEmitter.mixin(this.prototype, '_events', ['on'])``."""
        return self._events.on(name, listener, options)

    def get(self, name: str) -> Any:
        """Get a service value without requiring `inject`.

        - If no fiber provides the service in the current isolation realm, returns `None`.
        - If the providing fiber is ready (JS: ``isReady``), returns the service.
        - If the calling fiber or one of its ancestors provides the service, or the calling code
          has the service injected, returns the service.
        - Otherwise, returns `None`.
        """
        impl = self._get_impl(name, False)
        if impl is None:
            return None
        caller = getattr(self, "caller", None)
        def_site: Context = self.ctx if caller is None else caller
        if not impl.ctx.fiber.is_ready:
            result = locate(def_site, name)
            if result is None or result[1] is not impl:
                return None
        # trace the value with the same def site as a property read, which a service method
        # reaches through a shadow
        ctx = self.ctx if def_site is self.ctx else self.ctx.extend({"_shadow": def_site})
        return get_traceable(ctx, impl.value)

    def _get_impl(self, name: str, strict: bool = True) -> Impl | None:
        """Look up the ``Impl`` record for `name` in the current isolation realm. A strict lookup
        only finds a service whose provider is ready."""
        key = self.ctx._isolate.get(name)
        impl = self.store.get(key) if key is not None else None
        if impl is None:
            return None
        if strict and not impl.ctx.fiber.is_ready:
            return None
        return impl

    def set(self, name: str, value: Any) -> bool:
        """Replace the value of a service provided by the current fiber. Raises if `name` is not
        provided in the current realm or is provided by another fiber."""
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
    ) -> Disposable[None]:
        """Register a service implementation that is removed on unload.

        - Raises if `name` is already declared on the context or already provided in the same
          isolation realm.
        - Disposal notifies dependents and waits for all dependent fibers to finish unloading
          before withdrawing the provision.

        :param check: optional availability predicate evaluated in a dependent's context.
        :return: a disposer that unregisters the service.
        """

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
            impl = Impl(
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
            self.ctx.fiber._provisions[impl] = None
            if self.ctx.fiber.is_ready:
                self.notify([name])

            async def withdraw() -> None:
                if self.store.get(impl.isolate) is impl:
                    del self.store[impl.isolate]
                self.ctx.isolate(name, impl.isolate)._services.notify([name])
                # Retired bindings cannot gain new dependents. Wait only for their
                # cleanup, even if a fiber has left the registry or starts a new load.
                future: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                impl.release = future
                if not impl.dependents:
                    future.set_result(None)
                await settle(future)
                impl.release = None
                # ensure self access before dependencies cleanup
                self.ctx.fiber._provisions.pop(impl, None)

            return withdraw

        return self.ctx.fiber.effect(effect, f"ctx.provide({_label(name)})")

    def notify(
        self,
        names: Sequence[str],
        filter: Callable[[Context, str], bool] | None = None,
    ) -> None:
        """Re-evaluate the fibers depending on `names`, within the isolation realms `filter`
        admits, then dispatch the ``service`` event for each of them."""
        if filter is None:

            def filter(ctx: Context, name: str) -> bool:
                return ctx._isolate.get(name) is self.ctx._isolate.get(name)

        # collected before any refresh, so that changes of `_dependents` during the loop do not
        # affect it
        fibers: dict[Fiber, None] = {}
        for name in names:
            for fiber in self._dependents.get(name, {}):
                fibers[fiber] = None
        for fiber in fibers:
            fiber._notify(names, filter)
        for name in names:

            def predicate(target: Context, _name: str = name) -> bool:
                return filter(target, _name)

            self_ = self.ctx._child(self.ctx, {"_filter": predicate})
            impl = self._get_impl(name, False)
            try:
                self._events.emit(self_, "service", name, impl.value if impl is not None else None)
            except BaseException as error:
                if isinstance(error, SIGNALS):
                    raise
                self.ctx._components._report_error(self.ctx.fiber, error)

    def _track(self, fiber: Fiber, name: str) -> None:
        self._dependents.setdefault(name, {})[fiber] = None

    def _untrack(self, fiber: Fiber, name: str) -> None:
        fibers = self._dependents.get(name)
        if fibers is not None and fibers.pop(fiber, _MISSING) is not _MISSING and not fibers:
            del self._dependents[name]

    def accessor(self, name: str, options: Property.Accessor) -> Disposable[None]:
        """Define a computed context property backed by the `get` and optional `set` hooks of
        `options`. Raises if `name` is already declared."""

        def effect() -> Callable[[], Any]:
            if name in self.props:
                raise RuntimeError(
                    f'property "{name}" is already declared as {self.props[name].type}'
                )
            self.props[name] = options
            return lambda: self.props.pop(name, None)

        return self.ctx.fiber.effect(effect, f"ctx.accessor({_label(name)})")

    def namespace(self, name: str) -> Disposable[None]:
        """Expose `name:key` as ``ctx[name][key]`` in the accessing context."""
        target = object()
        prefix = name + ":"

        def get(ctx: Context, receiver: Any, error: BaseException) -> Namespace:
            return Namespace(ctx, prefix, target)

        return self.accessor(name, Property.Accessor(get=get))

    def mixin(self, source: str, mixins: Sequence[str] | Mapping[str, str]) -> Disposable[None]:
        """Forward selected members of service `source` onto the context as accessors.

        :param mixins: property names to forward as-is, or a map from source keys to context keys.
        """
        self_ = self

        def effect() -> Iterator[Disposable]:
            entries: list[tuple[str, str]]
            if isinstance(mixins, Mapping):
                entries = list(mixins.items())
            else:
                entries = [(key, key) for key in mixins]

            def get_target(ctx: Context, error: BaseException) -> Any:
                # TODO enhance error message
                return getattr(ctx, source)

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

    def _trace[T](self, value: T) -> T:
        return get_traceable(self.ctx, value)

    def _bind(self, callback: Callable[..., Any]) -> Bound:
        return Bound(callback, self._trace)
