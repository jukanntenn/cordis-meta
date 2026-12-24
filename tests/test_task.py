"""Port of ``packages/core/tests/task.spec.ts``."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from cordis import Context, FiberError, FiberState

from .utils import Deferred, sleep


class TestFiberTasks:
    async def test_runs_the_disposers_after_the_tasks_settle(self):
        root = Context()
        gate = Deferred()
        timeline: list[str] = []

        def component(ctx: Context) -> None:
            ctx.effect(lambda: lambda: timeline.append("disposed"))

        fiber = root.inject(["foo"], component)
        root.provide("foo", SimpleNamespace(value=1))
        await fiber

        async def run() -> None:
            await gate.promise
            timeline.append(f"task: {fiber.ctx.foo.value}")

        task = fiber.task(run)
        disposing = fiber.dispose()
        await sleep()
        assert timeline == []
        gate.resolve()
        await asyncio.gather(task, disposing)
        assert timeline == ["task: 1", "disposed"]

    async def test_withdraws_a_required_service_after_the_tasks_of_a_dependent_settle(self):
        root = Context()
        gate = Deferred()
        timeline: list[str] = []

        class Provided:
            async def run(self) -> None:
                await gate.promise
                timeline.append("run")

        def component(ctx: Context) -> None:
            ctx.provide("foo", Provided())
            ctx.effect(lambda: lambda: timeline.append("provider disposed"))

        provider = root.plugin(component)
        await provider
        consumer = root.inject(["foo"], lambda ctx: None)
        await consumer
        task = consumer.task(lambda: consumer.ctx.foo.run())
        disposing = provider.dispose()
        await sleep()
        assert timeline == []
        gate.resolve()
        await asyncio.gather(task, disposing)
        assert timeline == ["run", "provider disposed"]

    async def test_aborts_the_signal_after_the_fiber_starts_unloading(self):
        root = Context()
        timeline: list[str] = []
        fiber = root.plugin(lambda ctx: ctx.effect(lambda: lambda: timeline.append("disposed")))
        await fiber
        signal = fiber.signal
        assert signal.aborted is False
        state: dict[str, Any] = {"live": None, "error": None, "called": False}

        def on_abort() -> None:
            timeline.append("aborted")
            state["live"] = fiber.is_live
            try:
                fiber.task(lambda: state.__setitem__("called", True))
            except FiberError as reason:
                state["error"] = reason

        signal.add_event_listener("abort", on_abort)
        fiber.restart()
        await fiber
        assert signal.aborted is True
        assert timeline == ["aborted", "disposed"]
        assert state["live"] is False
        assert isinstance(state["error"], FiberError)
        assert state["error"].code == FiberError.Code.NOT_LIVE
        assert state["called"] is False
        next = fiber.signal
        assert next is not signal
        assert next.aborted is False

    async def test_allows_abort_listeners_to_restart_the_fiber(self):
        root = Context()
        count = 0

        def component(ctx: Context) -> None:
            nonlocal count
            count += 1

        fiber = root.plugin(component)
        await fiber
        fiber.signal.add_event_listener("abort", lambda: fiber.restart())
        fiber.restart()
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert count == 2

    async def test_allows_abort_listeners_to_dispose_the_fiber(self):
        root = Context()
        fiber = root.plugin(lambda ctx: None)
        await fiber
        fiber.signal.add_event_listener("abort", lambda: fiber.dispose())
        fiber.restart()
        await sleep()
        await fiber.settle()
        assert fiber.state == FiberState.DISPOSED

    async def test_keeps_the_signal_during_an_in_place_update(self):
        root = Context()

        def component(ctx: Context, config: dict) -> None:
            ctx.fiber.on("update", lambda fiber, config: None)

        fiber = root.plugin(component, {"value": 1})
        await fiber
        signal = fiber.signal
        await fiber.update({"value": 2})
        assert fiber.signal is signal
        assert signal.aborted is False

    async def test_rejects_tasks_once_the_fiber_starts_unloading(self):
        root = Context()
        gate = Deferred()
        errors: list = []
        state = {"called": False}
        callbacks: list = []

        def component(ctx: Context) -> None:
            def callback() -> None:
                try:
                    ctx.fiber.task(lambda: state.__setitem__("called", True))
                except FiberError as error:
                    errors.append(error)

            callbacks.append(callback)

        fiber = root.plugin(component)
        await fiber
        fiber.task(lambda: gate.promise)
        disposing = fiber.dispose()
        # an asynchronous entry point, such as an event listener, may still be reached while
        # unloading waits for the task
        callbacks[0]()
        assert len(errors) == 1
        assert isinstance(errors[0], FiberError)
        assert errors[0].code == FiberError.Code.NOT_LIVE
        assert state["called"] is False
        assert fiber.signal.aborted is True
        gate.resolve()
        await disposing
        with pytest.raises(FiberError) as info:
            fiber.task(lambda: None)
        assert info.value.code == FiberError.Code.NOT_LIVE
        assert fiber.signal.aborted is True

    async def test_supports_the_root_fiber_before_its_first_restart(self):
        root = Context()
        gate = Deferred()
        timeline: list[str] = []
        root.effect(lambda: lambda: timeline.append("disposed"))
        signal = root.fiber.signal

        async def run() -> None:
            await gate.promise
            timeline.append("task")

        task = root.fiber.task(run)
        disposing = root.fiber.dispose()
        await sleep()
        assert signal.aborted is True
        assert timeline == []
        gate.resolve()
        await asyncio.gather(task, disposing)
        assert timeline == ["task", "disposed"]
        assert root.fiber.signal.aborted is False

    async def test_passes_the_result_and_the_error_of_a_task_to_the_caller(self):
        root = Context()
        fiber = root.plugin(lambda ctx: None)
        await fiber
        assert await fiber.task(lambda: 1) == 1

        async def two() -> int:
            return 2

        assert await fiber.task(two) == 2

        def sync_fail() -> None:
            raise RuntimeError("sync")

        with pytest.raises(RuntimeError, match="sync"):
            fiber.task(sync_fail)

        async def async_fail() -> None:
            await sleep()
            raise RuntimeError("async")

        failure = fiber.task(async_fail)
        disposing = fiber.dispose()
        with pytest.raises(RuntimeError, match="async"):
            await failure
        await disposing
