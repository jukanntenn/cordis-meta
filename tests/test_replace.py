"""Port of ``packages/core/tests/replace.spec.ts``."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cordis import Fiber, FiberOptions, FiberState

from .utils import Deferred, capture_errors, mock, promise_all, race, schema, sleep


def noop(ctx, config):
    return None


def failed(ctx, config) -> None:
    raise RuntimeError("failed")


class TestRegistryReplace:
    async def test_swaps_the_implementation_behind_a_fiber_in_place(self, root):
        dispose_old = mock()

        def old(ctx, config):
            return dispose_old

        next = mock()
        fiber = root.use(old, {"foo": 1})
        await fiber
        id = fiber.id

        replaced = root._components.replace(old, next)
        await promise_all(*replaced)

        assert len(replaced) == 1
        assert dispose_old.call_count == 1
        assert next.call_count == 1
        assert next.calls[0].args[1] == {"foo": 1}
        # the reference returned by `ctx.use()` stays valid
        assert replaced[0] is fiber
        assert fiber.id == id
        assert fiber.state == FiberState.ACTIVE
        assert fiber.runtime is root._components.get(next)
        assert list(root._components.keys()) == [next]

    async def test_emits_registry_replace_events_for_each_moved_fiber(self, root):
        def old(ctx, config):
            return None

        def next(ctx, config):
            return None

        runtimes: list = []
        root._components.on("replace", lambda fiber: runtimes.append(fiber.runtime))
        a = root.use(old)
        await a
        b = root.use(old)
        await b

        replaced = root._components.replace(old, next)
        assert {id(fiber) for fiber in replaced} == {id(a), id(b)}
        # listeners see the fiber with its new implementation
        assert runtimes == [root._components.get(next)] * 2

    async def test_emits_registry_replace_events_with_the_new_dependencies_and_the_previous_state(
        self, root
    ):
        root.provide("available", {})
        old = SimpleNamespace(inject=["missing"], apply=noop)
        next = SimpleNamespace(inject=["available", "other"], apply=noop)
        fiber = root.use(old)
        await fiber.settle()
        assert fiber.state == FiberState.PENDING

        snapshots: list = []
        root._components.on("replace", lambda fiber: snapshots.append(fiber.snapshot))
        root._components.replace(old, next)
        assert snapshots == [{"state": FiberState.PENDING, "missing": ["other"]}]

    async def test_reports_errors_from_registry_replace_listeners_without_interrupting_replacement(
        self, root
    ):
        def replace_boom(fiber) -> None:
            raise RuntimeError("replace boom")

        errors = capture_errors(root)
        next = mock()
        root._components.on("replace", replace_boom)

        fiber = root.use(noop)
        await fiber
        root._components.replace(noop, next)
        await fiber

        assert fiber.state == FiberState.ACTIVE
        assert next.call_count == 1
        assert [error.args[0] for e in errors for error in e.error.exceptions] == ["replace boom"]

    async def test_validates_the_config_with_the_new_schema(self, root):
        apply = mock()
        old = SimpleNamespace(
            Config=schema(lambda value: {"value": {**value, "version": 1}}), apply=noop
        )
        next = SimpleNamespace(
            Config=schema(lambda value: {"value": {**value, "version": 2}}), apply=apply
        )
        await root.use(old, {"foo": 1})

        await promise_all(*root._components.replace(old, next))
        assert apply.calls[0].args[1] == {"foo": 1, "version": 2}

    async def test_keeps_a_pending_request_across_replacement_without_passing_old_validator_input_to_the_new_schema(  # noqa: E501
        self, root
    ):
        gate = Deferred()
        finished = Deferred()

        async def validate_old(value):
            return {"value": value}

        old = SimpleNamespace(Config=schema(validate_old), apply=noop)
        calls: list = []
        applied: list[int] = []

        async def config(fiber: Fiber, raw, validate):
            if fiber.runtime is None or fiber.runtime.callback is not old.apply or raw != 1:
                return await validate(raw)
            await gate.promise
            value = await validate(-1)
            finished.resolve()
            return value

        fiber = root._components.use(old, 0, FiberOptions(config=config))
        await fiber
        pending = fiber.update(1)

        async def validate_next(value):
            calls.append(value)
            return {"value": int(value) + 10}

        def apply(ctx, value):
            applied.append(value)

        root._components.replace(old, SimpleNamespace(Config=schema(validate_next), apply=apply))
        await pending
        await fiber
        gate.resolve()
        await finished.promise
        assert calls == [0, 1]
        assert applied == [11]
        assert fiber.config == 1

    async def test_takes_the_dependencies_of_the_new_component(self, root):
        old = SimpleNamespace(apply=noop)
        apply = mock()
        next = SimpleNamespace(inject=["dep"], apply=apply)
        fiber = root.use(old)
        await fiber

        root._components.replace(old, next)
        await fiber.settle()
        assert list(fiber.inject) == ["dep"]
        assert fiber.state == FiberState.PENDING
        assert apply.call_count == 0

        root.provide("dep", {})
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert apply.call_count == 1

    async def test_starts_a_pending_fiber_when_the_new_component_drops_the_missing_dependency(
        self, root
    ):
        old = SimpleNamespace(inject=["missing"], apply=noop)
        next = mock()
        fiber = root.use(old)
        await fiber.settle()
        assert fiber.state == FiberState.PENDING

        root._components.replace(old, next)
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert next.call_count == 1

    async def test_starts_a_pending_fiber_when_the_new_component_injects_an_available_service(
        self, root
    ):
        root.provide("available", {})
        old = SimpleNamespace(inject=["missing"], apply=noop)
        apply = mock()
        fiber = root.use(old)
        await fiber.settle()
        assert fiber.state == FiberState.PENDING

        root._components.replace(old, SimpleNamespace(inject=["available"], apply=apply))
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert apply.call_count == 1

    async def test_stops_depending_on_a_dependency_that_the_new_component_drops(self, root):
        provider = root.use(lambda ctx: ctx.provide("dep", {}))
        await provider
        old = SimpleNamespace(inject=["dep"], apply=noop)
        next = mock()
        fiber = root.use(old)
        await fiber

        root._components.replace(old, next)
        await fiber

        async def not_settled():
            await sleep(1000)
            raise RuntimeError("not settled")

        # JS: `Promise.race([provider.restart(), ...])`. `restart()` is synchronous here, so the
        # provider settling again is what stands for its promise.
        provider.restart()
        # the provider does not wait for the fiber to unload, nor is the fiber reloaded
        await race(provider, not_settled())
        assert fiber.state == FiberState.ACTIVE
        assert next.call_count == 1

    async def test_reloads_a_consumer_of_a_replaced_service(self, root):
        def old(ctx):
            ctx.provide("replaced", SimpleNamespace(value="old"))

        def next(ctx):
            ctx.provide("replaced", SimpleNamespace(value="next"))

        values: list[str] = []
        await root.use(old)
        consumer = root.use(
            SimpleNamespace(
                inject=["replaced"],
                apply=lambda ctx, config: values.append(ctx.get("replaced").value),
            )
        )
        await consumer

        (fiber,) = root._components.replace(old, next)
        await fiber
        await consumer
        assert values == ["old", "next"]
        assert consumer.state == FiberState.ACTIVE

    async def test_merges_the_fibers_into_a_registered_component(self, root):
        old = mock()
        next = mock()
        a = root.use(old, "a")
        await a
        b = root.use(next, "b")
        await b

        root._components.replace(old, next)
        await a

        assert len(list(root._components.keys())) == 1
        assert a.runtime is b.runtime
        assert sorted(fiber.config for fiber in a.runtime.fibers) == ["a", "b"]
        # the fiber of `next` is not restarted
        assert [call.args[1] for call in next.calls] == ["b", "a"]

    async def test_restarts_a_failed_fiber(self, root):
        next = mock()
        fiber = root.use(failed)
        await fiber.settle()
        assert fiber.state == FiberState.FAILED

        root._components.replace(failed, next)
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert next.call_count == 1

    async def test_moves_a_failed_fiber_to_pending_when_the_replacement_has_missing_dependencies(
        self, root
    ):
        apply = mock()
        fiber = root.use(failed)
        await fiber.settle()
        assert fiber.state == FiberState.FAILED

        root._components.replace(failed, SimpleNamespace(inject=["dep"], apply=apply))
        assert fiber.state == FiberState.PENDING
        assert apply.call_count == 0

        root.provide("dep", {})
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert apply.call_count == 1

    async def test_leaves_a_fiber_failed_when_the_new_component_fails_to_apply(self, root):
        fiber = root.use(noop)
        await fiber

        root._components.replace(noop, failed)
        with pytest.raises(RuntimeError, match="failed"):
            await fiber
        assert fiber.state == FiberState.FAILED

    async def test_forwards_the_old_component_to_the_new_one(self, root):
        old = mock()
        apply = mock()
        next = SimpleNamespace(inject=["dep"], apply=apply)
        await root.use(old)
        root._components.replace(old, next)

        fiber = root.use(old)
        assert list(fiber.inject) == ["dep"]
        assert fiber.runtime is root._components.get(next)
        assert root._components.get(old) is root._components.get(next)
        # the alias is not a registered component
        assert list(root._components.keys()) == [apply]

        root.provide("dep", {})
        await sleep()
        assert old.call_count == 1
        assert apply.call_count == 2

    async def test_forwards_a_component_that_is_not_registered(self, root):
        old = mock()
        next = mock()
        assert root._components.replace(old, next) == []
        assert len(list(root._components.keys())) == 0

        await root.use(old)
        assert old.call_count == 0
        assert next.call_count == 1

    async def test_follows_a_chain_of_replacements(self, root):
        a = mock()
        b = mock()
        c = mock()
        fiber = root.use(a)
        await fiber
        root._components.replace(a, b)
        root._components.replace(a, c)
        await fiber

        assert fiber.runtime is root._components.get(c)
        assert list(root._components.keys()) == [c]

    async def test_switches_back_to_a_replaced_component(self, root):
        a = mock()
        b = mock()
        fiber = root.use(a)
        await fiber
        root._components.replace(a, b)
        root._components.replace(b, a)
        await fiber

        assert fiber.runtime is root._components.get(a)
        assert list(root._components.keys()) == [a]
        assert a.call_count == 2

    async def test_unregisters_the_new_component_when_its_last_fiber_is_disposed(self, root):
        next = noop
        fiber = root.use(noop)
        await fiber
        root._components.replace(noop, next)
        await fiber

        await fiber.dispose()
        assert len(list(root._components.keys())) == 0
        assert root._components.has(next) is False


class TestServiceAccessDuringAReplacement:
    async def test_resolves_the_services_of_the_old_execution_while_it_unloads(self, root):
        root.provide("foo", 42)
        values: list = []

        def old(ctx):
            values.append(ctx.foo)
            return lambda: values.append(ctx.foo)

        fiber: Fiber

        async def component(ctx) -> None:
            nonlocal fiber
            fiber = ctx.use(old)

        await root.inject(["foo"], component)
        await fiber

        # the old execution does not declare `foo`, but its parent does
        errors = capture_errors(root)
        root._components.replace(old, SimpleNamespace(inject=["foo"], apply=old))
        await fiber
        assert errors == []
        assert values == [42, 42, 42]
