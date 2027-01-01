"""P4.5：Edge TTS 长连接池（预热 + 复用 + 失效丢弃 + 库回退）单元测试。

背景：edge_tts 7.3.1 的 Communicate 每次合成都会新建 aiohttp ClientSession + WebSocket 握手（实测约
0.8s），真正首块音频只要约 0.2~0.3s。本节点在进程内维护长连接池：提前建立连接，合成时直接复用，
把文字→首段的 TTS 合成延迟从约 1.2s 压到约 0.3s；池不可用/协议异常时回退 edge_tts 库。
"""
import asyncio
import time
from collections import deque
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.config import Settings


class FakeConn:
    def __init__(self, idx: int, *, fail_after_first: bool = False, hang_after_first: bool = False):
        self.idx = idx
        self.closed = False
        self.broken = False
        self.created_at = time.monotonic()
        self.calls: list[str] = []
        self.fail_after_first = fail_after_first
        self.hang_after_first = hang_after_first

    def is_usable(self) -> bool:
        return not self.closed and not self.broken

    async def synthesize(self, text: str):
        self.calls.append(text)
        yield f"FA{self.idx}:{text}".encode("utf-8")
        if self.fail_after_first:
            raise RuntimeError("stream broke mid-turn")
        if self.hang_after_first:
            await asyncio.sleep(10)
        yield f"-{self.idx}".encode("utf-8")

    async def close(self) -> None:
        self.closed = True


async def _settle(predicate, timeout: float = 1.0) -> None:
    t0 = time.monotonic()
    while not predicate():
        if time.monotonic() - t0 > timeout:
            raise AssertionError("condition not met in time")
        await asyncio.sleep(0.005)


# ---------------------------------------------------------------- 连接池核心

def test_pool_warms_idle_connections_and_reuses_them():
    async def go():
        created: list[FakeConn] = []

        async def connect():
            c = FakeConn(len(created))
            created.append(c)
            return c

        pool = tts_mod._EdgePool(connect=connect, idle_target=2, max_warming=2)
        assert pool.warm() == 2
        await _settle(lambda: pool.stats()["idle"] == 2)
        assert len(created) == 2

        a = await pool.acquire()
        b = await pool.acquire()
        assert {a, b} == set(created)             # 两次取用直接拿到预热好的连接，不临时握手
        assert len(created) == 2
        pool.release(a)
        pool.release(b)
        assert list(pool._idle) == [a, b]         # 用完归还，保持可复用
        assert not a.closed and not b.closed

        n = len(created)
        c = await pool.acquire()
        assert c is a and len(created) == n       # 再次取用仍是池内连接，acquire 本身不新建

    asyncio.run(go())


def test_pool_discards_broken_idle_connection_on_acquire():
    async def go():
        created: list[FakeConn] = []

        async def connect():
            c = FakeConn(len(created))
            created.append(c)
            return c

        pool = tts_mod._EdgePool(connect=connect, idle_target=1, max_warming=1)
        pool.warm()
        await _settle(lambda: pool.stats()["idle"] == 1)
        bad = pool._idle[0]
        bad.broken = True

        conn = await pool.acquire()
        assert conn is not bad and conn.idx == 1
        await _settle(lambda: bad.closed)
        assert bad not in list(pool._idle)

    asyncio.run(go())


def test_pool_synthesize_releases_on_success_and_discards_on_failure():
    async def go():
        created: list[FakeConn] = []

        async def connect():
            c = FakeConn(len(created), fail_after_first=(len(created) == 0))
            created.append(c)
            return c

        pool = tts_mod._EdgePool(connect=connect, idle_target=1, max_warming=1)
        pool.warm()
        await _settle(lambda: pool.stats()["idle"] == 1)
        first = created[0]

        # 失败：中途抛错 → 丢弃且关闭，不把半途连接放回池
        with pytest.raises(RuntimeError):
            async for _ in pool.synthesize("第一句"):
                pass
        await _settle(lambda: first.closed)
        assert first not in list(pool._idle)

        # 池自动补新连接；下一次合成成功并归还
        await _settle(lambda: pool.stats()["idle"] == 1)
        second = pool._idle[0]
        assert second is not first
        chunks = [c async for c in pool.synthesize("第二句")]
        assert chunks == [f"FA1:第二句".encode(), b"-1"]
        await _settle(lambda: second in list(pool._idle) or len(pool._idle) >= 1)
        assert not second.closed

    asyncio.run(go())


