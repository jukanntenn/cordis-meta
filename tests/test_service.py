"""Port of ``packages/core/tests/service.spec.ts``."""

from types import SimpleNamespace

from cordis import Context, FiberState, Service

from .utils import Counter, Deferred, mock, sleep


class Reader(Service):
    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx, "reader")

    def read(self):
        return self.ctx.get("foo")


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
        gate = Deferred()

        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            async def init(self) -> None:
                await gate.promise

        callback = mock()
        root.inject(["foo"], callback)
        assert callback.call_count == 0

        # inject should be blocked by `Service.init`
        root.use(Foo)
        await sleep()
        assert callback.call_count == 0

        gate.resolve()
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

        root.provide("counter")
        root.set("counter", Counter(root))

        await root.use(Foo)
        root.foo.increase()
        assert root.foo.value == 1

        def component(ctx: Context) -> None:
            root.foo.increase()
            assert ctx.foo.value == 2

        fiber = root.inject(["foo"], component)
        await fiber

        await fiber.dispose()
        root.foo.increase()
        assert root.foo.value == 3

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

        def component(ctx: Context) -> None:
            root.foo.increase()
            assert root.foo.value == 2

        fiber = root.inject(["foo"], component)
        await fiber
        await fiber.dispose()
        root.foo.increase()
        assert root.foo.value == 3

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

        first = root.use(Foo)
        second = root.use(Bar)
        await root.use(Qux)
        await first
        await second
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
        fiber.restart()
        await fiber
        assert seq == ["dependent", "foo"]
        await sleep()
        assert callback.call_count == 2

    async def test_keeps_the_service_available_while_its_provider_is_updating(self, root: Context):
        started = Deferred()
        release = Deferred()

        def apply(ctx: Context) -> None:
            ctx.provide("foo", SimpleNamespace(value=1))

            async def listener() -> None:
                started.resolve()
                await release.promise

            ctx.fiber.on("update", listener)

        provider = root.use(SimpleNamespace(apply=apply))
        await provider
        consumer = mock(lambda ctx: None)
        updating = provider.update({})
        await started.promise
        assert provider.state == FiberState.UPDATING

        # a lookup and a new consumer both see the provider
        assert root.get("foo") == SimpleNamespace(value=1)
        child = root.inject(["foo"], consumer)
        await child
        assert consumer.call_count == 1

        release.resolve()
        await updating
        await provider
        assert provider.state == FiberState.ACTIVE
        assert child.ctx.foo.value == 1
        await root.fiber.dispose()

    async def test_exposes_a_loading_provider_to_its_own_fiber_and_descendants_through_ctx_get(
        self, root: Context
    ):
        release = Deferred()
        seen: list = []

        async def apply(ctx: Context) -> None:
            ctx.provide("foo", SimpleNamespace(value=1))
            seen.append(ctx.get("foo"))
            ctx.use(lambda ctx: seen.append(ctx.get("foo")))
            await release.promise

        provider = root.use(SimpleNamespace(apply=apply))
        await sleep()
        assert provider.state == FiberState.LOADING
        assert seen == [SimpleNamespace(value=1), SimpleNamespace(value=1)]

        # other fibers do not see the provider before it is ready
        assert root.get("foo") is None
        release.resolve()
        await root.fiber.dispose()

    async def test_exposes_an_unloading_provider_to_its_dependents_through_ctx_get(
        self, root: Context
    ):
        seen: list = []

        def component(ctx: Context) -> None:
            ctx.provide("foo", SimpleNamespace(value=1))

        provider = root.use(component)
        await provider

        def dependent(ctx: Context) -> None:
            def effect():
                def disposer() -> None:
                    seen.extend([provider.is_ready, ctx.foo, ctx.get("foo")])

                return disposer

            ctx.effect(effect)

        dependent_fiber = root.inject(["foo"], dependent)
        await dependent_fiber
        await provider.dispose()
        assert seen == [False, SimpleNamespace(value=1), SimpleNamespace(value=1)]

    async def test_resolves_the_exemption_of_ctx_get_at_the_def_site_of_a_service_method(
        self, root: Context
    ):
        await root.use(Reader)
        seen: list = []
        release = Deferred()

        async def component(ctx: Context) -> None:
            ctx.provide("foo", SimpleNamespace(value=1))
            # the reader is neither the provider nor its descendant
            seen.append(ctx.reader.read())
            await release.promise

        provider = root.inject(["reader"], component)
        await sleep()
        assert provider.state == FiberState.LOADING
        assert seen == [None]
        release.resolve()
        await root.fiber.dispose()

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
