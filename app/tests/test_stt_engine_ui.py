"""P6.16 网页 STT 引擎下拉框：WS 协议（hello/stt.set/stt.state）与静态前端接线契约。

- 服务端：hello.ok 带 stt 描述；hello 可携带偏好引擎；stt.set 校验并只改当前 ChatSession 的 settings，
  不污染全局 get_settings() 或其他 client_id 会话；无效值返回 stt.error 并保持原引擎。
- 前端：index.html 有 sttEngine 下拉框与 sttNote 提示；app.js 通过 stt.set/stt.state 切换、持久化偏好、
  断线禁用、重连 hello 时恢复偏好。
"""
import base64
from dataclasses import replace

from fastapi.testclient import TestClient

from app import server as server_mod
from app.config import STT_ENGINE_CHOICES, get_settings
from app.server import app

from pathlib import Path
import re

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX = STATIC / "index.html"
APP_JS = STATIC / "app.js"


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def _setup_settings(monkeypatch, *, engine="faster_whisper", tinyasr=True):
    base = replace(get_settings(), stt_engine=engine)
    monkeypatch.setattr(server_mod, "get_settings", lambda: base)
    monkeypatch.setattr(server_mod.tinyasr_stt, "is_available", lambda settings: tinyasr)
    return base


def _recv_until(ws, pred, limit=80):
    msgs = []
    for _ in range(limit):
        m = ws.receive_json()
        msgs.append(m)
        if pred(msgs):
            return msgs
    raise AssertionError(f"未在 {limit} 条消息内满足条件，最后几条: {msgs[-4:]}")


def test_hello_ok_reports_stt_state_and_tinyasr_availability(monkeypatch):
    _setup_settings(monkeypatch, tinyasr=True)
    with TestClient(app).websocket_connect("/ws?client_id=stt-ui-hello") as ws:
        ws.send_json({"type": "hello"})
        msg = ws.receive_json()
    assert msg["type"] == "hello.ok"
    assert msg["stt"] == {
        "engine": "faster_whisper",
        "choices": list(STT_ENGINE_CHOICES),
        "tinyasr_available": True,
    }
    assert msg["stt"]["choices"] == ["faster_whisper", "tinyasr", "auto"]


def test_hello_applies_saved_stt_engine_preference_and_normalizes(monkeypatch):
    _setup_settings(monkeypatch)
    with TestClient(app).websocket_connect("/ws?client_id=stt-ui-pref") as ws:
        ws.send_json({"type": "hello", "stt_engine": "TinyASR"})
        msg = ws.receive_json()
        assert msg["type"] == "hello.ok"
        assert msg["stt"]["engine"] == "tinyasr"

        # 非法偏好忽略，保持当前引擎
        ws.send_json({"type": "hello", "stt_engine": "bogus-engine"})
        msg = ws.receive_json()
        assert msg["type"] == "hello.ok"
        assert msg["stt"]["engine"] == "tinyasr"

        # 连字符归一为 faster_whisper
        ws.send_json({"type": "hello", "stt_engine": "faster-whisper"})
        msg = ws.receive_json()
        assert msg["stt"]["engine"] == "faster_whisper"


def test_stt_set_updates_session_and_next_voice_uses_new_engine(monkeypatch):
    _setup_settings(monkeypatch, tinyasr=True)
    seen = {}

    def fake_transcribe(data, mime=None, *, settings=None):
        seen["engine"] = settings.stt_engine
        seen["data"] = data
        return ""

    monkeypatch.setattr(server_mod, "transcribe_bytes", fake_transcribe)

    with TestClient(app).websocket_connect("/ws?client_id=stt-ui-set") as ws:
        ws.send_json({"type": "hello"})
        assert ws.receive_json()["type"] == "hello.ok"

        ws.send_json({"type": "stt.set", "engine": "tinyasr"})
        state = ws.receive_json()
        assert state == {
            "type": "stt.state",
            "engine": "tinyasr",
            "choices": list(STT_ENGINE_CHOICES),
            "tinyasr_available": True,
        }

        ws.send_json({"type": "voice.start", "mime": "audio/webm"})
        ws.send_json({"type": "voice.chunk", "data": _b64(b"voice-bytes")})
        ws.send_json({"type": "voice.end", "mime": "audio/webm"})
        msgs = _recv_until(ws, lambda ms: any(m["type"] == "transcript" for m in ms))

    assert msgs[0] == {"type": "transcript", "text": "", "final": True}
    assert seen == {"engine": "tinyasr", "data": b"voice-bytes"}