def test_pool_synthesize_abandoned_mid_stream_discards_connection():
    """用户打断/流被关闭：生成器提前 aclose，连接必须丢弃，不能带着半个 turn 复用。"""
    async def go():
        created: list[FakeConn] = []

        async def connect():
            c = FakeConn(len(created), hang_after_first=True)
            created.append(c)
            return c

        pool = tts_mod._EdgePool(connect=connect, idle_target=1, max_warming=1)
        pool.warm()
        await _settle(lambda: pool.stats()["idle"] == 1)
        conn = created[0]

        agen = pool.synthesize("半截")
        first = await anext(agen)
        assert first.startswith(b"FA0:")
        await agen.aclose()
        await _settle(lambda: conn.closed)
        assert conn not in list(pool._idle)

    asyncio.run(go())


def test_pool_warm_replaces_stale_idle_connections():
    """空闲较久的连接在用户再次对话时被替换（新连接在模型思考期间后台建好，避免首个请求冷握手）。"""
    async def go():
        created: list[FakeConn] = []

        async def connect():
            c = FakeConn(len(created))
            created.append(c)
            return c

        pool = tts_mod._EdgePool(connect=connect, idle_target=1, max_warming=1)
        pool.warm()
        await _settle(lambda: pool.stats()["idle"] == 1)
        old = created[0]
        old.created_at = time.monotonic() - 100.0

        pool.warm(stale_after_s=45.0)
        await _settle(lambda: pool.stats()["idle"] == 1 and pool._idle[0] is not old)
        assert old.closed
        assert created[1] in list(pool._idle)

    asyncio.run(go())


# ---------------------------------------------------------------- _iter_edge_audio：池优先 + 库回退

def test_iter_edge_audio_uses_pool_first(monkeypatch):
    used = {"pool": 0, "lib": 0}

    class Pool:
        async def synthesize(self, text):
            used["pool"] += 1
            yield b"POOL-" + text.encode()

    async def fake_pool(voice):
        return Pool()

    async def lib(text, voice):
        used["lib"] += 1
        yield b"LIB"

    monkeypatch.setattr(tts_mod, "_get_edge_pool", fake_pool, raising=False)
    monkeypatch.setattr(tts_mod, "_iter_edge_library_audio", lib, raising=False)

    async def collect():
        return [c async for c in tts_mod._iter_edge_audio("你好", "zh-CN-XiaoxuanNeural")]

    assert asyncio.run(collect()) == [b"POOL-" + "你好".encode()]
    assert used == {"pool": 1, "lib": 0}


def test_iter_edge_audio_falls_back_to_library_when_pool_fails_before_audio(monkeypatch):
    used = {"pool": 0, "lib": 0}

    class BrokenPool:
        async def synthesize(self, text):
            used["pool"] += 1
            raise RuntimeError("pool connect refused")
            yield b""

    async def fake_pool(voice):
        return BrokenPool()

    async def lib(text, voice):
        used["lib"] += 1
        yield b"LIB-A"
        yield b"LIB-B"

    monkeypatch.setattr(tts_mod, "_get_edge_pool", fake_pool, raising=False)
    monkeypatch.setattr(tts_mod, "_iter_edge_library_audio", lib, raising=False)

    async def collect():
        return [c async for c in tts_mod._iter_edge_audio("你好", "zh-CN-XiaoxuanNeural")]

    assert asyncio.run(collect()) == [b"LIB-A", b"LIB-B"]
    assert used == {"pool": 1, "lib": 1}


