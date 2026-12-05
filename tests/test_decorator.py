"""Port of ``packages/core/tests/decorator.spec.ts``."""

from cordis import Context, Inject, Service

from .utils import mock


class TestDecorator:
    async def test_inject_on_class_method(self, root: Context):
        callback = mock()
        dispose = mock()

        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

        class Bar(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "bar")

            @Inject("foo")
            def method(self):
                callback()
                return dispose

        await root.use(Bar)
        assert callback.call_count == 0
        assert dispose.call_count == 0
        fiber = root.use(Foo)
        await fiber
        assert callback.call_count == 1
        assert dispose.call_count == 0
        await fiber.dispose()
        assert callback.call_count == 1
        assert dispose.call_count == 1
