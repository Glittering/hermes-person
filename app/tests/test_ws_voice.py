"""P2.1 WS 语音：voice.start/chunk/end → transcript + 自动起 run（FakeRuns + FakeSTT）。"""
import asyncio
import base64
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.config import get_settings
from app.server import app
from app.stt import STTError


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    s = replace(get_settings(), cache_dir=tmp_path)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    return s


class FakeClient:
    async def aclose(self):
        pass


def install_fake_runs(monkeypatch, *, script, run_ids=None, create_calls=None, stop_calls=None,
                      synth_calls=None):
    run_ids = run_ids if run_ids is not None else ["run_v"]
    state = {"n": 0}

    async def fake_create(client, *, input, session_id=None, instructions=None):
        idx = min(state["n"], len(run_ids) - 1)
        state["n"] += 1
        if create_calls is not None:
            create_calls.append({"input": input, "session_id": session_id, "instructions": instructions})
        return {"run_id": run_ids[idx], "status": "started"}

    async def fake_stream(client, run_id, last_seq=-1):
        for frame in script[run_id]:
            if isinstance(frame, float):
                await asyncio.sleep(frame)
                continue
            yield dict(frame)

    async def fake_stop(client, run_id):
        if stop_calls is not None:
            stop_calls.append(run_id)
        return {"status": "stopping"}

    async def fake_edge(text, voice):
        if synth_calls is not None:
            synth_calls.append(text)
        yield b"ID3fake-mp3:" + text.encode("utf-8")

    async def fail_cmd(text, settings, out_path, timeout=None):
        raise RuntimeError("fake command failure")

    monkeypatch.setattr(server_mod, "make_client", lambda settings=None: FakeClient())
    monkeypatch.setattr(server_mod, "create_run", fake_create)
    monkeypatch.setattr(server_mod, "stream_events", fake_stream)
    monkeypatch.setattr(server_mod, "stop_run", fake_stop)
    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)
    monkeypatch.setattr(tts_mod, "_synth_command", fail_cmd)


def recv_until(ws, pred, limit=120):
    msgs = []
    for _ in range(limit):
        m = ws.receive_json()
        msgs.append(m)
        if pred(msgs):
            return msgs
    raise AssertionError(f"未在 {limit} 条消息内满足条件，最后几条: {msgs[-4:]}")


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