def test_iter_edge_audio_does_not_fallback_after_pool_yielded_audio(monkeypatch):
    """池已经产出过音频后再失败：不能回退库重头合成，避免重复音频；异常原样抛出交上层。"""
    used = {"lib": 0}

    class MidFailPool:
        async def synthesize(self, text):
            yield b"POOL-PART"
            raise RuntimeError("boom mid-stream")

    async def fake_pool(voice):
        return MidFailPool()

    async def lib(text, voice):
        used["lib"] += 1
        yield b"LIB"

    monkeypatch.setattr(tts_mod, "_get_edge_pool", fake_pool, raising=False)
    monkeypatch.setattr(tts_mod, "_iter_edge_library_audio", lib, raising=False)

    async def collect():
        out = []
        async for c in tts_mod._iter_edge_audio("你好", "zh-CN-XiaoxuanNeural"):
            out.append(c)
        return out

    with pytest.raises(RuntimeError):
        asyncio.run(collect())
    assert used["lib"] == 0


def test_iter_edge_audio_uses_library_for_very_long_text(monkeypatch):
    """超长文本（>4000 字节）走库自带分片逻辑，不进单条 SSML 连接池路径。"""
    used = {"pool": 0, "lib": 0}

    class Pool:
        async def synthesize(self, text):
            used["pool"] += 1
            yield b"POOL"

    async def fake_pool(voice):
        return Pool()

    async def lib(text, voice):
        used["lib"] += 1
        yield b"LIB"

    monkeypatch.setattr(tts_mod, "_get_edge_pool", fake_pool, raising=False)
    monkeypatch.setattr(tts_mod, "_iter_edge_library_audio", lib, raising=False)

    async def collect():
        return [c async for c in tts_mod._iter_edge_audio("长" * 2000, "zh-CN-XiaoxuanNeural")]

    assert asyncio.run(collect()) == [b"LIB"]
    assert used == {"pool": 0, "lib": 1}


# ---------------------------------------------------------------- 长连接协议解析（假 WS，离线）

def _text_msg(data: str):
    import aiohttp
    return type("M", (), {"type": aiohttp.WSMsgType.TEXT, "data": data})()


def _audio_msg(payload: bytes, path: bytes = b"audio", content_type: bytes | None = b"audio/mpeg"):
    import aiohttp
    lines = [b"X-RequestId:r", b"Path:" + path]
    if content_type is not None:
        lines.append(b"Content-Type:" + content_type)
    hb = b"\r\n".join(lines)
    hl = 2 + len(hb)
    raw = hl.to_bytes(2, "big") + hb + b"\r\n" + payload
    return type("M", (), {"type": aiohttp.WSMsgType.BINARY, "data": raw})()


def test_edge_conn_sends_ssml_and_parses_audio_until_turn_end():
    import aiohttp

    class FakeWS:
        def __init__(self):
            self.closed = False
            self.sent: list[str] = []
            self.msgs = deque([
                _text_msg("X-RequestId:r\r\nPath:turn.start\r\n\r\n{}"),
                _text_msg("X-RequestId:r\r\nPath:response\r\n\r\n{}"),
                _text_msg("X-RequestId:r\r\nPath:audio.metadata\r\n\r\n{}"),
                _audio_msg(b"mp3-1"),
                _audio_msg(b""),  # 无数据的结束帧：忽略
                _audio_msg(b"mp3-2"),
                _text_msg("X-RequestId:r\r\nPath:turn.end\r\n\r\n{}"),
            ])

        async def send_str(self, s):
            self.sent.append(s)

        async def receive(self):
            if not self.msgs:
                return type("M", (), {"type": aiohttp.WSMsgType.CLOSE, "data": 1000})()
            return self.msgs.popleft()

        async def close(self):
            self.closed = True

    class FakeSession:
        closed = False

        async def close(self):
            self.closed = True

    async def go():
        ws = FakeWS()
        conn = tts_mod._EdgeConn(session=FakeSession(), ws=ws, voice="zh-CN-XiaoxuanNeural")
        chunks = [c async for c in conn.synthesize("你好<&")]
        assert chunks == [b"mp3-1", b"mp3-2"]
        assert len(ws.sent) == 1
        assert "Path:ssml" in ws.sent[0] and "XiaoxuanNeural" in ws.sent[0]
        assert "你好&lt;&amp;" in ws.sent[0]
        assert conn.is_usable()

    asyncio.run(go())


