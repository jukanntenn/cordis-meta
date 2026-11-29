"""Port of ``packages/core/tests/invoke.spec.ts``."""

from __future__ import annotations

from typing import Any

from cordis import Context, Service


def merge_intercepts(ctx: Context, name: str, result: dict[str, Any]) -> dict[str, Any]:
    """JS: `while (intercept) { Object.assign(result, intercept.foo); ... }`, walking up the
    prototype chain: every level contributes the value it sees, the innermost first."""
    visible: dict[str, Any] | None = None
    for own in ctx._intercept.maps:
        visible = own.get(name, visible)
        if visible is not None:
            result.update(visible)
    return result


class TestFunctionalService:
    async def test_functional_service(self, root: Context):
        class Foo(Service):
            def __init__(self, ctx: Context, config: dict[str, Any]) -> None:
                super().__init__(ctx, "foo")
                self.config = config

            # JS: `[Service.invoke](init?: Config)`
            def __call__(self, init: dict[str, Any] | None = None) -> dict[str, Any]:
                assert isinstance(self.ctx, Context)
                result = merge_intercepts(self.ctx, "foo", {**self.config})
                result.update(init or {})
                return result

            def invoke(self) -> dict[str, Any]:
                return self()

            def extend(  # ty: ignore[incompatible-method-override]  # JS: shadows `symbols.extend`
                self, config: dict[str, Any] | None = None
            ) -> Any:
                return super().extend({"config": {**self.config, **(config or {})}})

        await root.use(Foo, {"a": 1})

        # access from context
        assert root.foo() == {"a": 1}
        ctx1 = root.intercept("foo", {"b": 2})
        assert ctx1.foo() == {"a": 1, "b": 2}
        foo1 = ctx1.foo
        assert isinstance(foo1, Foo)

        # create extension
        foo2 = root.foo.extend({"c": 3})
        assert isinstance(foo2, Foo)
        assert foo2() == {"a": 1, "c": 3}
        foo3 = foo1.extend({"d": 4})
        assert isinstance(foo3, Foo)
        assert foo3.invoke() == {"a": 1, "b": 2, "d": 4}

        # context traceability
        assert foo1.invoke() == {"a": 1, "b": 2}

    async def test_uses_the_service_shadow_for_callable_extensions(self, root: Context):
        class Dependency(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "dependency")

        class Callable(Service):
            inject = ["dependency"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "callable")

            def __call__(self) -> Dependency:
                return self.ctx.dependency

            def extend(self) -> Callable:  # ty: ignore[incompatible-method-override]
                return super().extend()

        class Outer(Service):
            inject = ["callable"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "outer")

            def call(self) -> list[Dependency]:
                callable = self.ctx.callable
                return [callable(), callable.extend()()]

        await root.use(Dependency)
        await root.use(Callable)
        await root.use(Outer)

        result: list[Dependency] = []
        await root.inject(["outer"], lambda ctx: result.extend(ctx.outer.call()))

        assert isinstance(result[0], Dependency)
        assert isinstance(result[1], Dependency)
