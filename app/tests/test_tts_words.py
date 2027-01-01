"""P6.4 词级对齐：Edge WordBoundary 采集 / 缓存 sidecar / /api/tts/meta / 重试不重复。"""
import asyncio
import json
from collections import deque
from dataclasses import replace
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.config import Settings, get_settings
from app.server import app
from app.tts import cache_key, start_stream


def _tmp_settings(tmp_path, **kw) -> Settings:
    base = dict(hermes_home=Path("/nonexistent-hermes"), cache_dir=tmp_path,
                tts_voice="zh-CN-XiaoxuanNeural", tts_command=None)
    base.update(kw)
    return Settings(**base)


async def _fail_cmd(text, settings, out_path, timeout=None):
    raise RuntimeError("command fallback down")


def _text_msg(data: str):
    import aiohttp
    return type("M", (), {"type": aiohttp.WSMsgType.TEXT, "data": data})()


def _audio_msg(payload: bytes):
    import aiohttp
    lines = [b"X-RequestId:r", b"Path:audio", b"Content-Type:audio/mpeg"]
    hb = b"\r\n".join(lines)
    raw = (2 + len(hb)).to_bytes(2, "big") + hb + b"\r\n" + payload
    return type("M", (), {"type": aiohttp.WSMsgType.BINARY, "data": raw})()


def _meta_msg(*items) -> str:
    payload = {"Metadata": [
        {
            "Type": "WordBoundary",
            "Data": {
                "Offset": offset,
                "Duration": duration,
                "text": {"Text": text, "Length": len(text), "BoundaryType": "WordBoundary"},
            },
        }
        for text, offset, duration in items
    ]}
    return "X-RequestId:r\r\nPath:audio.metadata\r\n\r\n" + json.dumps(payload, ensure_ascii=False)


def test_edge_config_requests_word_boundary_metadata():
    cfg = tts_mod._edge_config_message({"date_to_string": lambda: "D"})
    assert '"wordBoundaryEnabled":"true"' in cfg
    assert '"sentenceBoundaryEnabled":"false"' in cfg


def test_edge_conn_parses_word_boundary_metadata_into_ms():
    import aiohttp

    class FakeWS:
        closed = False

        def __init__(self):
            self.msgs = deque([
                _text_msg("X-RequestId:r\r\nPath:turn.start\r\n\r\n{}"),
                _text_msg(_meta_msg(("别", 1_000_000, 1_875_000), ("哭", 2_875_000, 3_500_000))),
                _audio_msg(b"mp3-1"),
                _text_msg("X-RequestId:r\r\nPath:turn.end\r\n\r\n{}"),
            ])

        async def send_str(self, s):
            pass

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
        conn = tts_mod._EdgeConn(session=FakeSession(), ws=FakeWS(), voice="zh-CN-XiaoxuanNeural")
        words = []
        with tts_mod.capture_word_boundaries(words):
            chunks = [c async for c in conn.synthesize("别哭。")]
        assert chunks == [b"mp3-1"]
        return words

    assert asyncio.run(go()) == [
        {"text": "别", "startMs": 100.0, "endMs": 287.5},
        {"text": "哭", "startMs": 287.5, "endMs": 637.5},
    ]


def test_edge_library_requests_word_boundary_and_records_timings(monkeypatch):
    import edge_tts

    calls = []

    class FakeComm:
        def __init__(self, text, voice, **kw):
            calls.append((text, voice, kw))

        async def stream(self):
            yield {"type": "audio", "data": b"ID3-A"}
            yield {"type": "WordBoundary", "offset": 1_000_000, "duration": 1_875_000, "text": "别"}
            yield {"type": "audio", "data": b"-B"}

    monkeypatch.setattr(edge_tts, "Communicate", FakeComm)

    async def go():
        words = []
        with tts_mod.capture_word_boundaries(words):
            got = b"".join([c async for c in tts_mod._iter_edge_library_audio("别。", "zh-CN-XiaoxuanNeural")])
        return got, words

    got, words = asyncio.run(go())
    assert got == b"ID3-A-B"
    assert calls == [("别。", "zh-CN-XiaoxuanNeural", {"boundary": "WordBoundary"})]
    assert words == [{"text": "别", "startMs": 100.0, "endMs": 287.5}]


def test_stream_job_collects_words_writes_sidecar_and_meta_endpoint_serves_it(tmp_path, monkeypatch):
    s = _tmp_settings(tmp_path)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    monkeypatch.setattr(tts_mod, "_synth_command", _fail_cmd)
    text = "别哭，我陪着你。"

    async def fake_edge(t, voice):
        tts_mod._record_word_boundary("别", 1_000_000, 1_875_000)
        yield b"ID3-A"
        tts_mod._record_word_boundary("哭", 2_875_000, 3_500_000)
        yield b"-B"

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)

    async def go():
        job = start_stream(text, settings=s)
        assert job is not None
        await job.wait_done()
        return job

    job = asyncio.run(go())
    assert job.error is None
    want = [
        {"text": "别", "startMs": 100.0, "endMs": 287.5},
        {"text": "哭", "startMs": 287.5, "endMs": 637.5},
    ]
    assert job.words == want
    key = cache_key(text)
    sidecar = tmp_path / "tts" / f"{key}.words.json"
    assert sidecar.is_file()
    assert json.loads(sidecar.read_text(encoding="utf-8"))["words"] == want
    assert list((tmp_path / "tts").glob("*.tmp*")) == []

    client = TestClient(app)
    r = client.get("/api/tts/meta", params={"text": text})
    assert r.status_code == 200
    assert r.json() == {"key": key, "ready": True, "words": want}

    # 已落盘的 sidecar 会被重复读取返回一致结果（不依赖内存里的 job 状态）
    r2 = client.get("/api/tts/meta", params={"text": text})
    assert r2.status_code == 200 and r2.json() == r.json()


def test_stream_retry_drops_boundaries_from_failed_attempt(tmp_path, monkeypatch):
    s = _tmp_settings(tmp_path)
    attempts = {"n": 0}

    async def flaky_edge(t, voice):
        attempts["n"] += 1
        if attempts["n"] == 1:
            tts_mod._record_word_boundary("坏", 100_000, 100_000)
            raise RuntimeError("NoAudioReceived: No audio was received.")
        tts_mod._record_word_boundary("好", 1_000_000, 2_000_000)
        yield b"ID3-ok"

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", flaky_edge)

    async def go():
        job = start_stream("重试词边界。", settings=s)
        assert job is not None
        await job.wait_done()
        return job

    job = asyncio.run(go())
    assert job.error is None
    assert attempts["n"] == 2
    assert job.words == [{"text": "好", "startMs": 100.0, "endMs": 300.0}]


def test_meta_endpoint_returns_not_ready_for_old_cache_without_sidecar_and_validates(tmp_path, monkeypatch):
    s = _tmp_settings(tmp_path)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    calls = []

    async def fake_edge(t, voice):
        calls.append(t)
        yield b"ID3"

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)
    client = TestClient(app)
    text = "旧缓存，没有词边界。"
    tdir = tmp_path / "tts"
    tdir.mkdir()
    (tdir / f"{cache_key(text)}.mp3").write_bytes(b"ID3-old")

    r = client.get("/api/tts/meta", params={"text": text})
    assert r.status_code == 200
    assert r.json() == {"key": cache_key(text), "ready": False, "words": []}
    assert calls == []

    assert client.get("/api/tts/meta", params={"text": "   "}).status_code == 400
    assert client.get("/api/tts/meta", params={"text": "x" * 501}).status_code == 400
