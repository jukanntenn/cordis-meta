"""Port of ``packages/core/src/utils.ts``.

The JS implementation leans on proxies and prototype chains. They are replaced here by two
attribute-forwarding views:

- ``Traceable``: a view of a value as seen from a context (JS: ``createTraceable``).
- ``Overlay``: an object that inherits everything from a target and overrides some of its
  attributes (JS: ``withProps`` and ``Object.create``).

Symbol-keyed properties become plain attributes: internal slots are underscore-prefixed
(``_shadow``, ``_caller``...), while the protocols a user implements keep their names
(``init``, ``check``, ``tracker``, ``filter``...). ``symbols.invoke`` is Python's ``__call__``.
The services a context is built around, which JS keeps under ``symbols.events``,
``symbols.services`` and ``symbols.components``, are ``_events``, ``_services`` and
``_components``.
"""

from __future__ import annotations

import asyncio
import contextlib
import enum
import functools
import inspect
import math
import traceback
import types
from collections.abc import Awaitable, Callable, Coroutine, Generator, Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict, cast

from typing_extensions import TypeIs

if TYPE_CHECKING:
    from .context import Context

__all__ = [
    "AbortController",
    "AbortError",
    "AbortSignal",
    "Issue",
    "PathSegment",
    "StandardSchemaProps",
    "StandardSchemaResult",
    "StandardSchemaV1",
    "SuppressedError",
    "Tracker",
    "ValidationError",
    "call",
    "completed",
    "get_property_descriptor",
    "get_traceable",
    "get_use_site",
    "hyphenate",
    "is_constructor",
    "is_nullable",
    "is_object",
    "max_arity",
    "member",
    "settle",
    "with_props",
]

_MISSING = object()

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
    # JS: the result may be a promise, which the fiber awaits
    validate: Callable[[Any], StandardSchemaResult | Any]


# The Standard Schema V1 interface (<https://standardschema/dev>), keyed by `'~standard'`.
type StandardSchemaV1 = Mapping[str, StandardSchemaProps]


def format_path(path: Sequence[PropertyKey | PathSegment] | None) -> str:
    """JS: ``formatPath()``: the path of an issue, as dotted property keys."""
    return ".".join(map(str, ValidationError.normalize_path(path)))


class ValidationError(TypeError):
    """JS: ``ValidationError``: raised for a value that fails its Standard Schema validation."""

    def __init__(self, issues: Sequence[Issue], message: str = "invalid config") -> None:
        self.issues: Sequence[Issue] = issues
        lines = []
        for issue in issues:
            line = f"  - {member(issue, 'message')}"
            if member(issue, "path"):
                line += f" (at {format_path(member(issue, 'path'))})"
            lines.append(line)
        super().__init__(f"{message}:\n" + "\n".join(lines))

    @staticmethod
    def is_(error: BaseException | None) -> TypeIs[ValidationError]:
        """JS: ``ValidationError.is``."""
        return isinstance(error, ValidationError)

    @staticmethod
    def normalize_path(
        path: Sequence[PropertyKey | PathSegment] | None = None,
    ) -> list[PropertyKey]:
        """JS: ``ValidationError.normalizePath``: the plain property keys of an issue path."""
        return [
            member(segment, "key") if is_object(segment) else segment for segment in (path or [])
        ]


class SuppressedError(Exception):
    """JS: ``SuppressedError``: an error raised while handling another error.

    `error` is the newer failure, `suppressed` the one it happened during. Python has no such
    built-in, so the class stands in for it.
    """

    def __init__(self, error: Any, suppressed: Any, message: str = "") -> None:
        super().__init__(message)
        self.error = error
        self.suppressed = suppressed


@dataclass
class Tracker:
    """How a value is attached to the contexts that access it (JS: ``Tracker``)."""

    associate: str | None = None
    property: str | None = None
    no_shadow: bool = False


def is_constructor(func: Any) -> TypeIs[type]:
    # JS excludes arrow, async and generator functions, which have no usable `prototype`.
    # In Python only a class can be instantiated with a `this`.
    return inspect.isclass(func)


