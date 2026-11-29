"""Port of ``packages/core/tests/intercept.spec.ts``."""

from typing import Any, TypedDict

from cordis import Context, Service


class Config(TypedDict, total=False):
    a: int
    b: int
    c: int
    tags: list[str]


class Foo(Service[Config]):
    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx, "foo")

    def config(self) -> Config:
        return self.resolve_intercept()


class Bar(Service):
    inject = {"foo": {"a": 2}}

    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx, "bar")

    def config(self) -> Config:
        return self.ctx.foo.config()


class TestIntercept:
    async def test_merge_context_intercepts_from_outer_to_inner(self, root: Context):
        await root.use(Foo)
        assert root.foo.config() == {}
        ctx = root.intercept("foo", {"a": 1, "b": 1}).intercept("foo", {"b": 2})
        assert ctx.foo.config() == {"a": 1, "b": 2}

    async def test_merge_injected_config_under_context_intercepts(self, root: Context):
        await root.use(Foo)
        configs: list[Config] = []

        def component(ctx: Context) -> None:
            configs.append(ctx.intercept("foo", {"c": 3}).foo.config())

        await root.intercept("foo", {"b": 2}).inject({"foo": {"a": 1, "b": 1}}, component)
        assert configs == [{"a": 1, "b": 2, "c": 3}]

    async def test_take_injected_config_from_the_declaring_fiber(self, root: Context):
        await root.use(Foo)
        configs: list[Config] = []

        async def component(ctx: Context) -> None:
            # no declaration of its own, so the access is admitted by the outer fiber
            await ctx.use(lambda ctx: configs.append(ctx.foo.config()))
            # the nearest declaration wins, and the outer one is not merged in
            await ctx.inject({"foo": {"b": 2}}, lambda ctx: configs.append(ctx.foo.config()))

        await root.inject({"foo": {"a": 1}}, component)
        assert configs == [{"a": 1}, {"b": 2}]

    async def test_stop_looking_for_injected_config_at_an_isolation_boundary(self, root: Context):
        await root.use(Foo)
        label = object()
        await root.isolate("foo", label).use(Foo)
        configs: list[Config] = []

        async def component(ctx: Context) -> None:
            await ctx.use(lambda ctx: configs.append(ctx.isolate("foo", label).get("foo").config()))

        await root.inject({"foo": {"a": 1}}, component)
        assert configs == [{}]

    async def test_take_no_injected_config_for_own_provisions(self, root: Context):
        await root.use(Foo)
        configs: list[Config] = []

        def component(ctx: Context) -> None:
            isolated = ctx.isolate("foo")
            Foo(isolated)
            # the injected config belongs to the dependency, not to the service the fiber
            # provides itself
            configs.extend(
                [
                    ctx.foo.config(),
                    isolated.foo.config(),
                    isolated.intercept("foo", {"b": 2}).foo.config(),
                ]
            )

        await root.inject({"foo": {"a": 1}}, component)
        assert configs == [{"a": 1}, {}, {"b": 2}]

    async def test_take_injected_config_from_the_def_site(self, root: Context):
        await root.use(Foo)
        await root.use(Bar)
        assert root.intercept("foo", {"b": 1}).bar.config() == {"a": 2, "b": 1}

    async def test_custom_merge(self, root: Context):
        class Tagged(Foo):
            def merge_intercept(self, *configs: Config) -> Any:
                return {"tags": [tag for config in configs for tag in (config.get("tags") or [])]}

        await root.use(Tagged)
        configs: list[Any] = []
        await root.intercept("foo", {"tags": ["outer"]}).inject(
            {"foo": {"tags": ["inject"]}},
            lambda ctx: configs.append(ctx.intercept("foo", {"tags": ["inner"]}).foo.config()),
        )
        assert configs == [{"tags": ["inject", "outer", "inner"]}]
