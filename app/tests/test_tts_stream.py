"""P4.1 流式 TTS（边合成边播）：StreamJob 首块提前 + /api/tts/stream 路由 + 缓存/降级。"""
import asyncio
import time
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.config import Settings, get_settings
from app.server import app
from app.tts import cache_key, start_stream, stream_url


def _tmp_settings(tmp_path, **kw) -> Settings:
    base = dict(hermes_home=Path("/nonexistent-hermes"), cache_dir=tmp_path,
                tts_voice="zh-CN-XiaoxuanNeural", tts_command=None)
    base.update(kw)
    return Settings(**base)


async def _fail_cmd(text, settings, out_path, timeout=None):
    raise RuntimeError("command fallback down")


def test_stream_url_encodes_text():
    text = "你好，世界？a&b"
    url = stream_url(text)
    assert url.startswith("/api/tts/stream?text=")
    assert "%E4%BD%A0%E5%A5%BD" in url
    assert " " not in url and "&" not in url.split("?", 1)[1]


def test_start_stream_cache_hit_returns_none(tmp_path, monkeypatch):
    s = _tmp_settings(tmp_path)
    calls = []

    async def fake_edge(text, voice):
        calls.append(text)
        yield b"ID3-new"

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)
    cache_dir = tmp_path / "tts"
    cache_dir.mkdir()
    (cache_dir / f"{cache_key('缓存命中。')}.mp3").write_bytes(b"ID3-cached")

    async def go():
        return start_stream("缓存命中。", settings=s)

    assert asyncio.run(go()) is None
    assert calls == []


def test_start_stream_first_chunk_before_done_and_caches(tmp_path, monkeypatch):
    s = _tmp_settings(tmp_path)
    timeline = []

    async def fake_edge(text, voice):
        timeline.append(("start", time.monotonic()))
        yield b"ID3-A"
        timeline.append(("first", time.monotonic()))
        await asyncio.sleep(0.12)
        yield b"B"
        timeline.append(("end", time.monotonic()))

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)

    async def go():
        job = start_stream("流式首块测试。", settings=s)
        assert job is not None and job.task is not None
        t0 = time.monotonic()
        ok = await job.wait_first()
        first_wait = time.monotonic() - t0
        assert ok is True
        assert job.chunks == [b"ID3-A"]
        assert job.done is False                         # 首块已到，完整合成还在进行
        assert first_wait < 0.1
        chunks = []
        idx = 0
        while True:
            new, done = await job.wait_from(idx)
            chunks.extend(new)
            idx += len(new)
            if done and idx >= len(job.chunks):
                break
        await job.wait_done()
        return job, chunks

    job, chunks = asyncio.run(go())
    assert job.done is True and job.error is None
    assert b"".join(chunks) == b"ID3-AB"
    assert job.cache_path.name == f"{cache_key('流式首块测试。')}.mp3"
    assert job.cache_path.read_bytes() == b"ID3-AB"
    assert sorted(p.name for p in (tmp_path / "tts").iterdir()) == [job.cache_path.name]
    assert timeline[-1][1] - timeline[0][1] >= 0.1


def test_start_stream_falls_back_to_command_when_edge_fails_before_audio(tmp_path, monkeypatch):
    s = _tmp_settings(tmp_path, tts_command="fake-command", tts_command_timeout=5)
    cmd_calls = []
    edge_calls = []

    async def fail_edge(text, voice):
        edge_calls.append(text)
        raise RuntimeError("edge down")
        yield b""

    async def fake_cmd(text, settings, out_path, timeout=None):
        cmd_calls.append(text)
        out_path.write_bytes(b"CMD-AUDIO")

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fail_edge)
    monkeypatch.setattr(tts_mod, "_synth_command", fake_cmd)

    async def go():
        job = start_stream("降级测试。", settings=s)
        assert await job.wait_first() is True
        await job.wait_done()
        return job

    job = asyncio.run(go())
    assert job.error is None and cmd_calls == ["降级测试。"]
    assert edge_calls == ["降级测试。", "降级测试。"]      # P4.4：先快速重试一次 edge，再降级
    assert b"".join(job.chunks) == b"CMD-AUDIO"
    assert job.cache_path.read_bytes() == b"CMD-AUDIO"


