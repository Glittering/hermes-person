"""Gate P2 补丁：STT 模型启动预热（修「服务刚起第一次按住说话」冷启动 2.6s > 2s 门槛）。

- stt.warm_up()：0.3s 静音 WAV 走一遍 transcribe_bytes 全链路 → 触发 faster-whisper 模型加载。
- server lifespan：启动时后台线程执行，不阻塞 HTTP/WS 就绪；HERMES_PERSON_STT_WARMUP=0 可关（测试默认关）。
"""
import io
import threading
import time
import wave

from fastapi.testclient import TestClient

import app.stt as stt_mod
from app import server as server_mod


def test_warm_up_runs_silent_wav_through_transcribe(monkeypatch):
    seen = {}

    def fake_transcribe(data, mime=None, *, settings=None):
        seen["data"] = data
        seen["mime"] = mime
        seen["settings"] = settings
        return ""

    monkeypatch.setattr(stt_mod, "transcribe_bytes", fake_transcribe)
    assert stt_mod.warm_up() is True
    assert seen["mime"] == "audio/wav"
    with wave.open(io.BytesIO(seen["data"]), "rb") as w:
        assert w.getnchannels() == 1
        assert w.getsampwidth() == 2
        assert w.getframerate() == 16000
        dur = w.getnframes() / w.getframerate()
    assert 0.2 <= dur <= 0.5


def test_warm_up_failure_is_swallowed(monkeypatch, caplog):
    def boom(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(stt_mod, "transcribe_bytes", boom)
    with caplog.at_level("WARNING", logger="hermes_person.stt"):
        assert stt_mod.warm_up() is False
    assert any("warm-up failed" in r.getMessage() for r in caplog.records)


def test_lifespan_starts_warmup_in_background(monkeypatch):
    monkeypatch.setenv("HERMES_PERSON_STT_WARMUP", "1")
    called = threading.Event()

    def slow_warm_up():
        time.sleep(0.6)
        called.set()
        return True

    monkeypatch.setattr(stt_mod, "warm_up", slow_warm_up)
    t0 = time.monotonic()
    with TestClient(server_mod.app) as client:
        r = client.get("/api/catalog")
        startup_and_http = time.monotonic() - t0
        assert r.status_code == 200
        assert startup_and_http < 0.5, f"启动被预热阻塞了 {startup_and_http*1000:.0f}ms"
        assert called.wait(2.0), "lifespan 未在启动时触发 stt.warm_up"
    assert called.is_set()


def test_lifespan_skips_warmup_when_disabled(monkeypatch):
    monkeypatch.setenv("HERMES_PERSON_STT_WARMUP", "0")
    called = threading.Event()
    monkeypatch.setattr(stt_mod, "warm_up", lambda: called.set() or True)
    with TestClient(server_mod.app) as client:
        assert client.get("/api/catalog").status_code == 200
    assert not called.is_set()
