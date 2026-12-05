"""Port of ``packages/core/tests/dispose.spec.ts``."""

from __future__ import annotations

import asyncio

import pytest

from cordis import EffectMeta

from .utils import advance, mock, sleep


async def wait(value):
    """JS: `await value`."""
    return await value


class TestEffects:
    async def test_dispose_by_component(self, root):
        dispose = mock()

        def component(ctx):
            ctx.effect(lambda: dispose, "test")

        fiber = root.use(component)
        await fiber
        assert fiber.get_effects() == [EffectMeta(label="test", children=[])]
        assert dispose.call_count == 0
        await fiber.dispose()
        assert dispose.call_count == 1
        await fiber.dispose()
        assert dispose.call_count == 1

    async def test_dispose_manually(self, root):
        dispose1 = mock()
        dispose2 = root.effect(lambda: dispose1)
        assert root.fiber.get_effects() == [EffectMeta(label="anonymous", children=[])]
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
            yield root.on("custom-event", lambda: None)
            yield dispose2

            def inner():
                yield root.on("custom-event", lambda: None)
                yield dispose3

            yield root.effect(inner)

        dispose = root.effect(effect)
        root.on("custom-event", lambda: None)
        assert root.fiber.get_effects() == [
            EffectMeta(
                label="anonymous",
                children=[
                    # only root level anonymous effects are included
                    EffectMeta(label='ctx.on("custom-event")', children=[]),
                    EffectMeta(
                        label="anonymous",
                        children=[EffectMeta(label='ctx.on("custom-event")', children=[])],
                    ),
                ],
            ),
            EffectMeta(label='ctx.on("custom-event")', children=[]),
        ]
        assert seq == []
        dispose()
        assert seq == [3, 2, 1]
        dispose()
        assert seq == [3, 2, 1]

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
        dispose2, _ = await asyncio.gather(wait(dispose), advance(300))
        assert seq == [1, 3, 5]
        await dispose2()
        assert seq == [1, 3, 5, 6, 4, 2]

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
        with pytest.raises(RuntimeError, match="test"):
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
