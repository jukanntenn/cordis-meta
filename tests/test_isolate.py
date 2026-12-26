"""Port of ``packages/core/tests/isolate.spec.ts``."""

from types import SimpleNamespace

import pytest

from cordis import Context, Service

from .utils import EventService, Symbol, capture_errors, event, mock, sleep

MESSAGE = 'cannot get property "foo" without inject'


class TestIsolation:
    async def test_does_not_expose_own_provisions_across_isolation_boundaries(self, root: Context):
        async def component(ctx: Context) -> None:
            isolated = ctx.isolate("foo")
            isolated.provide("foo", {})
            assert isolated.foo is not None
            with pytest.raises(AttributeError, match=MESSAGE):
                ctx.foo

            def isolated_child(ctx: Context) -> None:
                assert ctx.foo is not None

            await isolated.use(isolated_child)

            def child(ctx: Context) -> None:
                with pytest.raises(AttributeError, match=MESSAGE):
                    ctx.foo

            await ctx.use(child)

        await root.use(component)
        await root.fiber.dispose()

    async def test_does_not_inherit_the_injected_view_across_isolation_boundaries(
        self, root: Context
    ):
        root.provide("foo", SimpleNamespace(value="outer"))

        def access(ctx: Context) -> str:
            try:
                return ctx.foo.value
            except AttributeError as error:
                return str(error)

        results: list[str] = []

        async def component(ctx: Context) -> None:
            await ctx.use(lambda ctx: results.append(access(ctx)))
            await ctx.isolate("foo").use(lambda ctx: results.append(access(ctx)))
            # pinning the same realm still derives an isolation of its own
            await ctx.isolate("foo", ctx._isolate["foo"]).use(
                lambda ctx: results.append(access(ctx))
            )

        await root.inject(["foo"], component)
        assert results == ["outer", MESSAGE, MESSAGE]
        await root.fiber.dispose()

    async def test_isolated_context(self, root: Context):
        callback = mock()
        dispose = mock()
        component = SimpleNamespace(inject=["foo"], apply=lambda ctx: (callback(), dispose)[1])

        await root.use(component).settle()
        ctx1 = root.isolate("foo")
        await ctx1.use(component).settle()
        ctx2 = root.isolate("foo")
        await ctx2.use(component).settle()

        dispose0 = root.provide("foo", {"bar": 100})
        assert root.foo["bar"] == 100
        assert ctx1.foo is None
        assert ctx2.foo is None
        await sleep()
        assert callback.call_count == 1
        assert dispose.call_count == 0

        ctx1.provide("foo", {"bar": 200})
        assert root.foo["bar"] == 100
        assert ctx1.foo["bar"] == 200
        assert ctx2.foo is None
        await sleep()
        assert callback.call_count == 2
        assert dispose.call_count == 0

        dispose0()
        assert root.foo is None
        assert ctx1.foo["bar"] == 200
        assert ctx2.foo is None
        await sleep()
        assert callback.call_count == 2
        assert dispose.call_count == 1

        ctx2.provide("foo", {"bar": 300})
        assert root.foo is None
        assert ctx1.foo["bar"] == 200
        assert ctx2.foo["bar"] == 300
        await sleep()
        assert callback.call_count == 3
        assert dispose.call_count == 1

    async def test_shared_label(self, root: Context):
        callback = mock()
        dispose = mock()
        component = SimpleNamespace(inject=["foo"], apply=lambda ctx: (callback(), dispose)[1])

        label = Symbol("test")
        await root.use(component).settle()
        ctx1 = root.isolate("foo", label)
        await ctx1.use(component).settle()
        ctx2 = root.isolate("foo", label)
        await ctx2.use(component).settle()
        await sleep()
        assert callback.call_count == 0

        root.provide("foo", {"bar": 100})
        assert root.foo["bar"] == 100
        assert ctx1.foo is None
        assert ctx2.foo is None
        await sleep()
        assert callback.call_count == 1
        assert dispose.call_count == 0

        dispose12 = ctx1.provide("foo", {"bar": 200})
        assert root.foo["bar"] == 100
        assert ctx1.foo["bar"] == 200
        assert ctx2.foo["bar"] == 200
        await sleep()
        assert callback.call_count == 3
        assert dispose.call_count == 0

        dispose12()
        assert root.foo["bar"] == 100
        assert ctx1.foo is None
        assert ctx2.foo is None
        await sleep()
        assert callback.call_count == 3
        assert dispose.call_count == 2

    async def test_isolated_event(self, root: Context):
        class Foo(Service):
            inject = ["events"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")
                self.ctx.events.emit(self, event)

        await root.use(EventService)
        ctx = root.isolate("foo")
        outer = mock()
        inner = mock()
        root.events.on(event, outer)
        ctx.events.on(event, inner)
        await ctx.use(Foo)

        assert outer.call_count == 0
        assert inner.call_count == 1

    async def test_keeps_own_provisions_separate_from_the_injected_view(self, root: Context):
        errors = capture_errors(root)
        root.provide("foo", SimpleNamespace(value="outer"))

        async def component(ctx: Context):
            first = ctx.isolate("foo")
            second = ctx.isolate("foo")
            withdraw = first.provide("foo", SimpleNamespace(value="first"))
            second.provide("foo", SimpleNamespace(value="second"))

            assert ctx.foo.value == "outer"
            assert first.foo.value == "first"
            assert second.foo.value == "second"

            async def first_child(ctx: Context) -> None:
                assert ctx.foo.value == "first"

            async def second_child(ctx: Context) -> None:
                assert ctx.foo.value == "second"

            await first.use(first_child)
            await second.use(second_child)

            await withdraw()
            assert ctx.foo.value == "outer"
            with pytest.raises(AttributeError, match=MESSAGE):
                first.foo
            assert second.foo.value == "second"

            def dispose() -> None:
                assert ctx.foo.value == "outer"

            return dispose

        fiber = root.inject(["foo"], component)
        await fiber
        await fiber.dispose()
        assert len(errors) == 0
        await root.fiber.dispose()
