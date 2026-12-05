"""Port of ``packages/core/tests/replace.spec.ts``."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from cordis import FiberState

from .utils import mock, promise_all, race, sleep


def noop(ctx, config):
    return None


def schema(validate):
    return {
        "~standard": {
            "version": 1,
            "vendor": "test",
            "validate": lambda value: {"value": validate(value)},
        },
    }


def failed(ctx, config) -> None:
    raise RuntimeError("failed")


class TestRegistryReplace:
    async def test_swaps_the_implementation_behind_a_fiber_in_place(self, root):
        dispose_old = mock()

        def old(ctx, config):
            def disposer():
                dispose_old()

            return disposer

        next = mock()
        fiber = root.use(old, {"foo": 1})
        await fiber
        uid = fiber.uid

        replaced = root.registry.replace(old, next)
        await promise_all(*replaced)

        assert len(replaced) == 1
        assert dispose_old.call_count == 1
        assert next.call_count == 1
        assert next.calls[0].args[1] == {"foo": 1}
        # the reference returned by `ctx.use()` stays valid
        assert fiber.uid == uid
        assert fiber.state == FiberState.ACTIVE
        assert fiber.runtime is root.registry.get(next)
        assert list(root.registry.keys()) == [next]

    async def test_emits_internal_replace_for_each_moved_fiber(self, root):
        def old(ctx, config):
            return None

        def next(ctx, config):
            return None

        runtimes: list = []
        root.on("internal/replace", lambda fiber: runtimes.append(fiber.runtime))
        a = root.use(old)
        await a
        b = root.use(old)
        await b

        replaced = root.registry.replace(old, next)
        assert sorted(id(fiber) for fiber in replaced) == sorted(id(fiber) for fiber in [a, b])
        # listeners see the fiber with its new implementation
        assert runtimes == [root.registry.get(next)] * 2

    async def test_validates_the_config_with_the_new_schema(self, root):
        apply = mock()
        old = SimpleNamespace(Config=schema(lambda value: {**value, "version": 1}), apply=noop)
        next = SimpleNamespace(Config=schema(lambda value: {**value, "version": 2}), apply=apply)
        await root.use(old, {"foo": 1})

        await promise_all(*root.registry.replace(old, next))
        assert apply.calls[0].args[1] == {"foo": 1, "version": 2}

    async def test_takes_the_dependencies_of_the_new_component(self, root):
        old = SimpleNamespace(apply=noop)
        apply = mock()
        next = SimpleNamespace(inject=["dep"], apply=apply)
        fiber = root.use(old)
        await fiber

        root.registry.replace(old, next)
        await fiber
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
        await fiber
        assert fiber.state == FiberState.PENDING

        root.registry.replace(old, next)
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
        await fiber
        assert fiber.state == FiberState.PENDING

        root.registry.replace(old, SimpleNamespace(inject=["available"], apply=apply))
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

        root.registry.replace(old, next)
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

        (fiber,) = root.registry.replace(old, next)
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

        root.registry.replace(old, next)
        await a

        assert root.registry.size == 1
        assert a.runtime is b.runtime
        assert sorted(fiber.config for fiber in a.runtime.fibers) == ["a", "b"]
        # the fiber of `next` is not restarted
        assert [call.args[1] for call in next.calls] == ["b", "a"]

    async def test_restarts_a_failed_fiber(self, root):
        next = mock()
        fiber = root.use(failed)
        await fiber.then(on_rejected=lambda reason: None)
        assert fiber.state == FiberState.FAILED

        root.registry.replace(failed, next)
        await fiber
        assert fiber.state == FiberState.ACTIVE
        assert next.call_count == 1

    async def test_leaves_a_fiber_failed_when_the_new_component_fails_to_apply(self, root):
        fiber = root.use(noop)
        await fiber

        root.registry.replace(noop, failed)
        with pytest.raises(RuntimeError, match="failed"):
            await fiber
        assert fiber.state == FiberState.FAILED

    async def test_forwards_the_old_component_to_the_new_one(self, root):
        old = mock()
        apply = mock()
        next = SimpleNamespace(inject=["dep"], apply=apply)
        await root.use(old)
        root.registry.replace(old, next)

        fiber = root.use(old)
        assert list(fiber.inject) == ["dep"]
        assert fiber.runtime is root.registry.get(next)
        assert root.registry.get(old) is root.registry.get(next)
        # the alias is not a registered component
        assert root.registry.size == 1
        assert list(root.registry.keys()) == [apply]

        root.provide("dep", {})
        await sleep()
        assert old.call_count == 1
        assert apply.call_count == 2

    async def test_forwards_a_component_that_is_not_registered(self, root):
        old = mock()
        next = mock()
        assert root.registry.replace(old, next) == []
        assert root.registry.size == 0

        await root.use(old)
        assert old.call_count == 0
        assert next.call_count == 1

    async def test_follows_a_chain_of_replacements(self, root):
        a = mock()
        b = mock()
        c = mock()
        fiber = root.use(a)
        await fiber
        root.registry.replace(a, b)
        root.registry.replace(a, c)
        await fiber

        assert fiber.runtime is root.registry.get(c)
        assert list(root.registry.keys()) == [c]

    async def test_switches_back_to_a_replaced_component(self, root):
        a = mock()
        b = mock()
        fiber = root.use(a)
        await fiber
        root.registry.replace(a, b)
        root.registry.replace(b, a)
        await fiber

        assert fiber.runtime is root.registry.get(a)
        assert list(root.registry.keys()) == [a]
        assert a.call_count == 2

    async def test_unregisters_the_new_component_when_its_last_fiber_is_disposed(self, root):
        def old(ctx, config):
            return None

        def next(ctx, config):
            return None

        fiber = root.use(old)
        await fiber
        root.registry.replace(old, next)
        await fiber

        await fiber.dispose()
        assert root.registry.size == 0
        assert root.registry.has(next) is False
