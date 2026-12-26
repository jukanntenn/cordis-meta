"""Port of ``packages/core/tests/fiber.spec.ts``."""

from __future__ import annotations

import asyncio
from collections.abc import Generator
from types import SimpleNamespace
from typing import Any

import pytest

from cordis import Context, FiberError, FiberOptions, FiberState, Service, UpdateSupersededError

from .utils import Deferred, capture_errors, eager, mock, set_immediate, sleep


def boom(ctx, config):
    raise RuntimeError("boom")


class Unprintable(Exception):
    def __str__(self) -> str:
        raise RuntimeError("no text")


# JS: `undefined, null, 0, '', 'plain', { code: 1 }, Symbol('thrown')`. Any value may be thrown,
# and the fiber fails on each of them. Python only raises exception instances, so these differ in
# kind instead: not an `Exception`, bare, with an argument, with an errno, and one without a text.
thrown = [
    pytest.param(BaseException("base"), id="BaseException"),
    pytest.param(Exception(), id="Exception"),
    pytest.param(ValueError("plain"), id="ValueError"),
    pytest.param(OSError(1, "with code"), id="OSError"),
    pytest.param(Unprintable(), id="Unprintable"),
]


def unreachable() -> None:
    pytest.fail("unreachable")


class Foo:
    def __init__(self, ctx, config: dict) -> None:
        self.ctx = ctx
        self.config = config


class TestFiberErrors:
    def test_distinguishes_lifecycle_and_update_errors(self):
        lifecycle = FiberError(FiberError.Code.DISPOSED)
        superseded = UpdateSupersededError()
        assert FiberError.is_(lifecycle) is True
        assert FiberError.is_(superseded) is False
        assert UpdateSupersededError.is_(superseded) is True
        assert UpdateSupersededError.is_(lifecycle) is False


class TestFiberFailures:
    async def test_reverts_effects_registered_before_a_component_throws(self, root):
        dispose = mock()
        errors = capture_errors(root)

        def apply(ctx: Context, config) -> None:
            ctx.effect(lambda: dispose)
            if not (config or {}).get("foo"):
                raise RuntimeError("component error")

        fiber1 = root.use(apply)
        fiber2 = root.use(apply, {"foo": True})
        await sleep()
        assert fiber1.state == FiberState.FAILED
        assert fiber2.state == FiberState.ACTIVE
        assert [str(e.error) for e in errors] == ["component error"]

        assert dispose.call_count == 1

    @pytest.mark.parametrize("value", thrown)
    async def test_fails_with_the_value_thrown_by_a_component(self, root, value):
        errors = capture_errors(root)

        def component(ctx):
            raise value

        fiber = root.plugin(component)
        error = await fiber.then(unreachable, lambda reason: reason)

        assert error is value
        assert fiber.state == FiberState.FAILED
        assert len(errors) == 1
        assert isinstance(errors[0].error, BaseException)

    @pytest.mark.parametrize("value", thrown)
    async def test_fails_with_the_value_thrown_by_an_update_listener(self, root, value):
        errors = capture_errors(root)

        def listener() -> None:
            raise value

        fiber = root.plugin(lambda ctx: ctx.fiber.on("update", listener))
        await fiber
        await fiber.update({})
        error = await fiber.then(unreachable, lambda reason: reason)

        assert error is value
        assert fiber.state == FiberState.FAILED
        assert len(errors) == 1
        assert isinstance(errors[0].error, BaseException)


