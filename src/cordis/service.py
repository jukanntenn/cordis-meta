"""Port of ``packages/core/src/service.ts``."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Generic, Never, cast

from typing_extensions import TypeVar

from .reflect import locate
from .utils import Overlay, Tracker

if TYPE_CHECKING:
    from .context import Context

__all__ = ["Service"]

# The intercept config of the service, declared as `Service[Config]` (JS: `Service<out T = never>`).
T = TypeVar("T", default=Never, covariant=True)


class Service(Generic[T]):
    """JS: ``Service``: the base class of services registered on a context."""

    def __init__(self, ctx: Context, name: str) -> None:
        """Register this instance as the service `name` on `ctx`."""
        tracker = Tracker(associate=name, property="ctx")

        self.ctx = ctx
        # the service name under which this instance is registered (JS: private, read by
        # `filter()` and the intercept resolution)
        self.name = name
        self.tracker = tracker

        self.ctx._services.provide(name, self, getattr(type(self), "check", None))

    def filter(self, ctx: Context) -> bool:
        """Whether the hooks of `ctx` apply to this service, when the service is a dispatch
        `thisArg` (JS: ``symbols.filter``)."""
        return ctx._isolate.get(self.name) is self.ctx._isolate.get(self.name)

    def extend(self, props: Mapping[str, Any] | None = None) -> Any:
        """Derive a copy of the service that reads through it (JS: ``symbols.extend``). A callable
        service stays callable."""
        return Overlay(self, dict(props) if props else {})

    def merge_intercept(self, *values: Any) -> Any:
        """Merge the intercept configs from outer to inner (JS: ``symbols.mergeIntercept``)."""
        return merge_intercept(*values)

    def resolve_intercept(self) -> T:
        """The intercept config in effect for this service (JS: ``symbols.resolveIntercept``)."""
        return cast("T", resolve_intercept(self))


def merge_intercept(*values: Any) -> dict[str, Any]:
    """JS: ``Service.prototype[symbols.mergeIntercept]``, i.e. ``Object.assign({}, ...values)``."""
    merged: dict[str, Any] = {}
    for value in values:
        if value is not None:
            merged.update(value)
    return merged


def resolve_intercept(service: Any) -> Any:
    """JS: ``Service.prototype[symbols.resolveIntercept]``, called on a service or on any object
    that tracks a context the way a service does, as the logger service does."""
    values: list[Any] = []
    intercept: Any = service.ctx._intercept
    while service.name in intercept:
        own = intercept.maps[0]
        if service.name in own:
            values.insert(0, own[service.name])
        intercept = intercept.parents
    # the injected config belongs to the fiber that declares the dependency
    declared = locate(getattr(service, "caller", None) or service.ctx, service.name)
    value = (
        declared[0].inject.get(service.name)
        if declared is not None and declared[0] is not None
        else None
    )
    if value is not None:
        values.insert(0, value)
    merge = getattr(service, "merge_intercept", None)
    if merge is None:
        return merge_intercept(*values)
    return merge(*values)
