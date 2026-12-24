"""Port of ``packages/core/tests/component.spec.ts``."""

from types import SimpleNamespace

import pytest

from cordis import Component, Context, FiberState

from .utils import mock


class TestComponent:
    async def test_apply_functional_component(self, root: Context):
        callback = mock()
        options = {"foo": "bar"}
        await root.use(callback, options)

        assert callback.call_count == 1
        assert callback.call_args_list[0].args[1] == options

    async def test_apply_object_component(self, root: Context):
        callback = mock()
        options = {"bar": "foo"}

        def apply(ctx: Context, config) -> None:
            callback(ctx, config)

        component = Component.define(SimpleNamespace(name="test-object", apply=apply))
        await root.use(component, options)

        assert callback.call_count == 1
        assert callback.call_args_list[0].args[1] == options
        assert Component.define(component) is component

    async def test_apply_component_through_deprecated_ctx_plugin(self, root: Context):
        callback = mock()
        options = {"foo": "bar"}
        fiber = root.plugin(callback, options)
        await fiber

        assert callback.call_count == 1
        assert callback.call_args_list[0].args[1] == options
        assert fiber.runtime is root._components.get(callback)

    async def test_apply_invalid_component(self, root: Context):
        with pytest.raises(RuntimeError, match="invalid component"):
            root.use(None)
        with pytest.raises(RuntimeError, match="invalid component"):
            root.use(SimpleNamespace())
        with pytest.raises(RuntimeError, match="invalid component"):
            root.use(SimpleNamespace(apply={}))

    async def test_context_inspect(self, root: Context):
        seen: list[str] = []

        assert repr(root) == "Context <root>"

        await root.use(lambda ctx: seen.append(repr(ctx)))

        async def foo(ctx: Context) -> None:
            seen.append(repr(ctx))

        await root.use(foo)

        await root.use(SimpleNamespace(name="bar", apply=lambda ctx: seen.append(repr(ctx))))

        class Qux:
            def __init__(self, ctx: Context) -> None:
                seen.append(repr(ctx))

        await root.use(Qux)

        assert seen == ["Context <root>", "Context <foo>", "Context <bar>", "Context <Qux>"]

    def test_ctx_components(self, root: Context):
        # make coverage happy
        root._components.keys()
        root._components.values()
        root._components.entries()
        root._components.for_each(lambda runtime, key: None)

    async def test_nested_components(self):
        dispose = mock()

        async def component(ctx: Context) -> None:
            ctx.effect(lambda: dispose)

            async def inner(ctx: Context) -> None:
                ctx.effect(lambda: dispose)
                await ctx.use(lambda ctx: ctx.effect(lambda: dispose))

            await ctx.use(inner)

        root = Context()
        root.effect(lambda: dispose)
        fiber = root.use(component)
        await fiber
        assert dispose.call_count == 0
        assert len(list(root._components.keys())) == 3

        # the effects of the component and its descendants are reverted
        await fiber.dispose()
        assert len(list(root._components.keys())) == 0
        assert dispose.call_count == 3

        # subsequent calls should be noop
        await fiber.dispose()
        assert len(list(root._components.keys())) == 0
        assert dispose.call_count == 3

    async def test_keeps_fiber_identities_when_disposing_the_root_and_its_children(
        self, root: Context
    ):
        dispose = mock()
        fiber = root.use(lambda ctx: dispose)
        await fiber
        id = fiber.id
        assert root.fiber.id == 0
        assert id != root.fiber.id
        assert dispose.call_count == 0
        assert len(root.fiber.get_effects()) == 1
        for _ in range(2):
            await root.fiber.dispose()
            assert root.fiber.id == 0
            assert root.fiber.state == FiberState.ACTIVE
            assert fiber.id == id
            assert fiber.state == FiberState.DISPOSED
            assert dispose.call_count == 1
            assert len(root.fiber.get_effects()) == 0
        assert root.use(lambda ctx: None).id != id

    async def test_service_init(self, root: Context):
        start = mock()
        stop = mock()

        class Foo:
            def init(self):
                start()
                return stop

        fiber = root.use(Foo)
        await fiber
        assert start.call_count == 1
        assert stop.call_count == 0
        await fiber.dispose()
        assert start.call_count == 1
        assert stop.call_count == 1