class TestFiberDispose:
    async def test_reports_a_cleanup_error_without_rejecting_disposal(self, root):
        errors = capture_errors(root)

        def disposing():
            raise RuntimeError("test")

        dispose = mock(disposing)

        def component(ctx: Context):
            return dispose

        fiber = root.use(component)
        await fiber
        assert dispose.call_count == 0
        assert await fiber.dispose() is None
        await sleep()
        assert dispose.call_count == 1
        assert [str(e.error) for e in errors] == ["test"]

    @pytest.mark.parametrize("mode", ["sync", "async"])
    async def test_completes_the_unload_when_the_dispose_option_fails(self, root, mode):
        errors = capture_errors(root)

        def dispose(fiber) -> Any:
            if mode == "sync":
                raise RuntimeError("dispose")
            failed = Deferred()
            failed.reject(RuntimeError("dispose"))
            return failed.promise

        fiber = root._components.use(lambda ctx: None, {}, FiberOptions(dispose=dispose))
        await fiber
        assert await fiber.dispose() is None
        await sleep()
        assert fiber.state == FiberState.DISPOSED
        assert [str(e.error) for e in errors] == ["dispose"]

    async def test_settles_a_pending_fiber_to_disposed_on_dispose(self, root):
        fiber = root.inject(["never-provided"], lambda ctx: None)
        transitions: list[tuple[FiberState, FiberState]] = []

        def listener(current, old_state) -> None:
            if current is fiber:
                transitions.append((old_state, current.state))

        off = root._components.on("status", listener)

        try:
            assert fiber.state == FiberState.PENDING

            await fiber.dispose()

            assert fiber.inertia is None
            assert fiber.state == FiberState.DISPOSED
            assert transitions == [(FiberState.PENDING, FiberState.DISPOSED)]
        finally:
            off()

    async def test_settles_a_failed_fiber_to_disposed_on_dispose(self, root):
        fiber = root.use(boom)
        transitions: list[tuple[FiberState, FiberState]] = []

        with pytest.raises(RuntimeError, match="boom"):
            await fiber
        assert fiber.state == FiberState.FAILED

        def listener(current, old_state) -> None:
            if current is fiber:
                transitions.append((old_state, current.state))

        off = root._components.on("status", listener)

        try:
            await fiber.dispose()

            assert fiber.inertia is None
            assert fiber.state == FiberState.DISPOSED
            assert transitions == [(FiberState.FAILED, FiberState.DISPOSED)]
        finally:
            off()

    async def test_settles_a_fiber_disposed_while_its_failure_unloads(self, root):
        release = Deferred()

        async def component(ctx) -> None:
            ctx.effect(lambda: lambda: release.promise)
            raise RuntimeError("boom")

        fiber = root.use(component)
        await sleep()
        assert fiber.state == FiberState.UNLOADING

        # waits for the unload that the failure started
        settled = eager(fiber.settle())
        disposed = fiber.dispose()
        release.resolve()
        await disposed
        assert fiber.state == FiberState.DISPOSED
        assert await settled == {"state": FiberState.DISPOSED}

    async def test_keeps_the_active_dispose_sequence_stable(self, root):
        fiber = root.use(lambda ctx: None)
        await fiber

        transitions: list[tuple[FiberState, FiberState]] = []

        def listener(current, old_state) -> None:
            if current is fiber:
                transitions.append((old_state, current.state))

        off = root._components.on("status", listener)

        try:
            await fiber.dispose()

            assert fiber.inertia is None
            assert fiber.state == FiberState.DISPOSED
            assert transitions == [
                (FiberState.ACTIVE, FiberState.UNLOADING),
                (FiberState.UNLOADING, FiberState.DISPOSED),
            ]
        finally:
            off()


class TestFiberRestart:
    async def test_reloads_an_active_fiber(self, root):
        callback = mock()
        fiber = root.use(callback)

        await fiber
        fiber.restart()
        await fiber

        assert callback.call_count == 2
        assert fiber.state == FiberState.ACTIVE

    async def test_stops_advancing_an_outdated_async_generator_and_collects_its_final_yield(
        self, root
    ):
        started = Deferred()
        release = Deferred()
        events: list[str] = []
        runs = 0

        async def component(ctx, config):
            nonlocal runs
            runs += 1
            events.append(f"load {runs}")
            if runs > 1:
                return
            started.resolve()
            await release.promise
            yield lambda: events.append("dispose 1")
            events.append("outdated continuation")

        fiber = root.use(component, {"value": 1})

        await started.promise
        fiber.restart()
        settled = fiber.then()
        release.resolve()
        await settled

        assert events == ["load 1", "dispose 1", "load 2"]
        assert fiber.state == FiberState.ACTIVE
        await root.fiber.dispose()

    async def test_throws_disposed_when_restarting_a_disposed_fiber(self, root):
        fiber = root.use(lambda ctx: None)
        await fiber
        await fiber.dispose()

        with pytest.raises(FiberError) as info:
            fiber.restart()
        assert info.value.code == FiberError.Code.DISPOSED

    async def test_restarts_a_failed_fiber_when_dependencies_are_satisfied(self, root):
        should_fail = True

        def impl(ctx, config) -> None:
            if should_fail:
                raise RuntimeError("boom")

        callback = mock(impl)
        fiber = root.use(callback)
        with pytest.raises(RuntimeError, match="boom"):
            await fiber
        assert fiber.state == FiberState.FAILED

        should_fail = False
        fiber.restart()
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert callback.call_count == 2

    async def test_moves_a_failed_fiber_to_pending_on_restart_when_dependencies_are_missing(
        self, root
    ):
        should_fail = True

        def impl(ctx, config) -> None:
            if should_fail:
                raise RuntimeError("boom")

        callback = mock(impl)
        withdraw = root.provide("dep", 1)
        fiber = root.inject(["dep"], callback)
        with pytest.raises(RuntimeError, match="boom"):
            await fiber
        assert fiber.state == FiberState.FAILED

        await withdraw()
        should_fail = False
        fiber.restart()
        assert fiber.state == FiberState.PENDING
        assert callback.call_count == 1

        root.provide("dep", 2)
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert callback.call_count == 2

    async def test_restarts_a_fiber_unloading_after_failure(self, root):
        release = Deferred()
        should_fail = True

        async def impl(ctx: Context) -> None:
            if not should_fail:
                return
            ctx.effect(lambda: lambda: release.promise)
            raise RuntimeError("boom")

        callback = mock(impl)
        fiber = root.use(callback)
        await sleep()
        assert fiber.state == FiberState.UNLOADING

        should_fail = False
        fiber.restart()
        release.resolve()
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert callback.call_count == 2


