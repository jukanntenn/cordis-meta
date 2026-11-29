"""Port of ``packages/core/tests/logger.spec.ts``."""

from __future__ import annotations

import pytest

from cordis import Context, Exporter, Service

from .utils import sleep


@pytest.fixture
def setup():
    ctx = Context()
    captured: list = []
    ctx.logger.exporter(Exporter(colors=0, levels={"default": 3}, export=captured.append))
    return ctx, captured


class TestLogger:
    def test_keeps_the_bounded_buffer_in_place_and_chronological(self):
        ctx = Context()
        buffer = ctx.logger.buffer
        ctx.logger.buffer_size = 2
        ctx.logger.info("one")
        ctx.logger.info("two")
        ctx.logger.info("three")
        assert ctx.logger.buffer is buffer
        assert [message.args[0] for message in buffer] == ["two", "three"]

        ctx.logger.buffer_size = 1
        ctx.logger.info("four")
        assert [message.args[0] for message in buffer] == ["four"]

        ctx.logger.buffer_size = 0
        ctx.logger.info("five")
        assert buffer == []

    def test_disposes_the_exporter_that_registered_the_disposer(self):
        ctx = Context()
        ctx.logger.exporters.clear()
        first: list = []
        second: list = []
        dispose_first = ctx.logger.exporter(Exporter(export=first.append))
        dispose_second = ctx.logger.exporter(Exporter(export=second.append))

        dispose_first()
        ctx.logger.info("test")
        assert first == []
        assert len(second) == 1

        dispose_second()
        ctx.logger.info("test")
        assert len(second) == 1

    def test_uses_fiber_name_when_called_from_outside_any_service(self, setup):
        ctx, captured = setup
        ctx.logger.debug("hello")
        assert [message.name for message in captured] == ["root"]

    def test_honours_explicit_name_argument(self, setup):
        ctx, captured = setup
        ctx.logger("custom").debug("hello")
        assert [message.name for message in captured] == ["custom"]

    def test_honours_intercept_name(self, setup):
        ctx, captured = setup
        ctx.intercept("logger", {"name": "intercepted"}).logger.debug("hello")
        assert [message.name for message in captured] == ["intercepted"]

    async def test_uses_service_name_when_called_from_inside_a_service_method(self, setup):
        ctx, captured = setup

        class FooService(Service):
            name = "foo:driver"

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def action(self) -> None:
                self.ctx.logger.debug("from action")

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
                self.ctx.logger.debug("from action")

        await ctx.use(FooService)
        ctx.intercept("logger", {"name": "caller-override"}).foo.action()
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
                self.ctx.logger.debug("from bar")

        class FooService(Service):
            name = "foo:driver"
            inject = ["bar"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def action(self) -> None:
                self.ctx.bar.action()
                self.ctx.logger.debug("from foo")

        await ctx.use(BarService)
        await ctx.use(FooService)
        await ctx.inject(["foo"], lambda ctx: ctx.foo.action())

        assert [(message.name, message.args[0]) for message in captured] == [
            ("bar:driver", "from bar"),
            ("foo:driver", "from foo"),
        ]

    async def test_uses_service_name_when_called_from_inside_service_init(self, setup):
        ctx, captured = setup

        class FooService(Service):
            name = "foo:driver"

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            async def init(self) -> None:
                self.ctx.logger.debug("from init")

        await ctx.use(FooService)
        await sleep()
        assert "foo:driver" in [message.name for message in captured]

    def test_logs_an_error_whose_errors_array_is_empty(self, setup):
        ctx, captured = setup

        # JS: an error whose `errors` array is empty. Python's ExceptionGroup rejects empty groups,
        # so the stand-in carries the empty members the way an aggregate does.
        class EmptyAggregate(RuntimeError):
            exceptions: list[BaseException] = []

        error = EmptyAggregate("empty aggregate")
        ctx.logger.warn(error)
        assert len(captured) == 1
        assert captured[0].args[0] is error

    def test_flattens_an_aggregate_error_into_its_members(self, setup):
        ctx, captured = setup
        inner = RuntimeError("inner")
        outer = ExceptionGroup("outer", [inner])
        ctx.logger.warn(outer)
        assert len(captured) == 1
        assert captured[0].args[0] is inner
