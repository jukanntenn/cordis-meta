"""Port of ``packages/core/tests/events.spec.ts``."""

from __future__ import annotations

import asyncio
import inspect
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any

import pytest

from cordis import (
    Context,
    EffectMetadata,
    EventEmitter,
    EventEmitterOptions,
    EventOptions,
    Fiber,
    FiberError,
    Service,
)

from .utils import (
    EventService,
    Filter,
    Session,
    Symbol,
    Unhandled,
    capture_errors,
    event,
    mock,
)

if TYPE_CHECKING:
    from collections.abc import Callable


async def wait(value):
    """JS: `await value`, which also accepts what is not a promise."""
    await asyncio.sleep(0)
    if inspect.isawaitable(value):
        return await value
    return value


NEXT_TWICE = r"next\(\) called multiple times"
FAILED = 'one or more listeners of event "custom-event" failed'


@pytest.fixture
async def events() -> Context:
    """JS: `setup()`: a root context with the test service ``ctx.events`` loaded."""
    root = Context()
    await root.use(EventService)
    return root


class Ticker(Service):
    """A service hosting an emitter of its own, of which `on` is mixed in (JS: `Ticker`)."""

    def __init__(self, ctx: Context, options: EventEmitterOptions | None = None) -> None:
        super().__init__(ctx, "ticker")
        self.items: list[int] = []
        self.events = EventEmitter(ctx, options)

    def tick(self, value: int) -> None:
        self.events.emit("tick", value)

    def create(self) -> Plain:
        return Plain(self.ctx)

    if TYPE_CHECKING:
        # JS: `interface Ticker extends Pick<EventEmitter<TickEvents>, 'on'> {}`: the methods
        # `EventEmitter.mixin()` defines below
        on: Callable[..., Any]


EventEmitter.mixin(Ticker, "events", ["on"])


class Plain:
    """A host without tracker: an object holding an emitter (JS: `Plain`)."""

    def __init__(self, ctx: Context, options: EventEmitterOptions | None = None) -> None:
        self.events = EventEmitter(ctx, options)

    def tick(self, value: int) -> None:
        self.events.emit("tick", value)

    if TYPE_CHECKING:
        # JS: `interface Plain extends Pick<EventEmitter<TickEvents>, 'on' | 'once'> {}`
        on: Callable[..., Any]
        once: Callable[..., Any]


EventEmitter.mixin(Plain, "events", ["on", "once"])


def get_contexts(events: Any, name: Any) -> list[Context]:
    """The contexts of the listeners of `name`, as passed to `Context.filter`."""

    def flt(ctx: Context) -> bool:
        contexts.append(ctx)
        return False

    contexts: list[Context] = []
    events.emit(SimpleNamespace(filter=flt), name)
    return contexts


async def expect_owner(events: Any, name: Any, caller: Context) -> None:
    """The listener of `name` belongs to `caller`, and is removed when the fiber of `caller`
    unloads."""
    contexts = get_contexts(events, name)
    assert len(contexts) == 1
    assert contexts[0] is caller
    await caller.fiber.dispose()
    assert len(get_contexts(events, name)) == 0


def raising(*args) -> None:
    raise RuntimeError("test")