class TestFiberLifecycleStates:
    async def test_reports_is_live_and_is_ready_across_lifecycle_states_and_disposal_during_updating(  # noqa: E501
        self,
    ):
        root = Context()
        load_gate = Deferred()
        update_started = Deferred()
        update_gate = Deferred()
        unload_gate = Deferred()

        pending = root.inject(["never-provided"], lambda ctx: None)
        assert pending.state == FiberState.PENDING
        assert pending.is_live is False
        assert pending.is_ready is False

        async def component(ctx: Context):
            ctx.provide("svc", SimpleNamespace(value=1))

            async def listener() -> None:
                update_started.resolve()
                await update_gate.promise

            ctx.fiber.on("update", listener)
            await load_gate.promise
            return lambda: unload_gate.promise

        fiber = root.use(component)
        assert fiber.snapshot == {"state": FiberState.VALIDATING, "inertia": fiber.inertia}
        assert fiber.is_live is False
        assert fiber.is_ready is False
        await fiber.inertia
        assert fiber.state == FiberState.LOADING
        assert fiber.is_live is True
        assert fiber.is_ready is False

        load_gate.resolve()
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert fiber.is_live is True
        assert fiber.is_ready is True

        consumer_disposed = mock()
        consumer = root.inject(["svc", "other"], lambda ctx: consumer_disposed)
        assert consumer.state == FiberState.PENDING

        updating = fiber.update({})
        validation = fiber.inertia
        assert fiber.state is FiberState.UPDATING
        assert fiber.is_live is True
        assert fiber.is_ready is True
        assert root.get("svc") == SimpleNamespace(value=1)
        await update_started.promise
        assert fiber.inertia is not validation
        assert fiber.state == FiberState.UPDATING
        assert fiber.is_live is True
        assert fiber.is_ready is True
        assert root.get("svc") == SimpleNamespace(value=1)

        assert fiber.is_disposed is False
        disposing = fiber.dispose()
        assert fiber not in fiber.runtime.fibers
        assert fiber.state == FiberState.UPDATING
        assert fiber.is_disposed is True
        assert fiber.is_live is True
        assert fiber.is_ready is True
        assert root.get("svc") == SimpleNamespace(value=1)

        root.provide("other", 1)
        await consumer
        assert consumer.state == FiberState.ACTIVE

        update_gate.resolve()
        await updating
        await sleep()
        assert fiber.state == FiberState.UNLOADING
        assert fiber.is_live is False
        assert fiber.is_ready is False
        assert root.get("svc") is None
        assert root.inject(["svc"], lambda ctx: None).state == FiberState.PENDING

        unload_gate.resolve()
        await disposing
        assert fiber.state == FiberState.DISPOSED
        assert fiber.is_disposed is True
        assert fiber.is_live is False
        assert fiber.is_ready is False
        assert consumer_disposed.call_count == 1
        assert consumer.state == FiberState.PENDING
        await root.fiber.dispose()

    async def test_rejects_effect_registration_outside_live_states_without_side_effects(self, root):
        def expect_not_live(ctx: Context) -> None:
            child = mock()
            fiber_events = mock()
            off = root._components.on("fiber", fiber_events)
            try:
                with pytest.raises(FiberError) as info:
                    ctx.fiber.assert_live()
                assert info.value.code == FiberError.Code.NOT_LIVE
                with pytest.raises(FiberError) as info:
                    ctx.effect(lambda: lambda: None)
                assert info.value.code == FiberError.Code.NOT_LIVE
                with pytest.raises(FiberError) as info:
                    ctx.use(child)
                assert info.value.code == FiberError.Code.NOT_LIVE
                assert root._components.has(child) is False
                assert fiber_events.call_count == 0
            finally:
                off()

        # PENDING
        pending = root.inject(["never-provided"], lambda ctx: None)
        assert pending.state == FiberState.PENDING
        expect_not_live(pending.ctx)

        # FAILED
        failed = root.use(boom)
        with pytest.raises(RuntimeError, match="boom"):
            await failed
        assert failed.state == FiberState.FAILED
        expect_not_live(failed.ctx)

        # UNLOADING during restart
        unload_gate = Deferred()
        reloading = root.use(lambda ctx: lambda: unload_gate.promise)
        await reloading
        id = reloading.id
        reloading.restart()
        assert reloading in reloading.runtime.fibers
        assert reloading.state == FiberState.UNLOADING
        expect_not_live(reloading.ctx)
        unload_gate.resolve()
        await reloading
        assert reloading.state == FiberState.ACTIVE
        assert reloading.id == id

        # VALIDATING and DISPOSED
        validating = root.use(lambda ctx: None)
        expect_not_live(validating.ctx)
        await validating.dispose()
        expect_not_live(validating.ctx)
        await root.fiber.dispose()

    async def test_accepts_effects_and_tasks_after_disposal_starts_during_loading(self, root):
        load_gate = Deferred()

        async def component():
            await load_gate.promise

        fiber = root.use(component)
        await fiber.inertia
        id, signal = fiber.id, fiber.signal
        disposing = fiber.dispose()
        assert fiber not in fiber.runtime.fibers
        assert fiber.id == id
        assert fiber.state == FiberState.LOADING
        assert fiber.is_disposed is True
        assert fiber.is_live is True
        assert fiber.signal is signal
        assert signal.aborted is False

        timeline: list[str] = []
        fiber.effect(lambda: lambda: timeline.append("revert"))
        task_gate = Deferred()

        async def task() -> None:
            await task_gate.promise
            timeline.append("task")

        fiber.task(task)
        load_gate.resolve()
        await sleep()
        assert signal.aborted is True
        assert timeline == []
        task_gate.resolve()
        await disposing
        assert timeline == ["task", "revert"]
        assert fiber.state == FiberState.DISPOSED
        await root.fiber.dispose()


