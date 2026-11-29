"""Port of ``packages/core/tests/fiber.spec.ts``."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any, cast

import pytest

from cordis import FiberState, Issue, Service, ValidationError

from .utils import advance, event, mock, run_all_timers, sleep


def boom(ctx, config):
    raise RuntimeError("boom")


class TestFiber:
    @pytest.mark.looptime
    async def test_inertia_lock_1(self, root):
        dispose = root.provide("foo", 1)

        def component(ctx):
            async def disposer():
                await sleep(1000)

            async def run():
                await sleep(1000)
                return disposer

            return run()

        fiber = root.inject(["foo"], component)
        await advance(400)  # 400
        assert fiber.state == FiberState.LOADING
        dispose()
        await advance(400)  # 800
        assert fiber.state == FiberState.LOADING
        await advance(400)  # 1200
        assert fiber.state == FiberState.UNLOADING
        root.provide("foo", 1)
        await advance(1000)  # 2200
        assert fiber.state == FiberState.LOADING
        await advance(1000)  # 3200
        assert fiber.state == FiberState.ACTIVE

    @pytest.mark.looptime
    async def test_inertia_lock_2(self, root):
        dispose = root.provide("foo", 1)

        def component(ctx):
            async def disposer():
                await sleep(1000)

            async def run():
                await sleep(1000)
                return disposer

            return run()

        fiber = root.inject(["foo"], component)
        await advance(400)  # 400
        assert fiber.state == FiberState.LOADING
        dispose()
        await advance(400)  # 800
        assert fiber.state == FiberState.LOADING
        root.provide("foo", 2)
        await advance(400)  # 1200
        # A new binding from the same provider still supersedes the old load.
        assert fiber.state == FiberState.UNLOADING
        await advance(1000)  # 2200
        assert fiber.state == FiberState.LOADING
        await advance(1000)  # 3200
        assert fiber.state == FiberState.ACTIVE
        assert fiber.ctx.foo == 2

    @pytest.mark.looptime
    async def test_inertia_lock_3(self, root):
        class Foo(Service):
            def __init__(self, ctx) -> None:
                super().__init__(ctx, "foo")

        provider = await root.use(Foo)

        def component(ctx):
            async def disposer():
                await sleep(1000)

            async def run():
                await sleep(1000)
                return disposer

            return run()

        fiber = root.inject(["foo"], component)
        await advance(400)  # 400
        assert fiber.state == FiberState.LOADING
        await run_all_timers()  # 1000
        assert fiber.state == FiberState.ACTIVE
        await asyncio.gather(provider.dispose(), run_all_timers())  # 2000
        assert fiber.state == FiberState.PENDING

    async def test_component_error(self, root):
        callback = mock()
        error = mock()
        root.logger.error = error

        def apply(ctx, config):
            ctx.on(event, callback)
            if not (config or {}).get("foo"):
                raise RuntimeError("component error")

        apply = cast(Any, mock(apply))
        fiber1 = root.use(apply)
        fiber2 = root.use(apply, {"foo": True})
        await sleep()
        assert fiber1.state == FiberState.FAILED
        assert fiber2.state == FiberState.ACTIVE
        assert error.call_count == 1

        root.emit(event)
        assert callback.call_count == 1

    async def test_failed_fiber_does_not_re_enter_on_dependency_refresh(self, root):
        root.logger.error = mock()
        apply = mock(boom)
        dispose = root.provide("foo", 1)
        fiber = root.inject(["foo"], apply)
        await sleep()
        assert fiber.state == FiberState.FAILED
        await dispose()
        root.provide("foo", 2)
        await sleep()
        assert apply.call_count == 1
        assert fiber.state == FiberState.FAILED

    async def test_update_recovers_a_failed_fiber(self, root):
        root.logger.error = mock()
        apply = mock(boom)
        root.provide("foo", 1)
        fiber = root.inject(["foo"], apply)
        await sleep()
        assert fiber.state == FiberState.FAILED
        apply.mock_implementation_once(lambda ctx, config: None)
        await fiber.update(None)
        assert apply.call_count == 2
        assert fiber.state == FiberState.ACTIVE

    async def test_update_waits_for_asynchronous_recovery(self, root):
        root.logger.error = mock()
        gate: asyncio.Future[None] = asyncio.get_running_loop().create_future()

        def component(ctx, config: dict):
            if not config["fixed"]:
                raise RuntimeError("boom")
            return gate

        fiber = root.use(component, {"fixed": False})
        with pytest.raises(RuntimeError, match="boom"):
            await fiber.await_()

        settled = mock()

        async def task_body():
            await fiber.update({"fixed": True})
            settled()

        task = asyncio.ensure_future(task_body())
        try:
            await sleep()
            assert settled.call_count == 0
        finally:
            gate.set_result(None)
            await task
        assert fiber.state == FiberState.ACTIVE

    async def test_update_surfaces_a_failed_recovery_to_its_caller(self, root):
        root.logger.error = mock()

        def component(ctx, config: dict):
            raise RuntimeError(config["message"])

        fiber = root.use(component, {"message": "initial failure"})
        with pytest.raises(RuntimeError, match="initial failure"):
            await fiber.await_()

        with pytest.raises(RuntimeError, match="retry failure"):
            await fiber.update({"message": "retry failure"})
        assert fiber.state == FiberState.FAILED

    async def test_update_surfaces_a_failed_reload_to_its_caller(self, root):
        root.logger.error = mock()
        apply = mock()
        fiber = root.use(apply)
        await fiber
        apply.mock_implementation_once(boom)
        with pytest.raises(RuntimeError, match="boom"):
            await fiber.update({})
        assert fiber.state == FiberState.FAILED

    # the fiber reports the failure itself, so a caller that never asks for the
    # result must not be punished with an unhandled rejection
    async def test_update_does_not_leak_a_dropped_failure(self, root):
        root.logger.error = mock()
        apply = mock()
        fiber = root.use(apply)
        await fiber
        apply.mock_implementation_once(boom)
        fiber.update({})
        await sleep()
        assert fiber.state == FiberState.FAILED

    async def test_dispose_error(self, root):
        error = mock()
        root.logger.error = error

        def disposing():
            raise RuntimeError("test")

        dispose = mock(disposing)
        component = lambda ctx: dispose  # noqa: E731 - JS: `(ctx) => dispose`

        fiber = await root.use(component)
        assert dispose.call_count == 0
        assert await fiber.dispose() is None
        await sleep()
        assert dispose.call_count == 1
        assert error.call_count == 1

    async def test_settles_a_pending_fiber_to_disposed_on_dispose(self, root):
        fiber = root.inject(["never-provided"], lambda ctx: None)
        transitions: list[tuple[FiberState, FiberState]] = []

        def listener(current, old_state) -> None:
            if current is fiber:
                transitions.append((old_state, current.state))

        off = root.on("internal/status", listener)

        try:
            assert fiber.state == FiberState.PENDING

            await fiber.dispose()

            assert fiber.uid is None
            assert fiber.inertia is None
            assert fiber.state == FiberState.DISPOSED
            assert transitions == [
                (FiberState.PENDING, FiberState.DISPOSED),
            ]
        finally:
            off()

    async def test_settles_a_failed_fiber_to_disposed_on_dispose(self, root):
        root.logger.error = mock()

        def component(ctx, config):
            raise RuntimeError("boom")

        fiber = root.use(component)
        transitions: list[tuple[FiberState, FiberState]] = []

        with pytest.raises(RuntimeError, match="boom"):
            await fiber.await_()
        assert fiber.state == FiberState.FAILED

        def listener(current, old_state) -> None:
            if current is fiber:
                transitions.append((old_state, current.state))

        off = root.on("internal/status", listener)

        try:
            await fiber.dispose()

            assert fiber.uid is None
            assert fiber.inertia is None
            assert fiber.state == FiberState.DISPOSED
            assert transitions == [
                (FiberState.FAILED, FiberState.DISPOSED),
            ]
        finally:
            off()

    async def test_keeps_the_active_dispose_sequence_stable(self, root):
        fiber = root.use(lambda ctx: None)
        await fiber.await_()

        transitions: list[tuple[FiberState, FiberState]] = []

        def listener(current, old_state) -> None:
            if current is fiber:
                transitions.append((old_state, current.state))

        off = root.on("internal/status", listener)

        try:
            await fiber.dispose()

            assert fiber.uid is None
            assert fiber.inertia is None
            assert fiber.state == FiberState.DISPOSED
            assert transitions == [
                (FiberState.ACTIVE, FiberState.UNLOADING),
                (FiberState.UNLOADING, FiberState.DISPOSED),
            ]
        finally:
            off()

    async def test_update_config_on_wrapped_fiber(self, root):
        callback = mock()

        fiber = root.use(callback, {"msg": "hello"})
        await fiber
        assert callback.call_count == 1
        assert callback.calls[0].args[1] == {"msg": "hello"}

        fiber.update({"msg": "world"})
        await fiber
        assert callback.call_count == 2
        assert callback.calls[1].args[1] == {"msg": "world"}

        fiber.update({"msg": "!!!"})
        await fiber
        assert callback.call_count == 3
        assert callback.calls[2].args[1] == {"msg": "!!!"}

    async def test_restart_wrapped_fiber(self, root):
        callback = mock()
        fiber = root.use(callback)

        await fiber
        await fiber.restart()

        assert callback.call_count == 2
        assert fiber.state == FiberState.ACTIVE
        # JS: the reference `ctx.use()` returns has no own `state` or `inertia`; in Python it is the
        # fiber itself, so there is nothing it could shadow.

    async def test_update_config_while_injected_service_reloads(self, root):
        applied: list[list] = []

        class Provider(Service):
            def __init__(self, ctx, config: dict) -> None:
                super().__init__(ctx, "provider")
                self.value = config["value"]

        consumer_component = SimpleNamespace(
            inject=["provider"],
            apply=lambda ctx, config: applied.append([ctx.provider.value, config["mode"]]),
        )

        provider = root.use(Provider, {"value": 1})
        consumer = root.use(consumer_component, {"mode": "old"})

        await provider
        await consumer

        provider.update({"value": 2})
        consumer.update({"mode": "new"})

        await asyncio.gather(provider.await_(), consumer.await_())

        assert applied == [
            [1, "old"],
            [2, "new"],
        ]
        # JS compares `config` and `state` with those of `Object.getPrototypeOf(consumer)`, the
        # fiber behind the reference that `ctx.use()` returns. In Python the reference is the fiber
        # itself (PORTING.md, deviation 5), so there is nothing separate to compare with.
        assert consumer.state == FiberState.ACTIVE


# config is resolved on every reload, so an invalid config can only be
# detected up front while the dependencies are satisfied
class TestFiberConfigValidation:
    Config = {
        "~standard": {
            "version": 1,
            "vendor": "test",
            "validate": lambda value: (
                {"value": {**value, "resolved": True}}
                if (value or {}).get("ok")
                else {"issues": [{"message": "not ok"}]}
            ),
        },
    }

    async def test_fail_on_first_load(self, root):
        root.logger.error = mock()
        apply = mock()

        fiber = root.use(SimpleNamespace(apply=apply, Config=self.Config), {"ok": False})
        await sleep()

        assert apply.call_count == 0
        assert fiber.state == FiberState.FAILED

    async def test_keep_a_running_component_on_update(self, root):
        root.logger.error = mock()
        apply = mock()

        fiber = root.use(SimpleNamespace(apply=apply, Config=self.Config), {"ok": True})
        await fiber
        assert apply.call_count == 1

        with pytest.raises(ValidationError, match="invalid config"):
            fiber.update({"ok": False})
        await sleep()

        assert apply.call_count == 1
        assert fiber.state == FiberState.ACTIVE
        assert fiber.config == {"ok": True}

    def test_keep_the_issues_and_their_paths(self):
        issues: list[Issue] = [
            {"message": "not a number", "path": [{"key": "items"}, 0]},
            {"message": "required", "path": []},
        ]
        error = ValidationError(issues)
        assert error.issues is issues
        assert ValidationError.is_(error) is True
        assert ValidationError.is_(TypeError()) is False
        assert str(error) == "invalid config:\n  - not a number (at items.0)\n  - required"

    # listeners see what the component would see, while the fiber keeps the source
    async def test_pass_the_resolved_config_to_listeners(self, root):
        received: list = []
        applied: list = []

        def apply(ctx, config):
            applied.append(config)
            ctx.on(
                "internal/update", lambda fiber, config, next: (received.append(config), next())[1]
            )

        apply = cast(Any, mock(apply))

        fiber = root.use(SimpleNamespace(apply=apply, Config=self.Config), {"ok": True})
        await fiber
        assert applied == [{"ok": True, "resolved": True}]

        await fiber.update({"ok": True, "extra": 1})

        assert received == [{"ok": True, "extra": 1, "resolved": True}]
        assert fiber.config == {"ok": True, "extra": 1}

    async def test_keep_the_source_config_when_a_listener_handles_the_update(self, root):
        received: list = []
        applied: list = []

        def apply(ctx, config):
            applied.append(config)
            ctx.on("internal/update", lambda fiber, config: received.append(config))

        fiber = await root.use(SimpleNamespace(Config=self.Config, apply=apply), {"ok": True})

        source = {"ok": True, "extra": 1}
        await fiber.update(source)
        assert received == [{"ok": True, "extra": 1, "resolved": True}]
        assert len(applied) == 1
        assert fiber.config is source

        await fiber.restart()
        assert applied == [
            {"ok": True, "resolved": True},
            {"ok": True, "extra": 1, "resolved": True},
        ]


class TestFiberLeak:
    async def test_leaves_a_disposer_to_the_fiber_that_takes_it_over(self, root):
        source = await root.use(lambda ctx: None)
        target = await root.use(lambda ctx: None)
        dispose = mock()
        child = source.ctx.effect(lambda: dispose)
        assert source.leak(child) is True
        target.ctx.effect(lambda: child)

        await source.dispose()
        assert dispose.call_count == 0
        await target.dispose()
        assert dispose.call_count == 1

    async def test_does_not_leak_a_disposer_of_another_fiber(self, root):
        source = await root.use(lambda ctx: None)
        other = await root.use(lambda ctx: None)
        dispose = mock()
        child = source.ctx.effect(lambda: dispose)
        assert other.leak(child) is False
        await source.dispose()
        assert dispose.call_count == 1
