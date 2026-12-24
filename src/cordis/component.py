"""Port of ``packages/core/src/component.ts``."""

from __future__ import annotations

import inspect
from collections.abc import Callable, ItemsView, KeysView, Mapping, Sequence, ValuesView
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Protocol, cast, overload

from typing_extensions import deprecated

from .events import EventEmitter, EventEmitterOptions, apply_hook
from .fiber import Fiber, FiberOptions
from .utils import SIGNALS, StandardSchemaV1, Tracker, is_object, member, on_settled, with_props

if TYPE_CHECKING:
    from .context import Context

__all__ = [
    "Component",
    "ComponentLike",
    "ComponentObject",
    "ComponentRegistry",
    "Inject",
    "InjectSpec",
    "ObjectComponent",
    "Runtime",
    "is_applicable",
]


def is_applicable(obj: Any) -> bool:
    return obj is not None and is_object(obj) and callable(getattr(obj, "apply", None))


# A dependency declaration: a list of names, or a mapping of names to the config injected with them.
type InjectSpec = Sequence[str] | Mapping[str, Any]


class ComponentObject(Protocol):
    """A component as an object with an `apply` method (JS: ``Component.Object``)."""

    apply: Callable[[Context, Any], Any]


# A function, a class or an object with an `apply` method. Any of them may also carry the static
# members of JS ``Component.Base``: name, Config and inject.
type ComponentLike = Callable[[Context, Any], Any] | type | ComponentObject


class Component:
    """The namespace of JS ``Component``. The type of the same name, i.e. what ``Context.use()``
    accepts, is ``ComponentLike`` here."""

    @staticmethod
    def define[P](component: P) -> P:
        """Define an object component, with its component shape preserved (JS: the identity)."""
        return component


def component_name(component: Any) -> str | None:
    """JS: ``component.name``. An anonymous function has none."""
    if inspect.isclass(component):
        name = getattr(component, "name", None)
        if isinstance(name, str) and name:
            return name
        return component.__name__
    name = getattr(component, "__name__", None)
    if name is not None:
        return None if name == "<lambda>" else name
    return getattr(component, "name", None)


def js_typeof(value: Any) -> str:
    """JS: ``typeof value``, for messages that quote it."""
    if value is None:
        return "undefined"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, (int, float, complex)):
        return "number"
    if isinstance(value, (str, bytes, bytearray)):
        return "string"
    if callable(value):
        return "function"
    return "object"


class Inject:
    """Declare a dependency of a class or of a method: ``@Inject('foo', config)``.

    On a class, the name joins the `inject` of the class. On a method, the method is run once the
    dependencies are available, with `self.ctx` bound to a context that injects them; whatever it
    returns becomes an effect of that context.
    """

    def __init__(self, name: str, config: Any = None) -> None:
        self.name = name
        self.config = config

    def __call__[T](self, value: T) -> T:
        return cast("T", self._decorate(value))

    def _decorate(self, value: Any) -> Any:
        if inspect.isclass(value):
            # JS: the class gets an `inject` of its own, which extends the one of its base class.
            inject = value.__dict__.get("inject", None)
            if inject is None:
                inject = Inject.resolve(getattr(value, "inject", None))
            elif not isinstance(inject, dict):
                inject = Inject.resolve(inject)
            inject[self.name] = self.config
            value.inject = inject
        elif inspect.isfunction(value):
            inject = getattr(value, "_inject", None)
            if inject is None:
                inject = {}
                value._inject = inject
            inject[self.name] = self.config
        else:
            raise RuntimeError("@Inject() can only be used on class or class methods")
        return value

    @staticmethod
    def resolve(inject: InjectSpec | None, result: dict[str, Any] | None = None) -> dict[str, Any]:
        """JS: ``Inject.resolve``: normalize a declaration into a plain map from service name to
        intercept config."""
        if result is None:
            result = {}
        if not inject:
            return result
        if isinstance(inject, Mapping):
            for name, value in inject.items():
                result[name] = value
        else:
            for name in inject:
                result[name] = None
        return result


def init_hooks(instance: Any) -> list[Callable[[], Any]]:
    """JS: ``this[symbols.initHooks]``, which the initializers of ``@Inject`` methods fill in
    when an instance is constructed."""
    hooks: list[Callable[[], Any]] = []
    for cls in reversed(type(instance).__mro__):
        for attr in vars(cls).values():
            inject = getattr(attr, "_inject", None) if inspect.isfunction(attr) else None
            if inject is not None:
                hooks.append(_init_hook(instance, attr, inject))
    return hooks


