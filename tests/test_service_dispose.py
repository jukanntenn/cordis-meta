"""Port of ``packages/core/tests/service-dispose.spec.ts``."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from cordis import ComponentRegistry, Context, Service

from .utils import Deferred, mock, promise_all, set_immediate


@pytest.fixture
async def services():
    root = Context()
    timeline: list[str] = []
    gate = Deferred()
    state = {"closed": False}

    class Provider(Service):
        def __init__(self, ctx: Context) -> None:
            super().__init__(ctx, "foo")

        def init(self):
            state["closed"] = False

            def disposer() -> None:
                state["closed"] = True
                timeline.append("provider closed")

            yield disposer

        def read(self) -> None:
            timeline.append(f"consumer read: {'closed' if state['closed'] else 'open'}")

    return SimpleNamespace(
        root=root,
        Provider=Provider,
        gate=gate,
        timeline=timeline,
        is_closed=lambda: state["closed"],
    )


async def flag(task, target: dict, key: str) -> None:
    """Record that `task` has settled."""
    await task
    target[key] = True


class TestServiceDisposal:
    @pytest.mark.parametrize("action", ["consumer", "provider", "root"])
    async def test_releases_an_injected_binding_after_providing_the_same_name_in_another_realm(
        self, action
    ):
        root = Context()
        provider = root.use(lambda ctx: ctx.provide("foo", {"value": 1}))
        await provider

        def component(ctx: Context) -> None:
            ctx.isolate("foo").provide("foo", {"outer": ctx.foo})

        consumer = root.inject(["foo"], component)
        await consumer
        if action == "root":
            task = root.fiber.dispose()
        elif action == "provider":
            task = provider.dispose()
        else:

            async def both() -> None:
                await consumer.dispose()
                await provider.dispose()

            task = asyncio.ensure_future(both())
        done: dict = {}
        marker = asyncio.ensure_future(flag(task, done, "disposed"))
        await set_immediate()
        assert done.get("disposed") is True
        await task
        await marker
        await root.fiber.dispose()

    async def test_waits_for_a_disposing_consumer_that_has_already_left_the_registry(self):
        root = Context()
        gate = Deferred()
        timeline: list[str] = []
        provider = root.use(lambda ctx: None)
        await provider
        withdraw = provider.ctx.provide("foo", {})

        async def component(ctx: Context):
            async def disposer() -> None:
                await gate.promise
                timeline.append("consumer finished")

            return disposer

        consumer = root.inject(["foo"], component)
        await consumer
        disposing = consumer.dispose()
        state: dict = {}

        async def withdrawing() -> None:
            await withdraw()
            state["withdrawn"] = True
            timeline.append("withdraw completed")

        withdrawing_task = asyncio.ensure_future(withdrawing())
        await set_immediate()
        withdrawn_during_cleanup = state.get("withdrawn", False)
        gate.resolve()
        await asyncio.gather(disposing, withdrawing_task)
        assert withdrawn_during_cleanup is False
        assert timeline == ["consumer finished", "withdraw completed"]
        await root.fiber.dispose()

    async def test_withdraws_one_binding_without_waiting_for_another_binding_from_the_same_provider(
        self,
    ):
        root = Context()
        gate = Deferred()
        provider = root.use(lambda ctx: None)
        await provider
        withdraw = provider.ctx.provide("foo", {})
        provider.ctx.provide("bar", {})
        first = root.inject(["foo"], lambda ctx: None)
        await first

        async def component(ctx: Context):
            async def disposer() -> None:
                await gate.promise

            return disposer

        second = root.inject(["bar"], component)
        await second
        disposing = second.dispose()
        state: dict = {}

        async def withdrawing() -> None:
            await withdraw()
            state["withdrawn"] = True

        withdrawing_task = asyncio.ensure_future(withdrawing())
        await set_immediate()
        withdrawn_during_other_cleanup = state.get("withdrawn", False)
        gate.resolve()
        await asyncio.gather(disposing, withdrawing_task)
        assert withdrawn_during_other_cleanup is True
        await first.dispose()
        await root.fiber.dispose()

    @pytest.mark.parametrize(
        "action", ["provider", "root", "provider first", "consumer first", "restart"]
    )
    async def test_retains_resources_during_consumer_cleanup(self, services, action):
        root, Provider, gate, timeline, is_closed = (
            services.root,
            services.Provider,
            services.gate,
            services.timeline,
            services.is_closed,
        )
        provider = root.use(Provider)
        await provider

        def component(ctx: Context) -> None:
            def effect():
                async def disposer() -> None:
                    await gate.promise
                    ctx.foo.read()

                return disposer

            ctx.effect(effect)

        consumer = root.inject(["foo"], component)
        await consumer
        if action == "root":
            task = root.fiber.dispose()
        elif action == "restart":
            # JS: `Promise.resolve(provider.restart()).then(() => provider)`
            provider.restart()
            task = provider
        elif action == "consumer first":
            task = asyncio.gather(consumer.dispose(), provider.dispose())
        elif action == "provider first":
            task = asyncio.gather(provider.dispose(), consumer.dispose())
        else:
            task = provider.dispose()

        await set_immediate()
        closed_during_drain = is_closed()
        gate.resolve()
        await task
        assert closed_during_drain is False
        assert timeline == ["consumer read: open", "provider closed"]
        if action == "restart":
            await consumer
            assert consumer.ctx.foo is not None
        await root.fiber.dispose()

    async def test_retains_transitive_dependencies_while_a_consumer_providing_a_service_drains(
        self, services
    ):
        root, Provider, gate, timeline, is_closed = (
            services.root,
            services.Provider,
            services.gate,
            services.timeline,
            services.is_closed,
        )
        fibers = []

        async def component(ctx: Context) -> None:
            fibers.append(ctx.use(Provider))

            def middle(ctx: Context):
                ctx.provide("bar", {})

                def disposer() -> None:
                    ctx.foo.read()

                return disposer

            fibers.append(ctx.inject(["foo"], middle))

            def last(ctx: Context):
                # JS: `() => async () => {...}`: the gate is awaited while disposing
                async def disposer() -> None:
                    timeline.append("consumer draining")
                    await gate.promise
                    timeline.append("consumer finished")

                return disposer

            fibers.append(ctx.inject(["bar"], last))

        owner = root.use(component)
        await owner
        for fiber in fibers:
            await fiber
        task = owner.dispose()
        await set_immediate()
        closed_during_drain = is_closed()
        gate.resolve()
        await task
        assert closed_during_drain is False
        assert timeline == [
            "consumer draining",
            "consumer finished",
            "consumer read: open",
            "provider closed",
        ]

    @pytest.mark.parametrize("fail", [False, True])
    async def test_retains_dependencies_through_in_flight_setup_and_rollback(self, services, fail):
        root, Provider, gate, timeline, is_closed = (
            services.root,
            services.Provider,
            services.gate,
            services.timeline,
            services.is_closed,
        )
        error = RuntimeError("setup failed")
        report = mock()
        root._components.on("error", lambda _fiber, error: report(error))
        provider = root.use(Provider)
        await provider

        def component(ctx: Context):
            async def gen():
                timeline.append("setup started")

                def rollback() -> None:
                    ctx.foo.read()
                    timeline.append("setup rolled back")

                yield rollback
                await gate.promise
                ctx.foo.read()
                if fail:
                    raise error

            return gen()

        consumer = root.inject(["foo"], component)
        await set_immediate()
        task = provider.dispose()
        await set_immediate()
        closed_during_setup = is_closed()
        gate.resolve()
        await task
        await consumer.dispose()
        assert closed_during_setup is False
        assert timeline == [
            "setup started",
            "consumer read: open",
            "consumer read: open",
            "setup rolled back",
            "provider closed",
        ]
        assert report.call_count == (1 if fail else 0)

    async def test_releases_dependencies_after_a_cleanup_error(self, services, monkeypatch):
        root, Provider, timeline = services.root, services.Provider, services.timeline
        error = RuntimeError("cleanup failed")
        # the listeners of the root fiber are removed before the error is reported
        report = mock()
        original = ComponentRegistry._report_error
        monkeypatch.setattr(
            ComponentRegistry,
            "_report_error",
            lambda self, fiber, error: (report(fiber, error), original(self, fiber, error))[1],
        )
        await root.use(Provider)

        def component(ctx: Context):
            def disposer() -> None:
                ctx.foo.read()
                raise error

            return disposer

        await root.inject(["foo"], component)
        await root.fiber.dispose()
        assert timeline == ["consumer read: open", "provider closed"]
        assert report.call_count == 1
        assert report.calls[0].args[1] is error

    async def test_keeps_provider_effects_alive_through_the_final_consumer_cleanup(self):
        root = Context()
        state = {"active": False}
        observe = mock(lambda: state["active"])

        def provider(ctx: Context) -> None:
            ctx.provide("foo", {})

            def effect():
                state["active"] = True

                def disposer() -> None:
                    state["active"] = False

                return disposer

            ctx.effect(effect)

        await root.use(provider)

        async def component(ctx: Context):
            async def disposer() -> None:
                await set_immediate()
                observe()

            return disposer

        await root.inject(["foo"], component)
        await root.fiber.dispose()
        assert observe.results == [True]

    async def test_allows_unrelated_providers_and_sibling_effects_to_clean_up_concurrently(
        self, services
    ):
        root, Provider, gate, is_closed = (
            services.root,
            services.Provider,
            services.gate,
            services.is_closed,
        )
        independent = mock()
        sibling = mock()

        def other(ctx: Context):
            ctx.provide("bar", {})
            return independent

        await root.use(Provider)
        await root.use(other)

        def component(ctx: Context) -> None:
            def effect():
                async def disposer() -> None:
                    await gate.promise
                    ctx.foo.read()

                return disposer

            ctx.effect(effect)
            ctx.effect(lambda: sibling)

        await root.inject(["foo"], component)
        task = root.fiber.dispose()
        await set_immediate()
        during_drain = [is_closed(), independent.call_count, sibling.call_count]
        gate.resolve()
        await task
        assert during_drain == [False, 1, 1]

    @pytest.mark.parametrize("owner_shutdown", [False, True])
    async def test_supports_composed_provider_effects(self, owner_shutdown):
        root = Context()
        gate = Deferred()
        timeline: list[str] = []
        state = {"closed": False}
        provider: list = []
        consumer: list = []

        async def owner(ctx: Context) -> None:
            def component(ctx: Context) -> None:
                def effect():
                    def inner():
                        def disposer() -> None:
                            state["closed"] = True
                            timeline.append("provider closed")

                        return disposer

                    yield ctx.effect(inner)
                    yield ctx.provide(
                        "foo",
                        SimpleNamespace(
                            read=lambda: timeline.append(
                                f"consumer read: {'closed' if state['closed'] else 'open'}"
                            )
                        ),
                    )

                ctx.effect(effect)

            provider.append(ctx.use(component))

            async def dependent(ctx: Context):
                async def disposer() -> None:
                    await gate.promise
                    ctx.foo.read()

                return disposer

            consumer.append(ctx.inject(["foo"], dependent))

        owner = root.use(owner)
        await owner
        await promise_all(provider[0], consumer[0])
        task = owner.dispose() if owner_shutdown else provider[0].dispose()
        await set_immediate()
        closed_during_drain = state["closed"]
        gate.resolve()
        await task
        assert closed_during_drain is False
        assert timeline == ["consumer read: open", "provider closed"]
        await owner.dispose()

    async def test_retains_an_ancestor_injection_until_its_child_finishes_cleanup(self, services):
        root, Provider, gate, timeline, is_closed = (
            services.root,
            services.Provider,
            services.gate,
            services.timeline,
            services.is_closed,
        )
        await root.use(Provider)
        child: list = []

        def child_component(ctx: Context):
            async def disposer() -> None:
                await gate.promise
                ctx.foo.read()

            return disposer

        def component(ctx: Context) -> None:
            child.append(ctx.use(child_component))

        await root.inject(["foo"], component)
        await child[0]
        task = root.fiber.dispose()
        await set_immediate()
        closed_during_drain = is_closed()
        gate.resolve()
        await task
        assert closed_during_drain is False
        assert timeline == ["consumer read: open", "provider closed"]

    async def test_waits_for_a_child_that_explicitly_injects_its_parent_service(self, services):
        root, Provider, gate, timeline, is_closed = (
            services.root,
            services.Provider,
            services.gate,
            services.timeline,
            services.is_closed,
        )
        provider = root.use(Provider)
        await provider

        async def component(ctx: Context):
            async def disposer() -> None:
                await gate.promise
                ctx.foo.read()

            return disposer

        await provider.ctx.inject(["foo"], component)
        task = provider.dispose()
        await set_immediate()
        closed_during_drain = is_closed()
        gate.resolve()
        await task
        assert closed_during_drain is False
        assert timeline == ["consumer read: open", "provider closed"]

    @pytest.mark.parametrize("root_shutdown", [False, True])
    async def test_tracks_same_name_services_in_separate_isolation_realms(self, root_shutdown):
        root = Context()
        gate = Deferred()
        first = object()
        second = object()
        closed = mock()
        read = mock()
        state = {"draining": False}

        def provider(ctx: Context):
            ctx.isolate("foo", first).provide("foo", SimpleNamespace(read=read))
            ctx.isolate("foo", second).provide("foo", {})
            return closed

        provider = root.use(provider)
        await provider

        def component(ctx: Context):
            async def disposer() -> None:
                state["draining"] = True
                await gate.promise
                ctx.foo.read()

            return disposer

        consumer = root.isolate("foo", first).inject(["foo"], component)
        await consumer
        task = root.fiber.dispose() if root_shutdown else provider.dispose()
        await set_immediate()
        closed_during_drain = closed.call_count
        notified = state["draining"]
        gate.resolve()
        await consumer.dispose()
        await task
        assert closed_during_drain == 0
        assert notified is True
        assert read.call_count == 1
        assert closed.call_count == 1
        await root.fiber.dispose()

    async def test_withdraws_only_the_old_binding_without_waiting_for_the_next_load(self):
        root = Context()
        old_cleanup = Deferred()
        new_setup = Deferred()
        versions: list[int] = []
        provider = root.use(lambda ctx: None)
        await provider
        withdraw = provider.ctx.provide("foo", SimpleNamespace(version=1))

        async def component(ctx: Context):
            versions.append(ctx.foo.version)
            if ctx.foo.version == 2:
                await new_setup.promise

            async def disposer() -> None:
                await old_cleanup.promise
                versions.append(ctx.foo.version)

            return disposer

        consumer = root.inject(["foo"], component)
        await consumer
        state: dict = {}

        withdrawal = withdraw()

        async def withdrawing() -> None:
            await withdrawal
            state["withdrawn"] = True

        task = asyncio.ensure_future(withdrawing())
        provider.ctx.provide("foo", SimpleNamespace(version=2))
        old_cleanup.resolve()
        await set_immediate()
        withdrawn_before_setup = state.get("withdrawn", False)
        foo = provider.ctx.foo
        current_version = foo.version if foo is not None else None
        new_setup.resolve()
        await task
        await consumer
        assert withdrawn_before_setup is True
        assert current_version == 2
        assert versions == [1, 1, 2]
        await root.fiber.dispose()

    @pytest.mark.parametrize("withdrawn_first", [False, True])
    async def test_waits_for_current_and_withdrawn_bindings_during_provider_disposal(
        self, services, withdrawn_first
    ):
        root, Provider, gate, timeline, is_closed = (
            services.root,
            services.Provider,
            services.gate,
            services.timeline,
            services.is_closed,
        )
        current = Deferred()
        provider = root.use(Provider)
        await provider
        withdraw = provider.ctx.provide("bar", {})

        async def on_foo(ctx: Context):
            async def disposer() -> None:
                await current.promise
                ctx.foo.read()

            return disposer

        async def on_bar(ctx: Context):
            async def disposer() -> None:
                await gate.promise
                timeline.append("consumer finished")

            return disposer

        await root.inject(["foo"], on_foo)
        await root.inject(["bar"], on_bar)
        withdrawal = withdraw()
        provider.ctx.provide("bar", {})
        task = provider.dispose()
        await set_immediate()
        closed_during_drain = is_closed()
        first, second = (gate, current) if withdrawn_first else (current, gate)
        first.resolve()
        await set_immediate()
        closed_after_first = is_closed()
        second.resolve()
        await asyncio.gather(withdrawal, task)
        assert closed_during_drain is False
        assert closed_after_first is False
        assert timeline == (
            ["consumer finished", "consumer read: open", "provider closed"]
            if withdrawn_first
            else ["consumer read: open", "consumer finished", "provider closed"]
        )
        await root.fiber.dispose()

    async def test_replaces_a_binding_from_the_same_provider_during_consumer_initialization(self):
        root = Context()
        setup = Deferred()
        versions: list[int] = []
        withdraw = root.provide("foo", SimpleNamespace(version=1))

        async def component(ctx: Context):
            versions.append(ctx.foo.version)
            await setup.promise

            def disposer() -> None:
                versions.append(-ctx.foo.version)

            return disposer

        consumer = root.inject(["foo"], component)
        await set_immediate()
        state: dict = {}

        withdrawal = withdraw()

        async def withdrawing() -> None:
            await withdrawal
            state["withdrawn"] = True

        task = asyncio.ensure_future(withdrawing())
        root.provide("foo", SimpleNamespace(version=2))
        setup.resolve()
        await consumer
        await set_immediate()
        withdrawn_after_setup = state.get("withdrawn", False)
        current_version = consumer.ctx.foo.version
        await consumer.dispose()
        await task
        assert withdrawn_after_setup is True
        assert current_version == 2
        assert versions == [1, -1, 2, -2]
        await root.fiber.dispose()
