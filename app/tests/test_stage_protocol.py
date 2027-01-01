"""P1.6 表演标签协议：STAGE_INSTRUCTIONS 契约 + 标签清洗端到端（含 TTS 文本）+ live 命中率。"""
import asyncio
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.catalog import ACTIONS, FX, MODEL_EMOTIONS, TILT
from app.config import get_settings, load_settings
from app.director import STAGE_INSTRUCTIONS, TAG_RE, Director
from app.hermes_runs import create_run, make_client, stream_events
from app.server import app


# ---------------------------------------------------------------- 单测：STAGE_INSTRUCTIONS 契约

def test_stage_instructions_contract():
    # P6.2 干净台词协议：模型只输出台词，不再要求模型写舞台标签（表演分镜由服务端导演生成）
    assert len(STAGE_INSTRUCTIONS) <= 300, f"STAGE_INSTRUCTIONS 过长: {len(STAGE_INSTRUCTIONS)}"
    assert "只输出" in STAGE_INSTRUCTIONS and "台词" in STAGE_INSTRUCTIONS
    assert "方括号" in STAGE_INSTRUCTIONS or "标签" in STAGE_INSTRUCTIONS
    for marker in ("[emote:", "[act:", "[fx:", "[tilt:"):
        assert marker not in STAGE_INSTRUCTIONS
    for token in MODEL_EMOTIONS + ACTIONS + FX:
        assert token not in STAGE_INSTRUCTIONS, f"干净台词提示不应再列表演白名单: {token}"
    assert f"{TILT['min']}~{TILT['max']}" not in STAGE_INSTRUCTIONS


# ---------------------------------------------------------------- 单测：标签清洗（计划里的那一条）

def test_director_emoji_bounce_sparkle_clean_text():
    d = Director(tts_enabled=False)
    d.on_chat("你好")
    d.set_run_id("run_x")
    msgs = []
    for chunk in ["[emote:happy]", "[act:bounce]", "[fx:sparkle]", " 好呀！"]:
        msgs += d.on_frame({"event": "message.delta", "run_id": "run_x", "delta": chunk})
    msgs += d.on_frame({"event": "run.completed", "run_id": "run_x"})

    rig_cmds = [m["cmd"] for m in msgs if m["type"] == "rig"]
    assert rig_cmds == [{"emote": "happy"}, {"act": "bounce"}, {"fx": "sparkle"}, {"act": "nod"}]
    deltas = "".join(m["delta"] for m in msgs if m["type"] == "assistant.delta")
    done = next(m for m in msgs if m["type"] == "assistant.done")
    assert deltas == "好呀！"
    assert done["text"] == "好呀！"
    assert "[" not in done["text"] and "]" not in done["text"]


# ---------------------------------------------------------------- 端到端（FakeRuns）：instructions 透传 + 朗读文本无标签

class _FakeClient:
    async def aclose(self):
        pass


