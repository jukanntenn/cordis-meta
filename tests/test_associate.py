"""Port of ``packages/core/tests/associate.spec.ts``."""

import pytest

from cordis import Context, Service, Tracker


class TestAssociation:
    async def test_service_injection(self, root: Context):
        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")
                self.qux = 1

        class FooBar(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo:bar")

        await root.use(Foo)
        fiber = root.use(FooBar)
        await fiber
        assert isinstance(root.foo, Foo)
        assert isinstance(root.foo.bar, FooBar)
        assert root.foo.qux == 1
        await fiber.dispose()
        assert root.foo.bar is None

    async def test_property_injection(self, root: Context):
        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

        root.provide("foo:bar")
        root.provide("foo:baz")
        await root.use(Foo)
        assert isinstance(root.foo, Foo)

        def baz(this):  # JS: `function () { return this }`
            return this

        root.foo.qux = 2
        root.foo.bar = 3
        root.foo.baz = baz

        def component(ctx: Context) -> None:
            assert ctx.foo.qux == 2
            assert ctx.foo.bar == 3
            with pytest.raises(
                AttributeError, match='cannot get property "foo:qux" without inject'
            ):
                getattr(ctx, "foo:qux")
            assert getattr(ctx, "foo:bar") == 3
            assert isinstance(ctx.foo.baz(), Foo)

        await root.inject(["foo"], component)

    async def test_associated_type_service_injection(self, root: Context):
        class Session:
            tracker = Tracker(property="ctx", associate="session")

            def __init__(self, ctx: Context) -> None:
                self.ctx = ctx

        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def create_session(self) -> Session:
                return Session(self.ctx)

        class Bar(Service):
            inject = ["foo"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "bar")
                ctx.mixin("bar", {"answer": "session:answer"})

            def answer(self) -> int:
                return 42

        async def component(ctx: Context) -> None:
            session = ctx.foo.create_session()
            assert isinstance(session, Session)
            assert getattr(session, "bar", None) is None

            await ctx.use(Bar)

            def inner(ctx: Context) -> None:
                session = ctx.foo.create_session()
                assert isinstance(session, Session)
                assert session.answer() == 42

            await ctx.inject(["bar"], inner)

        await root.inject(["foo"], component)

    async def test_associated_type_accessor_injection(self, root: Context):
        class Session:
            tracker = Tracker(property="ctx", associate="session")

            def __init__(self, ctx: Context) -> None:
                self.ctx = ctx

        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def session(self) -> Session:
                return Session(self.ctx)

        class Bar:
            def __init__(self, ctx: Context, config) -> None:
                ctx.mixin(self, {"bar": "session:bar"})

            @property
            def bar(self) -> int:
                return self.secret

            @bar.setter
            def bar(self, value: int) -> None:
                self.secret = value + 1

        await root.use(Foo)
        await root.use(Bar)

        async def component(ctx: Context) -> None:
            session = ctx.foo.session()
            assert isinstance(session, Session)
            with pytest.raises(AttributeError):
                session.bar

            # `Bar` is not a service, so nothing ever provides `bar`: this fiber stays pending
            # and its component never runs, as in the JS suite.
            def inner(ctx: Context) -> None:
                session = ctx.foo.session()
                assert getattr(session, "bar", None) is None
                session.bar = 100
                assert session.bar == 101

            await ctx.inject(["bar"], inner)

        await root.inject(["foo"], component)

    async def test_associated_access_follows_the_service_fiber(self, root: Context):
        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

        class FooBar(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo:bar")

            def hello(self) -> str:
                return "bar"

        class Baz(Service):
            inject = ["foo", "foo:bar"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "baz")

            def probe(self) -> str:
                return self.ctx.foo.bar.hello()

        class Qux(Service):
            # injects `foo` but not `foo:bar`
            inject = ["foo"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "qux")

            def probe(self) -> str:
                return self.ctx.foo.bar.hello()

        await root.use(Foo)
        await root.use(FooBar)
        await root.use(Baz)
        await root.use(Qux)

        # `ctx.foo.bar` must be governed by the same fiber as `ctx['foo:bar']`,
        # i.e. the service that runs the access, not whoever called it
        assert root.baz.probe() == "bar"
        message = 'cannot get property "foo:bar" without inject'
        with pytest.raises(AttributeError, match=message):
            root.qux.probe()

        def component(ctx: Context) -> None:
            assert ctx.baz.probe() == "bar"
            with pytest.raises(AttributeError, match=message):
                ctx.qux.probe()

        await root.inject(["baz", "qux"], component)

    # https://github.com/cordiverse/cordis/issues/14
    async def test_inspect(self, root: Context):
        class X:
            pass

        class Foo(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "foo")

            def bar(self, arg) -> None:
                # JS: `arg.toString()` includes `class X`
                assert arg is X
                self.baz(arg)

            def baz(self, arg) -> None:
                assert arg is X

        await root.use(Foo)
        root.foo.bar(X)