# The Python values that are not objects in the JS sense: its primitives, and its symbols, for which
# an `enum` member stands in.
PRIMITIVES = (bool, int, float, complex, str, bytes, bytearray, enum.Enum)
_PRIMITIVE_TYPES = frozenset(PRIMITIVES)


def is_object(value: Any) -> TypeIs[object]:
    """Whether `value` is an object in the JS sense (JS: ``typeof value === 'object' || typeof
    value === 'function'``).

    Like `typeof`, this does not throw: the answer comes from the type of `value`, not from
    `isinstance()`, which reads `value.__class__` and a value may fail to give it.
    """
    return value is not None and not _PRIMITIVE_TYPES.intersection(type(value).__mro__)


def is_nullable(value: Any) -> bool:
    return value is None


def member(obj: Any, name: str, default: Any = None) -> Any:
    """JS: ``obj.name``. An object handed to the framework may spell its members either as
    attributes or as keys of a mapping, so both are read."""
    if isinstance(obj, Mapping):
        return obj.get(name, default)
    return getattr(obj, name, default)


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


def max_arity(callback: Any) -> int | None:
    """How many positional arguments `callback` accepts at most, or ``None`` if it takes ``*args``.

    JS ignores the arguments a function does not declare. Framework code calls into components and
    listeners with a fixed set of them, so it relies on this to pass no more than are accepted.
    """
    try:
        return _max_arity(callback)
    except TypeError:  # unhashable
        return _max_arity.__wrapped__(callback)


def call(callback: Callable[..., Any], *args: Any) -> Any:
    """Call `callback` the way JS does: with the leading arguments it accepts, at most."""
    arity = max_arity(callback)
    if arity is not None and arity < len(args):
        args = args[:arity]
    return callback(*args)


def is_awaitable(value: Any) -> TypeIs[Awaitable[Any]]:
    """JS: ``isObject(value) && 'then' in value``."""
    return inspect.isawaitable(value)


# ---------------------------------------------------------------------------
# attribute lookup


@dataclass(frozen=True)
class Descriptor:
    """A property as found by ``get_property_descriptor`` (JS: a property descriptor)."""

    is_data: bool
    value: Any = None
    get: Callable[..., Any] | None = None
    set: Callable[..., Any] | None = None
    # A function taken from a class behaves like a method and receives its `this`.
    from_class: bool = False


def _plain_descriptor(obj: Any, name: str) -> Descriptor | None:
    namespace = getattr(obj, "__dict__", None)
    if isinstance(namespace, dict) and name in namespace:
        return Descriptor(is_data=True, value=namespace[name])
    for cls in type(obj).__mro__:
        attr = cls.__dict__.get(name, _MISSING)
        if attr is _MISSING:
            continue
        if isinstance(attr, property):
            return Descriptor(is_data=False, get=attr.fget, set=attr.fset, from_class=True)
        if isinstance(attr, (classmethod, staticmethod)):
            attr = attr.__get__(None, cls)
        return Descriptor(is_data=True, value=attr, from_class=True)
    return None


def _raw(target: Any) -> Any:
    """The object below any number of views."""
    while isinstance(target, (Traceable, Overlay)):
        target = (
            target._Traceable__target if isinstance(target, Traceable) else target._Overlay__target
        )
    return target


def get_property_descriptor(target: Any, name: str) -> Descriptor | None:
    """Find `name` on `target` or on what `target` inherits from, views included."""
    obj: Any = target
    while obj is not None:
        if isinstance(obj, Overlay):
            props = obj._Overlay__props
            if name != "constructor":
                if isinstance(props, Mapping):
                    if name in props:
                        return Descriptor(is_data=True, value=props[name])
                else:
                    desc = _plain_descriptor(props, name)
                    if desc is not None:
                        return desc
            obj = obj._Overlay__target
        elif isinstance(obj, Traceable):
            obj = obj._Traceable__target
        else:
            desc = _plain_descriptor(obj, name)
            if desc is not None:
                return desc
            return None
    return None