def test_ws_passes_stage_instructions_and_strips_tags_from_tts(monkeypatch, tmp_path):
    captured = {}
    synth_calls = []
    script = [
        {"event": "message.delta", "run_id": "run_tag", "delta": "[emote:shy][act:shy]", "_seq": 1},
        {"event": "message.delta", "run_id": "run_tag", "delta": " 人家害羞啦。", "_seq": 2},
        {"event": "run.completed", "run_id": "run_tag", "_seq": 3},
    ]

    async def fake_create(client, *, input, session_id=None, instructions=None):
        captured.update(input=input, session_id=session_id, instructions=instructions)
        return {"run_id": "run_tag", "status": "started"}

    async def fake_stream(client, run_id, last_seq=-1):
        for f in script:
            yield dict(f)

    async def fake_stop(client, run_id):
        return {"status": "stopping"}

    async def fake_edge(text, voice):
        synth_calls.append(text)
        yield b"ID3fake-mp3:" + text.encode("utf-8")

    async def fail_cmd(text, settings, out_path, timeout=None):
        raise RuntimeError("fake command failure")

    monkeypatch.setattr(server_mod, "get_settings", lambda: replace(get_settings(), cache_dir=tmp_path))
    monkeypatch.setattr(server_mod, "make_client", lambda settings=None: _FakeClient())
    monkeypatch.setattr(server_mod, "create_run", fake_create)
    monkeypatch.setattr(server_mod, "stream_events", fake_stream)
    monkeypatch.setattr(server_mod, "stop_run", fake_stop)
    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)
    monkeypatch.setattr(tts_mod, "_synth_command", fail_cmd)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "害羞地夸我一句"})
        msgs = []
        while True:
            msgs.append(ws.receive_json())
            if sum(1 for m in msgs if m["type"] == "tts.segment") >= 1 and \
                    any(m["type"] == "assistant.done" for m in msgs):
                break
        ws.send_json({"type": "playback.done", "run_id": "run_tag"})
        tail = []
        while not any(m["type"] == "status" and m["state"] == "idle" for m in tail):
            tail.append(ws.receive_json())

    assert captured["instructions"] == STAGE_INSTRUCTIONS     # D3：每次 create_run 都带舞台协议
    assert captured["input"] == "害羞地夸我一句"
    assert captured["session_id"] == "hermes-person-web"

    rig_cmds = [m["cmd"] for m in msgs if m["type"] == "rig"]
    # P6.2：正文表演不在文本到达时抢演；模型若仍写标签会被剥离但不作为主表演依据
    assert rig_cmds == [{"act": "think", "emote": "thinking"}]
    deltas = "".join(m["delta"] for m in msgs if m["type"] == "assistant.delta")
    assert deltas == "人家害羞啦。"
    done = next(m for m in msgs if m["type"] == "assistant.done")
    assert done["text"] == "人家害羞啦。"
    # P6.2：assistant.done / tts.segment 携带服务端具身导演生成的分镜锚点
    want_cues = [
        {"kind": "emote", "value": "shy", "offset": 0},
        {"kind": "act", "value": "shy", "offset": 2},
    ]
    assert done["cues"] == want_cues
    segs = [m for m in msgs if m["type"] == "tts.segment"]
    assert [s["text"] for s in segs] == ["人家害羞啦。"]       # 朗读文本无标签残留
    assert segs[0]["cues"] == want_cues
    assert synth_calls == ["人家害羞啦。"]
    for m in msgs:
        if m["type"] in ("assistant.delta", "assistant.done", "tts.segment"):
            assert "[" not in (m.get("text") or m.get("delta") or "")
    assert tail[0]["cmd"] == {"act": "nod"}


# ---------------------------------------------------------------- live：干净台词协议（不要求模型写标签）

@pytest.mark.live
def test_live_model_follows_clean_speech_contract():
    s = replace(load_settings(), session_id="hermes-person-selftest")
    prompt = "开心地跟我打个招呼。"

    async def one():
        client = make_client(s)
        try:
            resp = await create_run(client, input=prompt, session_id=s.session_id,
                                    instructions=STAGE_INSTRUCTIONS)
            frames = [f async for f in stream_events(client, resp["run_id"])]
        finally:
            await client.aclose()
        d = Director(tts_enabled=False)
        d.on_chat(prompt)
        d.set_run_id(resp["run_id"])
        raw, clean, evs = "", "", []
        for f in frames:
            evs.append(f.get("event"))
            if f.get("event") == "message.delta":
                raw += f.get("delta") or ""
            d.on_frame(f)
        clean = d.text
        return raw, clean, evs

    raw, clean, evs = asyncio.run(one())
    print(f"\n[live] P6.2 clean speech raw={raw!r}\n  clean={clean!r}")
    assert "run.completed" in evs
    assert clean.strip()
    assert TAG_RE.search(clean) is None
    assert "[" not in clean and "]" not in clean