class TestFiberRegistration:
    async def test_emits_registry_fiber_events_after_registry_membership_changes_and_before_status_transitions(  # noqa: E501
        self, root
    ):
        events: list[tuple] = []

        def component(ctx: Context) -> None:
            return None

        def on_fiber(fiber) -> None:
            if fiber.runtime is None or fiber.runtime.callback is not component:
                return
            in_registry = root._components.has(component)
            in_fibers = fiber in fiber.runtime.fibers
            events.append(("fiber", in_registry, in_fibers, fiber.state))

        def on_status(fiber, old_state) -> None:
            if fiber.runtime is None or fiber.runtime.callback is not component:
                return
            events.append(("status", old_state, fiber.state))

        root._components.on("fiber", on_fiber)
        root._components.on("status", on_status)

        fiber = root.use(component)
        await fiber
        await fiber.dispose()

        assert events == [
            ("fiber", True, True, FiberState.PENDING),
            ("status", FiberState.PENDING, FiberState.VALIDATING),
            ("status", FiberState.VALIDATING, FiberState.LOADING),
            ("status", FiberState.LOADING, FiberState.ACTIVE),
            ("fiber", False, False, FiberState.ACTIVE),
            ("status", FiberState.ACTIVE, FiberState.UNLOADING),
            ("status", FiberState.UNLOADING, FiberState.DISPOSED),
        ]

    async def test_reports_errors_from_registry_fiber_listeners_without_interrupting_registration_or_disposal(  # noqa: E501
        self, root
    ):
        errors = capture_errors(root)
        disposed = mock()

        def component(ctx: Context):
            return disposed

        def on_fiber(fiber) -> None:
            if fiber.runtime is None or fiber.runtime.callback is not component:
                return
            raise RuntimeError("add boom" if fiber in fiber.runtime.fibers else "remove boom")

        root._components.on("fiber", on_fiber)

        fiber = root.use(component)
        await fiber
        assert fiber.state == FiberState.ACTIVE

        await fiber.dispose()
        assert fiber.state == FiberState.DISPOSED
        assert disposed.call_count == 1
        assert root._components.has(component) is False
        assert [str(error) for e in errors for error in e.error.exceptions] == [
            "add boom",
            "remove boom",
        ]