def test_edge_conn_raises_no_audio_and_marks_broken_on_early_turn_end():
    async def go():
        class FakeWS:
            closed = False

            async def send_str(self, s):
                pass

            async def receive(self):
                return _text_msg("X-RequestId:r\r\nPath:turn.end\r\n\r\n{}")

            async def close(self):
                self.closed = True

        class FakeSession:
            async def close(self):
                pass

        conn = tts_mod._EdgeConn(session=FakeSession(), ws=FakeWS(), voice="zh-CN-XiaoxuanNeural")
        with pytest.raises(RuntimeError, match="NoAudioReceived"):
            async for _ in conn.synthesize("保持安静"):
                pass
        assert not conn.is_usable()

    asyncio.run(go())


def test_edge_conn_marks_broken_when_stream_abandoned():
    async def go():
        class FakeWS:
            closed = False

            async def send_str(self, s):
                pass

            async def receive(self):
                return _audio_msg(b"part")

            async def close(self):
                self.closed = True

        class FakeSession:
            async def close(self):
                pass

        conn = tts_mod._EdgeConn(session=FakeSession(), ws=FakeWS(), voice="zh-CN-XiaoxuanNeural")
        agen = conn.synthesize("半句")
        assert await anext(agen) == b"part"
        await agen.aclose()
        assert not conn.is_usable()

    asyncio.run(go())


# ---------------------------------------------------------------- 预热接线

def test_lifespan_schedules_tts_pool_warmup_without_blocking(monkeypatch):
    monkeypatch.setenv("HERMES_PERSON_TTS_WARMUP", "1")
    calls: list = []
    closed: list = []

    def fake_warm(voice=None):
        calls.append(voice)
        return 1

    async def fake_close():
        closed.append(True)

    monkeypatch.setattr(tts_mod, "warm_edge_pool", fake_warm)
    monkeypatch.setattr(tts_mod, "close_edge_pools", fake_close)
    t0 = time.monotonic()
    with TestClient(server_mod.app) as client:
        r = client.get("/api/catalog")
        assert r.status_code == 200
        assert time.monotonic() - t0 < 0.5
    assert len(calls) == 1
    assert closed == [True]


def test_lifespan_skips_tts_pool_warmup_when_disabled(monkeypatch):
    monkeypatch.setenv("HERMES_PERSON_TTS_WARMUP", "0")
    calls: list = []
    monkeypatch.setattr(tts_mod, "warm_edge_pool", lambda voice=None: calls.append(voice), raising=False)
    monkeypatch.setattr(tts_mod, "close_edge_pools", lambda: asyncio.sleep(0), raising=False)
    with TestClient(server_mod.app) as client:
        assert client.get("/api/catalog").status_code == 200
    assert calls == []


def test_chat_and_voice_start_trigger_edge_pool_warmup(monkeypatch, tmp_path):
    calls: list = []
    monkeypatch.setattr(tts_mod, "warm_edge_pool", lambda voice=None: calls.append(voice) or 1, raising=False)
    settings = Settings(hermes_home=Path("/nonexistent-hermes"), cache_dir=tmp_path,
                        tts_voice="zh-CN-XiaoxuanNeural")
    session = server_mod.ChatSession(None, settings=settings)

    async def send_many(*a, **k):
        return None

    async def fake_run(*a, **k):
        return None

    session.send_many = send_many
    session._run = fake_run

    async def go():
        await session.on_voice_start("audio/wav")
        await session.submit_chat("你好")
        if session.run_task is not None:
            await session.run_task

    asyncio.run(go())
    assert calls == ["zh-CN-XiaoxuanNeural", "zh-CN-XiaoxuanNeural"]