class TestEvents:
    async def test_supports_symbol_event_names_across_dispatch_modes(self, events: Context):
        sym = Symbol("event")
        emitter = EventEmitter(events)
        callback = mock(lambda value: value)
        dispose = emitter.on(sym, callback)

        emitter.emit(sym, 1)
        assert emitter.bail(sym, 2) == 2
        assert await emitter.bail_async(sym, 3) == 3
        await emitter.emit_async(sym, 4)
        assert [call.args[0] for call in callback.calls] == [1, 2, 3, 4]

        dispose()
        emitter.emit(sym, 5)
        assert callback.call_count == 4

    async def test_forwards_deprecated_dispatch_methods_to_their_replacements(
        self, events: Context
    ):
        emitter = EventEmitter(events)
        callback = mock(lambda value: value)
        emitter.on("test/value", callback)
        emitter.on("test/cascade", lambda value, next: value + next())

        await emitter.parallel("test/value", 1)  # ty: ignore[deprecated]
        assert await emitter.serial("test/value", 2) == 2  # ty: ignore[deprecated]
        assert emitter.waterfall("test/cascade", 1, lambda: 2) == 3  # ty: ignore[deprecated]
        assert [call.args[0] for call in callback.calls] == [1, 2]

    async def test_forwards_deprecated_event_methods_of_the_context_to_the_global_events(
        self, root: Context
    ):
        callback = mock()
        once = mock()

        def component(ctx: Context) -> None:
            ctx.on(event, callback)
            ctx.once(event, once)
            ctx.on("test/value", lambda value: value)
            ctx.on("test/cascade", lambda value, next: value + next())

        fiber = root.plugin(component)
        await fiber

        root.emit(event)
        await root.parallel(event)
        assert callback.call_count == 2
        assert once.call_count == 1
        assert root.bail("test/value", 3) == 3
        assert await root.serial("test/value", 4) == 4
        assert root.waterfall("test/cascade", 1, lambda: 2) == 3

        # the listeners belong to the component that registers them
        await fiber.dispose()
        root.emit(event)
        assert callback.call_count == 2

    async def test_supports_symbol_event_names_with_once(self, events: Context):
        sym = Symbol("once")
        emitter = EventEmitter(events)
        callback = mock()
        emitter.once(sym, callback)

        emitter.emit(sym)
        emitter.emit(sym)
        assert callback.call_count == 1

    async def test_treats_prototype_property_names_as_ordinary_events(self, events: Context):
        # dispatching an unregistered name must not reach `Object.prototype`
        events.events.emit("toString")

        for name in ("__proto__", "toString", "constructor"):
            callback = mock()
            dispose = events.events.on(name, callback)

            events.events.emit(name)
            assert callback.call_count == 1, name
            dispose()
            events.events.emit(name)
            assert callback.call_count == 1, name
            assert name not in events.events._events._hooks, name

    async def test_registers_a_listener_as_an_effect_labeled_with_the_event_name(
        self, events: Context
    ):
        events.events.on(event, lambda: None)
        assert EffectMetadata(label='ctx.on("custom-event")', children=[]) in (
            events.fiber.get_effects()
        )

    async def test_rejects_listeners_of_a_fiber_that_is_not_live(self, events: Context):
        # the service as accessed by the component
        captured: list = []

        fiber = events.inject(["events"], lambda ctx: captured.append(ctx.events))
        await fiber
        await fiber.dispose()
        with pytest.raises(FiberError) as info:
            captured[0].on(event, lambda: None)
        assert info.value.code == FiberError.Code.NOT_LIVE
        assert len(get_contexts(events.events, event)) == 0

    async def test_removes_empty_event_buckets_after_disposal(self, events: Context):
        first = events.events.on(event, lambda: None)
        second = events.events.on(event, lambda: None)

        first()
        assert event in events.events._events._hooks
        second()
        assert event not in events.events._events._hooks

    async def test_on(self, events: Context):
        callback = mock()
        dispose = events.events.on(event, callback)
        events.events.emit(event)
        assert callback.call_count == 1
        events.events.emit(event)
        assert callback.call_count == 2
        dispose()
        events.events.emit(event)
        assert callback.call_count == 2

    async def test_on_inserts_prepended_listeners_first(self, events: Context):
        order: list[str] = []

        def listen(name: str, prepend: bool | None = None):
            return events.events.on(
                event, lambda: order.append(name), EventOptions(prepend=prepend)
            )

        listen("a")
        dispose = listen("b", True)
        listen("c")
        listen("d", True)

        events.events.emit(event)
        assert order == ["d", "b", "a", "c"]
        order.clear()
        dispose()
        events.events.emit(event)
        assert order == ["d", "a", "c"]

    async def test_once(self, events: Context):
        callback = mock()
        dispose = events.events.once(event, callback)
        events.events.emit(event)
        assert callback.call_count == 1
        events.events.emit(event)
        assert callback.call_count == 1
        dispose()
        events.events.emit(event)
        assert callback.call_count == 1

    async def test_once_runs_once_when_an_earlier_listener_emits_recursively(self, events: Context):
        nested = False

        def listener() -> None:
            nonlocal nested
            if nested:
                return
            nested = True
            events.events.emit(event)

        events.events.on(event, listener)
        callback = mock()
        events.events.once(event, callback)

        events.events.emit(event)
        assert callback.call_count == 1

    async def test_once_runs_once_across_concurrent_bail_async_dispatches(self, events: Context):
        barrier: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        events.events.on(event, lambda: barrier)
        callback = mock()
        events.events.once(event, callback)

        first = events.events.bail_async(event)
        second = events.events.bail_async(event)
        barrier.set_result(None)
        await asyncio.gather(first, second)
        assert callback.call_count == 1

    @pytest.mark.parametrize("mode", ["emit", "emit_async", "bail", "bail_async"])
    async def test_skips_listeners_removed_during_dispatch(self, events: Context, mode):
        disposers: list = []

        def remover():
            disposers[0]()

        events.events.on(event, remover)
        removed = mock()
        disposers.append(events.events.on(event, removed))
        remaining = mock()
        events.events.on(event, remaining)

        await wait(getattr(events.events, mode)(event))
        assert removed.call_count == 0
        assert remaining.call_count == 1

    @pytest.mark.parametrize("mode", ["emit", "emit_async", "bail", "bail_async"])
    async def test_defers_added_listeners_until_the_next_dispatch(self, events: Context, mode):
        added = mock()

        def adder():
            events.events.on(event, added)

        events.events.on(event, adder)

        await wait(getattr(events.events, mode)(event))
        assert added.call_count == 0
        await wait(getattr(events.events, mode)(event))
        assert added.call_count == 1

    async def test_skips_a_listener_disposed_by_an_earlier_component_during_dispatch(
        self, events: Context
    ):
        child: Fiber

        async def listener():
            await child.dispose()

        events.events.on(event, listener)
        removed = mock()
        child = events.inject(["events"], lambda ctx: ctx.events.on(event, removed))
        await child

        await events.events.bail_async(event)
        assert removed.call_count == 0

    async def test_cascade_continues_past_a_removed_listener(self, events: Context):
        disposers: list = []

        def first(value, next):
            disposers[0]()
            return value + next()

        events.events.on("test/cascade", first)
        removed = mock(lambda value, next: value + next())
        disposers.append(events.events.on("test/cascade", removed))
        remaining = mock(lambda value, next: value + next())
        events.events.on("test/cascade", remaining)
        terminal = mock(lambda: 2)

        assert events.events.cascade("test/cascade", 1, terminal) == 4
        assert removed.call_count == 0
        assert remaining.call_count == 1
        assert terminal.call_count == 1

    async def test_cascade_defers_added_listeners_until_the_next_dispatch(self, events: Context):
        added = mock(lambda value, next: value + next())

        def listener(value, next):
            events.events.on("test/cascade", added)
            return next()

        events.events.on("test/cascade", listener)

        assert events.events.cascade("test/cascade", 1, lambda: 2) == 2
        assert added.call_count == 0
        assert events.events.cascade("test/cascade", 1, lambda: 2) == 3
        assert added.call_count == 1

    async def test_cascade_continues_after_a_recursive_dispatch_has_consumed_a_once_listener(
        self, events: Context
    ):
        nested = False

        def listener(value, next):
            nonlocal nested
            if not nested:
                nested = True
                events.events.cascade("test/cascade", value, lambda: 2)
            return next()

        events.events.on("test/cascade", listener)
        once = mock(lambda value, next: value + next())
        events.events.once("test/cascade", once)
        events.events.on("test/cascade", lambda value, next: value + next())

        assert events.events.cascade("test/cascade", 1, lambda: 2) == 3
        assert once.call_count == 1

    async def test_emit_async(self, events: Context):
        await events.events.emit_async(event)
        callback = mock()
        events.extend(Filter(True)).events.on(event, callback)

        await events.events.emit_async(event)
        assert callback.call_count == 1
        await events.events.emit_async(Session(False), event)
        assert callback.call_count == 1
        await events.events.emit_async(Session(True), event)
        assert callback.call_count == 2

        # a rejecting listener must not short-circuit the others
        settled = False

        async def rejecting() -> None:
            nonlocal settled
            await asyncio.sleep(0)
            settled = True
            raise RuntimeError("async")

        dispose = events.events.on(event, rejecting)
        callback.mock_implementation(raising)
        with pytest.raises(ExceptionGroup) as info:
            await events.events.emit_async(event)
        error = info.value
        assert error.args[0] == FAILED
        assert sorted(str(reason) for reason in error.exceptions) == ["async", "test"]
        assert settled is True
        dispose()

    async def test_emit_async_labels_symbol_events(self, events: Context):
        sym = Symbol("emitAsync")
        emitter = EventEmitter(events)
        emitter.on(sym, raising)
        with pytest.raises(ExceptionGroup) as info:
            await emitter.emit_async(sym)
        assert info.value.args[0] == "one or more listeners of event Symbol(emitAsync) failed"

    async def test_emit(self, events: Context):
        events.events.emit(event)
        callback = mock()
        events.extend(Filter(True)).events.on(event, callback)

        events.events.emit(event)
        assert callback.call_count == 1
        events.events.emit(Session(False), event)
        assert callback.call_count == 1
        events.events.emit(Session(True), event)
        assert callback.call_count == 2

        callback.mock_implementation(raising)
        with pytest.raises(ExceptionGroup):
            events.events.emit(event)

    async def test_emit_runs_every_listener_and_throws_synchronous_errors_together(
        self, events: Context
    ):
        callback = mock()

        def fail(message: str):
            def listener() -> None:
                raise RuntimeError(message)

            return listener

        events.events.on(event, fail("foo"))
        events.events.on(event, callback)
        events.events.on(event, fail("bar"))
        error: Any = None
        try:
            events.events.emit(event)
        except ExceptionGroup as e:
            error = e
        assert isinstance(error, ExceptionGroup)
        assert error.args[0] == FAILED
        assert [str(reason) for reason in error.exceptions] == ["foo", "bar"]
        assert callback.call_count == 1

    async def test_emit_reports_asynchronous_errors_of_listeners(self, events: Context):
        errors = capture_errors(events)
        reason = RuntimeError("async")

        async def listener() -> None:
            raise reason

        fiber = events.inject(["events"], lambda ctx: ctx.events.on(event, listener))
        await fiber
        unhandled = Unhandled()
        try:
            events.events.emit(event)  # does not throw
            await asyncio.sleep(0)
            assert [e.error for e in errors] == [reason]
            assert errors[0].fiber is fiber
            unhandled.collect()
            assert len(unhandled.calls) == 0
        finally:
            unhandled.off()

    async def test_drops_errors_of_the_listeners_of_the_error_event(self, events: Context):
        def fail(message: str):
            def listener(*args) -> None:
                raise RuntimeError(message)

            return listener

        async def fail_async(*args) -> None:
            raise RuntimeError("async")

        events._components.on("error", fail("sync"))
        events._components.on("error", fail_async)
        errors = capture_errors(events)
        reason = RuntimeError("listener")

        async def listener() -> None:
            raise reason

        events.events.on(event, listener)
        unhandled = Unhandled()
        try:
            events.events.emit(event)
            await asyncio.sleep(0)
            assert [e.error for e in errors] == [reason]
            unhandled.collect()
            assert len(unhandled.calls) == 0
        finally:
            unhandled.off()

    async def test_bail_async(self, events: Context):
        events.events.bail_async(event)
        callback = mock()
        events.extend(Filter(True)).events.on(event, callback)

        events.events.bail_async(event)
        assert callback.call_count == 1
        events.events.bail_async(Session(False), event)
        assert callback.call_count == 1
        events.events.bail_async(Session(True), event)
        assert callback.call_count == 2

        last = mock(lambda: "last")
        events.events.on(event, last)
        callback.mock_implementation(lambda: None)
        assert await events.events.bail_async(event) == "last"
        callback.mock_implementation(lambda: False)
        assert await events.events.bail_async(event) is False
        assert last.call_count == 1

        def fail() -> None:
            raise RuntimeError("message")

        callback.mock_implementation(fail)
        with pytest.raises(RuntimeError, match="message"):
            await events.events.bail_async(event)

    async def test_bail(self, events: Context):
        events.events.bail(event)
        callback = mock()
        events.extend(Filter(True)).events.on(event, callback)

        events.events.bail(event)
        assert callback.call_count == 1
        events.events.bail(Session(False), event)
        assert callback.call_count == 1
        events.events.bail(Session(True), event)
        assert callback.call_count == 2

        last = mock(lambda: "last")
        events.events.on(event, last)
        callback.mock_implementation(lambda: None)
        assert events.events.bail(event) == "last"
        callback.mock_implementation(lambda: False)
        assert events.events.bail(event) is False
        assert last.call_count == 1

        def fail() -> None:
            raise RuntimeError("message")

        callback.mock_implementation(fail)
        with pytest.raises(RuntimeError, match="message"):
            events.events.bail(event)

    async def test_cascade(self, events: Context):
        cb1 = mock(lambda value, next: value + next())
        events.events.on("test/cascade", cb1)
        cb2 = mock(lambda value, next: value + next())
        events.events.on("test/cascade", cb2)

        assert events.events.cascade("test/cascade", 1, lambda: 2) == 4
        assert cb1.call_count == 1
        assert cb2.call_count == 1
        cb1.reset_mock()
        cb2.reset_mock()

        cb3 = mock(lambda value, next: value)
        events.events.on("test/cascade", cb3)
        cb4 = mock(lambda value, next: value + next())
        events.events.on("test/cascade", cb4)
        assert events.events.cascade("test/cascade", 1, lambda: 2) == 3
        assert cb1.call_count == 1
        assert cb2.call_count == 1
        assert cb3.call_count == 1
        assert cb4.call_count == 0

    async def test_cascade_rejects_duplicate_next(self, events: Context):
        terminal = mock(lambda: 2)

        def twice(value, next):
            next()
            return next()

        callback = mock(twice)
        events.events.on("test/cascade", callback)

        with pytest.raises(RuntimeError, match=NEXT_TWICE):
            events.events.cascade("test/cascade", 1, terminal)
        assert callback.call_count == 1
        assert terminal.call_count == 1

    async def test_cascade_rejects_continuations_from_outer_frames(self, events: Context):
        calls: list[str] = []
        outer_next: list = []

        def first(value, next):
            outer_next.append(next)
            calls.append("first")
            return next()

        def second(value, next):
            calls.append("second")
            return next()

        events.events.on("test/cascade", first)
        events.events.on("test/cascade", second)

        def terminal():
            calls.append("terminal")
            return outer_next[0]()

        with pytest.raises(RuntimeError, match=NEXT_TWICE):
            events.events.cascade("test/cascade", 1, terminal)
        assert calls == ["first", "second", "terminal"]

    async def test_cascade_rejects_duplicate_next_after_awaiting(self, events: Context):
        terminal = mock(lambda: 2)

        async def listener(value, next):
            result = await wait(next())
            with pytest.raises(RuntimeError, match=NEXT_TWICE):
                next()
            return value + result

        events.events.on("test/async-cascade", listener)

        assert await events.events.cascade("test/async-cascade", 1, terminal) == 3
        assert terminal.call_count == 1

    async def test_cascade_supports_nested_async_calls(self, events: Context):
        terminal = mock(lambda: 2)

        async def nested(value, next):
            result = await wait(next())
            if value == 1:
                return result + await events.events.cascade("test/async-cascade", 2, terminal)
            return result

        callback = mock(nested)
        events.events.on("test/async-cascade", callback)

        assert await events.events.cascade("test/async-cascade", 1, terminal) == 4
        assert callback.call_count == 2
        assert terminal.call_count == 2


