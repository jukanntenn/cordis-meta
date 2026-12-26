"""Port of ``packages/core/tests/effect.spec.ts``."""

from __future__ import annotations

import asyncio

import pytest

from cordis import EffectMetadata, SuppressedError

from .utils import Deferred, advance, caught, mock, sleep, then


class TestEffects:
    async def test_dispose_by_component(self, root):
        dispose = mock()

        def component(ctx):
            ctx.effect(lambda: dispose, "test")

        fiber = root.use(component)
        await fiber
        assert fiber.get_effects() == [EffectMetadata(label="test", children=[])]
        assert dispose.call_count == 0
        await fiber.dispose()
        assert dispose.call_count == 1
        await fiber.dispose()
        assert dispose.call_count == 1

    async def test_dispose_manually(self, root):
        dispose1 = mock()
        dispose2 = root.effect(lambda: dispose1)
        assert root.fiber.get_effects() == [EffectMetadata(label=None, children=[])]
        assert dispose1.call_count == 0
        dispose2()
        assert dispose1.call_count == 1
        dispose2()
        assert dispose1.call_count == 1

    async def test_yield_dispose(self, root):
        seq: list[int] = []
        dispose1 = mock(lambda: seq.append(1))
        dispose2 = mock(lambda: seq.append(2))
        dispose3 = mock(lambda: seq.append(3))

        def effect():
            yield dispose1
            yield root.effect(lambda: lambda: None, "e1")
            yield dispose2

            def inner():
                yield root.effect(lambda: lambda: None, "e2")
                yield dispose3

            yield root.effect(inner)

        dispose = root.effect(effect)
        root.effect(lambda: lambda: None, "e3")
        assert root.fiber.get_effects() == [
            EffectMetadata(
                label=None,
                children=[
                    EffectMetadata(label="e1", children=[]),
                    EffectMetadata(label=None, children=[EffectMetadata(label="e2", children=[])]),
                ],
            ),
            EffectMetadata(label="e3", children=[]),
        ]
        assert seq == []
        dispose()
        assert seq == [3, 2, 1]
        dispose()
        assert seq == [3, 2, 1]

    async def test_runs_each_occurrence_of_a_repeated_teardown_in_reverse_order(self, root):
        calls: list[str] = []

        def release():
            calls.append("release")

        async def middle():
            calls.append("middle")

        def effect():
            yield lambda: calls.append("first")
            yield release
            yield middle
            yield release

        dispose = root.effect(effect)
        await dispose()
        assert calls == ["release", "middle", "release", "first"]

    async def test_waits_for_the_same_child_teardown_in_each_explicit_sequence(self, root):
        gate = Deferred()
        release = mock(lambda: gate.promise)
        child = root.effect(lambda: release, "child")
        finished: list[str] = []

        def parent(label):
            def effect():
                yield lambda: finished.append(label)
                yield child

            return root.effect(effect, label)

        first = parent("first")
        second = parent("second")
        assert root.fiber.get_effects() == [
            EffectMetadata(label="first", children=[EffectMetadata(label="child", children=[])]),
            EffectMetadata(label="second", children=[EffectMetadata(label="child", children=[])]),
        ]

        a = first()
        assert release.call_count == 1
        b = second()
        assert finished == []
        gate.resolve()
        await asyncio.gather(a, b)
        assert sorted(finished) == ["first", "second"]
        assert release.call_count == 1

    async def test_keeps_an_explicitly_returned_disposer_when_the_child_is_leaked(self, root):
        release = mock()
        child = root.effect(lambda: release)
        parent = root.effect(lambda: child)
        root.fiber.leak(child)
        parent()
        assert release.call_count == 1

    @pytest.mark.looptime
    async def test_async_return_1(self, root):
        seq: list[int] = []

        def effect():
            async def run():
                await sleep(100)
                seq.append(1)
                return lambda: seq.append(2)

            return run()

        dispose = root.effect(effect)
        assert seq == []
        await advance(100)
        assert seq == [1]
        await dispose()
        assert seq == [1, 2]

    @pytest.mark.looptime
    async def test_async_return_2(self, root):
        seq: list[int] = []

        def effect():
            async def run():
                await sleep(100)
                seq.append(1)
                return lambda: seq.append(2)

            return run()

        dispose = root.effect(effect)
        dispose()
        assert seq == []
        await advance(100)
        assert seq == [1, 2]

    @pytest.mark.looptime
    async def test_async_yield_1(self, root):
        seq: list[int] = []

        def effect():
            async def gen():
                await sleep(100)
                seq.append(1)
                yield lambda: seq.append(2)
                await sleep(100)
                seq.append(3)
                yield lambda: seq.append(4)
                await sleep(100)
                seq.append(5)
                yield lambda: seq.append(6)

            return gen()

        dispose = root.effect(effect)
        assert seq == []
        await advance(300)
        assert seq == [1, 3, 5]
        await dispose()
        assert seq == [1, 3, 5, 6, 4, 2]

    @pytest.mark.looptime
    async def test_async_yield_2_aborted(self, root):
        seq: list[int] = []

        def effect():
            async def gen():
                await sleep(100)
                seq.append(1)
                yield lambda: seq.append(2)
                await sleep(100)
                seq.append(3)
                yield lambda: seq.append(4)
                await sleep(100)
                seq.append(5)
                yield lambda: seq.append(6)

            return gen()

        dispose = root.effect(effect)
        await advance(50)
        dispose()
        assert seq == []
        await advance(300)
        assert seq == [1, 2]

    @pytest.mark.looptime
    async def test_async_yield_3_aborted(self, root):
        seq: list[int] = []

        def effect():
            async def gen():
                await sleep(100)
                seq.append(1)
                yield lambda: seq.append(2)
                await sleep(100)
                seq.append(3)
                yield lambda: seq.append(4)
                await sleep(100)
                seq.append(5)
                yield lambda: seq.append(6)

            return gen()

        dispose = root.effect(effect)
        assert seq == []
        await advance(100)
        assert seq == [1]
        dispose()
        assert seq == [1]
        await advance(200)
        assert seq == [1, 3, 4, 2]

    @pytest.mark.looptime
    async def test_async_yield_aborted_finally(self, root):
        seq: list[int] = []

        def effect():
            async def gen():
                try:
                    yield lambda: seq.append(1)
                    await sleep(100)
                    yield lambda: seq.append(2)
                    await sleep(100)
                    yield lambda: seq.append(3)
                finally:
                    seq.append(0)

            return gen()

        dispose = root.effect(effect)
        await advance(50)
        disposing = dispose()
        await advance(100)
        await disposing
        assert seq == [0, 2, 1]

    @pytest.mark.looptime
    async def test_async_yield_4_await_dispose(self, root):
        seq: list[int] = []

        def effect():
            async def gen():
                await sleep(100)
                seq.append(1)
                yield lambda: seq.append(2)
                await sleep(100)
                seq.append(3)
                yield lambda: seq.append(4)
                await sleep(100)
                seq.append(5)
                yield lambda: seq.append(6)

            return gen()

        dispose = root.effect(effect)
        assert seq == []
        dispose2, _ = await asyncio.gather(dispose, advance(300))
        assert seq == [1, 3, 5]
        await dispose2()
        assert seq == [1, 3, 5, 6, 4, 2]

    @pytest.mark.looptime
    async def test_waits_for_an_in_progress_teardown_on_repeated_dispose_and_fiber_unload(
        self, root
    ):
        seq: list[int] = []
        second: list = []

        def component(ctx):
            def effect():
                async def disposer() -> None:
                    await sleep(100)
                    seq.append(1)

                return disposer

            dispose = ctx.effect(effect)
            dispose()
            second.append(then(dispose(), lambda: seq.append(2)))

        fiber = root.use(component)
        await fiber
        assert len(fiber.get_effects()) == 1
        unloading = then(fiber.dispose(), lambda: seq.append(3))
        await advance(50)
        assert seq == []
        await advance(50)
        await asyncio.gather(second[0], unloading)
        assert seq[0] == 1
        assert len(seq) == 3
        assert fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_shares_teardown_between_the_returned_and_awaited_disposers(self, root):
        seq: list[int] = []

        def effect():
            async def setup():
                await sleep(100)

                async def disposer() -> None:
                    await sleep(100)
                    seq.append(1)

                return disposer

            return setup()

        dispose = root.effect(effect)
        dispose2, _ = await asyncio.gather(dispose, advance(100))
        dispose2()
        disposing = then(dispose(), lambda: seq.append(2))
        await advance(100)
        await disposing
        assert seq == [1, 2]
        assert root.fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_dispose_during_a_failing_setup_waits_for_the_rollback(self, root):
        seq: list[int] = []

        def effect():
            async def gen():
                async def disposer() -> None:
                    await sleep(100)
                    seq.append(1)

                yield disposer
                await sleep(100)
                raise RuntimeError("test")

            return gen()

        dispose = root.effect(effect)
        await advance(0)
        disposing = then(dispose(), lambda: seq.append(2))
        await advance(200)
        await disposing
        with pytest.raises(RuntimeError, match="test"):
            await dispose
        assert seq == [1, 2]
        assert root.fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_fiber_unload_waits_for_the_rollback_of_a_failed_async_effect(self, root):
        seq: list[int] = []
        setups: list = []

        def component(ctx):
            def effect():
                async def gen():
                    async def disposer() -> None:
                        await sleep(100)
                        seq.append(1)

                    yield disposer
                    raise RuntimeError("test")

                return gen()

            setups.append(ctx.effect(effect))

        fiber = root.use(component)
        await fiber
        with pytest.raises(RuntimeError, match="test"):
            await setups[0]
        assert len(fiber.get_effects()) == 1
        unloading = then(fiber.dispose(), lambda: seq.append(2))
        await advance(100)
        await unloading
        assert seq == [1, 2]
        assert fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_dispose_during_a_failing_setup_rejects_with_the_rollback_error(self, root):
        def effect():
            async def gen():
                async def disposer() -> None:
                    raise RuntimeError("rollback")

                yield disposer
                await sleep(100)
                raise RuntimeError("setup")

            return gen()

        dispose = root.effect(effect)
        await advance(0)
        disposing = caught(dispose())
        await advance(100)
        assert str(await disposing) == "rollback"
        with pytest.raises(RuntimeError, match="setup"):
            await dispose
        assert root.fiber.get_effects() == []

    async def test_dispose_after_a_failing_setup_rejects_with_the_rollback_error(self, root):
        async def effect():
            def rollback():
                raise RuntimeError("rollback")

            yield rollback
            raise RuntimeError("setup")

        dispose = root.effect(effect)
        with pytest.raises(RuntimeError, match="setup"):
            await dispose
        with pytest.raises(RuntimeError, match="rollback"):
            await dispose()
        assert root.fiber.get_effects() == []

    async def test_removes_an_effect_whose_cleanup_throws(self, root):
        def effect():
            def disposer():
                raise RuntimeError("test")

            return disposer

        dispose = root.effect(effect)
        with pytest.raises(RuntimeError, match="test"):
            dispose()
        assert root.fiber.get_effects() == []

    async def test_drains_remaining_disposers_after_synchronous_errors_and_folds_them_into_suppressed_error(  # noqa: E501
        self, root
    ):
        seq: list[int] = []
        e1 = RuntimeError("first")
        e3 = RuntimeError("third")
        e4 = RuntimeError("fourth")

        def effect():
            def first():
                seq.append(1)
                raise e1

            def second():
                seq.append(2)

            def third():
                seq.append(3)
                raise e3

            def fourth():
                seq.append(4)
                raise e4

            yield first
            yield second
            yield third
            yield fourth

        dispose = root.effect(effect)
        caught_error = None
        try:
            dispose()
        except BaseException as reason:
            caught_error = reason
        assert seq == [4, 3, 2, 1]
        assert isinstance(caught_error, SuppressedError)
        assert caught_error.error is e1
        assert isinstance(caught_error.suppressed, SuppressedError)
        assert caught_error.suppressed.error is e3
        assert caught_error.suppressed.suppressed is e4
        assert root.fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_drains_remaining_disposers_across_sync_and_async_failures(self, root):
        seq: list[int] = []
        e1 = RuntimeError("first")
        e3 = RuntimeError("third")
        e4 = RuntimeError("fourth")

        def effect():
            async def first():
                await sleep(50)
                seq.append(1)
                raise e1

            def second():
                seq.append(2)

            async def third():
                await sleep(50)
                seq.append(3)
                raise e3

            def fourth():
                seq.append(4)
                raise e4

            yield first
            yield second
            yield third
            yield fourth

        dispose = root.effect(effect)
        error = caught(dispose())
        await advance(100)
        err = await error
        assert seq == [4, 3, 2, 1]
        assert isinstance(err, SuppressedError)
        assert err.error is e1
        assert isinstance(err.suppressed, SuppressedError)
        assert err.suppressed.error is e3
        assert err.suppressed.suppressed is e4
        assert root.fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_throws_the_original_error_when_only_one_disposer_fails_while_draining(
        self, root
    ):
        seq: list[int] = []
        e2 = RuntimeError("second")

        def effect():
            async def second():
                await sleep(50)
                seq.append(2)
                raise e2

            yield lambda: seq.append(1)
            yield second
            yield lambda: seq.append(3)

        dispose = root.effect(effect)
        error = caught(dispose())
        await advance(50)
        assert await error is e2
        assert seq == [3, 2, 1]

    async def test_keeps_the_setup_error_when_synchronous_rollback_fails(self, root):
        logged: list = []
        off = root._components.on("error", lambda _fiber, reason: logged.append(reason))
        seq: list[int] = []
        e1 = RuntimeError("first")
        e2 = RuntimeError("second")
        setup_error = RuntimeError("setup")

        def effect():
            def first():
                seq.append(1)
                raise e1

            def second():
                seq.append(2)
                raise e2

            yield first
            yield second
            raise setup_error

        caught_error = None
        try:
            root.effect(effect)
        except BaseException as reason:
            caught_error = reason
        assert caught_error is setup_error
        assert seq == [2, 1]
        assert len(logged) == 1
        assert isinstance(logged[0], SuppressedError)
        assert logged[0].error is e1
        assert logged[0].suppressed is e2
        off()
        assert root.fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_waits_for_cleanup_when_effect_setup_unloads_its_own_fiber(self, root):
        seq: list[str] = []
        fiber = root.use(lambda ctx: None)
        await fiber
        unloading: list = []

        def effect():
            unloading.append(then(fiber.dispose(), lambda: seq.append("unloaded")))

            async def disposer() -> None:
                await sleep(100)
                seq.append("cleanup")

            return disposer

        fiber.ctx.effect(effect)
        await advance(100)
        await unloading[0]
        assert seq == ["cleanup", "unloaded"]

    @pytest.mark.looptime
    @pytest.mark.parametrize("timing", ["before", "during", "after"])
    async def test_waits_for_async_rollback_of_a_failing_synchronous_effect(self, root, timing):
        logged: list = []
        root._components.on("error", lambda _fiber, reason: logged.append(reason))
        seq: list[int] = []
        rollback_error = RuntimeError("rollback")
        setup_error = RuntimeError("setup")
        fiber = root.use(lambda ctx: None)
        await fiber
        unloading: list = []

        def unload():
            unloading.append(then(fiber.dispose(), lambda: seq.append(2)))

        def effect():
            async def rollback() -> None:
                if timing == "during":
                    unload()
                await sleep(100)
                seq.append(1)
                raise rollback_error

            yield rollback
            if timing == "before":
                unload()
            raise setup_error

        with pytest.raises(RuntimeError) as info:
            fiber.ctx.effect(effect)
        assert info.value is setup_error
        assert fiber.get_effects() == []
        if timing == "after":
            unload()
        await advance(50)
        assert seq == []
        await advance(50)
        await unloading[0]
        assert seq == [1, 2]
        assert logged == [rollback_error]

    async def test_return_with_error(self, root):
        seq: list[int] = []

        def effect():
            raise RuntimeError("test")
            return lambda: seq.append(1)

        with pytest.raises(RuntimeError, match="test"):
            root.effect(effect)
        assert seq == []

    async def test_yield_with_error(self, root):
        seq: list[int] = []

        def effect():
            yield lambda: seq.append(1)
            raise RuntimeError("test")
            yield lambda: seq.append(2)

        with pytest.raises(RuntimeError, match="test"):
            root.effect(effect)
        assert seq == [1]

    async def test_async_return_with_error(self, root):
        seq: list[int] = []

        def effect():
            async def run():
                raise RuntimeError("test")
                return lambda: seq.append(1)

            return run()

        dispose = root.effect(effect)
        assert seq == []
        with pytest.raises(RuntimeError):
            await dispose
        assert seq == []

    async def test_async_yield_with_error(self, root):
        seq: list[int] = []

        def effect():
            async def gen():
                yield lambda: seq.append(1)
                raise RuntimeError("test")
                yield lambda: seq.append(2)

            return gen()

        dispose = root.effect(effect)
        assert seq == []
        with pytest.raises(RuntimeError):
            await dispose
        assert seq == [1]
        assert root.fiber.get_effects() == []

    async def test_async_yield_invalid_effect(self, root):
        seq: list[int] = []

        def effect():
            async def gen():
                try:
                    yield lambda: seq.append(1)
                    yield 1
                finally:
                    seq.append(0)

            return gen()

        dispose = root.effect(effect)
        with pytest.raises(TypeError):
            await dispose
        assert seq == [0, 1]

    @pytest.mark.looptime
    async def test_component_iterator_disposes_yielded_effects_in_lifo_order_and_non_yielded_effects_concurrently(  # noqa: E501
        self, root
    ):
        seq: list[str] = []

        def component(ctx):
            def p1():
                async def disposer() -> None:
                    seq.append("p1-start")
                    await sleep(100)
                    seq.append("p1-end")

                return disposer

            ctx.effect(p1, "p1")

            def y1():
                async def disposer() -> None:
                    seq.append("y1-start")
                    await sleep(100)
                    seq.append("y1-end")

                return disposer

            y1_handle = ctx.effect(y1, "y1")
            yield y1_handle

            async def y2() -> None:
                seq.append("y2-start")
                await sleep(100)
                seq.append("y2-end")

            yield y2
            ctx.effect(lambda: lambda: None, "e1")

        fiber = root.use(component)
        await fiber
        assert fiber.get_effects() == [
            EffectMetadata(label="p1", children=[]),
            EffectMetadata(label="apply", children=[EffectMetadata(label="y1", children=[])]),
            EffectMetadata(label="e1", children=[]),
        ]

        unloading = fiber.dispose()
        await advance(50)
        assert sorted(seq) == ["p1-start", "y2-start"]
        await advance(50)
        assert "p1-end" in seq
        assert "y2-end" in seq
        assert "y1-start" in seq
        assert "y1-end" not in seq
        assert seq.index("y2-end") < seq.index("y1-start")
        await advance(100)
        await unloading
        assert "y1-end" in seq
        assert fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_async_component_iterator_rolls_back_yielded_effects_in_lifo_order_on_failure(
        self, root
    ):
        seq: list[str] = []

        async def component(ctx):
            async def first() -> None:
                seq.append("1-start")
                await sleep(100)
                seq.append("1-end")

            yield first
            await sleep(50)

            async def second() -> None:
                seq.append("2-start")
                await sleep(100)
                seq.append("2-end")

            yield second
            raise RuntimeError("fail")

        fiber = root.use(component)
        settled = caught(fiber)
        await advance(250)
        await settled
        assert seq == ["2-start", "2-end", "1-start", "1-end"]
        assert fiber.get_effects() == []

    async def test_returning_a_same_fiber_effect_replaces_its_default_teardown_with_an_explicit_registration(  # noqa: E501
        self, root
    ):
        disposer = mock()
        fiber = root.use(lambda ctx: ctx.effect(lambda: disposer, "inner"))
        await fiber
        assert fiber.get_effects() == [
            EffectMetadata(label="apply", children=[EffectMetadata(label="inner", children=[])])
        ]
        await fiber.dispose()
        assert disposer.call_count == 1
        assert fiber.get_effects() == []

    @pytest.mark.looptime
    async def test_component_iterator_waits_for_an_in_progress_teardown_of_a_cross_fiber_effect(
        self, root
    ):
        seq: list[str] = []
        other = root.use(lambda ctx: None)
        await other

        def effect():
            async def disposer() -> None:
                seq.append("f-start")
                await sleep(100)
                seq.append("f-end")

            return disposer

        foreign = other.ctx.effect(effect, "foreign")

        def component(ctx):
            yield lambda: seq.append("after-foreign")
            yield foreign

        fiber = root.use(component)
        await fiber
        assert other.get_effects() == [EffectMetadata(label="foreign", children=[])]

        other_disposing = other.dispose()
        fiber_disposing = fiber.dispose()
        await advance(100)
        await asyncio.gather(other_disposing, fiber_disposing)
        assert seq == ["f-start", "f-end", "after-foreign"]

    @pytest.mark.looptime
    async def test_async_component_iterator_collects_awaited_same_fiber_effects_in_lifo_order(
        self, root
    ):
        seq: list[str] = []

        async def component(ctx):
            yield ctx.effect(lambda: lambda: seq.append("A"), "A")

            async def b() -> None:
                seq.append("B:start")
                await sleep(50)
                seq.append("B:end")

            yield b

        fiber = root.use(component)
        await fiber
        assert fiber.get_effects() == [
            EffectMetadata(label="apply", children=[EffectMetadata(label="A", children=[])])
        ]
        unloading = fiber.dispose()
        await advance(50)
        await unloading
        assert seq == ["B:start", "B:end", "A"]
        assert fiber.get_effects() == []

    async def test_cancels_the_default_teardown_through_the_awaited_disposer(self, root):
        release = mock()
        dispose = await root.effect(lambda: release)
        root.fiber.leak(dispose)
        await root.fiber.dispose()
        assert release.call_count == 0
        await dispose()
        assert release.call_count == 1

    @pytest.mark.looptime
    async def test_service_init_iterator_disposes_yielded_effects_in_lifo_order(self, root):
        seq: list[str] = []

        class Foo:
            def init(self):
                async def first() -> None:
                    seq.append("1-start")
                    await sleep(50)
                    seq.append("1-end")

                async def second() -> None:
                    seq.append("2-start")
                    await sleep(50)
                    seq.append("2-end")

                yield first
                yield second

        fiber = root.use(Foo)
        await fiber
        unloading = fiber.dispose()
        await advance(100)
        await unloading
        assert seq == ["2-start", "2-end", "1-start", "1-end"]
