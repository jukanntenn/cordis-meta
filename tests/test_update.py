"""Port of ``packages/core/tests/update.spec.ts``."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from cordis import CordisError, EventOptions, FiberOptions, FiberState, ValidationError

from .utils import Deferred, Fn, capture_logs, mock, promise_all, sleep

SUPERSEDED = CordisError.Code.UPDATE_SUPERSEDED
INACTIVE_EFFECT = CordisError.Code.INACTIVE_EFFECT


async def rejects_code(awaitable: Any, code: CordisError.Code) -> None:
    """JS: `await expect(promise).rejects.toMatchObject({ code })`."""
    with pytest.raises(CordisError) as info:
        await awaitable
    assert info.value.code == code


class TestFiberConcurrentUpdates:
    @pytest.mark.parametrize("inject", [False, True])
    async def test_applies_the_latest_config_on_the_running_instance(self, root, inject):
        root.provide("foo", 1)
        started = Deferred()
        release = Deferred()
        applied: list[int] = []

        async def apply(ctx, config: dict) -> None:
            applied.append(config["value"])
            if inject:
                assert ctx.foo == 1

            async def listener(fiber, config: dict) -> None:
                if config["value"] == 1:
                    started.resolve()
                    await release.promise
                applied.append(config["value"])

            ctx.on("internal/update", listener)

        fiber = root.use(
            SimpleNamespace(inject=["foo"] if inject else [], apply=apply), {"value": 0}
        )
        await fiber

        first = fiber.update({"value": 1})
        await started.promise
        assert fiber.state == FiberState.UPDATING
        assert fiber.config == {"value": 1}

        second = fiber.update({"value": 2})
        third = fiber.update({"value": 3})
        # an update submitted during a phase is kept aside, not written to the config
        assert fiber.config == {"value": 1}

        release.resolve()
        # the second update is superseded by the third, which resolves
        await rejects_code(second, SUPERSEDED)
        await asyncio.gather(first, third)
        await fiber

        assert applied == [0, 1, 3]
        assert fiber.config == {"value": 3}
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_does_not_supersede_the_load_in_flight_with_a_later_config(self, root):
        started = Deferred()
        release = Deferred()
        applied: list[int] = []

        async def apply(ctx, config: dict) -> None:
            applied.append(config["value"])
            started.resolve()
            await release.promise

        fiber = root.use(apply, {"value": 1})
        await started.promise
        first = fiber.update({"value": 2})
        second = fiber.update({"value": 3})
        # an update neither writes the config of a phase nor runs a chain in it
        assert fiber.state == FiberState.LOADING
        assert fiber.config == {"value": 1}
        release.resolve()
        await rejects_code(first, SUPERSEDED)
        await promise_all(second, fiber)

        # the load runs to the end with its own config, and the update chain that
        # follows it restarts the execution on the latest one
        assert applied == [1, 3]
        assert fiber.config == {"value": 3}
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_coalesces_updates_during_unloading(self, root):
        unloading = Deferred()
        release = Deferred()
        applied: list[int] = []

        def apply(ctx, config: dict):
            applied.append(config["value"])

            async def disposer() -> None:
                if config["value"] != 0:
                    return
                unloading.resolve()
                await release.promise

            return disposer

        fiber = root.use(apply, {"value": 0})
        await fiber

        first = fiber.update({"value": 1})
        await unloading.promise
        second = fiber.update({"value": 2})
        assert applied == [0]
        assert fiber.state == FiberState.UNLOADING
        release.resolve()
        await asyncio.gather(first, second)
        await fiber

        assert applied == [0, 2]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    @pytest.mark.parametrize("mode", ["restart", "config ABA"])
    async def test_honors_while_loading_even_when_config_is_unchanged(self, root, mode):
        started = Deferred()
        release = Deferred()
        original = {"value": 1}
        applied: list[int] = []

        async def apply(ctx, config: dict) -> None:
            applied.append(config["value"])
            started.resolve()
            await release.promise

        fiber = root.use(apply, original)

        await started.promise
        queued: list[Any] = []
        if mode == "restart":
            fiber.restart()
        else:
            queued = [rejects_code(fiber.update({"value": 2}), SUPERSEDED), fiber.update(original)]
        release.resolve()
        await asyncio.gather(*queued)
        await fiber

        assert applied == [1, 1]
        assert fiber.config is original
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_cleans_up_a_superseded_failure_without_failing_the_latest_execution(self, root):
        logs = capture_logs(root)
        started = Deferred()
        release = Deferred()
        applied: list[int] = []
        disposed: list[int] = []
        runs = 0

        async def apply(ctx, config: dict) -> None:
            nonlocal runs
            applied.append(config["value"])
            ctx.effect(lambda: lambda: disposed.append(config["value"]))
            first = runs == 0
            runs += 1
            if not first:
                return
            started.resolve()
            await release.promise
            raise RuntimeError("superseded load")

        fiber = root.use(apply, {"value": 1})

        await started.promise
        # a restart supersedes the load that is about to fail
        fiber.restart()
        settled = fiber.then()
        release.resolve()
        await settled

        assert applied == [1, 1]
        assert disposed == [1]
        assert [str(m.args[0]) for m in logs.error] == ["superseded load"]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()
        assert disposed == [1, 1]

    async def test_reports_the_failure_of_a_load_started_by_an_update_to_an_awaiting_caller(
        self, root
    ):
        applied: list[int] = []

        def apply(ctx, config: dict) -> None:
            applied.append(config["value"])
            if config["value"] == 2:
                raise RuntimeError("latest load failed")

        fiber = root.use(apply, {"value": 0})
        await fiber

        # the update chain succeeds; the load it schedules reports its own failure
        await fiber.update({"value": 2})
        with pytest.raises(RuntimeError, match="latest load failed"):
            await fiber

        assert applied == [0, 2]
        assert fiber.state == FiberState.FAILED
        await root.fiber.dispose()

    @pytest.mark.parametrize(
        "mode", ["before next", "after next", "after an accepting downstream handler"]
    )
    async def test_keeps_the_update_of_a_handler_that_fails(self, root, mode):
        logs = capture_logs(root)
        applied: list[int] = []
        commit = mock()

        def component(ctx, config: dict) -> None:
            applied.append(config["value"])

            async def handler(fiber, config: dict, next) -> None:
                if mode != "before next":
                    next()
                    # JS: `await next()`
                    await asyncio.sleep(0)
                raise RuntimeError("handler failed")

            ctx.on("internal/update", handler)
            if mode == "after an accepting downstream handler":
                ctx.on("internal/update", lambda: None)

        fiber = root.registry.use(component, {"value": 0}, FiberOptions(commit=commit))
        await fiber

        # the update is applied before the chain runs, so the chain cannot reject it
        await fiber.update({"value": 1})
        assert fiber.config == {"value": 1}
        assert committed(commit) == [{"value": 1}]

        if mode == "after next":
            # the default tail restarts the execution before the failure, so the
            # failure is only logged and the restarted load decides the result
            await fiber
            assert applied == [0, 1]
            assert fiber.state == FiberState.ACTIVE
        else:
            # the execution is still the target when the chain fails
            with pytest.raises(RuntimeError, match="handler failed"):
                await fiber
            assert applied == [0]
            assert fiber.state == FiberState.FAILED
        assert [str(m.args[0]) for m in logs.error] == ["handler failed"]
        await root.fiber.dispose()

    async def test_survives_a_service_listener_that_throws_when_a_load_hands_over_to_an_update(
        self, root
    ):
        logs = capture_logs(root)
        release = Deferred()

        async def component(ctx) -> None:
            ctx.provide("foo", {"value": 1})
            await release.promise

        fiber = root.use(component)
        updating = fiber.update({})

        def listener(ctx, name: str) -> None:
            if name == "foo":
                raise RuntimeError("service listener boom")

        root.on("internal/service", listener, EventOptions(global_=True))

        release.resolve()
        await updating
        await fiber

        assert fiber.state == FiberState.ACTIVE
        # the listener fails on every notification of the restart, and nothing else is logged
        assert {str(m.args[0]) for m in logs.error} == {"service listener boom"}
        await root.fiber.dispose()

    async def test_survives_a_status_listener_that_throws(self, root):
        logs = capture_logs(root)

        def component(ctx) -> None:
            ctx.on("internal/update", lambda: None)

        fiber = root.use(component)
        await fiber

        def listener(fiber, old_state) -> None:
            if fiber.state == FiberState.UPDATING:
                raise RuntimeError("listener boom")

        root.on("internal/status", listener, EventOptions(global_=True))

        await fiber.update({})
        await fiber

        assert fiber.state == FiberState.ACTIVE
        assert [str(m.args[0]) for m in logs.error] == ["listener boom"]
        await root.fiber.dispose()

    async def test_publishes_the_service_of_a_recovery_load_only_when_it_finishes(self, root):
        entered = Deferred()
        release = Deferred()
        runs = 0

        async def component(ctx) -> None:
            nonlocal runs
            first = runs == 0
            runs += 1
            if first:
                raise RuntimeError("initial failure")
            ctx.provide("foo", {"value": 1})
            entered.resolve()
            await release.promise

        fiber = root.use(component)
        await fiber.then(on_rejected=lambda reason: None)
        assert fiber.state == FiberState.FAILED

        await fiber.update({})
        await entered.promise
        # the retry is a load, so the fiber is not available yet
        assert fiber.state == FiberState.LOADING
        assert root.get("foo") is None

        release.resolve()
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert root.get("foo") == {"value": 1}
        await root.fiber.dispose()

    async def test_waits_for_the_running_update_before_dispose_resolves(self, root):
        started = Deferred()
        release = Deferred()
        disposed = mock()

        def component(ctx) -> Fn:
            async def handler() -> None:
                started.resolve()
                await release.promise

            ctx.on("internal/update", handler)
            return disposed

        fiber = root.use(component)
        await fiber

        updating = fiber.update({"value": 1})
        await started.promise
        disposing = fiber.dispose()
        done = False

        async def flag() -> None:
            nonlocal done
            await disposing
            done = True

        marker = asyncio.ensure_future(flag())
        await sleep(10)
        # the update chain is part of inertia, so disposal waits for it
        assert done is False

        release.resolve()
        await asyncio.gather(updating, disposing, marker)
        assert fiber.state == FiberState.DISPOSED
        # the execution is cleaned up only after the chain returned
        assert disposed.call_count == 1
        await root.fiber.dispose()

    async def test_stops_advancing_an_outdated_async_generator_and_collects_its_final_yield(
        self, root
    ):
        started = Deferred()
        release = Deferred()
        events: list[str] = []
        runs = 0

        async def apply(ctx, _config: dict):
            nonlocal runs
            runs += 1
            events.append(f"load {runs}")
            if runs > 1:
                return
            started.resolve()
            await release.promise
            yield lambda: events.append("dispose 1")
            events.append("outdated continuation")

        fiber = root.use(apply, {"value": 1})

        await started.promise
        fiber.restart()
        settled = fiber.then()
        release.resolve()
        await settled

        assert events == ["load 1", "dispose 1", "load 2"]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_waits_for_dependencies_and_loads_only_the_latest_config(self, root):
        applied: list[int] = []

        def apply(ctx, config: dict) -> None:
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

    async def test_keeps_the_instance_when_a_listener_accepts_an_update_during_loading(self, root):
        started = Deferred()
        release = Deferred()
        applied: list[int] = []
        received: list[int] = []

        async def apply(ctx, config: dict) -> None:
            applied.append(config["value"])
            ctx.on("internal/update", lambda fiber, config: received.append(config["value"]))
            started.resolve()
            await release.promise

        fiber = root.use(apply, {"value": 1})

        await started.promise
        updating = fiber.update({"value": 2})
        release.resolve()
        await updating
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
        await rejects_code(updating, SUPERSEDED)
        release.resolve()
        await disposing

        assert applied == [1]
        assert disposed.call_count == 1
        assert fiber.state == FiberState.DISPOSED
        await root.fiber.dispose()

    async def test_rejects_an_invalid_config_without_disturbing_the_running_update(self, root):
        Config = {
            "~standard": {
                "version": 1,
                "vendor": "test",
                "validate": lambda value: (
                    {"value": value}
                    if (value or {}).get("ok")
                    else {"issues": [{"message": "not ok"}]}
                ),
            },
        }
        started = Deferred()
        release = Deferred()
        received: list[bool] = []

        def component(ctx) -> None:
            async def listener(fiber, config: dict) -> None:
                received.append(config["ok"])
                if len(received) == 1:
                    started.resolve()
                    await release.promise

            ctx.on("internal/update", listener)

        fiber = root.use(SimpleNamespace(Config=Config, apply=component), {"ok": True})
        await fiber

        updating = fiber.update({"ok": True})
        await started.promise
        # the invalid config is kept pending, and rejected when it is resolved
        invalid = fiber.update({"ok": False})
        release.resolve()
        await updating
        with pytest.raises(ValidationError, match="invalid config"):
            await invalid
        await fiber

        assert received == [True]
        assert fiber.config == {"ok": True}
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_rejects_an_update_on_a_disposed_fiber(self, root):
        applied: list[int] = []

        def apply(ctx, config: dict) -> None:
            applied.append(config["value"])

        fiber = root.use(apply, {"value": 0})
        await fiber
        await fiber.dispose()

        await rejects_code(fiber.update({"value": 1}), INACTIVE_EFFECT)
        assert fiber.config == {"value": 0}
        assert applied == [0]
        assert fiber.state == FiberState.DISPOSED
        await root.fiber.dispose()


def committed(commit: Fn) -> list[Any]:
    """The configs a `commit` was called with (JS: `call.arguments[0]`, after `this`)."""
    return [call.args[1] for call in commit.calls]


class TestFiberUpdateAcceptance:
    # a config is invalid when its value is negative
    Config = {
        "~standard": {
            "version": 1,
            "vendor": "test",
            "validate": lambda value: (
                {"issues": [{"message": "negative value"}]}
                if value["value"] < 0
                else {"value": value}
            ),
        },
    }

    async def test_loads_the_applied_config_when_a_pending_update_fails_to_resolve_during_unloading(
        self, root
    ):
        unloading = Deferred()
        release = Deferred()
        applied: list[int] = []
        commit = mock()

        def component(ctx, config: dict):
            applied.append(config["value"])

            async def disposer() -> None:
                if config["value"] != 0:
                    return
                unloading.resolve()
                await release.promise

            return disposer

        fiber = root.registry.use(
            SimpleNamespace(Config=self.Config, apply=component),
            {"value": 0},
            FiberOptions(commit=commit),
        )
        await fiber

        await fiber.update({"value": 1})
        await unloading.promise
        pending = fiber.update({"value": -1})
        release.resolve()

        with pytest.raises(ValidationError, match="negative value"):
            await pending
        await fiber
        assert applied == [0, 1]
        assert fiber.config == {"value": 1}
        assert committed(commit) == [{"value": 1}]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_reloads_a_failed_fiber_only_with_an_update_that_resolves(self, root):
        applied: list[int] = []
        commit = mock()

        def component(ctx, config: dict) -> None:
            applied.append(config["value"])
            if config["value"] == 0:
                raise RuntimeError("initial failure")

        fiber = root.registry.use(
            SimpleNamespace(Config=self.Config, apply=component),
            {"value": 0},
            FiberOptions(commit=commit),
        )
        with pytest.raises(RuntimeError, match="initial failure"):
            await fiber

        with pytest.raises(ValidationError, match="negative value"):
            await fiber.update({"value": -1})
        assert fiber.state == FiberState.FAILED
        assert fiber.config == {"value": 0}
        with pytest.raises(RuntimeError, match="initial failure"):
            await fiber

        await fiber.update({"value": 1})
        assert committed(commit) == [{"value": 1}]
        await fiber
        assert applied == [0, 1]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_rejects_an_update_that_fails_to_resolve_on_an_active_fiber(self, root):
        received: list[int] = []
        commit = mock()

        def component(ctx) -> None:
            ctx.on("internal/update", lambda fiber, config: received.append(config["value"]))

        fiber = root.registry.use(
            SimpleNamespace(Config=self.Config, apply=component),
            {"value": 0},
            FiberOptions(commit=commit),
        )
        await fiber
        states: list[FiberState] = []

        def listener(target, old_state) -> None:
            if target is fiber:
                states.append(target.state)

        root.on("internal/status", listener, EventOptions(global_=True))

        with pytest.raises(ValidationError, match="negative value"):
            await fiber.update({"value": -1})
        assert states == []
        assert received == []
        assert commit.call_count == 0
        assert fiber.config == {"value": 0}
        assert fiber.state == FiberState.ACTIVE

        # a valid update is published through UPDATING
        await fiber.update({"value": 1})
        await fiber
        assert states == [FiberState.UPDATING, FiberState.ACTIVE]
        await root.fiber.dispose()

    async def test_falls_back_to_an_earlier_update_when_the_later_ones_fail_to_resolve(self, root):
        started = Deferred()
        release = Deferred()
        received: list[int] = []
        commit = mock()

        def component(ctx) -> None:
            async def listener(fiber, config: dict) -> None:
                received.append(config["value"])
                if config["value"] != 1:
                    return
                started.resolve()
                await release.promise

            ctx.on("internal/update", listener)

        fiber = root.registry.use(
            SimpleNamespace(Config=self.Config, apply=component),
            {"value": 0},
            FiberOptions(commit=commit),
        )
        await fiber

        first = fiber.update({"value": 1})
        await started.promise
        updates = [
            fiber.update({"value": 2}),
            fiber.update({"value": 3}),
            fiber.update({"value": -1}),
            fiber.update({"value": -2}),
        ]
        # a pending update is committed when it is applied, not when it is submitted
        assert committed(commit) == [{"value": 1}]
        release.resolve()
        await first

        # as if each update were applied in the order of submission
        await rejects_code(updates[0], SUPERSEDED)
        await updates[1]
        with pytest.raises(ValidationError, match="negative value"):
            await updates[2]
        with pytest.raises(ValidationError, match="negative value"):
            await updates[3]
        await fiber
        assert received == [1, 3]
        assert committed(commit) == [{"value": 1}, {"value": 3}]
        assert fiber.config == {"value": 3}
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_applies_and_commits_an_update_on_a_pending_fiber(self, root):
        applied: list[int] = []
        commit = mock()

        def component(ctx, config: dict) -> None:
            applied.append(config["value"])

        fiber = root.registry.use(
            SimpleNamespace(inject=["foo"], Config=self.Config, apply=component),
            {"value": 0},
            FiberOptions(commit=commit),
        )

        await fiber.update({"value": 1})
        assert committed(commit) == [{"value": 1}]
        assert fiber.config == {"value": 1}
        assert fiber.state == FiberState.PENDING

        with pytest.raises(ValidationError, match="negative value"):
            await fiber.update({"value": -1})
        assert fiber.config == {"value": 1}
        assert applied == []
        await root.fiber.dispose()

    @pytest.mark.parametrize("mode", ["throws", "rejects"])
    async def test_keeps_the_update_when_the_commit_fails(self, root, mode):
        logs = capture_logs(root)

        def throwing(*args) -> None:
            raise RuntimeError("commit failed")

        async def rejecting(*args) -> None:
            raise RuntimeError("commit failed")

        commit = throwing if mode == "throws" else rejecting

        def component(ctx) -> None:
            ctx.on("internal/update", lambda: None)

        fiber = root.registry.use(component, {"value": 0}, FiberOptions(commit=commit))
        await fiber

        await fiber.update({"value": 1})
        await fiber
        assert fiber.config == {"value": 1}
        assert fiber.state == FiberState.ACTIVE
        assert [str(m.args[0]) for m in logs.error] == ["commit failed"]
        await root.fiber.dispose()
