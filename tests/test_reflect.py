"""Port of ``packages/core/tests/reflect.spec.ts``."""

import traceback
from pathlib import Path
from types import SimpleNamespace

import pytest

import cordis
from cordis import Context, FiberState

from .utils import capture_logs, mock

SET_WITHOUT_PROVIDE = 'cannot set property "bar" without provide'


def capture(callback):
    try:
        callback()
    except Exception as error:
        return error
    raise AssertionError("expected an access error")


PACKAGE = str(Path(cordis.__file__).parent)


def caller_of(error: BaseException) -> str:
    """The nearest frame outside the framework, i.e. the caller of the failed access.

    JS: the second line of the spliced stack.
    """
    frames = traceback.extract_tb(error.__traceback__)
    assert frames[-1].filename.startswith(PACKAGE), frames[-1]
    caller = next(frame for frame in reversed(frames) if not frame.filename.startswith(PACKAGE))
    return caller.name


class TestReflect:
    def test_context_is(self):
        class SubContext(Context):
            pass

        assert Context.is_(SubContext()) is True

    async def test_access_check(self, root: Context):
        async def component(ctx: Context) -> None:
            ctx.prototype  # does not throw
            ctx.constructor  # does not throw
            with pytest.raises(AttributeError, match='cannot get property "bar" without inject'):
                ctx.bar

            def set_bar() -> None:
                ctx.bar = 0

            with pytest.raises(AttributeError, match=SET_WITHOUT_PROVIDE):
                set_bar()

        await root.use(component)

        def checks(ctx: Context) -> None:
            def set_foo() -> None:
                ctx.foo = 0

            with pytest.raises(AttributeError, match='cannot set property "foo" without provide'):
                set_foo()
            ctx.provide("foo")  # does not throw
            with pytest.raises(RuntimeError, match='service "foo" has been registered at <root>'):
                ctx.provide("foo")
            ctx.foo = 0  # does not throw

        # an anonymous component, so that the message names the root fiber
        await root.use(lambda ctx: checks(ctx))

    async def test_service_injection(self, root: Context):
        logs = capture_logs(root)
        root.mixin("foo", ["bar"])
        root.provide("foo")
        root.set("foo", {"bar": 1})

        # foo is a service
        assert root.get("foo") is not None
        # bar is a mixin
        assert root.get("bar") is None
        # baz is a property
        assert root.extend({"baz": 1}).get("baz") is None

        inner_fibers: list = []

        def component(ctx: Context) -> None:
            def inner(ctx: Context) -> None:
                logs.warn.clear()
                assert ctx.baz == 2
                assert len(logs.warn) == 0

            inner_fibers.append(ctx.extend({"baz": 2}).use(inner))

        # awaited, unlike upstream, so that a failed assertion of the inner component fails the test
        await root.inject(["foo"], component)
        await inner_fibers[0]

    async def test_access_error(self, root: Context):
        root.provide("foo")
        root.set("foo", {"bar": 1})

        def get_bar(ctx: Context):
            return ctx.bar

        def set_bar(ctx: Context) -> None:
            ctx.bar = 0

        async def component(ctx: Context) -> None:
            for name, callback in (("get_bar", get_bar), ("set_bar", set_bar)):
                error = capture(lambda callback=callback: callback(ctx))
                # JS: the second line of the stack is the caller of the access
                assert caller_of(error) == name, traceback.format_exception(error)

        fiber = root.inject(["foo"], component)
        await fiber
        await fiber.dispose()

        def get_foo():
            return fiber.ctx.foo

        error = capture(get_foo)
        assert isinstance(error, Exception)
        assert str(error) == 'cannot get required service "foo" in inactive context'
        assert caller_of(error) == "get_foo"

    async def test_service_inject_leak(self, root: Context):
        root.provide("foo")
        root.set("foo", {"bar": 1})
        fiber = root.inject(["foo"], lambda ctx: None)
        await fiber
        assert fiber.ctx.foo is not None
        await fiber.dispose()
        with pytest.raises(
            AttributeError, match='cannot get required service "foo" in inactive context'
        ):
            fiber.ctx.foo

    async def test_does_not_load_a_fiber_disposed_during_service_notification(self, root: Context):
        apply = mock()
        component = SimpleNamespace(inject=["foo"], apply=apply)
        fiber1 = root.use(component, {"id": 1})
        fiber2 = root.use(component, {"id": 2})

        def on_status(fiber, old_state) -> None:
            if fiber is fiber1 and fiber.state == FiberState.LOADING:
                fiber2.dispose()

        root.on("internal/status", on_status)

        root.provide("foo", {})
        await fiber1
        assert [call.args[1]["id"] for call in apply.calls] == [1]
        assert fiber2.state == FiberState.DISPOSED
        await root.fiber.dispose()