def _is_method(fn: Any, desc: Descriptor | None) -> bool:
    return desc is not None and desc.from_class and inspect.isfunction(fn)


def _bind(fn: Any, desc: Descriptor | None, this: Any) -> Any:
    """Give a function found on a class its `this`, as a method call does.

    A coroutine function also starts running as soon as it is called, as every JS function does.
    """
    if this is None or not _is_method(fn, desc):
        return fn
    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        def method(*args: Any, **kwargs: Any) -> Any:
            return eager(fn(this, *args, **kwargs))

        return method
    return types.MethodType(fn, this)


def _reflect_get(target: Any, name: str, receiver: Any) -> Any:
    """JS: ``Reflect.get(target, name, receiver)``."""
    desc = get_property_descriptor(target, name)
    if desc is None:
        raise AttributeError(name)
    if desc.is_data:
        return _bind(desc.value, desc, receiver)
    if desc.get is None:
        raise AttributeError(name)
    return desc.get(receiver)


def _reflect_set(target: Any, name: str, value: Any, receiver: Any) -> None:
    """JS: ``Reflect.set(target, name, value, receiver)``: data properties land on the object."""
    desc = get_property_descriptor(target, name)
    if desc is not None and not desc.is_data:
        if desc.set is None:
            raise AttributeError(f'attribute "{name}" has no setter')
        desc.set(receiver, value)
        return
    setattr(_raw(target), name, value)


def get_tracker(value: Any) -> Tracker | None:
    """JS: ``value[symbols.tracker]``."""
    from .context import Context

    if isinstance(value, Context):
        return None
    return getattr(value, "tracker", None)


def own_layer(ctx: Context) -> dict[str, Any]:
    """The properties that belong to `ctx` itself, as opposed to those it inherits (JS: own)."""
    return object.__getattribute__(ctx, "_props").maps[0]


def is_shadow(ctx: Context) -> bool:
    """JS: ``Object.hasOwn(ctx, symbols.shadow)``."""
    return "_shadow" in own_layer(ctx)


def get_use_site(ctx: Context) -> Context:
    """JS: ``getUseSite``: the use site of `ctx`, which is the context below it if `ctx` is a
    shadow (JS: ``Object.getPrototypeOf``), or `ctx` itself."""
    if is_shadow(ctx):
        return cast("Context", object.__getattribute__(ctx, "_parent"))
    return ctx


def get_shadow(ctx: Context) -> Context | None:
    """JS: ``ctx[symbols.shadow]``."""
    return own_layer(ctx).get("_shadow")


# ---------------------------------------------------------------------------
# views

# The names a view defines for itself; everything else is looked up on what it wraps.
_TRACEABLE_OWN = frozenset({"_get", "_set", "_with_ctx", "_create_shadow"})


def _is_protocol(name: str) -> bool:
    """Whether `name` is one of Python's protocol names (``__class__``, ``__wrapped__``...), which
    stand for the symbol-keyed properties JS leaves untraced."""
    return name.startswith("__") and name.endswith("__")


_OVERLAY_OWN = frozenset({"_get", "_set"})