class TestEventEmitter:
    class TestMixin:
        async def test_defines_only_the_given_methods_on_the_prototype(self):
            root = Context()
            await root.use(Ticker)
            assert callable(root.ticker.on)
            assert not hasattr(root.ticker, "once")
            assert not hasattr(root.ticker, "emit")

        def test_rejects_a_method_that_the_prototype_already_defines(self):
            class Host:
                def on(self) -> None: ...

            with pytest.raises(RuntimeError):
                EventEmitter.mixin(Host, "events", ["on"])

    class TestOwnerContext:
        async def test_is_the_accessing_context_through_a_mixin_method_of_a_service_host(self):
            root = Context()
            await root.use(Ticker)
            callers: list[Context] = []

            def component(ctx: Context) -> None:
                callers.append(ctx)
                ctx.ticker.on("tick", lambda: None)

            await root.inject(["ticker"], component)
            await expect_owner(root.ticker.events, "tick", callers[0])

        async def test_is_the_accessing_context_through_a_mixin_method_of_a_host_without_shadow(
            self,
        ):
            root = Context()
            callers: list[Context] = []

            def component(ctx: Context) -> None:
                callers.append(ctx)
                ctx._components.on("status", lambda: None)

            await root.use(component)
            await expect_owner(root._components._events, "status", callers[0])

        async def test_is_the_accessing_context_through_the_emitter_held_as_a_field_of_a_service_host(  # noqa: E501
            self,
        ):
            root = Context()
            await root.use(Ticker)
            callers: list[Context] = []

            def component(ctx: Context) -> None:
                callers.append(ctx)
                ctx.ticker.events.on("tick", lambda: None)

            await root.inject(["ticker"], component)
            await expect_owner(root.ticker.events, "tick", callers[0])

        async def test_is_the_constructing_context_for_a_host_without_tracker(self):
            root = Context()
            callers: list[Context] = []
            plains: list[Plain] = []

            def component(ctx: Context) -> None:
                callers.append(ctx)
                plains.append(Plain(ctx))

            await root.use(component)
            plains[0].on("tick", lambda: None)
            await expect_owner(plains[0].events, "tick", callers[0])

        async def test_is_the_calling_context_for_a_host_without_tracker_created_by_a_service_method(  # noqa: E501
            self,
        ):
            root = Context()
            await root.use(Ticker)
            callers: list[Context] = []
            plains: list[Plain] = []

            def component(ctx: Context) -> None:
                callers.append(ctx)
                plains.append(ctx.ticker.create())

            await root.inject(["ticker"], component)
            plains[0].on("tick", lambda: None)
            await expect_owner(plains[0].events, "tick", callers[0])

        async def test_is_passed_to_register_as_this(self):
            root = Context()
            owners: list[Context] = []

            def register(ctx: Context, name, listener, options, next):
                owners.append(ctx)
                return next()

            await root.use(Ticker, EventEmitterOptions(register=register))
            callers: list[Context] = []

            def component(ctx: Context) -> None:
                callers.append(ctx)
                ctx.ticker.on("tick", lambda: None)

            await root.inject(["ticker"], component)
            assert len(owners) == 1
            assert owners[0] is callers[0]

    class TestRegister:
        async def test_replaces_the_listener_passed_to_the_default_registration(self):
            root = Context()

            def register(ctx, name, listener, options, next):
                return next(lambda value: listener(value * 10), options)

            await root.use(Ticker, EventEmitterOptions(register=register))
            calls: list[int] = []
            root.ticker.on("tick", lambda value: calls.append(value))
            root.ticker.tick(1)
            assert calls == [10]

        async def test_runs_after_the_default_registration(self):
            root = Context()

            class Replay(Ticker):
                def __init__(self, ctx: Context) -> None:
                    def register(ctx, name, listener, options, next):
                        dispose = next()
                        if name != "each":
                            return dispose
                        try:
                            for item in self.items:
                                listener(item)
                            return dispose
                        except BaseException:
                            dispose()
                            raise

                    super().__init__(ctx, EventEmitterOptions(register=register))
                    self.items.extend([1, 2])

            await root.use(Replay)
            calls: list[int] = []
            root.ticker.on("each", lambda value: calls.append(value))
            root.ticker.events.emit("each", 3)
            assert calls == [1, 2, 3]

        async def test_calls_a_once_listener_only_for_the_first_replay_during_registration(self):
            root = Context()
            plains: list[Plain] = []

            def register(ctx, name, listener, options, next):
                dispose = next()
                listener(1)
                listener(2)
                return dispose

            def component(ctx: Context) -> None:
                plains.append(Plain(ctx, EventEmitterOptions(register=register)))

            await root.use(component)
            calls: list[int] = []
            plains[0].once("tick", lambda value: calls.append(value))
            plains[0].tick(3)
            assert calls == [1]

        async def test_replaces_the_default_registration_without_calling_next(self):
            root = Context()

            def disposer() -> None: ...

            await root.use(Ticker, EventEmitterOptions(register=lambda *args: disposer))
            calls: list[int] = []
            assert root.ticker.on("tick", lambda value: calls.append(value)) is disposer
            root.ticker.tick(1)
            assert calls == []

    class TestDeprecatedInternalEvents:
        HOSTS = {
            "fiber": lambda root: root.fiber._events,
            "components": lambda root: root._components._events,
            "services": lambda root: root._services._events,
        }

        @pytest.mark.parametrize(
            ("name", "host", "event"),
            [
                ("internal/update", "fiber", "update"),
                ("internal/fiber", "components", "fiber"),
                ("internal/replace", "components", "replace"),
                ("internal/status", "components", "status"),
                ("internal/get", "services", "get"),
                ("internal/set", "services", "set"),
                ("internal/service", "services", "service"),
            ],
        )
        def test_forwards_name_to_the_host_event_event(self, root: Context, name, host, event):
            host_events = TestEventEmitter.TestDeprecatedInternalEvents.HOSTS[host](root)
            count = len(get_contexts(host_events, event))
            root.on(name, lambda: None)
            assert len(get_contexts(host_events, event)) == count + 1

        async def test_keeps_the_global_option_of_a_forwarded_listener(self, root: Context):
            names: list[str] = []
            # JS: `(name) => { names.push(name) }`; the dispatch carries a `thisArg`
            root.on(
                "internal/service",
                lambda this, name: names.append(name),
                EventOptions(global_=True),
            )
            await root.isolate("foo").use(lambda ctx: ctx.provide("foo", {}))
            assert "foo" in names
