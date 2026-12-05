"""Port of ``packages/core/tests/component.spec.ts``."""

from types import SimpleNamespace

import pytest

from cordis import Context

from .utils import event, get_hook_snapshot, mock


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
        component = SimpleNamespace(apply=callback)
        await root.use(component, options)

        assert callback.call_count == 1
        assert callback.call_args_list[0].args[1] == options

    async def test_apply_component_through_deprecated_ctx_plugin(self, root: Context):
        callback = mock()
        options = {"foo": "bar"}
        fiber = root.plugin(callback, options)
        await fiber

        assert callback.call_count == 1
        assert callback.call_args_list[0].args[1] == options
        assert fiber.runtime is root.registry.get(callback)

    async def test_apply_invalid_component(self, root: Context):
        with pytest.raises(RuntimeError, match="invalid component"):
            root.use(None)
        with pytest.raises(RuntimeError, match="invalid component"):
            root.use(SimpleNamespace())
        with pytest.raises(RuntimeError, match="invalid component"):
            root.use(SimpleNamespace(apply={}))

    async def test_inactive_context(self, root: Context):
        callback = mock()

        def checks(ctx: Context) -> None:
            with pytest.raises(Exception, match="inactive context"):
                ctx.use(callback)
            with pytest.raises(Exception, match="inactive context"):
                ctx.effect(lambda: lambda: None)
            with pytest.raises(Exception, match="inactive context"):
                ctx.on("custom-event", lambda: None)

        # The fiber is disposed before it loads, so the component, and with it the checks in its
        # disposer, never run (as in the JS suite).
        def component(ctx: Context):
            def dispose() -> None:
                checks(ctx)

            return dispose

        fiber = root.use(component)
        await fiber.dispose()
        assert callback.call_count == 0

        # so that the checks are made all the same, on the context of a fiber that did load
        loaded = root.use(lambda ctx: None)
        await loaded
        ctx = loaded.ctx
        await loaded.dispose()
        checks(ctx)
        assert callback.call_count == 0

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

    def test_ctx_registry(self, root: Context):
        # make coverage happy
        root.registry.keys()
        root.registry.values()
        root.registry.entries()
        root.registry.for_each(lambda runtime, key: None)

    async def test_nested_components(self, root: Context):
        async def component(ctx: Context) -> None:
            ctx.on(event, callback)

            async def inner(ctx: Context) -> None:
                ctx.on(event, callback)
                await ctx.use(lambda ctx: ctx.on(event, callback))

            await ctx.use(inner)

        callback = mock()
        root.on(event, callback)
        fiber = root.use(component)
        await fiber

        # 4 handlers by now
        assert callback.call_count == 0
        assert root.registry.size == 3
        root.emit(event)
        assert callback.call_count == 4

        # only 1 handler left
        callback.reset_mock()
        await fiber.dispose()
        assert root.registry.size == 0
        root.emit(event)
        assert callback.call_count == 1

        # subsequent calls should be noop
        callback.reset_mock()
        await fiber.dispose()
        assert root.registry.size == 0
        root.emit(event)
        assert callback.call_count == 1

    async def test_compare_snapshot(self, root: Context):
        async def component(ctx: Context) -> None:
            ctx.on(event, lambda: None)

            async def inner(ctx: Context) -> None:
                ctx.on(event, lambda: None)
                await ctx.use(lambda ctx: ctx.on(event, lambda: None))

            await ctx.use(inner)

        before = get_hook_snapshot(root)
        fiber = root.use(component)
        await fiber
        after = get_hook_snapshot(root)
        await fiber.dispose()
        assert before == get_hook_snapshot(root)
        await root.use(component)
        assert after == get_hook_snapshot(root)

    async def test_root_dispose(self, root: Context):
        dispose = mock()
        fiber = root.use(lambda ctx: dispose)
        assert root.fiber.uid == 0
        assert fiber.uid == 1
        assert dispose.call_count == 0
        assert root.fiber._disposables.length == 1
        await root.fiber.dispose()
        assert root.fiber.uid == 0
        assert fiber.uid is None
        assert dispose.call_count == 1
        assert root.fiber._disposables.length == 0
        await root.fiber.dispose()
        assert root.fiber.uid == 0
        assert fiber.uid is None
        assert dispose.call_count == 1
        assert root.fiber._disposables.length == 0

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