def _init_hook(
    instance: Any, method: Callable[..., Any], inject: Mapping[str, Any]
) -> Callable[[], Any]:
    def hook() -> Any:
        # the attribute through which the instance tracks its context, if it is a tracked object
        tracker = getattr(instance, "tracker", None)
        prop = tracker.property if tracker is not None else None

        def apply(ctx: Context) -> Any:
            this = with_props(instance, {prop: ctx}) if prop else instance
            return method(this)

        return instance.ctx.inject(inject, apply)

    return hook


@dataclass
class Runtime:
    """JS: ``Component.Runtime``: a component as registered, with the fibers that run it."""

    name: str | None
    callback: Callable[..., Any]
    # JS: a `Set`, iterated in the order of insertion
    fibers: dict[Fiber, None] = field(default_factory=dict)
    Config: StandardSchemaV1 | None = None


class ObjectComponent:
    """A component object built by the framework (JS: ``{ inject, apply, name }``)."""

    def __init__(self, inject: InjectSpec, apply: Callable[..., Any], name: str | None) -> None:
        self.inject = inject
        self.apply = apply
        self.name = name


class ComponentRegistry:
    """JS: ``ComponentRegistry``, installed as ``ctx._components``: manages registered components
    and their fibers.

    Its events (JS: ``ComponentRegistry.Events``) are dispatched with ``emit``, and a listener must
    not change the fiber's state:

    - ``fiber(fiber)``: a component fiber was registered in the registry, or removed on disposal;
    - ``replace(fiber)``: a fiber was reassigned to a replacement component, after its
      dependencies are re-checked and before it restarts;
    - ``status(fiber, old_state)``: a fiber transitioned to a new state;
    - ``error(fiber, error)``: an error that cannot be thrown to a caller occurred in `fiber`,
      such as a failed disposal or a rejected asynchronous listener. Errors thrown and promises
      rejected by the listeners of this event are dropped.
    """

    def __init__(self, ctx: Context) -> None:
        self._counter = 0
        self._internal: dict[Callable[..., Any], Runtime] = {}
        self._aliases: dict[Callable[..., Any], ComponentLike] = {}
        self._events: EventEmitter = EventEmitter(
            ctx, EventEmitterOptions(label="ctx[Context.components]")
        )
        self.ctx = ctx
        self.tracker = Tracker(property="ctx", no_shadow=True)

    def on(self, name: Any, listener: Callable[..., Any], options: Any = None):
        """JS: mixed in by ``EventEmitter.mixin(this.prototype, '_events', ['on'])``."""
        return self._events.on(name, listener, options)

    def _report_error(self, fiber: Fiber, error: BaseException) -> None:
        # Dispatch the `error` event without the error handling of `emit()`,
        # which would report a failure of a listener as another `error` event.
        _, hooks, _ = self._events._resolve(["error"])
        for hook in hooks:
            if hook.removed:
                continue
            try:
                result = apply_hook(hook, None, [fiber, error])
                if is_object(result):
                    on_settled(result)
            except BaseException as failure:
                if isinstance(failure, SIGNALS):
                    raise

    def _allocate_id(self) -> int:
        self._counter += 1
        return self._counter

    def resolve(self, component: ComponentLike) -> Callable[..., Any] | None:
        """JS: ``resolve``: the identifying executable function of `component`, or `None` if
        `component` is invalid."""
        # component.apply may throw
        try:
            if inspect.isroutine(component) or inspect.isclass(component):
                return component
            if is_applicable(component):
                return cast("Callable[..., Any]", member(component, "apply"))
            if callable(component):
                return component
        except BaseException as error:
            if isinstance(error, SIGNALS):
                raise
        return None

    def _forward(self, component: ComponentLike) -> tuple[Callable[..., Any], ComponentLike] | None:
        key = self.resolve(component)
        while key is not None:
            next = self._aliases.get(key)
            if next is None:
                return key, component
            component = next
            key = self.resolve(next)
        return None

    def _create(self, callback: Callable[..., Any], component: ComponentLike) -> Runtime:
        name = component_name(component)
        if name == "apply":
            name = None
        runtime = Runtime(name=name, callback=callback, Config=getattr(component, "Config", None))
        self._internal[callback] = runtime
        return runtime

    def get(self, component: ComponentLike) -> Runtime | None:
        """The runtime record for `component` (following replacement aliases), or `None` if not
        registered."""
        forwarded = self._forward(component)
        if forwarded is None:
            return None
        return self._internal.get(forwarded[0])

    def has(self, component: ComponentLike) -> bool:
        """Whether `component` (or its replacement alias) has a registered runtime."""
        forwarded = self._forward(component)
        return forwarded is not None and forwarded[0] in self._internal

    def _unregister(self, runtime: Runtime) -> None:
        self._internal.pop(runtime.callback, None)

    def replace(self, old_component: ComponentLike, new_component: ComponentLike) -> list[Fiber]:
        """Replace `old_component` with `new_component`.

        - Reassigns and restarts all registered fibers of `old_component` under `new_component`.
        - Redirects subsequent calls using `old_component` (such as ``ctx.use(old_component)``)
          to `new_component`.

        :return: the fibers that were reassigned.
        """
        source = self._forward(old_component)
        if source is None:
            raise RuntimeError(
                'invalid component, expect function or object with an "apply" method, received '
                + js_typeof(old_component)
            )
        key = self.resolve(new_component)
        if key is None:
            raise RuntimeError(
                'invalid component, expect function or object with an "apply" method, received '
                + js_typeof(new_component)
            )

        # `next` is an implementation of its own again
        self._aliases.pop(key, None)
        old_key = source[0]
        runtime = self._internal.get(old_key)
        target = self._internal.get(key)
        if old_key is not key:
            self._internal.pop(old_key, None)
            self._aliases[old_key] = new_component

        fibers = list(runtime.fibers) if runtime is not None else []
        if not fibers:
            return fibers
        if target is None:
            target = self._create(key, new_component)

        for fiber in fibers:
            fiber._replace(target, Inject.resolve(getattr(new_component, "inject", None)))
        return fibers

    def keys(self) -> KeysView[Callable[..., Any]]:
        return self._internal.keys()

    def values(self) -> ValuesView[Runtime]:
        return self._internal.values()

    def entries(self) -> ItemsView[Callable[..., Any], Runtime]:
        return self._internal.items()

    def for_each(self, callback: Callable[[Runtime, Callable[..., Any]], None]) -> None:
        for key, runtime in list(self._internal.items()):
            callback(runtime, key)

    def inject(self, inject: InjectSpec, callback: Callable[[Context, Any], Any]) -> Fiber[None]:
        """Run `callback` as a child component whenever all services in `inject` are available,
        unloading and re-running it when a dependency changes.

        Shorthand for ``ctx.use({ inject: deps, apply: callback })``.
        """
        return self.use(
            ObjectComponent(inject=inject, apply=callback, name=component_name(callback))
        )

    # JS: `Fiber<Component.Instance<P>>`: the fiber of a class component resolves to an instance
    # of it, any other fiber to nothing
    @overload
    @deprecated("Use `use()` instead.")
    def plugin[I](
        self, component: type[I], config: Any = None, options: FiberOptions | None = None
    ) -> Fiber[I]: ...

    @overload
    @deprecated("Use `use()` instead.")
    def plugin(
        self, component: ComponentLike, config: Any = None, options: FiberOptions | None = None
    ) -> Fiber[None]: ...

    @deprecated("Use `use()` instead.")
    def plugin(
        self, component: ComponentLike, config: Any = None, options: FiberOptions | None = None
    ) -> Fiber[Any]:
        return self.use(component, config, options)

    @overload
    def use[I](
        self, component: type[I], config: Any = None, options: FiberOptions | None = None
    ) -> Fiber[I]: ...

    @overload
    def use(
        self, component: ComponentLike, config: Any = None, options: FiberOptions | None = None
    ) -> Fiber[None]: ...

    def use(
        self, component: ComponentLike, config: Any = None, options: FiberOptions | None = None
    ) -> Fiber[Any]:
        """Instantiate `component` in the current context and return its fiber.

        Awaiting the returned fiber waits until it settles; see ``Fiber.then()``.
        """
        # check if it's a valid component
        forwarded = self._forward(component)
        if forwarded is None:
            raise RuntimeError(
                'invalid component, expect function or object with an "apply" method, received '
                + js_typeof(component)
            )
        self.ctx.fiber.assert_live()

        callback, target = forwarded
        runtime = self._internal.get(callback)
        if runtime is None:
            runtime = self._create(callback, target)
        return Fiber(
            self.ctx, config, Inject.resolve(getattr(target, "inject", None)), runtime, options
        )