def test_stt_set_invalid_returns_error_and_keeps_engine(monkeypatch):
    _setup_settings(monkeypatch)
    with TestClient(app).websocket_connect("/ws?client_id=stt-ui-bad") as ws:
        ws.send_json({"type": "stt.set", "engine": "whisper-turbo"})
        err = ws.receive_json()
        assert err["type"] == "stt.error"
        assert isinstance(err.get("message"), str) and err["message"]

        ws.send_json({"type": "hello"})
        assert ws.receive_json()["stt"]["engine"] == "faster_whisper"


def test_stt_engine_is_session_local_and_does_not_mutate_global_settings(monkeypatch):
    base = _setup_settings(monkeypatch)
    with TestClient(app).websocket_connect("/ws?client_id=stt-ui-a") as a, \
            TestClient(app).websocket_connect("/ws?client_id=stt-ui-b") as b:
        a.send_json({"type": "hello"})
        assert a.receive_json()["stt"]["engine"] == "faster_whisper"
        b.send_json({"type": "hello"})
        assert b.receive_json()["stt"]["engine"] == "faster_whisper"

        a.send_json({"type": "stt.set", "engine": "tinyasr"})
        assert a.receive_json()["engine"] == "tinyasr"

        b.send_json({"type": "hello"})
        assert b.receive_json()["stt"]["engine"] == "faster_whisper"
        a.send_json({"type": "hello"})
        assert a.receive_json()["stt"]["engine"] == "tinyasr"

    assert base.stt_engine == "faster_whisper"
    assert get_settings().stt_engine == "faster_whisper"


def test_index_has_stt_engine_dropdown_with_three_choices():
    html = INDEX.read_text(encoding="utf-8")
    m = re.search(r'<select[^>]*id="sttEngine"[^>]*>(.*?)</select>', html, re.S)
    assert m, "缺少 id=sttEngine 下拉框"
    select_tag = html[m.start():html.index(">", m.start()) + 1]
    assert "disabled" in select_tag, "连接成功前下拉框应禁用"
    assert 'aria-label="语音识别引擎"' in select_tag or 'aria-label="语音识别引擎"' in html
    options = dict(re.findall(r'<option[^>]*value="([^"]+)"[^>]*>(.*?)</option>', m.group(1), re.S))
    assert set(options) == set(STT_ENGINE_CHOICES)
    assert "TinyASR" in options["tinyasr"]
    assert "faster-whisper" in options["faster_whisper"]
    assert "自动" in options["auto"]
    assert 'id="sttNote"' in html
    assert 'for="sttEngine"' in html


def test_index_voice_options_css_has_compact_mini_layout():
    html = INDEX.read_text(encoding="utf-8")
    assert ".voice-options" in html
    assert re.search(r"html\.mini\s+\.voice-options", html), "mini 小窗需要紧凑样式"
    assert ".stt-note" in html


def test_app_js_wires_stt_dropdown_protocol_and_persistence():
    js = APP_JS.read_text(encoding="utf-8")
    for token in (
        "sttEngine", "sttNote", "STT_ENGINE_KEY",
        "type: 'stt.set'", "case 'stt.state':", "case 'stt.error':",
        "tinyasr_available", "hello.stt_engine", "applySttState",
        "localStorage.getItem(STT_ENGINE_KEY)", "localStorage.setItem(STT_ENGINE_KEY",
    ):
        assert token in js, f"app.js 缺少 STT 下拉框接线: {token}"
    # 断线时禁用；hello.ok 应用服务端状态时恢复可用
    closed = js[js.index("function onSocketClosed()"):]
    closed = closed[:closed.index("function connect()")]
    assert "sttSelect.disabled = true" in closed
    hello_ok = js[js.index("case 'hello.ok':"):]
    hello_ok = hello_ok[:hello_ok.index("case 'resume.ok':")]
    assert "msg.stt" in hello_ok and "applySttState(" in hello_ok
    # 切换失败回退到当前有效引擎
    err = js[js.index("case 'stt.error':"):]
    err = err[:err.index("default:")]
    assert "sttSelect.value = sttState.engine" in err