class Overlay:
    """An object that inherits every attribute from `target` and overrides `props` (JS:
    ``withProps``).

    It is also what ``Object.create(target)`` yields in ``Service[symbols.extend]``: a derived
    object reading through its base. Callables stay callable.
    """

    def __init__(self, target: Any, props: Mapping[str, Any] | Any) -> None:
        object.__setattr__(self, "_Overlay__target", target)
        object.__setattr__(self, "_Overlay__props", props)

    @property
    def __class__(self) -> type:
        return type(_raw(self._Overlay__target))

    def __getattribute__(self, name: str) -> Any:
        if name.startswith("_Overlay__") or name in _OVERLAY_OWN:
            return object.__getattribute__(self, name)
        return Overlay._get(self, name, self)

    def _get(self, name: str, receiver: Any) -> Any:
        if name == "__class__":
            return type(_raw(self._Overlay__target))
        props = self._Overlay__props
        if name != "constructor":
            if isinstance(props, Mapping):
                if name in props:
                    return props[name]
            else:
                desc = _plain_descriptor(props, name)
                if desc is not None:
                    return _reflect_get(props, name, receiver)
        target = self._Overlay__target
        if isinstance(target, Traceable):
            return Traceable._get(target, name, receiver)
        if isinstance(target, Overlay):
            return Overlay._get(target, name, receiver)
        return _reflect_get(target, name, receiver)

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_Overlay__") or name in _OVERLAY_OWN:
            object.__setattr__(self, name, value)
            return
        props = self._Overlay__props
        if name != "constructor":
            if isinstance(props, Mapping):
                if name in props:
                    props[name] = value
                    return
            elif _plain_descriptor(props, name) is not None:
                _reflect_set(props, name, value, self)
                return
        target = self._Overlay__target
        if isinstance(target, Traceable):
            Traceable._set(target, name, value, self)
            return
        if isinstance(target, Overlay):
            Overlay._set(target, name, value, self)
            return
        _reflect_set(target, name, value, self)

    def _set(self, name: str, value: Any, receiver: Any) -> None:
        self.__setattr__(name, value)

    def __call__(self, *args: Any) -> Any:
        # JS: the function made by `createCallable`, which applies a traceable of itself.
        ctx: Context | None = getattr(self, "ctx", None)
        if ctx is None:
            return _raw(self)(*args)
        trace = get_traceable(ctx, self)
        if trace is self:
            return _raw(self)(*args)
        return trace(*args)