class TestAwaitFiber:
    async def test_resolves_to_the_instance_of_an_active_class_component(self, root):
        instance = await root.use(Foo, {"value": 1})
        assert isinstance(instance, Foo)
        assert instance.config == {"value": 1}

    async def test_resolves_to_undefined_for_a_function_component(self, root):
        assert await root.use(lambda ctx: None) is None
        assert await root.use(SimpleNamespace(apply=lambda ctx: None)) is None

    async def test_resolves_to_the_instance_of_the_current_execution(self, root):
        fiber = root.use(Foo, {"value": 1})
        first = await fiber
        fiber.restart()
        second = await fiber
        assert isinstance(second, Foo)
        assert second is not first

    async def test_rejects_with_the_missing_services_for_a_pending_fiber(self, root):
        class Consumer(Foo):
            inject = ["foo"]

        pending = root.use(Consumer, {"value": 1})
        assert await pending.settle() == {"state": FiberState.PENDING, "missing": ["foo"]}
        error = await pending.then(None, lambda reason: reason)
        assert FiberError.is_(error) is True
        assert error.code == FiberError.Code.PENDING
        assert error.missing == ["foo"]

    async def test_rejects_for_a_disposed_fiber(self, root):
        disposed = root.use(Foo, {"value": 1})
        await disposed
        await disposed.dispose()
        assert await disposed.settle() == {"state": FiberState.DISPOSED}
        with pytest.raises(FiberError) as info:
            await disposed
        assert info.value.code == FiberError.Code.DISPOSED


class Thenable:
    """A component whose instance is awaitable, and rejects when awaited (JS: a thenable)."""

    def __await__(self) -> Generator[Any, Any, None]:
        async def reject() -> None:
            raise RuntimeError("adopted")

        return reject().__await__()


class TestFiberThen:
    async def test_passes_the_instance_as_is_to_on_fulfilled(self, root):
        fiber = root.use(Thenable)
        snapshot = await fiber.settle()
        assert snapshot["state"] == FiberState.ACTIVE
        assert isinstance(snapshot["value"], Thenable)
        on_rejected = mock()
        instance = await fiber.then(lambda value: {"value": value}, on_rejected)
        assert isinstance(instance["value"], Thenable)
        assert on_rejected.call_count == 0

    async def test_adopts_the_instance_where_it_resolves_a_promise(self, root):
        fiber = root.use(Thenable)
        with pytest.raises(RuntimeError, match="adopted"):
            await fiber
        with pytest.raises(RuntimeError, match="adopted"):
            await fiber.then()
        assert fiber.state == FiberState.ACTIVE


