"""P1.4/P1.5 WS 协议 + 文字对话闭环 + 按句 TTS（FakeRuns + FakeTTS，不依赖真实 gateway/网络）。"""
import asyncio
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.config import get_settings
from app.server import app
from app.tts import stream_url


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    """每个用例用独立缓存目录，FakeTTS 不碰真实 app/cache/tts（避免污染真缓存）。"""
    s = replace(get_settings(), cache_dir=tmp_path)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    return s


class FakeClient:
    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


def make_fake_stream(*, delays=None, calls=None, fail=False):
    """Fake edge_tts 流：首块 yield 前可 sleep(delay)；fail=True 在出声前抛错。"""
    delays = delays or {}

    async def fake_edge(text, voice):
        if calls is not None:
            calls.append(text)
        if fail:
            raise RuntimeError("fake tts failure")
        d = delays.get(text, 0)
        if d:
            await asyncio.sleep(d)
        yield b"ID3fake-mp3:" + text.encode("utf-8")

    return fake_edge


def install_fake_runs(monkeypatch, *, script, run_ids=None, stop_calls=None, create_calls=None,
                      stream_calls=None, synth_calls=None, synth_delays=None, synth_fail=False):
    """把 server 里的 hermes_runs 函数与 tts.synthesize 替换成脚本化 Fake。"""
    run_ids = run_ids if run_ids is not None else ["run_fake"]
    state = {"n": 0}

    async def fake_create(client, *, input, session_id=None, instructions=None):
        idx = min(state["n"], len(run_ids) - 1)
        rid = run_ids[idx]
        state["n"] += 1
        if create_calls is not None:
            create_calls.append({"input": input, "session_id": session_id, "instructions": instructions})
        return {"run_id": rid, "status": "started"}

    async def fake_stream(client, run_id, last_seq=-1):
        if stream_calls is not None:
            stream_calls.append(run_id)
        for frame in script[run_id]:
            if isinstance(frame, float):
                await asyncio.sleep(frame)   # 列表里的数字 = 停顿秒数
                continue
            yield dict(frame)

    async def fake_stop(client, run_id):
        if stop_calls is not None:
            stop_calls.append(run_id)
        return {"status": "stopping"}

    monkeypatch.setattr(server_mod, "make_client", lambda settings=None: FakeClient())
    monkeypatch.setattr(server_mod, "create_run", fake_create)
    monkeypatch.setattr(server_mod, "stream_events", fake_stream)
    monkeypatch.setattr(server_mod, "stop_run", fake_stop)
    async def fail_cmd(text, settings, out_path, timeout=None):
        raise RuntimeError("fake command failure")

    monkeypatch.setattr(tts_mod, "_iter_edge_audio",
                        make_fake_stream(delays=synth_delays, calls=synth_calls, fail=synth_fail))
    monkeypatch.setattr(tts_mod, "_synth_command", fail_cmd)


def recv_until(ws, pred, limit=120):
    msgs = []
    for _ in range(limit):
        m = ws.receive_json()
        msgs.append(m)
        if pred(msgs):
            return msgs
    raise AssertionError(f"未在 {limit} 条消息内满足条件，最后几条: {msgs[-4:]}")


def type_seq(msgs):
    return [m["type"] for m in msgs]


def test_ws_hello(monkeypatch):
    install_fake_runs(monkeypatch, script={})
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "hello"})
        msg = ws.receive_json()
        assert msg["type"] == "hello.ok"
        assert msg["session_id"] == "hermes-person-web"
        assert msg["catalog"]["actions"][0] == "nod"
        assert "happy" in msg["catalog"]["model"]["emotions"]
        assert "talk" not in msg["catalog"]["model"]["emotions"]


