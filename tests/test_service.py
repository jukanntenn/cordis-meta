"""Port of ``packages/core/tests/service.spec.ts``."""

import asyncio

from cordis import Context, Service

from .utils import Counter, mock, sleep


class Foo(Service):
    seq: list[str]
    active: bool

    def __init__(self, ctx: Context, seq: list[str]) -> None:
        super().__init__(ctx, "foo")
        self.seq = seq
        self.active = False

    def init(self):
        self.active = True

        def dispose() -> None:
            self.active = False
            self.seq.append("foo")

        yield dispose


def dependent(seq: list[str]):
    def component(ctx: Context) -> None:
        def effect():
            async def dispose() -> None:
                await sleep(10)
                seq.append("dependent" if ctx.foo.active else "dependent (stale)")

            return dispose

        ctx.effect(effect)

    return component


class TestService:
    async def test_pending_inject(self, root: Context):
        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            async def init(self) -> None:
                ready: asyncio.Future[None] = asyncio.get_running_loop().create_future()
                self.ctx.on("custom-event", lambda: ready.set_result(None))
                await ready

        callback = mock()
        root.inject(["foo"], callback)
        assert callback.call_count == 0

        # inject should be blocked by `Service.init`
        root.use(Foo)
        await sleep()
        assert callback.call_count == 0

        root.emit("custom-event")
        await sleep()
        assert callback.call_count == 1

    async def test_traceable_effect_with_inject(self, root: Context):
        class Foo(Service):
            inject = ["counter"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            @property
            def value(self) -> int:
                return self.ctx.counter.value

            def increase(self):
                return self.ctx.counter.increase()

        warning = mock()
        root.logger.warn = warning
        root.provide("counter")
        root.set("counter", Counter(root))

        await root.use(Foo)
        root.foo.increase()
        assert root.foo.value == 1
        assert warning.call_count == 0

        seen: list[int] = []

        def component(ctx: Context) -> None:
            root.foo.increase()
            seen.append(ctx.foo.value)

        fiber = await root.inject(["foo"], component)
        assert seen == [2]
        assert warning.call_count == 0
        await fiber.dispose()
        root.foo.increase()
        assert root.foo.value == 3
        assert warning.call_count == 0

    async def test_traceable_effect_without_inject(self, root: Context):
        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            @property
            def value(self) -> int:
                return self.ctx.counter.value

            def increase(self):
                return self.ctx.counter.increase()

        root.provide("counter")
        root.set("counter", Counter(root))

        await root.use(Foo)
        root.foo.increase()
        assert root.foo.value == 1

        seen: list[int] = []

        def component(ctx: Context) -> None:
            root.foo.increase()
            seen.append(ctx.foo.value)

        fiber = await root.inject(["foo"], component)
        assert seen == [2]
        await fiber.dispose()
        root.foo.increase()
        assert root.foo.value == 3

    async def test_compare_snapshot(self, root: Context):
        class Probe(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "test")
                ctx.inject(["test"], lambda ctx: None)

        from .utils import get_hook_snapshot

        before = get_hook_snapshot(root)
        fiber = await root.use(Probe)
        after = get_hook_snapshot(root)
        await fiber.dispose()
        assert before == get_hook_snapshot(root)
        root.use(Probe)
        assert after == get_hook_snapshot(root)

    async def test_multiple_injects(self, root: Context):
        foo, bar, qux = mock(), mock(), mock()

        class Foo(Service):
            inject = ["qux"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def init(self) -> None:
                foo()

        class Bar(Service):
            inject = ["foo", "qux"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "bar")

            def init(self) -> None:
                bar()

        class Qux(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "qux")

            def init(self) -> None:
                qux()

        await root.use(Foo)
        await root.use(Bar)
        await root.use(Qux)
        await sleep()
        assert foo.call_count == 1
        assert bar.call_count == 1
        assert qux.call_count == 1

    async def test_dispose_dependents_before_provider(self, root: Context):
        seq: list[str] = []

        def component(ctx: Context) -> None:
            ctx.use(Foo, seq)
            ctx.inject(["foo"], dependent(seq))

        fiber = root.use(component)
        await sleep()
        await fiber.dispose()
        assert seq == ["dependent", "foo"]

    async def test_dispose_dependents_before_provider_restarts(self, root: Context):
        seq: list[str] = []
        fiber = root.use(Foo, seq)
        callback = mock(dependent(seq))
        root.inject(["foo"], callback)
        await sleep()
        assert callback.call_count == 1
        await fiber.restart()
        assert seq == ["dependent", "foo"]
        await sleep()
        assert callback.call_count == 2

    async def test_dispose_dependents_before_isolated_provider(self, root: Context):
        label = object()
        callback = mock()
        dispose = mock()
        root.isolate("foo", label).inject(["foo"], lambda ctx: (callback(), dispose)[1])

        def component(ctx: Context) -> None:
            ctx.isolate("foo", label).provide("foo", {})

        fiber = root.use(component)
        await sleep()
        assert callback.call_count == 1
        await fiber.dispose()
        assert dispose.call_count == 1


class TestServiceHasInstance:
    # a value with no `constructor` must answer the question instead of throwing
    def test_answers_for_null(self):
        # Python has a single null object, which stands for both `null` and `undefined` of JS.
        assert not isinstance(None, Service)

    # `Function.prototype` has no `prototype` of its own, so this walks the chain
    # to its end before answering
    def test_answers_for_a_plain_object_after_walking_to_the_end_of_the_chain(self):
        assert not isinstance({}, Service)
        assert not isinstance([], Service)