class TestFiberServiceChanges:
    @pytest.mark.parametrize("phase", ["loading", "unloading"])
    async def test_reloads_after_cleanup_when_a_binding_is_replaced_during_phase(self, root, phase):
        withdraw = root.provide("foo", 1)
        loaded = Deferred()
        cleaned = Deferred()
        values: list[int] = []

        async def component(ctx: Context):
            values.append(ctx.foo)
            await loaded.promise
            return lambda: cleaned.promise

        fiber = root.inject(["foo"], component)
        await set_immediate()
        assert fiber.state == FiberState.LOADING
        disposal = withdraw()
        if phase == "loading":
            root.provide("foo", 2)
        assert fiber.state == FiberState.LOADING

        loaded.resolve()
        await set_immediate()
        assert fiber.state == FiberState.UNLOADING
        if phase == "unloading":
            root.provide("foo", 2)
        await set_immediate()
        assert fiber.state == FiberState.UNLOADING
        assert values == [1]

        cleaned.resolve()
        await disposal
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert values == [1, 2]

    async def test_finishes_the_same_load_when_a_held_service_recovers_before_commit(self, root):
        state = {"available": True}
        root.provide("foo", 1, lambda: state["available"])
        started = Deferred()
        gate = Deferred()
        steps: list[str] = []

        async def component(ctx):
            steps.append("start")
            started.resolve()
            await gate.promise
            yield lambda: None
            steps.append("finish")

        fiber = root.inject(["foo"], component)
        await started.promise
        state["available"] = False
        root._services.notify(["foo"])
        state["available"] = True
        root._services.notify(["foo"])
        gate.resolve()
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert steps == ["start", "finish"]

    async def test_finishes_the_iterator_before_unloading_when_a_service_stays_unavailable(
        self, root
    ):
        withdraw = root.provide("foo", 1)
        started = Deferred()
        gate = Deferred()
        steps: list[str] = []

        async def component(ctx):
            started.resolve()
            await gate.promise
            yield lambda: steps.append("cleanup")
            steps.append("finish")

        fiber = root.inject(["foo"], component)
        await started.promise
        disposal = withdraw()
        gate.resolve()
        await disposal
        await fiber.settle()
        assert fiber.state == FiberState.PENDING
        assert steps == ["finish", "cleanup"]

    async def test_returns_an_active_consumer_to_pending_when_its_provider_is_disposed(self, root):
        provider = root.use(lambda ctx: ctx.provide("foo", 1))
        await provider
        gate = Deferred()
        fiber = root.inject(["foo"], lambda ctx: lambda: gate.promise)
        await fiber
        assert fiber.state == FiberState.ACTIVE

        disposal = provider.dispose()
        await set_immediate()
        assert fiber.state == FiberState.UNLOADING
        gate.resolve()
        await disposal
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["foo"]}

    async def test_does_not_retry_a_failed_load_when_a_service_is_replaced(self, root):
        def fail(ctx, config) -> None:
            raise RuntimeError("boom")

        apply = mock(fail)
        dispose = root.provide("foo", 1)
        fiber = root.inject(["foo"], apply)
        await fiber.settle()
        assert fiber.state == FiberState.FAILED
        await dispose()
        root.provide("foo", 2)
        await fiber.settle()
        assert apply.call_count == 1
        assert fiber.state == FiberState.FAILED

    async def test_loads_the_latest_config_when_the_provider_reloads(self, root):
        applied: list[list] = []

        class Provider(Service):
            def __init__(self, ctx, config: dict) -> None:
                super().__init__(ctx, "provider")
                self.value = config["value"]

        def apply(ctx: Context, config: dict) -> None:
            applied.append([ctx.provider.value, config["mode"]])

        consumer_component = SimpleNamespace(inject=["provider"], apply=apply)
        provider = root.use(Provider, {"value": 1})
        consumer = root.use(consumer_component, {"mode": "old"})

        await provider
        await consumer

        await asyncio.gather(provider.update({"value": 2}), consumer.update({"mode": "new"}))
        await provider
        await consumer

        assert applied == [[1, "old"], [2, "new"]]
        assert consumer.state == FiberState.ACTIVE


