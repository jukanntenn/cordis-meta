"""Port of ``packages/core/tests/events.spec.ts``."""

from __future__ import annotations

import asyncio
import inspect
from typing import Any

import pytest

from cordis import Context, EventOptions

from .utils import Filter, Session, Symbol, Unhandled, capture_logs, event, mock, sleep


async def wait(value):
    """JS: `await value`, which also accepts what is not a promise."""
    await asyncio.sleep(0)
    if inspect.isawaitable(value):
        return await value
    return value


NEXT_TWICE = r"next\(\) called multiple times"


def raising(*args):
    raise RuntimeError("test")


class TestEvents:
    def test_deprecated_dispatch_returns_bound_callbacks_that_respect_later_removal(self, root):
        name = Symbol("legacy")
        target = {}

        def implementation(this, value):
            assert this is target
            return value

        callback = mock(implementation)
        dispose = root.on(name, callback)
        (invoke,) = root.events.dispatch("bail", [target, name])

        assert invoke("value") == "value"
        dispose()
        assert invoke("removed") is None
        assert callback.call_count == 1

    def test_deprecated_waterfall_dispatch_continues_past_a_removed_callback(self, root):
        name = Symbol("legacy waterfall")
        callback = mock()
        dispose = root.on(name, callback)
        (invoke,) = root.events.dispatch("waterfall", [name])
        next = mock(lambda: "continued")

        dispose()
        assert invoke("value", next) == "continued"
        assert callback.call_count == 0
        assert next.call_count == 1

    async def test_supports_symbol_event_names_across_dispatch_modes(self, root):
        event = Symbol("event")
        callback = mock(lambda value: value)
        dispose = root.on(event, callback)

        root.emit(event, 1)
        assert root.bail(event, 2) == 2
        assert await root.serial(event, 3) == 3
        await root.parallel(event, 4)
        assert [call.args[0] for call in callback.calls] == [1, 2, 3, 4]

        dispose()
        root.emit(event, 5)
        assert callback.call_count == 4

    def test_supports_symbol_event_names_with_ctx_once(self, root):
        event = Symbol("once")
        callback = mock()
        root.once(event, callback)

        root.emit(event)
        root.emit(event)
        assert callback.call_count == 1

    def test_treats_prototype_property_names_as_ordinary_events(self, root):

        # dispatching an unregistered name must not reach `Object.prototype`
        root.emit("toString")

        for name in ("__proto__", "toString", "constructor"):
            callback = mock()
            dispose = root.on(name, callback)

            root.emit(name)
            assert callback.call_count == 1, name
            dispose()
            root.emit(name)
            assert callback.call_count == 1, name
            assert name not in root.events._hooks, name

    def test_removes_empty_event_buckets_after_disposal(self, root):
        event = Symbol("temporary")
        first = root.on(event, lambda: None)
        second = root.on(event, lambda: None)

        first()
        assert event in root.events._hooks
        second()
        assert event not in root.events._hooks

    async def test_ctx_on(self, root):
        callback = mock()
        dispose = root.on(event, callback)
        root.emit(event)
        assert callback.call_count == 1
        root.emit(event)
        assert callback.call_count == 2
        dispose()
        root.emit(event)
        assert callback.call_count == 2

    async def test_ctx_once(self, root):
        callback = mock()
        dispose = root.once(event, callback)
        root.emit(event)
        assert callback.call_count == 1
        root.emit(event)
        assert callback.call_count == 1
        dispose()
        root.emit(event)
        assert callback.call_count == 1

    def test_ctx_once_runs_once_when_an_earlier_listener_emits_recursively(self, root):
        nested = False

        def listener():
            nonlocal nested
            if nested:
                return
            nested = True
            root.emit(event)

        root.on(event, listener)
        callback = mock()
        root.once(event, callback)

        root.emit(event)
        assert callback.call_count == 1

    async def test_ctx_once_runs_once_across_concurrent_serial_dispatches(self, root):
        barrier: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        root.on(event, lambda: barrier)
        callback = mock()
        root.once(event, callback)

        first = root.serial(event)
        second = root.serial(event)
        barrier.set_result(None)
        await asyncio.gather(first, second)
        assert callback.call_count == 1

    @pytest.mark.parametrize("mode", ["emit", "parallel", "serial", "bail"])
    async def test_skips_listeners_removed_during_dispatch(self, root, mode):
        disposers: list = []

        def remover():
            disposers[0]()

        root.on(event, remover)
        removed = mock()
        disposers.append(root.on(event, removed))
        remaining = mock()
        root.on(event, remaining)

        await wait(getattr(root, mode)(event))
        assert removed.call_count == 0
        assert remaining.call_count == 1

    @pytest.mark.parametrize("mode", ["emit", "parallel", "serial", "bail"])
    async def test_defers_added_listeners_until_the_next_dispatch(self, root, mode):
        added = mock()

        def adder():
            root.on(event, added)

        root.on(event, adder)

        await wait(getattr(root, mode)(event))
        assert added.call_count == 0
        await wait(getattr(root, mode)(event))
        assert added.call_count == 1

    async def test_skips_a_listener_disposed_by_an_earlier_component_during_dispatch(self, root):

        async def listener():
            await child.dispose()

        root.on(event, listener)
        removed = mock()
        child = root.use(lambda ctx: ctx.on(event, removed))
        await child

        await root.serial(event)
        assert removed.call_count == 0

    def test_waterfall_continues_past_a_removed_listener(self, root):
        disposers: list = []

        def first(value, next):
            disposers[0]()
            return value + next()

        root.on("test/waterfall", first)
        removed = mock(lambda value, next: value + next())
        disposers.append(root.on("test/waterfall", removed))
        remaining = mock(lambda value, next: value + next())
        root.on("test/waterfall", remaining)
        terminal = mock(lambda: 2)

        assert root.waterfall("test/waterfall", 1, terminal) == 4
        assert removed.call_count == 0
        assert remaining.call_count == 1
        assert terminal.call_count == 1

    def test_waterfall_defers_added_listeners_until_the_next_dispatch(self, root):
        added = mock(lambda value, next: value + next())

        def listener(value, next):
            root.on("test/waterfall", added)
            return next()

        root.on("test/waterfall", listener)

        assert root.waterfall("test/waterfall", 1, lambda: 2) == 2
        assert added.call_count == 0
        assert root.waterfall("test/waterfall", 1, lambda: 2) == 3
        assert added.call_count == 1

    def test_waterfall_continues_after_a_recursive_dispatch_has_consumed_a_once_listener(
        self, root
    ):
        nested = False

        def listener(value, next):
            nonlocal nested
            if not nested:
                nested = True
                root.waterfall("test/waterfall", value, lambda: 2)
            return next()

        root.on("test/waterfall", listener)
        once = mock(lambda value, next: value + next())
        root.once("test/waterfall", once)
        root.on("test/waterfall", lambda value, next: value + next())

        assert root.waterfall("test/waterfall", 1, lambda: 2) == 3
        assert once.call_count == 1

    async def test_internal_update_continues_past_a_removed_fiber_listener(self, root):
        removed = mock()
        remaining = mock()
        loaded: list[int] = []
        disposers: list = []

        def component(ctx: Context, config: dict) -> None:
            loaded.append(config["n"])

            def self_removing(fiber, config, next):
                disposers[0]()
                return next()

            def call(target):
                return lambda fiber, config, next: (target(), next())[1]

            ctx.on("internal/update", self_removing)
            disposers.append(ctx.on("internal/update", call(removed)))
            ctx.on("internal/update", call(remaining))

        child = root.use(component, {"n": 0})
        await child

        await child.update({"n": 1})

        await child
        assert removed.call_count == 0
        assert remaining.call_count == 1
        assert loaded == [0, 1]

    async def test_ctx_parallel(self, root):
        await root.parallel(event)
        callback = mock()
        root.extend(Filter(True)).on(event, callback)

        await root.parallel(event)
        assert callback.call_count == 1
        await root.parallel(Session(False), event)
        assert callback.call_count == 1
        await root.parallel(Session(True), event)
        assert callback.call_count == 2

        # a rejecting listener must not short-circuit the others
        settled = False

        async def rejecting(this):
            nonlocal settled
            await asyncio.sleep(0)
            settled = True
            raise RuntimeError("async")

        def failing(*args):
            raise RuntimeError("test")

        dispose = root.on(event, rejecting)
        callback.mock_implementation(failing)
        with pytest.raises(ExceptionGroup) as info:
            await root.parallel(Session(True), event)
        error = info.value
        assert error.args[0] == 'one or more listeners of event "custom-event" failed'
        assert sorted(str(reason) for reason in error.exceptions) == ["async", "test"]
        assert settled is True
        dispose()

    async def test_ctx_parallel_labels_symbol_events(self, root):
        event = Symbol("parallel")
        root.on(event, raising)
        with pytest.raises(ExceptionGroup) as info:
            await root.parallel(event)
        assert info.value.args[0] == "one or more listeners of event Symbol(parallel) failed"

    async def test_ctx_emit(self, root):
        root.emit(event)
        callback = mock()
        root.extend(Filter(True)).on(event, callback)

        root.emit(event)
        assert callback.call_count == 1
        root.emit(Session(False), event)
        assert callback.call_count == 1
        root.emit(Session(True), event)
        assert callback.call_count == 2

        callback.mock_implementation(raising)
        with pytest.raises(ExceptionGroup):
            root.emit(event)

    def test_ctx_emit_runs_every_listener_and_throws_synchronous_errors_together(self, root):
        callback = mock()

        def failing(message: str):
            def listener() -> None:
                raise RuntimeError(message)

            return listener

        root.on(event, failing("foo"))
        root.on(event, callback)
        root.on(event, failing("bar"))
        with pytest.raises(ExceptionGroup) as info:
            root.emit(event)
        error = info.value
        assert error.args[0] == 'one or more listeners of event "custom-event" failed'
        assert [str(reason) for reason in error.exceptions] == ["foo", "bar"]
        assert callback.call_count == 1

    async def test_ctx_emit_logs_asynchronous_errors_of_listeners(self, root):
        logs = capture_logs(root)
        reason = RuntimeError("async")

        def component(ctx: Context) -> None:
            async def listener() -> None:
                raise reason

            ctx.on(event, listener)

        fiber = root.plugin(component)
        await fiber
        unhandled = Unhandled()
        try:
            root.emit(event)
            await sleep()
            unhandled.collect()
            assert [message.args[0] for message in logs.error] == [reason]
            # JS: `logs.error[0].fiber?.deref()`
            reference = logs.error[0].fiber
            assert reference is not None
            assert reference() is fiber
            assert unhandled.calls == []
        finally:
            unhandled.off()

    async def test_ctx_serial(self, root):
        await root.serial(event)
        callback = mock()
        root.extend(Filter(True)).on(event, callback)

        await root.serial(event)
        assert callback.call_count == 1
        await root.serial(Session(False), event)
        assert callback.call_count == 1
        await root.serial(Session(True), event)
        assert callback.call_count == 2

        last = mock(lambda: "last")
        root.on(event, last)
        callback.mock_implementation(lambda: None)
        assert await root.serial(event) == "last"
        callback.mock_implementation(lambda: False)
        assert await root.serial(event) is False
        assert last.call_count == 1

        def failing(*args):
            raise RuntimeError("message")

        callback.mock_implementation(failing)
        with pytest.raises(RuntimeError, match="message"):
            await root.serial(event)

    async def test_ctx_bail(self, root):
        root.bail(event)
        callback = mock()
        root.extend(Filter(True)).on(event, callback)

        root.bail(event)
        assert callback.call_count == 1
        root.bail(Session(False), event)
        assert callback.call_count == 1
        root.bail(Session(True), event)
        assert callback.call_count == 2

        last = mock(lambda: "last")
        root.on(event, last)
        callback.mock_implementation(lambda: None)
        assert root.bail(event) == "last"
        callback.mock_implementation(lambda: False)
        assert root.bail(event) is False
        assert last.call_count == 1

        def failing(*args):
            raise RuntimeError("message")

        callback.mock_implementation(failing)
        with pytest.raises(RuntimeError, match="message"):
            root.bail(event)

    async def test_ctx_waterfall(self, root):
        cb1 = mock(lambda value, next: value + next())
        root.on("test/waterfall", cb1)
        cb2 = mock(lambda value, next: value + next())
        root.on("test/waterfall", cb2)

        assert root.waterfall("test/waterfall", 1, lambda: 2) == 4
        assert cb1.call_count == 1
        assert cb2.call_count == 1
        cb1.reset_mock()
        cb2.reset_mock()

        cb3 = mock(lambda value, next: value)
        root.on("test/waterfall", cb3)
        cb4 = mock(lambda value, next: value + next())
        root.on("test/waterfall", cb4)
        assert root.waterfall("test/waterfall", 1, lambda: 2) == 3
        assert cb1.call_count == 1
        assert cb2.call_count == 1
        assert cb3.call_count == 1
        assert cb4.call_count == 0

    def test_ctx_waterfall_rejects_duplicate_next(self, root):
        terminal = mock(lambda: 2)

        def implementation(value, next):
            next()
            return next()

        callback = mock(implementation)
        root.on("test/waterfall", callback)

        with pytest.raises(RuntimeError, match=NEXT_TWICE):
            root.waterfall("test/waterfall", 1, terminal)
        assert callback.call_count == 1
        assert terminal.call_count == 1

    def test_ctx_waterfall_rejects_continuations_from_outer_frames(self, root):
        calls: list[str] = []
        outer_next: Any = None

        def first(value, next):
            nonlocal outer_next
            outer_next = next
            calls.append("first")
            return next()

        root.on("test/waterfall", first)

        def second(value, next):
            calls.append("second")
            return next()

        root.on("test/waterfall", second)

        def terminal():
            calls.append("terminal")
            return outer_next()

        with pytest.raises(RuntimeError, match=NEXT_TWICE):
            root.waterfall("test/waterfall", 1, terminal)
        assert calls == ["first", "second", "terminal"]

    async def test_ctx_waterfall_rejects_duplicate_next_after_awaiting(self, root):
        terminal = mock(lambda: 2)

        async def callback(value, next):
            result = await wait(next())
            with pytest.raises(RuntimeError, match=NEXT_TWICE):
                next()
            return value + result

        root.on("test/async-waterfall", callback)

        assert await root.waterfall("test/async-waterfall", 1, terminal) == 3
        assert terminal.call_count == 1

    async def test_ctx_waterfall_supports_nested_async_calls(self, root):
        terminal = mock(lambda: 2)
        values: list[int] = []

        async def callback(value, next):
            values.append(value)
            result = await wait(next())
            if value == 1:
                return result + await root.waterfall("test/async-waterfall", 2, terminal)
            return result

        root.on("test/async-waterfall", callback)

        assert await root.waterfall("test/async-waterfall", 1, terminal) == 4
        assert len(values) == 2
        assert terminal.call_count == 2


