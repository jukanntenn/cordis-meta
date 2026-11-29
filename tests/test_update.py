"""Port of ``packages/core/tests/update.spec.ts``."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest

from cordis import FiberState

from .utils import Deferred, mock


async def track(task, settled) -> None:
    """JS: `Promise.resolve(task).then(settled)`."""
    await task
    settled()


class TestFiberConcurrentUpdates:
    # #34: a restart during loading must not disappear when dependencies match.
    @pytest.mark.parametrize("inject", [False, True])
    async def test_settles_concurrent_updates_on_the_latest_config(self, root, inject):
        root.provide("foo", 1)
        started = Deferred()
        release = Deferred()
        latest_started = Deferred()
        latest_release = Deferred()
        applied: list[int] = []
        disposed: list[int] = []
        settled = mock()

        async def apply(ctx, config: dict):
            applied.append(config["value"])
            if inject:
                assert ctx.foo == 1
            if config["value"] == 1:
                started.resolve()
                await release.promise
            elif config["value"] == 3:
                latest_started.resolve()
                await latest_release.promise

            def disposer():
                disposed.append(config["value"])

            return disposer

        fiber = await root.use(
            SimpleNamespace(inject=["foo"] if inject else [], apply=apply), {"value": 0}
        )

        first = asyncio.ensure_future(track(fiber.update({"value": 1}), settled))
        await started.promise
        second = asyncio.ensure_future(track(fiber.update({"value": 2}), settled))
        third = asyncio.ensure_future(track(fiber.update({"value": 3}), settled))
        release.resolve()
        await latest_started.promise

        assert applied == [0, 1, 3]
        assert disposed == [0, 1]
        assert settled.call_count == 0
        assert fiber.state == FiberState.LOADING
        latest_release.resolve()
        await asyncio.gather(first, second, third)

        assert settled.call_count == 3
        assert fiber.config == {"value": 3}
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()
        assert disposed == [0, 1, 3]

    async def test_skips_superseded_loads_before_executing_the_component(self, root):
        applied: list[int] = []

        def apply(ctx, config: dict):
            applied.append(config["value"])

        fiber = root.use(apply, {"value": 1})
        first = fiber.update({"value": 2})
        second = fiber.update({"value": 3})
        await asyncio.gather(first, second, fiber.await_())

        assert applied == [3]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_coalesces_updates_during_unloading(self, root):
        unloading = Deferred()
        release = Deferred()
        applied: list[int] = []

        async def apply(ctx, config: dict):
            applied.append(config["value"])

            async def disposer():
                if config["value"] != 0:
                    return
                unloading.resolve()
                await release.promise

            return disposer

        fiber = await root.use(apply, {"value": 0})

        first = fiber.update({"value": 1})
        await unloading.promise
        second = fiber.update({"value": 2})
        assert applied == [0]
        assert fiber.state == FiberState.UNLOADING
        release.resolve()
        await asyncio.gather(first, second)

        assert applied == [0, 2]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    @pytest.mark.parametrize("mode", ["restart", "config ABA"])
    async def test_honors_it_while_loading_even_when_config_is_unchanged(self, root, mode):
        started = Deferred()
        release = Deferred()
        original = {"value": 1}
        applied: list[int] = []

        async def apply(ctx, config: dict):
            applied.append(config["value"])
            started.resolve()
            await release.promise

        fiber = root.use(apply, original)

        await started.promise
        if mode == "restart":
            updates = [fiber.restart()]
        else:
            updates = [fiber.update({"value": 2}), fiber.update(original)]
        release.resolve()
        await asyncio.gather(*updates)

        assert applied == [1, 1]
        assert fiber.config is original
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_cleans_up_a_superseded_failure_without_failing_the_latest_update(self, root):
        logged = mock()
        root.logger.error = logged
        started = Deferred()
        release = Deferred()
        failure = RuntimeError("superseded load")
        applied: list[int] = []
        disposed: list[int] = []

        async def apply(ctx, config: dict):
            applied.append(config["value"])
            ctx.effect(lambda: lambda: disposed.append(config["value"]))
            if config["value"] != 1:
                return
            started.resolve()
            await release.promise
            raise failure

        fiber = root.use(apply, {"value": 1})

        await started.promise
        updating = fiber.update({"value": 2})
        release.resolve()
        await asyncio.gather(updating, fiber.await_())

        assert applied == [1, 2]
        assert disposed == [1]
        assert logged.call_count == 1
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()
        assert disposed == [1, 2]

    async def test_rejects_all_waiting_updates_when_the_latest_load_fails(self, root):
        root.logger.error = mock()
        started = Deferred()
        release = Deferred()
        applied: list[int] = []
        disposed: list[int] = []

        async def apply(ctx, config: dict):
            applied.append(config["value"])
            ctx.effect(lambda: lambda: disposed.append(config["value"]))
            if config["value"] == 1:
                started.resolve()
                await release.promise
            elif config["value"] == 2:
                raise RuntimeError("latest load failed")

        fiber = await root.use(apply, {"value": 0})

        first = fiber.update({"value": 1})
        await started.promise
        second = fiber.update({"value": 2})
        results = asyncio.gather(first, second, return_exceptions=True)
        release.resolve()

        for result in await results:
            assert isinstance(result, Exception)
            assert str(result) == "latest load failed"
        assert applied == [0, 1, 2]
        assert disposed == [0, 1, 2]
        assert fiber.state == FiberState.FAILED
        await root.fiber.dispose()

    async def test_stops_advancing_an_outdated_async_generator_and_collects_its_final_yield(
        self, root
    ):
        started = Deferred()
        release = Deferred()
        events: list[str] = []

        def apply(ctx, config: dict):
            async def gen():
                events.append(f"load {config['value']}")
                if config["value"] != 1:
                    return
                started.resolve()
                await release.promise
                yield lambda: events.append("dispose 1")
                events.append("outdated continuation")

            return gen()

        fiber = root.use(apply, {"value": 1})

        await started.promise
        updating = fiber.update({"value": 2})
        release.resolve()
        await updating

        assert events == ["load 1", "dispose 1", "load 2"]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_waits_for_dependencies_and_loads_only_the_latest_config(self, root):
        applied: list[int] = []

        def apply(ctx, config: dict):
            assert ctx.foo == "available"
            applied.append(config["value"])

        fiber = root.use(SimpleNamespace(inject=["foo"], apply=apply), {"value": 0})

        await asyncio.gather(fiber.update({"value": 1}), fiber.update({"value": 2}))
        assert fiber.state == FiberState.PENDING
        assert applied == []
        root.provide("foo", "available")
        await fiber

        assert applied == [2]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_does_not_restart_when_a_listener_accepts_an_update_during_loading(self, root):
        started = Deferred()
        release = Deferred()
        applied: list[int] = []
        received: list[int] = []

        async def apply(ctx, config: dict):
            applied.append(config["value"])
            ctx.on("internal/update", lambda fiber, config: received.append(config["value"]))
            started.resolve()
            await release.promise

        fiber = root.use(apply, {"value": 1})

        await started.promise
        await fiber.update({"value": 2})
        release.resolve()
        await fiber

        assert applied == [1]
        assert received == [2]
        assert fiber.config == {"value": 2}
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_does_not_load_a_queued_config_after_disposal(self, root):
        started = Deferred()
        release = Deferred()
        applied: list[int] = []
        disposed = mock()

        async def apply(ctx, config: dict):
            applied.append(config["value"])
            started.resolve()
            await release.promise
            return disposed

        fiber = root.use(apply, {"value": 1})

        await started.promise
        updating = fiber.update({"value": 2})
        disposing = fiber.dispose()
        release.resolve()
        await asyncio.gather(updating, disposing)

        assert applied == [1]
        assert disposed.call_count == 1
        assert fiber.state == FiberState.DISPOSED
        await root.fiber.dispose()