class Traceable:
    """A view of `target` as accessed from `ctx` (JS: the proxy made by ``createTraceable``).

    `ctx` may be a shadow, i.e. a pair of a def site, where the accessing code was defined and which
    governs service resolution, and a use site, where the value is consumed and which governs
    intercept, isolate and effects.
    """

    def __init__(
        self,
        target: Any,
        tracker: Tracker,
        ctx: Context,
        def_site: Context,
        use_site: Context,
        shadow_ctx: Context | None = None,
    ) -> None:
        object.__setattr__(self, "_Traceable__target", target)
        object.__setattr__(self, "_Traceable__tracker", tracker)
        object.__setattr__(self, "_Traceable__ctx", ctx)
        object.__setattr__(self, "_Traceable__def_site", def_site)
        object.__setattr__(self, "_Traceable__use_site", use_site)
        object.__setattr__(self, "_Traceable__shadow", shadow_ctx)

    @property
    def __class__(self) -> type:
        return type(_raw(self._Traceable__target))

    def __repr__(self) -> str:
        return f"<Traceable {self._Traceable__target!r}>"

    def __getattribute__(self, name: str) -> Any:
        if name.startswith("_Traceable__") or name in _TRACEABLE_OWN:
            return object.__getattribute__(self, name)
        return Traceable._get(self, name, self)

    def _with_ctx(self, shadow_ctx: Context) -> Traceable:
        """The same view, with `tracker.property` resolving to `shadow_ctx` (JS: ``withProp``)."""
        return Traceable(
            self._Traceable__target,
            self._Traceable__tracker,
            self._Traceable__ctx,
            self._Traceable__def_site,
            self._Traceable__use_site,
            shadow_ctx,
        )

    def _create_shadow(self, receiver: Any) -> Any:
        """JS: ``createShadow(useSite, target, tracker.property, receiver)``."""
        property = self._Traceable__tracker.property
        if not property:
            return receiver
        desc = get_property_descriptor(self._Traceable__target, property)
        if desc is None or not desc.is_data or not desc.value:
            return receiver
        value = desc.value
        # JS: `value[symbols.shadow] ?? value`
        def_site: Context = get_shadow(value) or value
        shadow_ctx = self._Traceable__use_site.extend({"_shadow": def_site})
        return with_prop(receiver, property, shadow_ctx)

    def _get(self, name: str, receiver: Any) -> Any:
        if name == "__class__":
            return type(_raw(self._Traceable__target))
        tracker = self._Traceable__tracker
        if name == "original":
            return self._Traceable__target
        if name == "caller":
            return self._Traceable__def_site
        if name == tracker.property:
            shadow = self._Traceable__shadow
            return shadow if shadow is not None else self._Traceable__use_site
        use_site = self._Traceable__use_site
        if _is_protocol(name):
            return _reflect_get(self._Traceable__target, name, receiver)
        associate = tracker.associate
        if (
            associate is not None
            and use_site._services.props.get(f"{associate}:{name}") is not None
        ):
            result = self._Traceable__ctx._get(f"{associate}:{name}", receiver)
            # JS: a function reached this way is called as a method, so it receives its `this`
            if isinstance(result, types.FunctionType):
                return types.MethodType(result, self)
            return result
        desc = get_property_descriptor(self._Traceable__target, name)
        shadow = None
        if desc is None:
            # JS: the target has no such property, so the access yields `undefined`
            raise AttributeError(name)
        if desc.is_data:
            inner = desc.value
        elif desc.get is not None:
            shadow = self._create_shadow(receiver)
            inner = desc.get(shadow)
        else:
            raise AttributeError(name)
        if get_tracker(inner) is not None:
            return get_traceable(use_site, inner)
        if callable(inner):
            if not tracker.no_shadow:
                if shadow is None:
                    shadow = self._create_shadow(receiver)
                return ShadowMethod(inner, desc, shadow, use_site)
            return _bind(inner, desc, self)
        return inner

    def __setattr__(self, name: str, value: Any) -> None:
        if name.startswith("_Traceable__"):
            object.__setattr__(self, name, value)
            return
        Traceable._set(self, name, value, self)

    def _set(self, name: str, value: Any, receiver: Any) -> None:
        tracker = self._Traceable__tracker
        if name in ("original", "caller") or name == tracker.property:
            raise AttributeError(f'attribute "{name}" is read-only')
        if _is_protocol(name):
            _reflect_set(self._Traceable__target, name, value, receiver)
            return
        associate = tracker.associate
        if (
            associate is not None
            and self._Traceable__use_site._services.props.get(f"{associate}:{name}") is not None
        ):
            self._Traceable__ctx._set(f"{associate}:{name}", value, receiver)
            return
        _reflect_set(self._Traceable__target, name, value, self._create_shadow(receiver))

    def __call__(self, *args: Any) -> Any:
        tracker = self._Traceable__tracker
        this = self if tracker.no_shadow else self._create_shadow(self)
        return apply_traceable(this, self._Traceable__target, *args)


class ShadowMethod:
    """A method accessed through a ``Traceable``: it runs with the service shadow as `this`
    (JS: ``createShadowMethod``)."""

    __slots__ = ("_fn", "_method", "_shadow", "_use_site")

    def __init__(self, fn: Any, desc: Descriptor | None, shadow: Any, use_site: Context) -> None:
        self._fn = fn
        self._method = _is_method(fn, desc)
        self._shadow = shadow
        self._use_site = use_site

    def __call__(self, *args: Any) -> Any:
        result = self._fn(self._shadow, *args) if self._method else self._fn(*args)
        # a coroutine method starts running at the call, as an async function does in JS
        return get_traceable(self._use_site, ensure_task(result))


def _invoke_of(raw: Any) -> Callable[..., Any] | None:
    """JS: ``value[symbols.invoke]``. A plain function has none: it is simply called."""
    if inspect.isroutine(raw) or isinstance(raw, functools.partial):
        return None
    for cls in type(raw).__mro__:
        if cls is object:
            return None
        invoke = cls.__dict__.get("__call__")
        if invoke is not None:
            return invoke
    return None


def apply_traceable(this: Any, target: Any, *args: Any) -> Any:
    """JS: ``applyTraceable``: a service is entered through its invoke hook."""
    raw = _raw(target)
    invoke = _invoke_of(raw)
    if invoke is None:
        return raw(*args)
    return invoke(this, *args)