def test_ws_chat_full_flow_with_tts(monkeypatch):
    script = {
        "run_fake": [
            {"event": "message.delta", "run_id": "run_fake", "delta": "你好，", "_seq": 1},
            {"event": "message.delta", "run_id": "run_fake", "delta": "我是", "_seq": 2},
            {"event": "message.delta", "run_id": "run_fake", "delta": "测试。", "_seq": 3},
            {"event": "tool.started", "run_id": "run_fake", "tool": "terminal", "preview": "echo hi", "tool_call_id": "c1", "_seq": 4},
            {"event": "tool.completed", "run_id": "run_fake", "tool": "terminal", "duration": 0.2, "error": False, "tool_call_id": "c1", "_seq": 5},
            {"event": "run.completed", "run_id": "run_fake", "output": "你好，我是测试。", "_seq": 6},
        ]
    }
    create_calls, stop_calls, stream_calls, synth_calls = [], [], [], []
    install_fake_runs(monkeypatch, script=script, create_calls=create_calls, stop_calls=stop_calls,
                      stream_calls=stream_calls, synth_calls=synth_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "你好"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
        # 还有语音没播：run.completed 之后不应立刻 idle
        assert not any(m["type"] == "status" and m["state"] == "idle" for m in msgs)
        ws.send_json({"type": "playback.done", "run_id": "run_fake"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))

    assert tail == [
        {"type": "rig", "cmd": {"act": "nod"}},
        {"type": "status", "state": "idle", "run_id": "run_fake"},
    ]
    ctrl = [m for m in msgs if m["type"] != "tts.segment"]
    assert type_seq(ctrl) == ["status", "rig", "status", "assistant.delta", "assistant.delta",
                              "assistant.delta", "tool", "rig", "tool", "assistant.done"]
    assert ctrl[0] == {"type": "status", "state": "thinking", "run_id": None}
    assert ctrl[1] == {"type": "rig", "cmd": {"act": "think", "emote": "thinking"}}
    assert ctrl[2] == {"type": "status", "state": "speaking", "run_id": "run_fake"}
    assert "".join(m["delta"] for m in ctrl[3:6]) == "你好，我是测试。"
    assert ctrl[6] == {"type": "tool", "phase": "started", "tool": "terminal", "preview": "echo hi"}
    assert ctrl[7] == {"type": "rig", "cmd": {"act": "lean"}}
    assert ctrl[8] == {"type": "tool", "phase": "completed", "tool": "terminal", "error": False, "duration": 0.2}
    # P6.2：正文表演不即时抢演，改由 tts.segment.cues 在音频时钟执行；done 仅带服务端分镜
    assert ctrl[9] == {"type": "assistant.done", "text": "你好，我是测试。", "cues": [
        {"kind": "emote", "value": "smile", "offset": 0},
        {"kind": "act", "value": "nod", "offset": 0},
    ]}

    segs = [m for m in msgs if m["type"] == "tts.segment"]
    assert len(segs) == 1
    assert segs[0] == {"type": "tts.segment", "seq": 0, "text": "你好，我是测试。",
                       "url": stream_url("你好，我是测试。"), "run_id": "run_fake",
                       "cues": [{"kind": "emote", "value": "smile", "offset": 0},
                                {"kind": "act", "value": "nod", "offset": 0}]}
    r = TestClient(app).get(segs[0]["url"])
    assert r.status_code == 200 and r.headers["content-type"].startswith("audio/mpeg")
    assert r.content == b"ID3fake-mp3:" + "你好，我是测试。".encode("utf-8")

    assert create_calls and create_calls[0]["input"] == "你好" and create_calls[0]["session_id"] == "hermes-person-web"
    assert stream_calls == ["run_fake"] and stop_calls == []
    assert synth_calls == ["你好，我是测试。"]


def test_ws_tts_two_sentences_emitted_in_seq_order(monkeypatch):
    script = {
        "run_fake": [
            {"event": "message.delta", "run_id": "run_fake", "delta": "第一句。第", "_seq": 1},
            {"event": "message.delta", "run_id": "run_fake", "delta": "二句。", "_seq": 2},
            {"event": "run.completed", "run_id": "run_fake", "_seq": 3},
        ]
    }
    synth_calls = []
    # 第 1 句故意慢（0.15s），第 2 句快 → 完成乱序，但发给前端必须按 seq 0,1
    install_fake_runs(monkeypatch, script=script, synth_calls=synth_calls,
                      synth_delays={"第一句。": 0.15, "第二句。": 0.0})

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "说两句"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 2)
        segs = [m for m in msgs if m["type"] == "tts.segment"]
        assert [s["seq"] for s in segs] == [0, 1]
        assert [s["text"] for s in segs] == ["第一句。", "第二句。"]
        assert segs[0]["url"] != segs[1]["url"]
        for s in segs:
            assert s["run_id"] == "run_fake"
            r = TestClient(app).get(s["url"])
            assert r.status_code == 200 and r.content.startswith(b"ID3fake-mp3:")
        done = [m for m in msgs if m["type"] == "assistant.done"][0]
        assert done["text"] == "第一句。第二句。"
        ws.send_json({"type": "playback.done", "run_id": "run_fake"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
        assert tail == [
            {"type": "rig", "cmd": {"act": "nod"}},
            {"type": "status", "state": "idle", "run_id": "run_fake"},
        ]
    assert synth_calls == ["第一句。", "第二句。"]


def test_ws_tts_all_failed_finishes_without_playback_done(monkeypatch):
    script = {
        "run_fake": [
            {"event": "message.delta", "run_id": "run_fake", "delta": "没合成出来。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_fake", "_seq": 2},
        ]
    }
    install_fake_runs(monkeypatch, script=script, synth_fail=True)
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "hi"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
    assert not any(m["type"] == "tts.segment" for m in msgs)
    # P6.2：TTS 全失败没有音频时钟；done 后由服务端补最终底色 + 收尾 nod 再 idle
    assert type_seq(msgs) == ["status", "rig", "status", "assistant.delta", "assistant.done",
                              "rig", "rig", "status"]
    assert msgs[4]["cues"] == [{"kind": "emote", "value": "neutral", "offset": 0}]
    assert msgs[5] == {"type": "rig", "cmd": {"emote": "neutral"}}    # 最终底色
    assert msgs[6] == {"type": "rig", "cmd": {"act": "nod"}}
    assert msgs[7] == {"type": "status", "state": "idle", "run_id": "run_fake"}


def test_ws_stop_then_new_chat_discards_stale_run(monkeypatch):
    script = {
        "run_1": [
            {"event": "message.delta", "run_id": "run_1", "delta": "旧1", "_seq": 1},
            0.35,
            {"event": "message.delta", "run_id": "run_1", "delta": "旧2", "_seq": 2},
            0.15,
            {"event": "message.delta", "run_id": "run_1", "delta": "旧3。", "_seq": 3},
            {"event": "run.cancelled", "run_id": "run_1", "interrupted": True, "_seq": 4},
        ],
        "run_2": [
            {"event": "message.delta", "run_id": "run_2", "delta": "新回复", "_seq": 1},
            {"event": "run.completed", "run_id": "run_2", "_seq": 2},
        ],
    }
    create_calls, stop_calls, synth_calls = [], [], []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_1", "run_2"], stop_calls=stop_calls,
                      create_calls=create_calls, synth_calls=synth_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        # 第一轮
        ws.send_json({"type": "chat", "text": "第一轮"})
        first = [ws.receive_json() for _ in range(4)]
        assert [m["type"] for m in first] == ["status", "rig", "status", "assistant.delta"]
        assert first[3]["delta"] == "旧1"

        # 中途点停止
        ws.send_json({"type": "stop"})
        stopped = [ws.receive_json(), ws.receive_json()]
        assert stopped == [
            {"type": "status", "state": "idle", "run_id": "run_1"},
            {"type": "rig", "cmd": {"emote": "neutral"}},
        ]
        assert stop_calls == ["run_1"]

        # 立刻发第二轮：旧 run 的 旧2/旧3 不得漏进来，也不得为旧 run 合成语音
        ws.send_json({"type": "chat", "text": "第二轮"})
        second = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                            and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
        ctrl = [m for m in second if m["type"] != "tts.segment"]
        assert type_seq(ctrl) == ["status", "rig", "status", "assistant.delta", "assistant.done"]
        assert ctrl[3]["delta"] == "新回复"
        assert ctrl[4] == {"type": "assistant.done", "text": "新回复", "cues": [
            {"kind": "emote", "value": "neutral", "offset": 0},
        ]}
        segs = [m for m in second if m["type"] == "tts.segment"]
        assert [s["text"] for s in segs] == ["新回复"]
        assert segs[0]["cues"] == [{"kind": "emote", "value": "neutral", "offset": 0}]
        ws.send_json({"type": "playback.done", "run_id": "run_2"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
        assert tail == [
            {"type": "rig", "cmd": {"act": "nod"}},
            {"type": "status", "state": "idle", "run_id": "run_2"},
        ]
        assert [c["input"] for c in create_calls] == ["第一轮", "第二轮"]
        assert stop_calls == ["run_1"]   # 第二轮没有重复去 stop 旧 run
        assert synth_calls == ["新回复"]  # 旧 run 的句子没有被合成


def test_ws_stop_without_active_run(monkeypatch):
    install_fake_runs(monkeypatch, script={})
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "stop"})
        assert ws.receive_json() == {"type": "status", "state": "idle", "run_id": None}
        assert ws.receive_json() == {"type": "rig", "cmd": {"emote": "neutral"}}


def test_ws_create_run_failure_reports_error(monkeypatch):
    async def boom(client, *, input, session_id=None, instructions=None):
        raise RuntimeError("gateway down")

    async def never_stream(client, run_id, last_seq=-1):
        yield {"event": "run.completed", "run_id": run_id}

    monkeypatch.setattr(server_mod, "make_client", lambda settings=None: FakeClient())
    monkeypatch.setattr(server_mod, "create_run", boom)
    monkeypatch.setattr(server_mod, "stream_events", never_stream)

    async def fake_stop(client, run_id):
        return {"status": "stopping"}

    monkeypatch.setattr(server_mod, "stop_run", fake_stop)
    async def fail_cmd(text, settings, out_path, timeout=None):
        raise RuntimeError("fake command failure")

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", make_fake_stream())
    monkeypatch.setattr(tts_mod, "_synth_command", fail_cmd)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "hi"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
    assert type_seq(msgs) == ["status", "rig", "run.error", "rig", "status"]
    assert "gateway down" in msgs[2]["message"]
    assert msgs[3]["cmd"] == {"emote": "speechless", "fx": "sweat"}


def test_ws_empty_chat_ignored(monkeypatch):
    calls = []
    install_fake_runs(monkeypatch, script={}, create_calls=calls)
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "   "})
        ws.send_json({"type": "hello"})
        msg = ws.receive_json()
        assert msg["type"] == "hello.ok"   # 空 chat 无任何回复，下一条就是 hello.ok
        assert calls == []