class TestInternalUpdate:
    def recording(self, calls: list):
        return lambda fiber, config, next: (calls.append(config["n"]), next())[1]

    async def test_does_not_accumulate_across_reloads(self, root):
        calls: list[int] = []

        def component(ctx: Context, config: dict) -> None:
            ctx.on("internal/update", self.recording(calls))

        fiber = root.use(component, {"n": 0})

        await fiber
        await fiber.update({"n": 1})
        await fiber
        await fiber.update({"n": 2})
        await fiber
        await fiber.update({"n": 3})
        await fiber
        assert calls == [1, 2, 3]

    async def test_can_be_disposed_explicitly(self, root):
        calls: list[int] = []
        disposers: list = []

        def component(ctx: Context, config: dict) -> None:
            disposers.append(ctx.on("internal/update", self.recording(calls)))

        fiber = root.use(component, {"n": 0})

        await fiber
        disposers[0]()
        await fiber.update({"n": 1})
        assert calls == []

    async def test_runs_prepended_listeners_first(self, root):
        order: list[str] = []
        disposer: Any = None

        def component(ctx: Context, config: dict) -> None:
            nonlocal disposer

            def listen(name: str, prepend: bool | None = None):
                return ctx.on(
                    "internal/update",
                    lambda fiber, config, next: (order.append(name), next())[1],
                    EventOptions(prepend=prepend),
                )

            listen("a")
            # reassigned on every load, so that it always refers to the listener in place
            disposer = listen("b", True)
            listen("c")
            listen("d", True)

        fiber = root.use(component, {"n": 0})

        await fiber
        await fiber.update({"n": 1})
        await fiber
        assert order == ["d", "b", "a", "c"]

        order.clear()
        disposer()
        await fiber.update({"n": 2})
        await fiber
        assert order == ["d", "a", "c"]

    async def test_global_listeners_are_not_tied_to_a_child_fiber_reload(self, root):
        global_calls: list[int] = []
        local_calls: list[int] = []
        root.on("internal/update", self.recording(global_calls), EventOptions(global_=True))

        def component(ctx: Context, config: dict) -> None:
            ctx.on("internal/update", self.recording(local_calls))

        fiber = root.use(component, {"n": 0})

        await fiber
        await fiber.update({"n": 1})
        await fiber
        await fiber.update({"n": 2})
        await fiber
        assert global_calls == [1, 2]
        assert local_calls == [1, 2]