def create_traceable(ctx: Context, value: Any, tracker: Tracker) -> Traceable:
    """JS: ``createTraceable``."""
    def_site = get_shadow(ctx)
    if def_site is None:
        def_site = ctx
        use_site_ = ctx
    else:
        use_site_ = get_use_site(ctx)
    return Traceable(value, tracker, ctx, def_site, use_site_)


def get_traceable[T](ctx: Context, value: T) -> T:
    """JS: ``getTraceable``: a tracked value is returned as seen from `ctx`."""
    if not is_object(value):
        return value
    from .context import Context

    if isinstance(value, Context):
        return cast("T", get_use_site(value))
    tracker = get_tracker(value)
    if tracker is None:
        return value
    return cast("T", create_traceable(ctx, value, tracker))


def with_props(target: Any, props: Any) -> Any:
    """JS: ``withProps``."""
    if not props:
        return target
    return Overlay(target, props)


def with_prop(target: Any, prop: str, value: Any) -> Any:
    """JS: ``withProp``: a read-only override of a single attribute."""
    if isinstance(target, Traceable) and prop == target._Traceable__tracker.property:
        return target._with_ctx(value)
    return Overlay(target, {prop: value})


def get_filter(this_arg: Any) -> Callable[[Context], bool] | None:
    """JS: ``thisArg?.[Context.filter]``, the filter a dispatch `thisArg` carries."""
    if this_arg is None:
        return None
    from .context import Context

    if isinstance(this_arg, Context):
        return getattr(this_arg, "_filter", None)
    return getattr(this_arg, "filter", None)


# ---------------------------------------------------------------------------
# asyncio


def eager[T](coro: Coroutine[Any, Any, T]) -> asyncio.Future[T]:
    """Run `coro` the way a JS async function runs when called: synchronously up to its first real
    suspension, and in the background afterwards."""
    return asyncio.eager_task_factory(asyncio.get_running_loop(), coro)


def ensure_task[T](value: T) -> T:
    """The promise that a JS async function returns: a coroutine has already started running."""
    if inspect.iscoroutine(value):
        return cast("T", eager(value))
    return value


async def settle(value: Any) -> Any:
    """JS: ``await value``.

    An await in JS always suspends until a microtask turn, even when the promise is already settled,
    so that code observing the awaiting fiber in the meantime finds it suspended. A Python `await`
    continues synchronously in that case, hence the explicit yield.
    """
    if is_awaitable(value):
        if isinstance(value, asyncio.Future) and value.done():
            await asyncio.sleep(0)
            return value.result()
        return await value
    await asyncio.sleep(0)
    return value


def then(task: asyncio.Future[Any], callback: Callable[[], Any]) -> asyncio.Future[Any]:
    """JS: ``task.then(() => callback())``."""

    async def chained() -> Any:
        await settle(task)
        return await settle(callback())

    return eager(chained())


def resolved[T](value: T) -> asyncio.Future[T]:
    """JS: ``Promise.resolve(value)``; needs the event loop, as everything that settles does."""
    future: asyncio.Future[T] = asyncio.get_running_loop().create_future()
    future.set_result(value)
    return future


class Fulfilled[T](Awaitable[T]):
    """A promise that is already fulfilled. Awaiting it needs no event loop, which matters for a
    disposer that has nothing left to do and is called from plain code (JS: ``await undefined``)."""

    __slots__ = ("_value",)

    def __init__(self, value: T) -> None:
        self._value = value

    def __await__(self) -> Generator[Any, Any, T]:
        if False:
            yield  # a generator, so that it can be awaited
        return self._value


def completed[T](value: T) -> Awaitable[T]:
    """JS: ``Promise.resolve(value)``, as something to await wherever there is no loop to run on."""
    return Fulfilled(value)


def resolve(future: asyncio.Future[Any] | None) -> None:
    """Call a resolver stored as a future (JS: ``resolve?.()``)."""
    if future is not None and not future.done():
        future.set_result(None)


