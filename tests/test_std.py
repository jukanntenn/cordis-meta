"""Port of ``packages/core/tests/std.spec.ts``."""

from __future__ import annotations

from typing import TypedDict

import pytest

from cordis import Context, Inject, Service

WITHOUT_INJECT = 'cannot get property "{}" without inject'


class Config(TypedDict, total=False):
    value: int


class Foo(Service[Config]):
    def __init__(self, ctx: Context) -> None:
        super().__init__(ctx, "std:foo")

    def hello(self) -> str:
        return "foo"

    def config(self) -> Config:
        return self.resolve_intercept()


class Counter:
    """JS: `{ value: 42, read() { return this.value } }`."""

    def __init__(self) -> None:
        self.value = 42

    def read(self) -> int:
        return self.value


class TestStandardNamespace:
    def test_retains_the_accessing_context_for_each_view_of_the_namespace(self, root: Context):
        left = root.isolate("std:bar")
        right = root.isolate("std:bar")
        left.provide("std:bar", 1)
        right.provide("std:bar", 2)
        a = left.std
        b = right.std
        assert a.bar == 1
        assert b.bar == 2
        target = a.original
        assert target is not None
        assert b.original is target

    def test_forwards_a_function_value_with_its_ordinary_call_receiver(self, root: Context):
        def receiver(this):  # JS: `function receiver(this) { return this }`
            return this

        root.provide("std:receiver", receiver)
        std = root.std
        assert std.receiver is receiver
        assert std.receiver(std) is std
        assert getattr(root, "std:receiver")(root) is root

    async def test_exposes_services_and_mixins_in_a_plugin_namespace(self, root: Context):
        def component(ctx: Context) -> None:
            ctx._services.namespace("tools")
            ctx._services.mixin("tools:counter", {"read": "tools:read"})

        plugin = root.use(component)
        await plugin
        counter = Counter()
        await root.use(lambda ctx: ctx.provide("tools:counter", counter))

        def injected(ctx: Context) -> None:
            assert ctx.tools.counter is counter
            assert ctx.tools.read() == 42

        await root.inject(["tools:counter"], injected)

        def plain(ctx: Context) -> None:
            with pytest.raises(AttributeError, match=WITHOUT_INJECT.format("tools:counter")):
                ctx.tools.read()

        await root.use(plain)
        await plugin.dispose()
        assert "tools" not in root
        assert root.get("tools:counter") is counter

    async def test_service_access(self, root: Context):
        await root.use(Foo)

        def injected(ctx: Context) -> None:
            assert isinstance(ctx.std.foo, Foo)
            assert ctx.std.foo.hello() == "foo"
            assert "foo" in ctx.std

        await root.inject(["std:foo"], injected)

        def plain(ctx: Context) -> None:
            with pytest.raises(AttributeError, match=WITHOUT_INJECT.format("std:foo")):
                ctx.std.foo
            with pytest.raises(AttributeError, match=WITHOUT_INJECT.format("std:qux")):
                ctx.std.qux
            assert "qux" not in ctx.std

        await root.use(plain)

    async def test_property_injection(self, root: Context):
        root.provide("std:bar")
        root.std.bar = 1
        assert root.get("std:bar") == 1

        def injected(ctx: Context) -> None:
            assert ctx.std.bar == 1

            def set_bar() -> None:
                ctx.std.bar = 2

            with pytest.raises(
                RuntimeError, match='cannot set property "std:bar" in multiple fibers'
            ):
                set_bar()

        await root.inject(["std:bar"], injected)

    async def test_access_follows_the_def_site(self, root: Context):
        class Baz(Service):
            inject = ["std:foo"]

            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "baz")

            def probe(self) -> str:
                return self.ctx.std.foo.hello()

        class Qux(Service):
            def __init__(self, ctx: Context) -> None:
                super().__init__(ctx, "qux")

            def probe(self) -> str:
                return self.ctx.std.foo.hello()

        await root.use(Foo)
        await root.use(Baz)
        await root.use(Qux)

        def injected(ctx: Context) -> None:
            assert ctx.baz.probe() == "foo"
            with pytest.raises(AttributeError, match=WITHOUT_INJECT.format("std:foo")):
                ctx.qux.probe()

        await root.inject(["baz", "qux"], injected)

    async def test_associated_service(self, root: Context):
        await root.use(Foo)
        await root.use(lambda ctx: ctx.provide("std:foo:qux", 1))

        def both(ctx: Context) -> None:
            assert ctx.std.foo.qux == 1

        await root.inject(["std:foo", "std:foo:qux"], both)

        def only_foo(ctx: Context) -> None:
            with pytest.raises(AttributeError, match=WITHOUT_INJECT.format("std:foo:qux")):
                ctx.std.foo.qux

        await root.inject(["std:foo"], only_foo)

    async def test_intercept(self, root: Context):
        await root.use(Foo)
        assert root.intercept("std:foo", {"value": 1}).std.foo.config() == {"value": 1}
        # JS: `root.intercept<'std:foo'>('std:foo', { value: '1' })` fails to type-check

        configs: list[Config] = []

        @Inject("std:foo", {"value": 2})
        class Consumer:
            def __init__(self, ctx: Context, config) -> None:
                configs.append(ctx.std.foo.config())

        await root.use(Consumer)
        assert configs == [{"value": 2}]

    async def test_reserved_name(self, root: Context):
        def component(ctx: Context) -> None:
            def assign() -> None:
                ctx.std = {}

            with pytest.raises(TypeError):
                assign()

        await root.use(component)
        with pytest.raises(RuntimeError, match='property "std" is already declared as accessor'):
            root.provide("std")