def test_ws_voice_full_flow_transcript_then_run(monkeypatch):
    script = {"run_v": [
        {"event": "message.delta", "run_id": "run_v", "delta": "今天天气", "_seq": 1},
        {"event": "message.delta", "run_id": "run_v", "delta": "不错哦。", "_seq": 2},
        {"event": "run.completed", "run_id": "run_v", "_seq": 3},
    ]}
    create_calls, synth_calls, stt_calls = [], [], []

    def fake_transcribe(data, mime=None, *, settings=None):
        stt_calls.append((data, mime))
        return "今天天气怎么样？"

    install_fake_runs(monkeypatch, script=script, create_calls=create_calls, synth_calls=synth_calls)
    monkeypatch.setattr(server_mod, "transcribe_bytes", fake_transcribe)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "voice.start", "mime": "audio/webm;codecs=opus"})
        ws.send_json({"type": "voice.chunk", "data": b64(b"webm-part1")})
        ws.send_json({"type": "voice.chunk", "data": b64(b"webm-part2")})
        ws.send_json({"type": "voice.end", "mime": "audio/webm;codecs=opus"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
        ws.send_json({"type": "playback.done", "run_id": "run_v"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))

    assert stt_calls == [(b"webm-part1webm-part2", "audio/webm;codecs=opus")]
    ctrl = [m for m in msgs if m["type"] != "tts.segment"]
    assert [m["type"] for m in ctrl] == ["transcript", "status", "rig", "status",
                                          "assistant.delta", "assistant.delta", "assistant.done"]
    assert ctrl[0] == {"type": "transcript", "text": "今天天气怎么样？", "final": True}
    assert ctrl[1] == {"type": "status", "state": "thinking", "run_id": None}
    assert ctrl[2] == {"type": "rig", "cmd": {"act": "think", "emote": "thinking"}}
    assert ctrl[3] == {"type": "status", "state": "speaking", "run_id": "run_v"}
    assert "".join(m["delta"] for m in ctrl[4:6]) == "今天天气不错哦。"
    # P6.11：中性回复默认平静 neutral 底色，由 tts.segment.cues 在音频开播时应用；done 带服务端分镜
    assert ctrl[6] == {"type": "assistant.done", "text": "今天天气不错哦。", "cues": [
        {"kind": "emote", "value": "neutral", "offset": 0},
    ]}
    assert tail == [
        {"type": "rig", "cmd": {"act": "nod"}},
        {"type": "status", "state": "idle", "run_id": "run_v"},
    ]
    assert create_calls and create_calls[0]["input"] == "今天天气怎么样？"
    assert create_calls[0]["session_id"] == "hermes-person-web"
    assert synth_calls == ["今天天气不错哦。"]


def test_ws_voice_empty_transcript_reports_error_and_no_run(monkeypatch):
    create_calls = []
    install_fake_runs(monkeypatch, script={}, create_calls=create_calls)
    monkeypatch.setattr(server_mod, "transcribe_bytes", lambda data, mime=None, *, settings=None: "   ")
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "voice.start", "mime": "audio/webm"})
        ws.send_json({"type": "voice.chunk", "data": b64(b"x")})
        ws.send_json({"type": "voice.end", "mime": "audio/webm"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
    assert [m["type"] for m in msgs] == ["transcript", "run.error", "rig", "status"]
    assert msgs[0] == {"type": "transcript", "text": "", "final": True}
    assert msgs[2]["cmd"] == {"emote": "speechless", "fx": "sweat"}
    assert msgs[3]["state"] == "idle"
    assert create_calls == []


def test_ws_voice_stt_failure_reports_error(monkeypatch):
    create_calls = []

    def boom(data, mime=None, *, settings=None):
        raise STTError("音频解码失败")

    install_fake_runs(monkeypatch, script={}, create_calls=create_calls)
    monkeypatch.setattr(server_mod, "transcribe_bytes", boom)
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "voice.start", "mime": "audio/webm"})
        ws.send_json({"type": "voice.chunk", "data": b64(b"bad")})
        ws.send_json({"type": "voice.end", "mime": "audio/webm"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
    assert [m["type"] for m in msgs] == ["run.error", "rig", "status"]
    assert "音频解码失败" in msgs[0]["message"]
    assert msgs[1]["cmd"] == {"emote": "speechless", "fx": "sweat"}
    assert create_calls == []


def test_ws_voice_end_without_data_reports_error(monkeypatch):
    install_fake_runs(monkeypatch, script={})
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "voice.end", "mime": "audio/webm"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
    assert [m["type"] for m in msgs] == ["run.error", "rig", "status"]
    assert "录音" in msgs[0]["message"]


def test_ws_voice_diag_logs_cover_end_stt_playback(monkeypatch, caplog):
    """P4.3：服务端诊断日志记录 voice.end 字节数、STT 耗时/字数、playback.done，便于排查真实语音失败。"""
    import logging
    script = {"run_log": [
        {"event": "message.delta", "run_id": "run_log", "delta": "收到。", "_seq": 1},
        {"event": "run.completed", "run_id": "run_log", "_seq": 2},
    ]}
    install_fake_runs(monkeypatch, script=script, run_ids=["run_log"])
    monkeypatch.setattr(server_mod, "transcribe_bytes", lambda data, mime=None, *, settings=None: "日志测试")
    caplog.set_level(logging.INFO, logger="hermes_person.server")
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "voice.start", "mime": "audio/wav"})
        ws.send_json({"type": "voice.chunk", "data": b64(b"12345")})
        ws.send_json({"type": "voice.end", "mime": "audio/wav"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
        assert any(m["type"] == "transcript" and m["text"] == "日志测试" for m in msgs)
        ws.send_json({"type": "playback.done", "run_id": "run_log"})
        recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
    text = "\n".join(r.getMessage() for r in caplog.records)
    assert "voice.start mime=audio/wav" in text
    assert "voice.end mime=audio/wav bytes=5" in text
    assert "STT ok" in text and "chars=4" in text
    assert "playback.done" in text


def test_ws_chat_during_transcription_discards_stale_transcript(monkeypatch):
    script = {"run_chat": [
        {"event": "message.delta", "run_id": "run_chat", "delta": "你好呀。", "_seq": 1},
        {"event": "run.completed", "run_id": "run_chat", "_seq": 2},
    ]}
    create_calls, stt_calls = [], []

    def slow_transcribe(data, mime=None, *, settings=None):
        stt_calls.append(data)
        time.sleep(0.4)
        return "迟到的语音"

    install_fake_runs(monkeypatch, script=script, run_ids=["run_chat"], create_calls=create_calls)
    monkeypatch.setattr(server_mod, "transcribe_bytes", slow_transcribe)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "voice.start", "mime": "audio/webm"})
        ws.send_json({"type": "voice.chunk", "data": b64(b"x")})
        ws.send_json({"type": "voice.end", "mime": "audio/webm"})
        time.sleep(0.05)
        ws.send_json({"type": "chat", "text": "你好"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
        time.sleep(0.5)                       # 等慢转写返回，确认它被丢弃
        ws.send_json({"type": "playback.done", "run_id": "run_chat"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))

    assert stt_calls == [b"x"]
    assert not any(m["type"] == "transcript" for m in msgs)
    assert not any("迟到" in str(m) for m in msgs + tail)
    assert [c["input"] for c in create_calls] == ["你好"]
    assert tail == [
        {"type": "rig", "cmd": {"act": "nod"}},
        {"type": "status", "state": "idle", "run_id": "run_chat"},
    ]


def test_ws_voice_barge_in_stop_then_wav_utterance_starts_new_run(monkeypatch):
    """P4.2：连续对话播报中开口——前端先发 stop 打断，再提交一段 audio/wav 自动起新一轮。"""
    script = {
        "run_1": [
            {"event": "message.delta", "run_id": "run_1", "delta": "旧回复", "_seq": 1},
            0.4,
            {"event": "message.delta", "run_id": "run_1", "delta": "残帧", "_seq": 2},
            {"event": "run.cancelled", "run_id": "run_1", "interrupted": True, "_seq": 3},
        ],
        "run_2": [
            {"event": "message.delta", "run_id": "run_2", "delta": "插话后的回复。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_2", "_seq": 2},
        ],
    }
    create_calls, stop_calls, stt_calls = [], [], []

    def fake_transcribe(data, mime=None, *, settings=None):
        stt_calls.append((data, mime))
        return "我插一句"

    install_fake_runs(monkeypatch, script=script, run_ids=["run_1", "run_2"],
                      create_calls=create_calls, stop_calls=stop_calls)
    monkeypatch.setattr(server_mod, "transcribe_bytes", fake_transcribe)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "讲个长故事"})
        first = [ws.receive_json() for _ in range(4)]
        assert [m["type"] for m in first] == ["status", "rig", "status", "assistant.delta"]
        # 播报中开口：前端立即 stop（本地同时停播），随后用户说完才 voice.start(WAV)/chunk/end
        ws.send_json({"type": "stop"})
        stopped = [ws.receive_json(), ws.receive_json()]
        assert stopped == [
            {"type": "status", "state": "idle", "run_id": "run_1"},
            {"type": "rig", "cmd": {"emote": "neutral"}},
        ]
        wav = b"RIFF" + b"\x00" * 24 + b"WAVEfmt " + b"\x00" * 24 + b"data" + b"\x00" * 16
        ws.send_json({"type": "voice.start", "mime": "audio/wav"})
        ws.send_json({"type": "voice.chunk", "data": b64(wav[:20])})
        ws.send_json({"type": "voice.chunk", "data": b64(wav[20:])})
        ws.send_json({"type": "voice.end", "mime": "audio/wav"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
        assert not any("残帧" in str(m) or "旧回复" in str(m) for m in msgs)
        ctrl = [m for m in msgs if m["type"] != "tts.segment"]
        assert ctrl[0] == {"type": "transcript", "text": "我插一句", "final": True}
        assert [m["type"] for m in ctrl] == ["transcript", "status", "rig", "status",
                                              "assistant.delta", "assistant.done"]
        assert ctrl[5] == {"type": "assistant.done", "text": "插话后的回复。", "cues": [
            {"kind": "emote", "value": "neutral", "offset": 0},
        ]}
        ws.send_json({"type": "playback.done", "run_id": "run_2"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
        assert tail[0] == {"type": "rig", "cmd": {"act": "nod"}}

    assert stt_calls == [(wav, "audio/wav")]
    assert stop_calls == ["run_1"]
    assert [c["input"] for c in create_calls] == ["讲个长故事", "我插一句"]


def test_ws_voice_start_interrupts_active_run(monkeypatch):
    script = {
        "run_1": [
            {"event": "message.delta", "run_id": "run_1", "delta": "旧回复", "_seq": 1},
            0.4,
            {"event": "message.delta", "run_id": "run_1", "delta": "残帧", "_seq": 2},
            {"event": "run.cancelled", "run_id": "run_1", "interrupted": True, "_seq": 3},
        ],
        "run_2": [
            {"event": "message.delta", "run_id": "run_2", "delta": "语音来的回复。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_2", "_seq": 2},
        ],
    }
    create_calls, stop_calls = [], []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_1", "run_2"],
                      create_calls=create_calls, stop_calls=stop_calls)
    monkeypatch.setattr(server_mod, "transcribe_bytes", lambda data, mime=None, *, settings=None: "语音提问")

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "第一轮"})
        first = [ws.receive_json() for _ in range(4)]
        assert [m["type"] for m in first] == ["status", "rig", "status", "assistant.delta"]
        # 按住说话打断当前 run
        ws.send_json({"type": "voice.start", "mime": "audio/webm"})
        stopped = [ws.receive_json(), ws.receive_json()]
        assert stopped == [
            {"type": "status", "state": "idle", "run_id": "run_1"},
            {"type": "rig", "cmd": {"emote": "neutral"}},
        ]
        assert stop_calls == ["run_1"]
        ws.send_json({"type": "voice.chunk", "data": b64(b"y")})
        ws.send_json({"type": "voice.end", "mime": "audio/webm"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
        assert msgs[0] == {"type": "transcript", "text": "语音提问", "final": True}
        assert not any("残帧" in str(m) for m in msgs)
        ctrl = [m for m in msgs if m["type"] != "tts.segment"]
        assert [m["type"] for m in ctrl] == ["transcript", "status", "rig", "status",
                                              "assistant.delta", "assistant.done"]
        assert ctrl[5] == {"type": "assistant.done", "text": "语音来的回复。", "cues": [
            {"kind": "emote", "value": "neutral", "offset": 0},
        ]}
        ws.send_json({"type": "playback.done", "run_id": "run_2"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
        assert tail[0] == {"type": "rig", "cmd": {"act": "nod"}}
    assert [c["input"] for c in create_calls] == ["第一轮", "语音提问"]
    assert stop_calls == ["run_1"]