class TestFiberSetInject:
    async def test_loads_a_pending_fiber_when_its_missing_requirement_is_removed(self, root):
        fiber = root.inject(["missing"], lambda ctx: None)
        assert fiber.state == FiberState.PENDING
        fiber.set_inject([])
        await fiber
        assert fiber.state == FiberState.ACTIVE

    async def test_releases_removed_services_without_reloading(self, root):
        provider = root.use(lambda ctx: ctx.provide("a", 1))
        await provider
        await root.use(lambda ctx: ctx.provide("b", 2))
        apply = mock()
        fiber = root.use(SimpleNamespace(inject=["a", "b"], apply=apply))
        await fiber
        ctx = fiber.ctx

        fiber.set_inject(["b"])
        assert ctx.b == 2
        with pytest.raises(AttributeError, match="without inject"):
            ctx.a
        await provider.dispose()
        await fiber
        assert apply.call_count == 1

    async def test_unloads_before_acquiring_an_available_service_from_its_own_child(self, root):
        async def component(ctx: Context) -> None:
            await ctx.use(lambda child: child.provide("b", 2))

        fiber = root.use(component)
        await fiber
        fiber.set_inject(["b"])
        await fiber.settle()
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["b"]}

    async def test_resumes_when_a_newly_declared_service_becomes_available(self, root):
        root.provide("a", {})
        apply = mock()
        fiber = root.use(SimpleNamespace(inject=["a"], apply=apply))
        await fiber

        fiber.set_inject(["a", "b"])
        await fiber.settle()
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["b"]}

        root.provide("b", {})
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert apply.call_count == 2

    async def test_re_resolves_the_services_of_all_names(self, root):
        state = {"available": True}
        root.provide("a", {}, lambda: state["available"])
        fiber = root.use(SimpleNamespace(inject=["a"], apply=lambda ctx: None))
        await fiber

        state["available"] = False
        fiber.set_inject({"a": {"foo": 1}})
        await fiber.settle()
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["a"]}

    @pytest.mark.parametrize("keep", [False, True])
    async def test_reloads_only_if_an_addition_survives_until_the_load_commits(self, root, keep):
        gate = Deferred()
        started = Deferred()
        loads = 0

        async def component():
            nonlocal loads
            loads += 1
            started.resolve()
            await gate.promise

        fiber = root.use(component)
        await started.promise
        fiber.set_inject(["b"])
        await root.use(lambda ctx: ctx.provide("b", 2))
        with pytest.raises(AttributeError, match="without inject"):
            fiber.ctx.b
        if not keep:
            fiber.set_inject([])
        gate.resolve()
        await fiber
        assert fiber.state == FiberState.ACTIVE
        if keep:
            assert fiber.ctx.b == 2
        assert loads == (2 if keep else 1)

    @pytest.mark.parametrize("order", ["before", "after"])
    async def test_keeps_the_execution_when_set_inject_removes_a_service_withdrawal_during_an_update(  # noqa: E501
        self, root, order
    ):
        provider = root.use(lambda ctx: ctx.provide("a", 1))
        await provider
        gate = Deferred()
        loads = 0

        def apply(ctx: Context) -> None:
            nonlocal loads
            loads += 1
            ctx.fiber.on("update", lambda: gate.promise)

        fiber = root.use(SimpleNamespace(inject=["a"], apply=apply))
        await fiber
        await fiber.update({})
        if order == "before":
            fiber.set_inject([])
        state = {"disposed": False}

        async def disposing() -> None:
            await provider.dispose()
            state["disposed"] = True

        disposal = eager(disposing())
        if order == "after":
            fiber.set_inject([])
        await set_immediate()
        assert state["disposed"] is False
        assert fiber.ctx.a == 1
        gate.resolve()
        await fiber
        await disposal
        assert fiber.state == FiberState.ACTIVE
        assert loads == 1

    async def test_keeps_the_execution_when_a_removed_name_is_restored_with_the_same_binding_before_commit(  # noqa: E501
        self, root
    ):
        root.provide("a", 1)
        root.provide("b", 2)
        gate = Deferred()

        def component(ctx: Context) -> None:
            ctx.fiber.on("update", lambda: gate.promise)

        fiber = root.inject(["a", "b"], component)
        await fiber
        signal = fiber.signal
        await fiber.update({})
        fiber.set_inject(["b"])
        fiber.set_inject(["b", "a"])
        gate.resolve()
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert signal.aborted is False

    async def test_reloads_if_a_removed_name_is_added_back_with_another_implementation_before_commit(  # noqa: E501
        self, root
    ):
        withdraw = root.provide("a", 1)
        gate = Deferred()
        values: list[int] = []

        def apply(ctx: Context) -> None:
            values.append(ctx.a)
            ctx.fiber.on("update", lambda: gate.promise)

        fiber = root.use(SimpleNamespace(inject=["a"], apply=apply))
        await fiber
        await fiber.update({})
        fiber.set_inject([])
        disposal = withdraw()
        root.provide("a", 2)
        fiber.set_inject(["a"])
        gate.resolve()
        await fiber
        await disposal
        assert values == [1, 2]

    async def test_unloads_with_the_previous_view_if_an_addition_is_still_missing_after_an_update(
        self, root
    ):
        await root.use(lambda ctx: ctx.provide("a", 1))
        gate = Deferred()
        values: list[int] = []

        def apply(ctx: Context):
            ctx.fiber.on("update", lambda: gate.promise)
            return lambda: values.append(ctx.a)

        fiber = root.use(SimpleNamespace(inject=["a"], apply=apply))
        await fiber
        await fiber.update({})
        fiber.set_inject(["b"])
        gate.resolve()
        await fiber.settle()
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["b"]}
        assert values == [1]

    async def test_uses_the_new_declaration_for_the_next_load_without_cancelling_an_unload(
        self, root
    ):
        gate = Deferred()
        loads = 0

        def component(ctx: Context):
            nonlocal loads
            loads += 1
            return lambda: gate.promise

        fiber = root.use(component)
        await fiber
        fiber.restart()
        assert fiber.state == FiberState.UNLOADING
        fiber.set_inject(["b"])
        await set_immediate()
        assert fiber.state == FiberState.UNLOADING
        gate.resolve()
        await fiber.settle()
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["b"]}
        assert loads == 1

        root.provide("b", 2)
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert loads == 2

    async def test_does_not_recover_a_failed_fiber_when_the_declaration_changes(self, root):
        error = RuntimeError("load failed")

        def component(ctx: Context) -> None:
            raise error

        fiber = root.use(component)
        await fiber.settle()
        fiber.set_inject(["missing"])
        assert fiber.snapshot == {"state": FiberState.FAILED, "reason": error}

    async def test_throws_on_a_disposed_fiber(self, root):
        fiber = root.use(lambda ctx: None)
        await fiber.dispose()
        with pytest.raises(FiberError) as info:
            fiber.set_inject([])
        assert info.value.code == FiberError.Code.DISPOSED