def test_ws_tts_second_segment_emotion_beat_suppresses_micro(monkeypatch):
    """P6.3：第二句本地语义从安慰转疑问 → 段内新情绪节拍+锚定动作，且不再叠发 micro。"""
    text = "我会一直陪着你。你想继续吗？"
    script = {
        "run_m": [
            {"event": "message.delta", "run_id": "run_m", "delta": text, "_seq": 1},
            {"event": "run.completed", "run_id": "run_m", "_seq": 2},
        ]
    }
    synth_calls = []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_m"], synth_calls=synth_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "安慰我"})
        msgs = recv_until(ws, lambda ms: any(m.get("type") == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 2)
        segs = [m for m in msgs if m["type"] == "tts.segment"]
        done = next(m for m in msgs if m["type"] == "assistant.done")

    assert [s["seq"] for s in segs] == [0, 1]
    assert [s["text"] for s in segs] == ["我会一直陪着你。", "你想继续吗？"]
    assert segs[0]["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 4},
    ]
    assert segs[1]["cues"] == [
        {"kind": "emote", "value": "thinking", "offset": 0},
        {"kind": "act", "value": "think", "offset": 4},
    ]
    assert "micro" not in segs[0]
    assert "micro" not in segs[1]
    assert done["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 4},
        {"kind": "emote", "value": "thinking", "offset": text.index("你想继续")},
        {"kind": "act", "value": "think", "offset": text.index("吗")},
    ]


def test_ws_tts_multi_sentence_cues_include_local_emotion_beat(monkeypatch):
    """P6.3：多句回复每段 TTS 的分镜与全局 done 分镜保持一致（含第二句情绪节拍）。"""
    text = "别哭，我陪着你。周末要不要一起出门？"
    script = {
        "run_n": [
            {"event": "message.delta", "run_id": "run_n", "delta": text, "_seq": 1},
            {"event": "run.completed", "run_id": "run_n", "_seq": 2},
        ]
    }
    install_fake_runs(monkeypatch, script=script, run_ids=["run_n"])

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "安慰我，再约我出门"})
        msgs = recv_until(ws, lambda ms: any(m.get("type") == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 2)
        segs = [m for m in msgs if m["type"] == "tts.segment"]
        done = next(m for m in msgs if m["type"] == "assistant.done")

    assert [s["text"] for s in segs] == ["别哭，我陪着你。", "周末要不要一起出门？"]
    assert segs[0]["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 3},
    ]
    assert segs[1]["cues"] == [
        {"kind": "emote", "value": "thinking", "offset": 0},
        {"kind": "act", "value": "think", "offset": 2},
    ]
    assert "micro" not in segs[1]
    assert done["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 3},
        {"kind": "emote", "value": "thinking", "offset": text.index("周末")},
        {"kind": "act", "value": "think", "offset": text.index("要不要")},
    ]


def test_ws_stage_cues_are_assigned_in_seq_order_when_tts_finishes_out_of_order(monkeypatch):
    """P6.3 真实验收回归：两段 TTS 并发合成，后一句先出首块也不能把分镜状态顺序打乱。"""
    text = "别难过，我陪着你。周末要不要一起出门？"
    script = {
        "run_o": [
            {"event": "message.delta", "run_id": "run_o", "delta": text, "_seq": 1},
            {"event": "run.completed", "run_id": "run_o", "_seq": 2},
        ]
    }
    install_fake_runs(
        monkeypatch, script=script, run_ids=["run_o"],
        synth_delays={"别难过，我陪着你。": 0.25, "周末要不要一起出门？": 0.0},
    )

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "安慰我，再约我出门"})
        msgs = recv_until(ws, lambda ms: any(m.get("type") == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 2)
        segs = [m for m in msgs if m["type"] == "tts.segment"]

    assert [s["seq"] for s in segs] == [0, 1]
    assert [s["text"] for s in segs] == ["别难过，我陪着你。", "周末要不要一起出门？"]
    assert segs[0]["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 0},
    ]
    assert segs[1]["cues"] == [
        {"kind": "emote", "value": "thinking", "offset": 0},
        {"kind": "act", "value": "think", "offset": 2},
    ]
    assert "micro" not in segs[1]


def test_ws_stage_director_cues_are_attached_to_tts_segments(monkeypatch):
    """P6.2：TTS 段携带服务端导演的段内锚点 cues；文本到达时不提前抢演，done 带全局分镜。"""
    script = {
        "run_s": [
            {"event": "message.delta", "run_id": "run_s", "delta": "别哭，我陪着你。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_s", "_seq": 2},
        ]
    }
    install_fake_runs(monkeypatch, script=script, run_ids=["run_s"])

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "安慰我"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
        segs = [m for m in msgs if m["type"] == "tts.segment"]
        done = next(m for m in msgs if m["type"] == "assistant.done")
        ws.send_json({"type": "playback.done", "run_id": "run_s"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))

    # 只允许等待态 thinking rig，不允许正文到达就抢演 sad/lean
    rigs = [m["cmd"] for m in msgs if m["type"] == "rig"]
    assert rigs == [{"act": "think", "emote": "thinking"}]
    assert len(segs) == 1
    assert segs[0]["text"] == "别哭，我陪着你。"
    assert segs[0]["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 3},
    ]
    assert done["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 3},
    ]
    assert tail == [
        {"type": "rig", "cmd": {"act": "nod"}},
        {"type": "status", "state": "idle", "run_id": "run_s"},
    ]