def reject(future: asyncio.Future[Any] | None, error: BaseException) -> None:
    """Reject a future stored as one (JS: ``reject(error)``); a settled one is left as it is."""
    if future is not None and not future.done():
        future.set_exception(error)


def rejected(error: BaseException) -> asyncio.Future[Any]:
    """JS: ``Promise.reject(error)``."""
    future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    future.set_exception(error)
    return future


def mark_handled(future: asyncio.Future[Any]) -> None:
    """JS: ``promise.catch(() => {})``: a failure that nobody asks for is not reported, while a
    later `await` still observes it."""

    def retrieved(finished: asyncio.Future[Any]) -> None:
        if not finished.cancelled():
            finished.exception()

    future.add_done_callback(retrieved)


def on_settled(
    value: Any,
    on_success: Callable[[Any], None] | None = None,
    on_failure: Callable[[BaseException], None] | None = None,
) -> None:
    """JS: ``Promise.resolve(value).then(on_success, on_failure)``.

    A handler runs once `value` has settled, in a later turn of the event loop when it has settled
    already, as a JS handler does in a later microtask. A failure is dropped unless `on_failure` is
    given, and a cancelled task has no outcome to pass on.
    """
    if inspect.iscoroutine(value):
        value = eager(value)
    if not is_awaitable(value):
        future: asyncio.Future[Any] = resolved(value)
    elif isinstance(value, asyncio.Future):
        future = value
    else:
        future = asyncio.ensure_future(value)

    def done(finished: asyncio.Future[Any]) -> None:
        if finished.cancelled():
            return
        error = finished.exception()
        if error is None:
            if on_success is not None:
                on_success(finished.result())
        elif on_failure is not None:
            on_failure(error)

    future.add_done_callback(done)


# A `catch` of JS takes whatever is thrown, and so do the `except BaseException` of the framework.
# Of what Python raises outside `Exception`, a plain `BaseException` is a failure like any other;
# the ones below are not the failure of a component but a signal to the code that runs it, and pass
# through. JS has none of them.
SIGNALS: tuple[type[BaseException], ...] = (
    asyncio.CancelledError,
    GeneratorExit,
    KeyboardInterrupt,
    SystemExit,
)


def promise[T](value: T) -> asyncio.Future[T]:
    """JS: ``Promise.resolve(value)``: what to await for `value`, be it a coroutine already running,
    a promise or a plain result."""
    if inspect.iscoroutine(value):
        return cast("asyncio.Future[T]", eager(value))
    if isinstance(value, asyncio.Future):
        return value
    if is_awaitable(value):
        return cast("asyncio.Future[T]", asyncio.ensure_future(cast("Awaitable[T]", value)))
    return resolved(value)


# ---------------------------------------------------------------------------
# abort


class AbortError(Exception):
    """JS: the ``AbortError`` a signal is aborted with when no reason is given."""


class AbortSignal:
    """JS: ``AbortSignal`` (MDN), reduced to what a fiber needs: ``aborted``, ``reason`` and the
    listeners of its ``abort`` event.

    An exception of a listener is reported as uncaught and does not reach the caller of
    ``AbortController.abort()``, as with any event listener; the listeners after it still run.
    """

    def __init__(self) -> None:
        self._aborted = False
        self._reason: Any = None
        self._listeners: list[Callable[[], Any]] = []

    @property
    def aborted(self) -> bool:
        return self._aborted

    @property
    def reason(self) -> Any:
        return self._reason

    def add_event_listener(self, type: str, listener: Callable[[], Any]) -> None:
        """JS: ``addEventListener('abort', listener)``."""
        if type != "abort":
            raise ValueError(f'unsupported event "{type}"')
        self._listeners.append(listener)

    def remove_event_listener(self, type: str, listener: Callable[[], Any]) -> None:
        """JS: ``removeEventListener('abort', listener)``."""
        with contextlib.suppress(ValueError):
            self._listeners.remove(listener)

    def throw_if_aborted(self) -> None:
        """JS: ``throwIfAborted()``."""
        if self._aborted:
            raise self._reason

    @staticmethod
    def abort(reason: Any = None) -> AbortSignal:
        """JS: ``AbortSignal.abort()``: a signal that is aborted already."""
        controller = AbortController()
        controller.abort(reason)
        return controller.signal

    def _abort(self, reason: Any) -> None:
        """Dispatch the abort, once, the way the event does."""
        if self._aborted:
            return
        self._aborted = True
        self._reason = reason
        listeners, self._listeners = self._listeners, []
        for listener in listeners:
            try:
                listener()
            except BaseException as error:
                if isinstance(error, SIGNALS):
                    raise
                _report_uncaught(error)


