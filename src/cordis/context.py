"""Port of ``packages/core/src/context.ts``.

A context is a layered object: ``extend`` derives a new context that inherits every property of its
base and adds some of its own. The layers live in a ``collections.ChainMap``, where a write
always lands in the top layer, as a write to a JS object with a prototype chain does.

The proxy that guards attribute access on the root context (JS: ``new Proxy(this,
ServiceRegistry._handler)``) is the attribute protocol of this class. Symbol-keyed properties are
attributes here: ``symbols.isolate`` is ``_isolate``, ``symbols.intercept`` is ``_intercept``,
``symbols.shadow`` is ``_shadow``, ``symbols.root`` is ``_root`` and ``symbols.filter`` is
``_filter``. All of them start with an underscore, which is also what marks a property as internal
and exempt from the access checks. The three services a context is built around are the same kind
of property: the event bus ``_events`` (JS: ``symbols.events``), the service registry ``_services``
(``symbols.services``) and the component registry ``_components`` (``symbols.components``).
"""

from __future__ import annotations

from collections import ChainMap
from collections.abc import Mapping
from typing import Any

from typing_extensions import TypeIs

from .component import ComponentRegistry
from .events import EventEmitter, EventEmitterOptions, forward_internal
from .fiber import Fiber
from .reflect import INTERNAL_SERVICES, RESERVED_WORDS, ServiceRegistry, is_special_property, locate
from .utils import get_traceable, get_use_site, own_layer

__all__ = ["Context"]


class Context:
    @staticmethod
    def is_(value: Any) -> TypeIs[Context]:
        """JS: ``Context.is``."""
        return isinstance(value, Context)

    def __init__(self) -> None:
        props: dict[str, Any] = {}
        object.__setattr__(self, "_props", ChainMap(props))
        object.__setattr__(self, "_parent", None)
        props["_isolate"] = ChainMap({})
        props["_intercept"] = ChainMap({})
        props["_root"] = self
        props["fiber"] = Fiber(self, {}, {}, None)
        props["_services"] = ServiceRegistry(self)
        props["_components"] = ComponentRegistry(self)
        props["_events"] = EventEmitter(self, EventEmitterOptions(register=forward_internal))
        props["_services"].namespace("std")
        props["fiber"]._disposables.clear()

    def __repr__(self) -> str:
        return f"Context <{self.fiber.name}>"

    # ------------------------------------------------------------------ attribute protocol

    def __getattribute__(self, name: str) -> Any:
        if name == "_props" or name == "_parent":
            return object.__getattribute__(self, name)
        return Context._get(self, name)

    def __setattr__(self, name: str, value: Any) -> None:
        Context._set(self, name, value)

    def __contains__(self, name: str) -> bool:
        props = object.__getattribute__(self, "_props")
        if is_special_property(name):
            return name in props or hasattr(type(self), name)
        if name in props or name == "constructor" or _has_member(type(self), name):
            return True
        return bool(self._services.props.get(name))

    @staticmethod
    def _child(parent: Context, props: dict[str, Any]) -> Context:
        """JS: ``Object.create(parent)`` followed by ``Object.defineProperty`` for each property."""
        child = object.__new__(type(parent))
        object.__setattr__(
            child, "_props", ChainMap(props, object.__getattribute__(parent, "_props"))
        )
        object.__setattr__(child, "_parent", parent)
        return child

    def _get(self, name: str, receiver: Any = None) -> Any:
        props = object.__getattribute__(self, "_props")
        if is_special_property(name):
            if name in props:
                # the three services are traced, as a string-keyed property of the root is
                if name in INTERNAL_SERVICES:
                    return get_traceable(self, props[name])
                return props[name]
            try:
                return object.__getattribute__(self, name)
            except AttributeError:
                if name in RESERVED_WORDS:
                    return None
                raise
        maps = props.maps
        for index, layer in enumerate(maps):
            if name in layer:
                # only the properties of the root pass through the handler and get traced
                if index == len(maps) - 1:
                    return get_traceable(self, layer[name])
                return layer[name]
        if name == "constructor":
            return type(self)
        if _has_member(type(self), name):
            return object.__getattribute__(self, name)
        return self._access(name, receiver)

    def _access(self, name: str, receiver: Any = None) -> Any:
        """Read a name that no context declares as a plain property (JS: the rest of `get`)."""
        error = AttributeError(f'cannot get property "{name}" without inject')
        def_ = self._services.props.get(name)
        if def_ is not None and def_.type == "accessor":
            return def_.get(self, receiver, error)
        # a fiber-less def site cannot declare `inject` at all, so it keeps the unchecked root
        # access.
        def_site = own_layer(self).get("_shadow")
        if def_site is None:
            def_site = self
        if def_site.fiber.runtime is None:
            impl = self._services._get_impl(name, False)
            return get_traceable(self, impl.value if impl is not None else None)

        def fallback() -> Any:
            result = locate(def_site, name)
            if result is None:
                raise error
            if result[1] is not None:
                return get_traceable(self, result[1].value)
            raise AttributeError(f'cannot get required service "{name}" in inactive context')

        return self._services._events.cascade(self, "internal/get", name, error, fallback)

    def _set(self, name: str, value: Any, receiver: Any = None) -> None:
        props = object.__getattribute__(self, "_props")
        if is_special_property(name):
            props.maps[0][name] = value
            return
        error = AttributeError(f'cannot set property "{name}" without provide')
        def_ = self._services.props.get(name)
        if def_ is None:
            if self.fiber.runtime is None:
                props.maps[0][name] = value
                return
            raise error
        if def_.type == "accessor":
            if def_.set is None:
                # JS: the trap answers `false`, which strict mode reports as a TypeError
                raise TypeError(f'cannot set property "{name}" of {self!r} which has only a getter')
            def_.set(self, value, receiver, error)
            return
        self._services._events.cascade(
            self, "internal/set", name, value, error, lambda: self._services.set(name, value)
        )

    # ------------------------------------------------------------------ public API

    def extend(self, meta: Mapping[str, Any] | Any = None) -> Context:
        shadow = own_layer(self).get("_shadow")
        self_ = type(self)._child(get_use_site(self), dict(_entries(meta)))
        if shadow is None:
            return self_
        return type(self)._child(self_, {"_shadow": shadow})

    def isolate(self, name: str, label: Any = None) -> Context:
        shadow = ChainMap({name: label if label is not None else object()}, self._isolate)
        return self.extend({"_isolate": shadow})

    def intercept(self, name: str, config: Any) -> Context:
        intercept = ChainMap({name: config}, self._intercept)
        return self.extend({"_intercept": intercept})


def _entries(meta: Any) -> Mapping[str, Any]:
    """The own properties of `meta` (JS: ``Reflect.ownKeys``): a mapping or an object."""
    if meta is None:
        return {}
    if isinstance(meta, Mapping):
        return meta
    return vars(meta)


def _has_member(cls: type, name: str) -> bool:
    """Whether `name` is declared on the class itself, as opposed to being a stored property
    (JS: a member of ``Context.prototype``)."""
    return not name.startswith("_") and any(name in vars(base) for base in cls.__mro__)