def test_start_stream_retries_edge_once_before_command_fallback(tmp_path, monkeypatch):
    """P4.4：edge 首块前 NoAudioReceived 等瞬时失败 → 立刻进程内重试（不启动 CLI 降级，少等 2~4s）。"""
    s = _tmp_settings(tmp_path, tts_command="fake-command", tts_command_timeout=5)
    edge_calls = []
    cmd_calls = []

    async def flaky_edge(text, voice):
        edge_calls.append(text)
        if len(edge_calls) == 1:
            raise RuntimeError("NoAudioReceived: No audio was received.")
        yield b"ID3-retry"
        yield b"-ok"

    async def fake_cmd(text, settings, out_path, timeout=None):
        cmd_calls.append(text)
        out_path.write_bytes(b"CMD-AUDIO")

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", flaky_edge)
    monkeypatch.setattr(tts_mod, "_synth_command", fake_cmd)

    async def go():
        job = start_stream("重试测试。", settings=s)
        assert await job.wait_first() is True
        await job.wait_done()
        return job

    job = asyncio.run(go())
    assert job.error is None
    assert edge_calls == ["重试测试。", "重试测试。"]
    assert cmd_calls == []
    assert b"".join(job.chunks) == b"ID3-retry-ok"
    assert job.cache_path.read_bytes() == b"ID3-retry-ok"


def test_start_stream_retries_edge_after_first_chunk_timeout(tmp_path, monkeypatch):
    """P4.4：edge 首块超时（卡死）→ 触发快速重试，不无限等也不走慢 CLI 降级。"""
    s = _tmp_settings(tmp_path, tts_command="fake-command", tts_command_timeout=5)
    monkeypatch.setattr(tts_mod, "EDGE_FIRST_CHUNK_TIMEOUT_S", 0.05)
    calls = []
    cmd_calls = []

    async def slow_then_ok(text, voice):
        calls.append(text)
        if len(calls) == 1:
            await asyncio.sleep(5)
            yield b"late"
        else:
            yield b"ID3-fast"

    async def fake_cmd(text, settings, out_path, timeout=None):
        cmd_calls.append(text)
        out_path.write_bytes(b"CMD-AUDIO")

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", slow_then_ok)
    monkeypatch.setattr(tts_mod, "_synth_command", fake_cmd)

    async def go():
        job = start_stream("超时重试。", settings=s)
        ok = await job.wait_first()
        await job.wait_done()
        return job, ok

    t0 = time.monotonic()
    job, ok = asyncio.run(go())
    elapsed = time.monotonic() - t0
    assert ok is True and job.error is None
    assert elapsed < 1.0
    assert calls == ["超时重试。", "超时重试。"]
    assert cmd_calls == []
    assert job.cache_path.read_bytes() == b"ID3-fast"


def test_start_stream_all_failed_marks_done_without_chunks(tmp_path, monkeypatch):
    s = _tmp_settings(tmp_path)

    async def fail_edge(text, voice):
        raise RuntimeError("edge down")
        yield b""

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fail_edge)
    monkeypatch.setattr(tts_mod, "_synth_command", _fail_cmd)

    async def go():
        job = start_stream("全失败测试。", settings=s)
        assert await job.wait_first() is False
        await job.wait_done()
        return job

    job = asyncio.run(go())
    assert job.done is True and job.error is not None
    assert job.chunks == []
    assert not job.cache_path.exists()
    assert list((tmp_path / "tts").iterdir()) == []      # 不残留 tmp


def test_api_tts_stream_route_streams_caches_and_validates(tmp_path, monkeypatch):
    s = replace(get_settings(), cache_dir=tmp_path, tts_command=None)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    monkeypatch.setattr(tts_mod, "_synth_command", _fail_cmd)
    calls = []

    async def fake_edge(text, voice):
        calls.append((text, voice))
        yield b"ID3stream-"
        await asyncio.sleep(0.01)
        yield text.encode("utf-8")

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)
    client = TestClient(app)
    text = "流式路由测试。"

    r = client.get("/api/tts/stream", params={"text": text})
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("audio/mpeg")
    assert r.content == b"ID3stream-" + text.encode("utf-8")
    assert calls == [(text, s.tts_voice)]
    cache_file = tmp_path / "tts" / f"{cache_key(text)}.mp3"
    assert cache_file.read_bytes() == r.content

    r2 = client.get("/api/tts/stream", params={"text": text})
    assert r2.status_code == 200 and r2.content == r.content
    assert len(calls) == 1                               # 二次命中缓存，不再合成

    assert client.get("/api/tts/stream", params={"text": "   "}).status_code == 400
    assert client.get("/api/tts/stream", params={"text": "x" * 501}).status_code == 400


