"""Port of ``packages/logger/tests/index.spec.ts``."""

from __future__ import annotations

import asyncio

import pytest

from cordis import Context, Exporter, Logger, LoggerService, Message, Service, SuppressedError

from .utils import Deferred, Symbol, Unhandled, sleep


async def create() -> Context:
    ctx = Context()
    await ctx.use(LoggerService)
    return ctx


@pytest.fixture
async def setup():
    ctx = await create()
    captured: list[Message] = []
    ctx.get("std:logger").exporter(
        Exporter(colors=0, levels={"default": 3}, export=captured.append)
    )
    return ctx, captured


class TestLogger:
    async def test_keeps_the_bounded_buffer_in_place_and_chronological(self):
        ctx = await create()
        logger = ctx.get("std:logger")
        buffer = logger.buffer
        logger.buffer_size = 2
        logger.info("one")
        logger.info("two")
        logger.info("three")
        assert logger.buffer is buffer
        assert [message.args[0] for message in buffer] == ["two", "three"]

        logger.buffer_size = 1
        logger.info("four")
        assert [message.args[0] for message in buffer] == ["four"]

        logger.buffer_size = 0
        logger.info("five")
        assert buffer == []

    async def test_disposes_the_exporter_that_registered_the_disposer(self):
        ctx = await create()
        logger = ctx.get("std:logger")
        logger.exporters.clear()
        first: list[Message] = []
        second: list[Message] = []
        dispose_first = logger.exporter(Exporter(export=first.append))
        dispose_second = logger.exporter(Exporter(export=second.append))

        dispose_first()
        logger.info("test")
        assert first == []
        assert len(second) == 1

        dispose_second()
        logger.info("test")
        assert len(second) == 1

    async def test_uses_fiber_name_when_called_from_outside_any_service(self, setup):
        ctx, captured = setup
        ctx.get("std:logger").debug("hello")
        assert [message.name for message in captured] == ["root"]

    async def test_honours_explicit_name_argument(self, setup):
        ctx, captured = setup
        ctx.get("std:logger")("custom").debug("hello")
        assert [message.name for message in captured] == ["custom"]

    async def test_honours_intercept_name(self, setup):
        ctx, captured = setup
        ctx.intercept("std:logger", {"name": "intercepted"}).get("std:logger").debug("hello")
        assert [message.name for message in captured] == ["intercepted"]

    async def test_uses_service_name_when_called_from_inside_a_service_method_regression(
        self, setup
    ):
        ctx, captured = setup

        class FooService(Service):
            name = "foo:driver"

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def action(self) -> None:
                self.ctx.get("std:logger").debug("from action")

        await ctx.use(FooService)
        ctx.foo.action()
        await sleep()
        names = [message.name for message in captured]
        assert "foo:driver" in names
        assert "root" not in names

    async def test_still_lets_outer_caller_intercept_override_the_service_derived_name(self, setup):
        ctx, captured = setup

        class FooService(Service):
            name = "foo:driver"

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def action(self) -> None:
                self.ctx.get("std:logger").debug("from action")

        await ctx.use(FooService)
        ctx.intercept("std:logger", {"name": "caller-override"}).foo.action()
        await sleep()
        names = [message.name for message in captured]
        assert "caller-override" in names
        assert "foo:driver" not in names

    async def test_uses_the_innermost_service_name_and_restores_the_outer_service(self, setup):
        ctx, captured = setup

        class BarService(Service):
            name = "bar:driver"

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "bar")

            def action(self) -> None:
                self.ctx.get("std:logger").debug("from bar")

        class FooService(Service):
            name = "foo:driver"
            inject = ["bar"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def action(self) -> None:
                self.ctx.bar.action()
                self.ctx.get("std:logger").debug("from foo")

        await ctx.use(BarService)
        await ctx.use(FooService)
        await ctx.inject(["foo"], lambda ctx: ctx.foo.action())

        assert [(message.name, message.args[0]) for message in captured] == [
            ("bar:driver", "from bar"),
            ("foo:driver", "from foo"),
        ]

    async def test_uses_service_name_when_called_from_inside_service_init_unchanged_behaviour(
        self, setup
    ):
        ctx, captured = setup

        class FooService(Service):
            name = "foo:driver"

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            async def init(self) -> None:
                self.ctx.get("std:logger").debug("from init")

        await ctx.use(FooService)
        await sleep()
        assert "foo:driver" in [message.name for message in captured]

    async def test_logs_the_errors_that_the_component_registry_reports_in_its_isolation_realm(
        self, setup
    ):
        ctx, captured = setup
        isolated = ctx.isolate("std:logger")
        await isolated.use(LoggerService)
        others: list[Message] = []
        isolated.get("std:logger").exporter(Exporter(levels={"default": 3}, export=others.append))

        error = RuntimeError("cleanup")

        def foo_bar(ctx: Context) -> None:
            def disposer() -> None:
                raise error

            ctx.effect(lambda: disposer)

        fiber = ctx.use(foo_bar)
        await fiber
        await fiber.dispose()
        messages = [message for message in captured if message.type == "error"]
        assert [(message.name, message.args[0]) for message in messages] == [("foo-bar", error)]
        assert messages[0].fiber() is fiber
        assert [message for message in others if message.type == "error"] == []

    async def test_ignores_an_aggregate_error_whose_errors_array_is_empty(self, setup):
        ctx, captured = setup

        # JS: `new AggregateError([], 'empty aggregate')`. Python's ExceptionGroup rejects empty
        # groups, so the stand-in is built with a member it then hides the way an empty one does.
        class EmptyAggregate(ExceptionGroup):
            @property
            def exceptions(self) -> tuple:
                return ()

        error = EmptyAggregate("empty aggregate", [RuntimeError("hidden")])
        ctx.get("std:logger").warn(error)
        assert captured == []

    async def test_flattens_an_aggregate_error_into_its_members(self, setup):
        ctx, captured = setup
        inner = RuntimeError("inner")
        outer = ExceptionGroup("outer", [inner])
        ctx.get("std:logger").warn(outer)
        assert len(captured) == 1
        assert captured[0].args[0] is inner

    async def test_does_not_flatten_a_plain_error_carrying_errors_or_suppressed_fields(self, setup):
        ctx, captured = setup

        # JS: `Object.assign(new Error('plain1'), { errors: [...] })`: an error of a plain kind
        # that merely carries the attributes of another
        class WithErrors(RuntimeError):
            errors: list[BaseException]

        class WithSuppressed(RuntimeError):
            error: BaseException
            suppressed: BaseException

        with_errors = WithErrors("plain1")
        with_errors.errors = [RuntimeError("a")]
        with_suppressed = WithSuppressed("plain2")
        with_suppressed.error = RuntimeError("b")
        with_suppressed.suppressed = RuntimeError("c")
        ctx.get("std:logger").warn(with_errors)
        ctx.get("std:logger").warn(with_suppressed)
        assert [message.args[0] for message in captured] == [with_errors, with_suppressed]

    async def test_flattens_a_suppressed_error_chain_in_occurrence_order(self, setup):
        ctx, captured = setup
        e1 = RuntimeError("first")
        e2 = RuntimeError("second")
        e3 = RuntimeError("third")
        ctx.get("std:logger").warn(SuppressedError(e3, SuppressedError(e2, e1)))
        assert [message.args[0] for message in captured] == [e1, e2, e3]

    async def test_logs_every_error_of_a_cyclic_suppressed_error_once(self, setup):
        ctx, captured = setup
        a = RuntimeError("a")
        err = SuppressedError(a, None)
        err.suppressed = err
        ctx.get("std:logger").warn(err)  # does not throw
        assert [message.args[0] for message in captured] == [a]

    async def test_logs_every_error_of_a_cyclic_cause_chain_once(self, setup):
        ctx, captured = setup
        a = RuntimeError("a")
        b = RuntimeError("b")
        b.__cause__ = a
        a.__cause__ = b
        ctx.get("std:logger").warn(a)  # does not throw
        assert [message.args[0] for message in captured] == [b, a]

    async def test_expands_the_other_errors_when_one_cannot_be_inspected(self, setup):
        ctx, captured = setup

        # JS: an error whose `cause` getter throws
        class BrokenCause(RuntimeError):
            @property
            def __cause__(self):
                raise RuntimeError("broken cause")

            @__cause__.setter
            def __cause__(self, value):
                raise RuntimeError("broken cause")

        broken = BrokenCause("broken")
        outer = RuntimeError("outer")
        outer.__cause__ = broken
        sibling = RuntimeError("sibling")
        ctx.get("std:logger").warn(ExceptionGroup("aggregate", [outer, sibling]))
        assert [message.args[0] for message in captured] == [broken, outer, sibling]

    async def test_logs_a_single_value_that_cannot_be_inspected_as_itself(self, setup):
        ctx, captured = setup

        # JS: a revoked proxy, whose prototype cannot be had
        class Revoked:
            @property
            def __class__(self):
                raise RuntimeError("revoked")

        proxy = Revoked()
        ctx.get("std:logger").error(proxy)  # does not throw
        # a revoked proxy cannot be compared structurally
        assert [message.args[0] is proxy for message in captured] == [True]

    async def test_logs_a_cause_shared_by_aggregated_errors_once(self, setup):
        ctx, captured = setup
        cause = RuntimeError("cause")
        x = RuntimeError("x")
        x.__cause__ = cause
        y = RuntimeError("y")
        y.__cause__ = cause
        ctx.get("std:logger").warn(ExceptionGroup("aggregate", [x, y]))
        assert [message.args[0] for message in captured] == [cause, x, y]


class TestExporterFailures:
    @staticmethod
    def failing(ctx: Context, should_fail) -> list[Message]:
        """An exporter of `ctx` that fails on the messages `should_fail` accepts; returns what it
        delivered."""
        received: list[Message] = []

        def export(message: Message) -> None:
            if should_fail(message):
                raise RuntimeError(f"cannot export {message.args[0]}")
            received.append(message)

        ctx.get("std:logger").exporter(Exporter(levels={"default": 3}, export=export))
        return received

    @staticmethod
    def capture(ctx: Context) -> list[Message]:
        captured: list[Message] = []
        ctx.get("std:logger").exporter(Exporter(levels={"default": 3}, export=captured.append))
        return captured

    @staticmethod
    def is_report(message: Message) -> bool:
        return message.name == "logger"

    def reports(self, captured: list[Message]) -> list[Message]:
        return [message for message in captured if self.is_report(message)]

    async def test_reports_a_failure_to_every_exporter_after_the_message(self):
        ctx = await create()
        received = self.failing(ctx, lambda message: message.args[0] == "bad")
        captured = self.capture(ctx)

        ctx.get("std:logger").info("bad")  # does not throw
        assert [(message.name, message.type, str(message.args[0])) for message in captured] == [
            ("root", "info", "bad"),
            # JS: `String(error)` carries the class name, i.e. `Error: cannot export bad`
            ("logger", "error", "cannot export bad"),
        ]
        assert [str(message.args[0]) for message in received] == ["cannot export bad"]

    async def test_reports_a_persistent_failure_once_until_the_exporter_delivers_a_message(self):
        ctx = await create()
        broken = True

        def should_fail(message: Message) -> bool:
            # the exporter cannot deliver ordinary messages, but can deliver reports
            return broken and not self.is_report(message)

        self.failing(ctx, should_fail)
        captured = self.capture(ctx)

        ctx.get("std:logger").info("one")
        ctx.get("std:logger").info("two")
        assert len(self.reports(captured)) == 1

        broken = False
        ctx.get("std:logger").info("three")
        broken = True
        ctx.get("std:logger").info("four")
        assert len(self.reports(captured)) == 2

    async def test_orders_failures_by_message_rather_than_by_settlement(self):
        ctx = await create()

        def export(message: Message):
            # a delivered export settles asynchronously, while a failed export throws synchronously
            if message.args[0] != "good":
                raise RuntimeError(f"cannot export {message.args[0]}")
            return asyncio.sleep(0)

        ctx.get("std:logger").exporter(Exporter(levels={"default": 3}, export=export))
        captured = self.capture(ctx)

        ctx.get("std:logger").info("good")
        ctx.get("std:logger").info("bad")
        await sleep()
        ctx.get("std:logger").info("worse")
        assert [str(m.args[0]) for m in self.reports(captured)] == ["cannot export bad"]

    async def test_reports_failures_that_settle_after_a_later_delivery_once(self):
        ctx = await create()
        pending: list[Deferred] = []

        def export(message: Message):
            if message.args[0] == "delivered":
                return None
            task = Deferred()
            pending.append(task)
            return task.promise

        ctx.get("std:logger").exporter(Exporter(levels={"default": 3}, export=export))
        captured = self.capture(ctx)

        for _ in range(10):
            ctx.get("std:logger").info("pending")
        ctx.get("std:logger").info("delivered")
        for task in pending:
            task.reject(RuntimeError("late"))
        await sleep()
        assert len(self.reports(captured)) == 1

    async def test_reports_each_run_of_failures_once_when_they_settle_out_of_order(self):
        ctx = await create()
        pending: dict[str, Deferred] = {}

        def export(message: Message):
            label = message.args[0]
            if label == "s":
                return None
            pending[label] = Deferred()
            return pending[label].promise

        ctx.get("std:logger").exporter(Exporter(levels={"default": 3}, export=export))
        captured = self.capture(ctx)

        # two runs of failures, a-b and c-d, separated by a delivery
        for label in ["a", "b", "s", "c", "d"]:
            ctx.get("std:logger").info(label)
        for label in ["a", "c", "b", "d"]:
            pending[label].reject(RuntimeError(label))
        await sleep()
        assert len(self.reports(captured)) == 2

    async def test_reports_an_asynchronous_failure(self):
        ctx = await create()

        async def export(message: Message) -> None:
            raise RuntimeError(f"cannot export {message.args[0]}")

        ctx.get("std:logger").exporter(Exporter(levels={"default": 3}, export=export))
        captured = self.capture(ctx)
        unhandled = Unhandled()
        try:
            ctx.get("std:logger").info("one")
            ctx.get("std:logger").info("two")
            await sleep()
            unhandled.collect()
            reports = [str(m.args[0]) for m in self.reports(captured)]
            assert reports == ["cannot export one"]
            assert unhandled.calls == []
        finally:
            unhandled.off()

    async def test_isolates_an_exporter_whose_levels_cannot_be_read(self):
        ctx = await create()

        # JS: an exporter whose `levels` getter throws
        class BrokenLevels:
            @property
            def levels(self):
                raise RuntimeError("broken levels")

            def export(self, message: Message) -> None:
                pass

        ctx.get("std:logger").exporter(BrokenLevels())
        captured = self.capture(ctx)

        ctx.get("std:logger").info("message")
        assert [str(message.args[0]) for message in captured] == ["message", "broken levels"]


class TestFormat:
    exporter = Exporter(colors=0, export=lambda message: None)

    def format(self, *args) -> str:
        return Logger.format(self.exporter, Message(0, 0, "", "info", 0, list(args)))

    def test_serializes_circular_references_and_bigints(self):
        # JS: `id: 1n`, a bigint, which JSON writes as a string; Python has none, and an `int` is a
        # number of JSON
        value = {"id": 1, "shared": {"a": 1}}
        value["self"] = value
        value["other"] = value["shared"]
        assert self.format("%o", value) == (
            '{"id":1,"shared":{"a":1},"self":"[Circular]","other":{"a":1}}'
        )

    def test_does_not_throw_on_unformattable_values(self):
        # JS: an object whose `toJSON()` throws
        class Broken:
            @property
            def __dict__(self):
                raise RuntimeError("broken")

        broken = Broken()
        assert self.format("%o", broken) == "[object Object]"
        assert self.format("value", broken, Symbol("foo")) == "value [object Object] Symbol(foo)"

        # JS: an object without a prototype, which `String()` cannot format either
        class NoText(Broken):
            def __str__(self):
                raise RuntimeError("broken")

            __repr__ = __str__

        assert self.format("%o", NoText()) == "[unformattable]"

    def test_does_not_reveal_a_value_whose_custom_formatter_throws(self):
        def broken(*args):
            raise RuntimeError("broken")

        exporter = Exporter(formatters={"x": broken, "o": broken}, export=lambda message: None)

        def format(*args) -> str:
            return Logger.format(exporter, Message(0, 0, "", "info", 0, list(args)))

        assert format("secret=%x", "value") == "secret=[unformattable]"
        assert format("secret", {"value": 1}) == "secret [unformattable]"