class TestFiberSnapshot:
    class Foo:
        def __init__(self, ctx) -> None:
            self.ctx = ctx

    async def test_reports_the_inertia_of_a_loading_fiber(self, root):
        release = Deferred()

        async def component():
            await release.promise

        fiber = root.use(component)
        await sleep()
        assert fiber.snapshot == {"state": FiberState.LOADING, "inertia": fiber.inertia}
        release.resolve()
        await fiber
        assert fiber.snapshot == {"state": FiberState.ACTIVE, "value": None}

    async def test_reports_the_instance_and_the_inertia_of_an_updating_fiber(self, root):
        release = Deferred()

        class Component:
            def __init__(self, ctx: Context, config) -> None:
                ctx.fiber.on("update", lambda: release.promise)

        fiber = root.use(Component, {})
        instance = await fiber
        await fiber.update({})
        assert fiber.snapshot == {
            "state": FiberState.UPDATING,
            "value": instance,
            "inertia": fiber.inertia,
        }
        release.resolve()
        await fiber
        assert fiber.snapshot == {"state": FiberState.ACTIVE, "value": instance}

    async def test_reports_the_inertia_of_an_unloading_fiber(self, root):
        release = Deferred()

        def component(ctx: Context) -> None:
            ctx.effect(lambda: lambda: release.promise)

        fiber = root.use(component)
        await fiber
        disposing = fiber.dispose()
        await sleep()
        assert fiber.snapshot == {"state": FiberState.UNLOADING, "inertia": fiber.inertia}
        release.resolve()
        await disposing
        assert fiber.snapshot == {"state": FiberState.DISPOSED}

    async def test_reports_the_instance_of_an_active_fiber(self, root):
        fiber = root.use(TestFiberSnapshot.Foo)
        instance = await fiber
        assert fiber.snapshot == {"state": FiberState.ACTIVE, "value": instance}

    async def test_reports_the_failure_of_a_failed_fiber(self, root):
        error = RuntimeError("boom")

        def component(ctx: Context) -> None:
            raise error

        fiber = root.use(component)
        assert await fiber.settle() == {"state": FiberState.FAILED, "reason": error}
        with pytest.raises(RuntimeError) as info:
            await fiber
        assert info.value is error

    async def test_reports_the_unavailable_services_of_a_pending_fiber(self, root):
        fiber = root.inject(["foo", "bar"], lambda ctx: None)
        await fiber.settle()
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["foo", "bar"]}

        dispose = root.provide("foo", 1)
        await fiber.settle()
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["bar"]}

        root.provide("bar", 1)
        await fiber
        assert fiber.snapshot["state"] == FiberState.ACTIVE

        dispose()
        await fiber.settle()
        assert fiber.snapshot == {"state": FiberState.PENDING, "missing": ["foo"]}

    async def test_reports_the_failure_until_a_failed_fiber_is_disposed(self, root):
        error = RuntimeError("boom")

        def component(ctx: Context) -> None:
            raise error

        fiber = root.use(component)
        with pytest.raises(RuntimeError) as info:
            await fiber
        assert info.value is error

        snapshots: list = []

        def on_fiber(current) -> None:
            if current is fiber:
                snapshots.append(fiber.snapshot)

        def on_status(current, old_state) -> None:
            if current is fiber:
                snapshots.append(fiber.snapshot)

        root._components.on("fiber", on_fiber)
        root._components.on("status", on_status)
        await fiber.dispose()

        assert snapshots == [
            {"state": FiberState.FAILED, "reason": error},
            {"state": FiberState.DISPOSED},
        ]


class TestFiberLeak:
    async def test_leaves_a_disposer_to_the_fiber_that_takes_it_over(self, root):
        source = root.use(lambda ctx: None)
        await source
        target = root.use(lambda ctx: None)
        await target
        dispose = mock()
        child = source.ctx.effect(lambda: dispose)
        source.leak(child)
        target.ctx.effect(lambda: child)

        await source.dispose()
        assert dispose.call_count == 0
        await target.dispose()
        assert dispose.call_count == 1

    async def test_does_not_leak_a_disposer_of_another_fiber(self, root):
        source = root.use(lambda ctx: None)
        await source
        other = root.use(lambda ctx: None)
        await other
        dispose = mock()
        child = source.ctx.effect(lambda: dispose)
        other.leak(child)
        await source.dispose()
        assert dispose.call_count == 1