SAFARI_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
             "(KHTML, like Gecko) Version/27.3.1 Safari/605.1.15")


def test_api_tts_stream_safari_waits_full_file_for_finite_duration_and_range(tmp_path, monkeypatch):
    """Safari/WebKit 对 chunked 流式 mp3 会 duration=Infinity、MediaElementSource 无信号且不触发 ended：
    必须等整句落盘后按 FileResponse 返回（有限 Content-Length + 支持 Range）。"""
    s = replace(get_settings(), cache_dir=tmp_path, tts_command=None)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    monkeypatch.setattr(tts_mod, "_synth_command", _fail_cmd)

    async def fake_edge(text, voice):
        yield b"ID3-part1"
        await asyncio.sleep(0.12)
        yield b"part2"

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)
    client = TestClient(app)
    full = b"ID3-part1part2"

    # Safari 首个探测请求：Range: bytes=0-1，且必须等整句合成完才回应（耗时 ≥ 0.1s）
    text = "Safari 探测请求。"
    t0 = time.monotonic()
    r = client.get("/api/tts/stream", params={"text": text},
                   headers={"User-Agent": SAFARI_UA, "Range": "bytes=0-1"})
    elapsed = time.monotonic() - t0
    assert elapsed >= 0.1
    assert r.status_code == 206
    assert r.headers["content-range"] == f"bytes 0-1/{len(full)}"
    assert r.headers["content-length"] == "2"
    assert r.content == full[:2]

    # Safari 随后的完整 Range 请求：命中缓存，返回全文 206
    r2 = client.get("/api/tts/stream", params={"text": text},
                    headers={"User-Agent": SAFARI_UA, "Range": f"bytes=0-{len(full) - 1}"})
    assert r2.status_code == 206
    assert r2.headers["content-range"] == f"bytes 0-{len(full) - 1}/{len(full)}"
    assert r2.content == full

    # 无 Range 的 Safari 请求：同样走完整文件（200 + Content-Length），不能返回 chunked 流
    text2 = "Safari 无 Range 请求。"
    t0 = time.monotonic()
    r3 = client.get("/api/tts/stream", params={"text": text2}, headers={"User-Agent": SAFARI_UA})
    assert time.monotonic() - t0 >= 0.1
    assert r3.status_code == 200
    assert r3.headers["content-length"] == str(len(full))
    assert r3.content == full


@pytest.mark.live
def test_live_stream_first_chunk_before_complete(tmp_path):
    """真实 edge_tts：流式首块必须早于整句合成完成（记录实测时间）。"""
    s = Settings(hermes_home=get_settings().hermes_home, cache_dir=tmp_path,
                 tts_voice=get_settings().tts_voice, tts_command=None)
    text = "主人你今天状态好好，说话声音软软的，很适合陪着你待一会儿。"
    t0 = time.perf_counter()
    first_at = None

    async def go():
        nonlocal first_at
        job = start_stream(text, settings=s)
        assert job is not None
        try:
            assert await job.wait_first() is True
            first_at = time.perf_counter() - t0
            await job.wait_done()
            return job
        finally:
            # P4.5：live 直连池会在 loop 上留空闲长连接；asyncio.run 关闭 loop 前收尾，避免
            # "Unclosed client session / Event loop is closed" 噪声（服务端由 lifespan 负责）。
            await tts_mod.close_edge_pools()

    job = asyncio.run(go())
    total = time.perf_counter() - t0
    data = job.cache_path.read_bytes()
    assert job.error is None and len(data) > 1000
    assert data[:3] == b"ID3" or (len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0)
    assert first_at < total
    print(f"\n[live] stream first_chunk={first_at*1000:.0f}ms total={total*1000:.0f}ms size={len(data)}B")
