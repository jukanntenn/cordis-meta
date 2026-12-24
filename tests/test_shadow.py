"""Port of ``packages/core/tests/shadow.spec.ts``."""

from __future__ import annotations

import pytest

from cordis import Context, Service, Tracker

from .utils import capture_errors

WITHOUT_INJECT = 'cannot get property "inner" without inject'


class TestTraceableCaller:
    async def test_keeps_caller_metadata_separate_from_the_service_shadow(self, root: Context):
        origins: dict[str, Context] = {}

        class Inner(Service):
            caller: Context  # provided by the traceable the method runs through

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "inner")
                origins["inner"] = ctx

            def inspect(self) -> dict:
                return {
                    "caller": self.caller,
                    "shadow": self.ctx._shadow,
                }

        class Outer(Service):
            inject = ["inner"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "outer")
                origins["outer"] = ctx

            def inspect(self) -> dict:
                result = self.ctx.inner.inspect()
                return {**result, "outerShadow": self.ctx._shadow}

        await root.use(Inner)
        await root.use(Outer)

        results: list[dict] = []
        await root.inject(["outer"], lambda ctx: results.append(ctx.outer.inspect()))

        result = results[0]
        assert result["caller"] is origins["outer"]
        assert result["shadow"] is origins["inner"]
        assert result["outerShadow"] is origins["outer"]

        # accessing the service from root must not collapse the shadow
        direct = root.outer.inspect()
        assert direct["caller"] is origins["outer"]
        assert direct["shadow"] is origins["inner"]
        assert direct["outerShadow"] is origins["outer"]

    async def test_keeps_the_def_site_of_a_service_read_through_ctx_get(self, root: Context):
        origins: dict[str, Context] = {}

        class Inner(Service):
            caller: Context  # provided by the traceable the method runs through

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "inner")

            def inspect(self) -> Context:
                return self.caller

        class Outer(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "outer")
                origins["outer"] = ctx

            def inspect(self) -> Context:
                return self.ctx.get("inner").inspect()

        await root.use(Inner)
        await root.use(Outer)

        callers: list[Context] = []
        await root.inject(["outer"], lambda ctx: callers.append(ctx.outer.inspect()))
        assert callers[0] is origins["outer"]

    async def test_applies_the_service_inject_when_entered_from_root(self, root: Context):
        class Inner(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "inner")

            def hello(self) -> str:
                return "hello"

        class Outer(Service):
            # deliberately does not inject `inner`
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "outer")

            def probe(self) -> str:
                return self.ctx.inner.hello()

        await root.use(Inner)
        await root.use(Outer)

        with pytest.raises(AttributeError, match=WITHOUT_INJECT):
            root.outer.probe()

        def component(ctx: Context) -> None:
            with pytest.raises(AttributeError, match=WITHOUT_INJECT):
                ctx.outer.probe()

        await root.inject(["outer"], component)

    async def test_resolves_dependencies_through_a_captured_shadow(self, root: Context):
        class Inner(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "inner")

            def hello(self) -> str:
                return "hello"

        # a plain object handed out by a service, capturing its `this.ctx`
        class Holder:
            tracker = Tracker(property="ctx")

            def __init__(self, ctx: Context) -> None:
                self.ctx = ctx

            def probe(self) -> list:
                return [self.ctx.outer.tag(), self.ctx.inner.hello()]

            def depth(self) -> int:
                depth = 0
                cursor: Context | None = self.ctx
                while cursor is not None and getattr(cursor, "_shadow", None) is not None:
                    depth += 1
                    cursor = cursor._shadow
                return depth

        class Outer(Service):
            inject = ["inner"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "outer")

            def tag(self) -> str:
                return "outer"

            def create(self) -> Holder:
                return Holder(self.ctx)

        await root.use(Inner)
        await root.use(Outer)

        # the holder's own ctx is a shadow, but the shadow it is accessed through
        # must stay exactly one level deep
        assert root.outer.create().probe() == ["outer", "hello"]
        assert root.outer.create().depth() == 1

        def component(ctx: Context) -> None:
            assert ctx.outer.create().probe() == ["outer", "hello"]
            assert ctx.outer.create().depth() == 1

        await root.inject(["outer"], component)

    async def test_resolves_same_name_own_provisions_at_their_definition_sites(self, root: Context):
        first = object()
        second = object()

        class Probe(Service):
            def __init__(self, ctx: Context, tag: str) -> None:
                super().__init__(ctx, "foo")
                self.tag = tag

            def inspect(self) -> list:
                return [self.ctx.foo.tag, self.ctx._isolate["foo"]]

        class Relay(Service):
            inject = ["foo"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "relay")

            def inspect(self) -> list:
                return self.ctx.foo.inspect()

        def component(ctx: Context) -> None:
            Probe(ctx.isolate("foo", first), "first")
            Probe(ctx.isolate("foo", second), "second")

        await root.use(component)
        await root.isolate("foo", first).use(Relay)
        # The use site changes, while the definition sites of the relay and the
        # probe it injects stay in the first realm.
        assert root.isolate("foo", second).relay.inspect() == ["first", second]
        assert root.isolate("foo", second).foo.inspect() == ["second", second]
        await root.fiber.dispose()

    async def test_keeps_unchecked_access_for_services_provided_on_the_root_ctx(
        self, root: Context
    ):
        class Inner(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "inner")

            def hello(self) -> str:
                return "hello"

        # provided outside the fiber system, so it can never declare `inject`
        class Rooted:
            tracker = Tracker(property="ctx")

            def __init__(self, ctx: Context) -> None:
                self.ctx = ctx

            def probe(self) -> str:
                return self.ctx.inner.hello()

        await root.use(Inner)
        root.provide("rooted", Rooted(root))

        assert root.rooted.probe() == "hello"

    async def test_exposes_the_caller_without_preserving_shadow_for_no_shadow_services(
        self, root: Context
    ):
        origins: dict[str, Context] = {}

        class Probe:
            caller: Context  # provided by the traceable the method runs through
            tracker = Tracker(property="ctx", no_shadow=True)

            def __init__(self, ctx: Context) -> None:
                self.ctx = ctx

            def inspect(self) -> dict:
                return {
                    "caller": self.caller,
                    "shadow": getattr(self.ctx, "_shadow", None),
                }

        class Outer(Service):
            inject = ["probe"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "outer")
                origins["outer"] = ctx

            def inspect(self) -> dict:
                return self.ctx.probe.inspect()

        root.provide("probe", Probe(root))
        await root.use(Outer)

        results: list[dict] = []
        await root.inject(["outer"], lambda ctx: results.append(ctx.outer.inspect()))

        result = results[0]
        assert result["caller"] is origins["outer"]
        assert result["shadow"] is None

    async def test_exposes_the_caller_to_callable_services(self, root: Context):
        origins: dict[str, Context] = {}

        class Callable(Service):
            caller: Context  # provided by the traceable the method runs through

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "callable")

            def __call__(self) -> Context:
                return self.caller

        class Outer(Service):
            inject = ["callable"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "outer")
                origins["outer"] = ctx

            def call(self) -> Context:
                return self.ctx.callable()

        await root.use(Callable)
        await root.use(Outer)

        callers: list[Context] = []
        await root.inject(["outer"], lambda ctx: callers.append(ctx.outer.call()))

        assert callers[0] is origins["outer"]

    async def test_strips_service_shadow_before_creating_components(self, root: Context):
        class Loader(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "loader")

            def load(self, component) -> Context:
                return self.ctx.use(component)

        class Server(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "server")

        injected: list[bool] = []

        class Consumer:
            # JS: a plain `function` component is invoked with `new`, so the fiber it returns takes
            # the place of the instance, which has no `init`.
            def __new__(cls, ctx: Context, config):
                def component(ctx: Context) -> None:
                    injected.append(isinstance(ctx.server, Server))

                return ctx.inject(["server"], component)

        errors = capture_errors(root)
        await root.use(Loader)

        async def component(ctx: Context) -> None:
            loader = ctx.loader
            await loader.load(Server)
            await loader.load(Consumer)

        await root.inject(["loader"], component)

        assert injected == [True]
        assert len(errors) == 0

    async def test_keeps_the_def_site_when_a_service_derives_from_its_own_ctx(self, root: Context):
        origins: dict[str, Context] = {}

        class Inner(Service):
            caller: Context  # provided by the traceable the method runs through

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "inner")

            def inspect(self) -> Context:
                return self.caller

        class Outer(Service):
            inject = ["inner"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "outer")
                origins["outer"] = ctx

            def derive(self) -> dict:
                derived = self.ctx.extend({"tag": "derived"})
                return {
                    "tag": derived.tag,
                    "caller": derived.inner.inspect(),
                }

        await root.plugin(Inner)
        await root.plugin(Outer)

        results: list[dict] = []
        await root.inject(["outer"], lambda ctx: results.append(ctx.outer.derive()))

        # `this.ctx` is a shadow inside a service method; deriving from it must keep
        # the def site, or the derived ctx resolves services from the wrong site
        result = results[0]
        assert result["tag"] == "derived"
        assert result["caller"] is origins["outer"]