def _report_uncaught(error: BaseException) -> None:
    """Report `error` as uncaught, which is what happens to the exception of an event listener: the
    event loop handles it as it does any failure that nobody is waiting for."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:  # no event loop to report to: print it, as an uncaught exception is
        traceback.print_exception(error)
        return
    loop.call_exception_handler(
        {"message": "uncaught exception in an abort listener", "exception": error}
    )


class AbortController:
    """JS: ``AbortController`` (MDN)."""

    def __init__(self) -> None:
        self._signal = AbortSignal()

    @property
    def signal(self) -> AbortSignal:
        return self._signal

    def abort(self, reason: Any = None) -> None:
        """Abort the signal, with `reason` or the default ``AbortError``."""
        self._signal._abort(
            AbortError("signal is aborted without reason") if reason is None else reason
        )


# ---------------------------------------------------------------------------
# JS value coercion


def to_number(value: Any) -> float:
    """JS: ``Number(value)``, as a float: ``NaN`` and the infinities included."""
    if value is None or value is False:
        return 0.0
    if value is True:
        return 1.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, (str, bytes, bytearray)):
        text = value.decode() if not isinstance(value, str) else value
        text = text.strip()
        if not text:
            return 0.0
        try:
            return float(text)
        except ValueError:
            return {"Infinity": math.inf, "+Infinity": math.inf, "-Infinity": -math.inf}.get(
                text, math.nan
            )
    if isinstance(value, (list, tuple)):
        return to_number(to_string(value)) if value else 0.0
    return math.nan


def to_string(value: Any) -> str:
    """JS: ``String(value)``."""
    if value is None:
        return "null"
    if value is True:
        return "true"
    if value is False:
        return "false"
    if isinstance(value, str):
        return value
    if isinstance(value, int):
        return str(value)
    if isinstance(value, float):
        return _number_to_string(value)
    if isinstance(value, (list, tuple)):
        return ",".join("" if item is None else to_string(item) for item in value)
    if isinstance(value, BaseException):
        return f"{type(value).__name__}: {value}"
    if type(value).__str__ is not object.__str__:
        return str(value)
    return "[object Object]"


def _number_to_string(number: float) -> str:
    if math.isnan(number):
        return "NaN"
    if math.isinf(number):
        return "Infinity" if number > 0 else "-Infinity"
    if number.is_integer() and abs(number) < 1e21:
        return str(int(number))
    return repr(number)


# ---------------------------------------------------------------------------
# cosmokit


def hyphenate(source: str) -> str:
    """Convert text to dash-delimited parameter case (cosmokit ``hyphenate``)."""
    output: list[str] = []
    upper = False
    delim = True
    for i, char in enumerate(source):
        if "A" <= char <= "Z":
            if upper:
                nxt = source[i + 1] if i + 1 < len(source) else ""
                if "a" <= nxt <= "z":
                    output.append("-")
            elif not delim:
                output.append("-")
            output.append(char.lower())
            upper, delim = True, False
        elif "a" <= char <= "z":
            output.append(char)
            upper, delim = False, False
        elif char in "-_":
            if not delim:
                output.append("-")
            upper, delim = False, True
        else:
            output.append(char)
    return "".join(output)
