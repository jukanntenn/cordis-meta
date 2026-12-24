"""Port of ``packages/core/tests/config.spec.ts``."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from cordis import (
    Context,
    EventOptions,
    FiberError,
    FiberOptions,
    FiberState,
    Issue,
    UpdateSupersededError,
    ValidationError,
)

from .utils import Deferred, capture_errors, eager, mock, schema, set_immediate, sleep


async def rejects(awaitable: Any, error_type: type[BaseException]) -> None:
    """JS: `await expect(promise).rejects.toBeInstanceOf(type)`."""
    with pytest.raises(error_type):
        await awaitable


async def rejects_code(awaitable: Any, code: FiberError.Code) -> None:
    """JS: `await expect(promise).rejects.toMatchObject({ code })`."""
    with pytest.raises(FiberError) as info:
        await awaitable
    assert info.value.code == code


def committed(commit) -> list[Any]:
    """The configs a `commit` option was called with (JS: `call.arguments[0]`, after `this`)."""
    return [call.args[1] for call in commit.calls]


class TestFiberConfigValidation:
    # a config is valid when `ok` is set
    Config = {
        "~standard": {
            "version": 1,
            "vendor": "test",
            "validate": lambda value: (
                {"value": {**value, "validated": True}}
                if (value or {}).get("ok")
                else {"issues": [{"message": "not ok"}]}
            ),
        },
    }

    @pytest.mark.parametrize("config", [{}, {"~standard": {}}], ids=["{}", "~standard"])
    async def test_rejects_an_invalid_component_config_before_apply(self, config):
        root = Context()
        apply = mock(lambda ctx, config: None)
        fiber = root.use(SimpleNamespace(apply=apply, Config=config), {})
        await rejects(fiber, TypeError)
        with pytest.raises(TypeError, match="component Config must implement Standard Schema V1"):
            await fiber
        assert apply.call_count == 0

    async def test_fails_on_first_load(self):
        root = Context()
        apply = mock(lambda ctx, config: None)

        fiber = root.use(SimpleNamespace(apply=apply, Config=self.Config), {"ok": False})
        await rejects(fiber, ValidationError)

        assert apply.call_count == 0
        assert fiber.state == FiberState.FAILED

    async def test_awaits_the_custom_validator_and_schema_before_executing_a_generator_retaining_the_raw_input(  # noqa: E501
        self,
    ):
        root = Context()
        events: list[int] = []

        async def validate(value):
            return {"value": int(value) * 2}

        async def apply(ctx: Context, value: int):
            events.append(value)
            yield lambda: events.append(-value)

        async def config(fiber, raw, validate_):
            return (await validate_(raw + 1)) + 1

        fiber = root._components.use(
            SimpleNamespace(Config=schema(validate), apply=apply), 1, FiberOptions(config=config)
        )
        await fiber
        assert fiber.config == 1
        await fiber.dispose()
        assert events == [5, -5]

    async def test_keeps_a_running_component_on_update(self):
        root = Context()
        apply = mock(lambda ctx, config: None)

        fiber = root.use(SimpleNamespace(apply=apply, Config=self.Config), {"ok": True})
        await fiber
        assert apply.call_count == 1

        with pytest.raises(ValidationError, match="invalid config"):
            await fiber.update({"ok": False})
        await fiber

        assert apply.call_count == 1
        assert fiber.state == FiberState.ACTIVE
        assert fiber.config == {"ok": True}

    def test_keeps_the_issues_and_their_paths(self):
        issues: list[Issue] = [
            {"message": "not a number", "path": [{"key": "items"}, 0]},
            {"message": "required", "path": []},
        ]
        error = ValidationError(issues)
        assert error.issues == issues
        assert ValidationError.is_(error) is True
        assert ValidationError.is_(TypeError()) is False
        assert str(error) == "invalid config:\n  - not a number (at items.0)\n  - required"

    # listeners see what the component would see, while the fiber keeps the source
    async def test_passes_the_validated_config_to_listeners(self):
        root = Context()
        received: list = []
        applied: list = []

        def impl(ctx: Context, config) -> None:
            applied.append(config)

            def listener(fiber, config, next):
                received.append(config)
                return next()

            ctx.fiber.on("update", listener)

        apply = mock(impl)
        fiber = root.use(SimpleNamespace(apply=apply, Config=self.Config), {"ok": True})
        await fiber
        assert applied == [{"ok": True, "validated": True}]

        await fiber.update({"ok": True, "extra": 1})

        assert received == [{"ok": True, "extra": 1, "validated": True}]
        assert fiber.config == {"ok": True, "extra": 1}

    async def test_keeps_the_source_config_when_a_listener_handles_the_update(self):
        root = Context()
        received: list = []
        applied: list = []

        def apply(ctx: Context, config) -> None:
            applied.append(config)
            ctx.fiber.on("update", lambda fiber, config: received.append(config))

        fiber = root.use(SimpleNamespace(Config=self.Config, apply=apply), {"ok": True})
        await fiber

        source = {"ok": True, "extra": 1}
        await fiber.update(source)
        assert received == [{"ok": True, "extra": 1, "validated": True}]
        assert len(applied) == 1
        assert fiber.config is source

        fiber.restart()
        await fiber
        assert applied == [
            {"ok": True, "validated": True},
            {"ok": True, "extra": 1, "validated": True},
        ]


class TestFiberUpdate:
    async def test_reloads_with_each_new_configuration_by_default(self):
        root = Context()
        applied: list[int] = []

        def component(ctx, config: dict) -> None:
            applied.append(config["value"])

        fiber = root.use(component, {"value": 0})
        await fiber
        for value in [1, 2]:
            await fiber.update({"value": value})
            await fiber
        assert applied == [0, 1, 2]
        await root.fiber.dispose()

    async def test_removes_update_listeners_when_the_execution_unloads(self):
        root = Context()
        calls: list[int] = []

        def component(ctx: Context, config: dict) -> None:
            def listener(fiber, config, next):
                calls.append(config["n"])
                return next()

            ctx.fiber.on("update", listener)

        fiber = root.use(component, {"n": 0})

        await fiber
        await fiber.update({"n": 1})
        await fiber
        await fiber.update({"n": 2})
        await fiber
        assert calls == [1, 2]


class TestFiberValidationAndSettlement:
    async def test_selects_a_same_turn_update_before_loading_without_a_schema(self):
        applied: list[int] = []
        fiber = Context().use(lambda ctx, value: applied.append(value), 0)
        update = fiber.update(1)
        await fiber
        await update
        assert applied == [1]

    @pytest.mark.parametrize("phase", ["initial", "update"])
    async def test_preserves_validation_across_dependency_checks_and_rejected_proposals(
        self, phase
    ):
        active = phase == "update"
        root = Context()
        gate = Deferred()
        applied: list[int] = []

        async def validate(value):
            if value == 1:
                await gate.promise
            if value == 2:
                raise RuntimeError("invalid")
            return {"value": value}

        fiber = root.use(
            SimpleNamespace(
                Config=schema(validate), apply=lambda ctx, value: applied.append(value)
            ),
            0 if active else 1,
        )
        if active:
            await fiber
        earlier = fiber.update(1) if active else None
        inertia = fiber.inertia
        waiter = eager(fiber.settle())
        fiber.set_inject([])
        assert fiber.inertia is inertia
        rejected = fiber.update(2)
        assert fiber.inertia is inertia
        with pytest.raises(RuntimeError, match="invalid"):
            await rejected
        assert fiber.inertia is inertia
        gate.resolve()
        assert (await waiter)["state"] == FiberState.ACTIVE
        assert applied == ([0, 1] if active else [1])
        if earlier is not None:
            await earlier

    @pytest.mark.parametrize("phase", ["loading", "updating", "unloading"])
    async def test_waits_for_validation_after_phase_finishes(self, phase):
        root = Context()
        work = Deferred()
        validation = Deferred()
        seen: list[int] = []

        async def validate(value):
            if value == 2:
                await validation.promise
            return {"value": value}

        async def apply(ctx: Context, value: int):
            seen.append(value)

            async def listener(fiber, config: int) -> None:
                if config == 1:
                    await work.promise
                seen.append(config)

            ctx.fiber.on("update", listener)
            if phase == "loading":
                await work.promise
            return lambda: work.promise

        fiber = root.use(SimpleNamespace(Config=schema(validate), apply=apply), 0)
        if phase == "loading":
            await fiber.inertia
        else:
            await fiber
            if phase == "updating":
                await fiber.update(1)
            else:
                fiber.restart()
        waiter = eager(fiber.settle())
        current = fiber.inertia
        request = fiber.update(2)
        work.resolve()
        await current
        assert fiber.inertia is not None
        assert fiber.inertia is not current
        assert fiber.state == (
            FiberState.VALIDATING if phase == "unloading" else FiberState.UPDATING
        )
        validation.resolve()
        assert (await waiter)["state"] == FiberState.ACTIVE
        assert seen[-1] == 2
        await request
        await root.fiber.dispose()

    @pytest.mark.parametrize("phase", ["initial", "update"])
    async def test_releases_dependencies_without_waiting_for_validation(self, phase):
        active = phase == "update"
        root = Context()
        provider = root.use(lambda ctx: ctx.provide("dep", {}))
        await provider
        gate = Deferred()
        calls: list = []

        async def validate(value):
            calls.append(value)
            if value == 1:
                await gate.promise
            return {"value": value}

        fiber = root.use(
            SimpleNamespace(inject=["dep"], Config=schema(validate), apply=lambda ctx, value: None),
            0 if active else 1,
        )
        if active:
            await fiber
        request = fiber.update(1) if active else None
        assert fiber.state == (FiberState.UPDATING if active else FiberState.VALIDATING)
        waiter = eager(fiber.settle())
        await provider.dispose()
        assert await waiter == {"state": FiberState.PENDING, "missing": ["dep"]}
        assert fiber.inertia is None
        await rejects_code(fiber, FiberError.Code.PENDING)
        root.provide("dep", {})
        assert fiber.state == FiberState.VALIDATING
        gate.resolve()
        await fiber
        if request is not None:
            await request
        assert fiber.config == 1
        assert calls == ([0, 1] if active else [1])
        await root.fiber.dispose()


class TestFiberConcurrentUpdates:
    @pytest.mark.parametrize("inject", [False, True])
    async def test_applies_the_latest_config_on_the_running_instance(self, inject):
        root = Context()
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

            ctx.fiber.on("update", listener)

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
        await rejects(second, UpdateSupersededError)
        await asyncio.gather(first, third)
        await fiber

        assert applied == [0, 1, 3]
        assert fiber.config == {"value": 3}
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_can_load_a_newer_input_without_waiting_for_the_original_validator(self):
        root = Context()
        errors = capture_errors(root)
        first = Deferred()
        applied: list[int] = []

        async def validate(value):
            if value == 0:
                await first.promise
            return {"value": value}

        fiber = root.use(
            SimpleNamespace(
                Config=schema(validate), apply=lambda ctx, value: applied.append(value)
            ),
            0,
        )
        assert fiber.state == FiberState.VALIDATING
        loading = fiber.then()
        await fiber.update(1)
        await loading
        first.reject(RuntimeError("obsolete"))
        await fiber.dispose()
        assert applied == [1]
        assert errors == []

    async def test_does_not_supersede_the_load_in_flight_with_a_later_config(self):
        root = Context()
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
        await rejects(first, UpdateSupersededError)
        await asyncio.gather(second, fiber)

        # the load runs to the end with its own config, and the update chain that
        # follows it restarts the execution on the latest one
        assert applied == [1, 3]
        assert fiber.config == {"value": 3}
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_waits_for_the_winning_proposal_but_not_a_superseded_validator(self):
        root = Context()
        first = Deferred()
        last = Deferred()
        commits: list[int] = []
        applied: list[int] = []
        calls: list = []

        async def validate(value):
            calls.append(value)
            if value == 1:
                await first.promise
            if value == 3:
                await last.promise
            return {"value": value}

        def commit(fiber, raw):
            commits.append(raw)

        fiber = root._components.use(
            SimpleNamespace(
                Config=schema(validate), apply=lambda ctx, value: applied.append(value)
            ),
            0,
            FiberOptions(commit=commit),
        )
        await fiber
        a = fiber.update(1)
        b = fiber.update(2)
        c = fiber.update(3)
        assert calls == [0, 1, 2, 3]
        settled = mock()
        waiter = fiber.then(settled)
        await set_immediate()
        assert fiber.state == FiberState.UPDATING
        assert settled.call_count == 0
        assert commits == []
        last.resolve()
        await c
        await rejects(a, UpdateSupersededError)
        await rejects(b, UpdateSupersededError)
        await waiter
        assert settled.call_count == 1
        first.resolve()
        assert fiber.state == FiberState.ACTIVE
        assert commits == [3]
        assert applied == [0, 3]
        assert calls == [0, 1, 2, 3]

    async def test_falls_back_to_the_latest_valid_result_when_a_later_validator_rejects(self):
        root = Context()
        gate = Deferred()
        calls: list = []
        seen: list = []

        async def validate(value):
            calls.append(value)
            if value == 2:
                await gate.promise
            return {"value": None if value == 1 else value}

        fiber = root.use(
            SimpleNamespace(Config=schema(validate), apply=lambda ctx, value: seen.append(value)),
            0,
        )
        await fiber
        valid = fiber.update(1)
        invalid = fiber.update(2)
        waiter = eager(fiber.settle())
        assert fiber.config == 0
        # JS: `gate.reject(undefined)`, which Python cannot raise: the same rejection with an
        # exception standing in for `undefined`
        reason = RuntimeError("rejected")
        gate.reject(reason)
        with pytest.raises(RuntimeError) as info:
            await invalid
        assert info.value is reason
        await valid
        assert (await waiter)["state"] == FiberState.ACTIVE
        assert fiber.config == 1
        assert seen == [0, None]
        assert calls == [0, 1, 2]

    async def test_coalesces_updates_during_unloading(self):
        root = Context()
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

    async def test_restarts_with_the_accepted_value_if_the_pending_proposal_fails(self):
        root = Context()
        gate = Deferred()
        unloading = Deferred()
        seen: list[int] = []
        validations = 0

        async def validate(value):
            nonlocal validations
            if value == 2:
                await gate.promise
                return None
            if validations:
                raise RuntimeError("validated twice")
            validations += 1
            return {"value": 10}

        def apply(ctx, value: int):
            seen.append(value)
            return lambda: unloading.resolve()

        fiber = root.use(SimpleNamespace(Config=schema(validate), apply=apply), 1)
        await fiber
        update = fiber.update(2)
        assert fiber.state == FiberState.UPDATING
        fiber.restart()
        assert fiber.state == FiberState.UNLOADING
        await asyncio.gather(unloading.promise, fiber.inertia)
        assert fiber.state == FiberState.VALIDATING
        gate.reject(RuntimeError("invalid"))
        with pytest.raises(RuntimeError, match="invalid"):
            await update
        await fiber
        assert seen == [10, 10]
        assert validations == 1

    @pytest.mark.parametrize("mode", ["restart", "config ABA"])
    async def test_honors_mode_while_loading_even_when_config_is_unchanged(self, mode):
        root = Context()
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
            queued = [
                rejects(fiber.update({"value": 2}), UpdateSupersededError),
                fiber.update(original),
            ]
        release.resolve()
        await asyncio.gather(*queued)
        await fiber

        assert applied == [1, 1]
        assert fiber.config is original
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_cleans_up_a_superseded_failure_without_failing_the_latest_execution(self):
        root = Context()
        errors = capture_errors(root)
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
        assert [str(e.error) for e in errors] == ["superseded load"]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()
        assert disposed == [1, 1]

    async def test_waits_for_dependencies_and_loads_only_the_latest_config(self):
        root = Context()
        applied: list[int] = []

        def apply(ctx: Context, config: dict) -> None:
            assert ctx.foo == "available"
            applied.append(config["value"])

        fiber = root.use(SimpleNamespace(inject=["foo"], apply=apply), {"value": 0})

        first = fiber.update({"value": 1})
        await fiber.update({"value": 2})
        await rejects(first, UpdateSupersededError)
        assert fiber.state == FiberState.PENDING
        assert applied == []
        root.provide("foo", "available")
        await fiber

        assert applied == [2]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_keeps_the_instance_when_a_listener_accepts_an_update_during_loading(self):
        root = Context()
        started = Deferred()
        release = Deferred()
        applied: list[int] = []
        received: list[int] = []

        async def apply(ctx, config: dict) -> None:
            applied.append(config["value"])
            ctx.fiber.on("update", lambda fiber, config: received.append(config["value"]))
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

    async def test_rejects_an_invalid_config_without_disturbing_the_running_update(self):
        root = Context()

        def validate(value):
            return (
                {"value": value} if (value or {}).get("ok") else {"issues": [{"message": "not ok"}]}
            )

        started = Deferred()
        release = Deferred()
        received: list[bool] = []

        def component(ctx: Context) -> None:
            async def listener(fiber, config: dict) -> None:
                received.append(config["ok"])
                if len(received) == 1:
                    started.resolve()
                    await release.promise

            ctx.fiber.on("update", listener)

        fiber = root.use(SimpleNamespace(Config=schema(validate), apply=component), {"ok": True})
        await fiber

        updating = fiber.update({"ok": True})
        await started.promise
        # the invalid config is rejected when validated without disturbing the running update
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


class TestFiberUpdateFailuresAndRecovery:
    async def test_keeps_the_initial_failure_separate_from_rejected_proposals_and_only_retries_a_new_input(  # noqa: E501
        self,
    ):
        root = Context()
        failure = RuntimeError("initial")
        proposal = Deferred()
        errors = capture_errors(root)
        gate = Deferred()
        calls: list = []

        async def validate(value):
            calls.append(value)
            if value == 0:
                await gate.promise
                raise failure
            if value == 1:
                await proposal.promise
            if value != 3:
                return {"issues": [{"message": "bad update"}]}
            return {"value": value}

        fiber = root.use(
            SimpleNamespace(inject=["foo"], Config=schema(validate), apply=lambda ctx, value: None),
            0,
        )
        pending = fiber.update(1)
        assert await fiber.settle() == {"state": FiberState.PENDING, "missing": ["foo"]}
        gate.resolve()
        await set_immediate()
        # The failure is visible even before another update triggers a lifecycle decision.
        assert await fiber.settle() == {"state": FiberState.FAILED, "reason": failure}
        later = fiber.update(2)
        assert fiber.snapshot == {"state": FiberState.FAILED, "reason": failure}
        await rejects(later, ValidationError)
        proposal.resolve()
        await rejects(pending, ValidationError)
        root.provide("foo", 1)
        with pytest.raises(RuntimeError) as info:
            await fiber
        assert info.value is failure
        fiber.restart()
        with pytest.raises(RuntimeError) as info:
            await fiber
        assert info.value is failure
        await fiber.update(3)
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert calls == [0, 1, 2, 3]
        assert len(errors) == 1

    async def test_reports_the_failure_of_a_load_started_by_an_update_to_an_awaiting_caller(self):
        root = Context()
        applied: list[int] = []

        def component(ctx, config: dict) -> None:
            applied.append(config["value"])
            if config["value"] == 2:
                raise RuntimeError("latest load failed")

        fiber = root.use(component, {"value": 0})
        await fiber

        # the update chain succeeds; the load it schedules reports its own failure
        await fiber.update({"value": 2})
        with pytest.raises(RuntimeError, match="latest load failed"):
            await fiber

        assert applied == [0, 2]
        assert fiber.state == FiberState.FAILED
        await root.fiber.dispose()

    async def test_reports_a_failed_reload_even_when_the_caller_awaits_neither_the_update_nor_the_fiber(  # noqa: E501
        self,
    ):
        root = Context()
        errors = capture_errors(root)

        def component(ctx, config: dict) -> None:
            if config["fail"]:
                raise RuntimeError("reload failed")

        fiber = root.use(component, {"fail": False})
        await fiber
        fiber.update({"fail": True})
        await set_immediate()
        assert fiber.state == FiberState.FAILED
        assert [str(e.error) for e in errors] == ["reload failed"]
        await root.fiber.dispose()

    async def test_waits_for_recovery_and_publishes_its_service_only_when_the_retry_finishes(
        self,
    ):
        root = Context()
        entered = Deferred()
        release = Deferred()
        runs = 0
        root.provide("dep", {})

        async def component(ctx) -> None:
            nonlocal runs
            first = runs == 0
            runs += 1
            if first:
                raise RuntimeError("initial failure")
            ctx.provide("foo", SimpleNamespace(value=1))
            entered.resolve()
            await release.promise

        fiber = root.inject(["dep"], component)
        await fiber.settle()
        assert fiber.state == FiberState.FAILED

        await fiber.update(None)
        settled = mock()
        task = fiber.then(settled)
        await entered.promise
        await set_immediate()
        assert settled.call_count == 0
        # the retry is a load, so the fiber is not available yet
        assert fiber.state == FiberState.LOADING
        assert root.get("foo") is None

        release.resolve()
        await task
        assert fiber.state == FiberState.ACTIVE
        assert root.get("foo") == SimpleNamespace(value=1)
        await root.fiber.dispose()

    async def test_reports_the_new_failure_when_an_update_retries_a_failed_fiber(self):
        root = Context()

        def component(ctx, config: dict) -> None:
            raise RuntimeError(config["message"])

        fiber = root.use(component, {"message": "initial failure"})
        with pytest.raises(RuntimeError, match="initial failure"):
            await fiber

        await fiber.update({"message": "retry failure"})
        with pytest.raises(RuntimeError, match="retry failure"):
            await fiber
        assert fiber.state == FiberState.FAILED
        await root.fiber.dispose()


class TestFiberUpdateListenerErrors:
    @pytest.mark.parametrize(
        "mode", ["before next", "after next", "after an accepting downstream handler"]
    )
    async def test_keeps_the_update_of_a_handler_that_fails_mode(self, mode):
        root = Context()
        errors = capture_errors(root)
        applied: list[int] = []
        commit = mock()

        def component(ctx: Context, config: dict) -> None:
            applied.append(config["value"])

            async def handler(fiber, config, next) -> None:
                if mode != "before next":
                    next()
                    # JS: `await next()`
                    await asyncio.sleep(0)
                raise RuntimeError("handler failed")

            ctx.fiber.on("update", handler)
            if mode == "after an accepting downstream handler":
                ctx.fiber.on("update", lambda fiber, config, next: None)

        fiber = root._components.use(component, {"value": 0}, FiberOptions(commit=commit))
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
        assert [str(e.error) for e in errors] == ["handler failed"]
        await root.fiber.dispose()

    async def test_survives_a_service_listener_that_throws_when_a_load_hands_over_to_an_update(
        self,
    ):
        root = Context()
        errors = capture_errors(root)
        release = Deferred()

        async def component(ctx) -> None:
            ctx.provide("foo", SimpleNamespace(value=1))
            await release.promise

        fiber = root.use(component)
        updating = fiber.update({})

        def listener(this, name: str) -> None:
            # JS: the dispatch carries a `thisArg`, which is the first argument here
            if name == "foo":
                raise RuntimeError("service listener boom")

        root._services.on("service", listener, EventOptions(global_=True))

        release.resolve()
        await updating
        await fiber

        assert fiber.state == FiberState.ACTIVE
        # the listener fails on every notification of the restart, and nothing else is reported
        assert {str(error) for e in errors for error in e.error.exceptions} == {
            "service listener boom"
        }
        await root.fiber.dispose()

    async def test_survives_a_status_listener_that_throws(self):
        root = Context()
        errors = capture_errors(root)

        def component(ctx) -> None:
            ctx.fiber.on("update", lambda fiber, config, next: None)

        fiber = root.use(component)
        await fiber

        def listener(fiber) -> None:
            if fiber.state == FiberState.UPDATING:
                raise RuntimeError("listener boom")

        root._components.on("status", listener)

        await fiber.update({})
        await fiber

        assert fiber.state == FiberState.ACTIVE
        assert [str(error) for e in errors for error in e.error.exceptions] == ["listener boom"]
        await root.fiber.dispose()


class TestFiberUpdatesAndDisposal:
    async def test_waits_for_the_running_update_before_dispose_resolves(self):
        root = Context()
        started = Deferred()
        release = Deferred()
        disposed = mock()

        def component(ctx):
            async def listener() -> None:
                started.resolve()
                await release.promise

            ctx.fiber.on("update", listener)
            return disposed

        fiber = root.use(component)
        await fiber

        updating = fiber.update({"value": 1})
        await started.promise
        disposing = fiber.dispose()
        state = {"done": False}

        async def flag() -> None:
            await disposing
            state["done"] = True

        marker = eager(flag())
        await sleep(10)
        # the update chain is part of inertia, so disposal waits for it
        assert state["done"] is False

        release.resolve()
        await asyncio.gather(updating, disposing, marker)
        assert fiber.state == FiberState.DISPOSED
        # the execution is cleaned up only after the chain returned
        assert disposed.call_count == 1
        await root.fiber.dispose()

    async def test_does_not_load_a_queued_config_after_disposal(self):
        root = Context()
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
        await rejects(updating, FiberError)
        await rejects_code(updating, FiberError.Code.DISPOSED)
        release.resolve()
        await disposing

        assert applied == [1]
        assert disposed.call_count == 1
        assert fiber.state == FiberState.DISPOSED
        await root.fiber.dispose()

    @pytest.mark.parametrize("active", [False, True])
    async def test_disposes_without_waiting_for_stalled_validations(self, active):
        root = Context()
        gate = Deferred()

        async def validate(value):
            if (not active) or value == 1:
                await gate.promise
            return {"value": value}

        fiber = root.use(SimpleNamespace(Config=schema(validate), apply=lambda ctx, value: None), 0)
        if active:
            await fiber
        update = fiber.update(1)
        assert fiber.state == (FiberState.UPDATING if active else FiberState.VALIDATING)
        waiter = eager(fiber.settle())
        disposing = fiber.dispose()
        assert fiber.state == (FiberState.UNLOADING if active else FiberState.DISPOSED)
        await disposing
        assert await waiter == {"state": FiberState.DISPOSED}
        await rejects(update, FiberError)
        await rejects_code(update, FiberError.Code.DISPOSED)
        assert fiber.state == FiberState.DISPOSED
        assert fiber.config == 0

    async def test_rejects_an_update_on_a_disposed_fiber(self):
        root = Context()
        applied: list[int] = []

        def component(ctx, config: dict) -> None:
            applied.append(config["value"])

        fiber = root.use(component, {"value": 0})
        await fiber
        await fiber.dispose()

        update = fiber.update({"value": 1})
        await rejects(update, FiberError)
        await rejects_code(update, FiberError.Code.DISPOSED)
        assert fiber.config == {"value": 0}
        assert applied == [0]
        assert fiber.state == FiberState.DISPOSED
        await root.fiber.dispose()


class TestFiberUpdateValidationAndCommit:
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

    async def test_loads_the_applied_config_when_an_update_pending_during_unloading_fails_validation(  # noqa: E501
        self,
    ):
        root = Context()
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

        fiber = root._components.use(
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

    async def test_reloads_a_failed_fiber_only_with_an_update_that_passes_validation(self):
        root = Context()
        failure = RuntimeError("initial failure")
        applied: list[int] = []
        commit = mock()

        def component(ctx, config: dict) -> None:
            applied.append(config["value"])
            if config["value"] == 0:
                raise failure

        fiber = root._components.use(
            SimpleNamespace(Config=self.Config, apply=component),
            {"value": 0},
            FiberOptions(commit=commit),
        )
        with pytest.raises(RuntimeError) as info:
            await fiber
        assert info.value is failure

        first = fiber.update({"value": -1})
        last = fiber.update({"value": -2})
        assert fiber.state == FiberState.VALIDATING
        waiter = eager(fiber.settle())
        with pytest.raises(ValidationError, match="negative value"):
            await first
        with pytest.raises(ValidationError, match="negative value"):
            await last
        assert await waiter == {"state": FiberState.FAILED, "reason": failure}
        assert fiber.state == FiberState.FAILED
        assert fiber.config == {"value": 0}
        with pytest.raises(RuntimeError) as info:
            await fiber
        assert info.value is failure

        await fiber.update({"value": 1})
        assert committed(commit) == [{"value": 1}]
        await fiber
        assert applied == [0, 1]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_rejects_an_update_that_fails_validation_on_an_active_fiber(self):
        root = Context()
        received: list[int] = []
        commit = mock()

        def component(ctx: Context) -> None:
            ctx.fiber.on("update", lambda fiber, config: received.append(config["value"]))

        fiber = root._components.use(
            SimpleNamespace(Config=self.Config, apply=component),
            {"value": 0},
            FiberOptions(commit=commit),
        )
        await fiber
        states: list[FiberState] = []

        def listener(target) -> None:
            if target is fiber:
                states.append(target.state)

        root._components.on("status", listener)

        with pytest.raises(ValidationError, match="negative value"):
            await fiber.update({"value": -1})
        assert states == [FiberState.UPDATING, FiberState.ACTIVE]
        states.clear()
        assert received == []
        assert commit.call_count == 0
        assert fiber.config == {"value": 0}
        assert fiber.state == FiberState.ACTIVE

        # Validation and application share one UPDATING transition.
        await fiber.update({"value": 1})
        await fiber
        assert received == [1]
        assert states == [FiberState.UPDATING, FiberState.ACTIVE]
        await root.fiber.dispose()

    async def test_falls_back_to_an_earlier_update_when_the_later_ones_fail_validation(self):
        root = Context()
        started = Deferred()
        release = Deferred()
        received: list[int] = []
        commit = mock()

        def component(ctx: Context) -> None:
            async def listener(fiber, config: dict) -> None:
                received.append(config["value"])
                if config["value"] != 1:
                    return
                started.resolve()
                await release.promise

            ctx.fiber.on("update", listener)

        fiber = root._components.use(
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
        await rejects(updates[0], UpdateSupersededError)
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

    async def test_applies_and_commits_an_update_on_a_pending_fiber(self):
        root = Context()
        applied: list[int] = []
        commit = mock()

        def component(ctx, config: dict) -> None:
            applied.append(config["value"])

        fiber = root._components.use(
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
    async def test_keeps_the_update_when_the_commit_mode(self, mode):
        root = Context()
        errors = capture_errors(root)

        def throwing(fiber, raw) -> None:
            raise RuntimeError("commit failed")

        async def rejecting(fiber, raw) -> None:
            raise RuntimeError("commit failed")

        commit = throwing if mode == "throws" else rejecting

        def component(ctx: Context) -> None:
            ctx.fiber.on("update", lambda fiber, config, next: None)

        fiber = root._components.use(component, {"value": 0}, FiberOptions(commit=commit))
        await fiber

        await fiber.update({"value": 1})
        await fiber
        assert fiber.config == {"value": 1}
        assert fiber.state == FiberState.ACTIVE
        assert [str(e.error) for e in errors] == ["commit failed"]
        await root.fiber.dispose()
