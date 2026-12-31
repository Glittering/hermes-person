"""P2.2/P4.1 流式 TTS 流水线 + 打断（FakeRuns + Fake edge 流，不依赖真实 gateway/网络）：
- 空闲软切（关闭即时子句切时）：长句 ≥18 字且距上次 delta ≥ IDLE_S 后提前吐句；
- 即时子句软切（P4.1）：≥ soft_min_len 的逗号子句一到就切，不等句号/idle；
- 打断：stop 清待发队列并取消在途流式合成；旧 run 的句子不再下发 tts.segment，不合成后续句。
"""
import asyncio
import time
from dataclasses import replace

import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.config import get_settings
from app.server import app


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    s = replace(get_settings(), cache_dir=tmp_path)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    return s


class FakeClient:
    async def aclose(self):
        pass


def make_fake_edge(*, delays=None, calls=None, completed=None):
    """Fake edge 流：首块 yield 前 sleep(delay)，yield 完后记入 completed（用于观测在途是否被取消）。"""
    delays = delays or {}

    async def fake_edge(text, voice):
        if calls is not None:
            calls.append(text)
        d = delays.get(text, 0)
        if d:
            await asyncio.sleep(d)
        yield b"ID3fake-mp3:" + text.encode("utf-8")
        if completed is not None:
            completed.append(text)

    return fake_edge


def install_fake_runs(monkeypatch, *, script, run_ids=None, stop_calls=None, synth_calls=None,
                      synth_delays=None, synth_completed=None):
    run_ids = run_ids if run_ids is not None else ["run_fake"]
    state = {"n": 0}

    async def fake_create(client, *, input, session_id=None, instructions=None):
        idx = min(state["n"], len(run_ids) - 1)
        rid = run_ids[idx]
        state["n"] += 1
        return {"run_id": rid, "status": "started"}

    async def fake_stream(client, run_id, last_seq=-1):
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
                        make_fake_edge(delays=synth_delays, calls=synth_calls, completed=synth_completed))
    monkeypatch.setattr(tts_mod, "_synth_command", fail_cmd)


def recv_until(ws, pred, limit=120):
    msgs = []
    for _ in range(limit):
        m = ws.receive_json()
        msgs.append(m)
        if pred(msgs):
            return msgs
    raise AssertionError(f"未在 {limit} 条消息内满足条件，最后几条: {msgs[-4:]}")


def test_ws_idle_soft_flush_emits_first_segment_before_terminator(monkeypatch):
    monkeypatch.setattr(server_mod._RunTTS, "IDLE_S", 0.05)   # 缩短空闲窗口便于测试
    monkeypatch.setattr(server_mod._RunTTS, "SOFT_MIN_LEN", 10**9)  # 关闭即时软切，专测 idle 路径
    prefix = "今天天气真的非常非常不错而且阳光也很温暖，"        # 21 字，以逗号结尾
    rest = "我们出门去公园走走吧。"
    script = {
        "run_s": [
            {"event": "message.delta", "run_id": "run_s", "delta": prefix, "_seq": 1},
            0.45,
            {"event": "message.delta", "run_id": "run_s", "delta": rest, "_seq": 2},
            {"event": "run.completed", "run_id": "run_s", "output": prefix + rest, "_seq": 3},
        ]
    }
    synth_calls = []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_s"], synth_calls=synth_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "说个长句"})
        timed = []
        t0 = time.monotonic()
        for _ in range(60):
            m = ws.receive_json()
            timed.append((time.monotonic() - t0, m))
            if any(x["type"] == "assistant.done" for _, x in timed):
                break
        ws.send_json({"type": "playback.done", "run_id": "run_s"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))

    assert tail == [
        {"type": "rig", "cmd": {"act": "nod"}},
        {"type": "status", "state": "idle", "run_id": "run_s"},
    ]
    deltas = [(t, m) for t, m in timed if m["type"] == "assistant.delta"]
    segs = [(t, m) for t, m in timed if m["type"] == "tts.segment"]
    assert [m["delta"] for _, m in deltas] == [prefix, rest]
    assert [m["text"] for _, m in segs] == [prefix, rest]
    assert [m["seq"] for _, m in segs] == [0, 1]
    assert all(m["run_id"] == "run_s" for _, m in segs)
    # 首段必须在第二个 delta（终止符）到达之前就发出：靠 0.8s（测试 0.05s）空闲软切提前触发
    t_d1, t_d2 = deltas[0][0], deltas[1][0]
    t_seg0 = segs[0][0]
    assert t_seg0 >= t_d1 + 0.03, f"seg0 too early: {t_seg0} vs delta1 {t_d1}"
    assert t_seg0 < t_d2, f"seg0 {t_seg0} 没有早于第二个 delta {t_d2}"
    assert t_d2 - t_seg0 > 0.15
    done = [m for _, m in timed if m["type"] == "assistant.done"][0]
    assert done["text"] == prefix + rest
    assert synth_calls == [prefix, rest]


def test_ws_soft_clause_emits_first_segment_before_sentence_terminator(monkeypatch):
    """P4.1：≥6 字的逗号子句到达时立即派发首段，不等句号（也不靠 0.8s idle）。"""
    prefix = "主人你今天状态好好，"        # 10 字，以逗号结尾
    rest = "说话声音软软的。"
    script = {
        "run_c": [
            {"event": "message.delta", "run_id": "run_c", "delta": prefix, "_seq": 1},
            0.40,
            {"event": "message.delta", "run_id": "run_c", "delta": rest, "_seq": 2},
            {"event": "run.completed", "run_id": "run_c", "output": prefix + rest, "_seq": 3},
        ]
    }
    synth_calls = []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_c"], synth_calls=synth_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "说个带逗号的句子"})
        timed = []
        t0 = time.monotonic()
        for _ in range(80):
            m = ws.receive_json()
            timed.append((time.monotonic() - t0, m))
            if (any(x["type"] == "assistant.done" for _, x in timed)
                    and sum(1 for _, x in timed if x["type"] == "tts.segment") >= 2):
                break
        ws.send_json({"type": "playback.done", "run_id": "run_c"})
        tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))

    assert tail == [
        {"type": "rig", "cmd": {"act": "nod"}},
        {"type": "status", "state": "idle", "run_id": "run_c"},
    ]
    deltas = [(t, m) for t, m in timed if m["type"] == "assistant.delta"]
    segs = [(t, m) for t, m in timed if m["type"] == "tts.segment"]
    assert [m["delta"] for _, m in deltas] == [prefix, rest]
    assert [m["text"] for _, m in segs] == [prefix, rest]
    assert [m["seq"] for _, m in segs] == [0, 1]
    # 首段必须在句号 delta 到达前就发出
    assert segs[0][0] < deltas[1][0] - 0.15
    assert synth_calls == [prefix, rest]


def test_ws_followup_sentence_waits_for_terminator_and_keeps_comma(monkeypatch):
    """P4.1.2：首段逗号子句仍立即派发；后续句子即使带逗号也等句号整句派发，不再按逗号切碎。"""
    prefix = "主人你今天状态好好，"      # 首段：10 字逗号子句，立即切
    mid = "说话声音软软的，"             # 第二句中间逗号，不能拆
    end = "听着很舒服。"
    script = {
        "run_h": [
            {"event": "message.delta", "run_id": "run_h", "delta": prefix, "_seq": 1},
            0.10,
            {"event": "message.delta", "run_id": "run_h", "delta": mid, "_seq": 2},
            0.25,
            {"event": "message.delta", "run_id": "run_h", "delta": end, "_seq": 3},
            {"event": "run.completed", "run_id": "run_h", "output": prefix + mid + end, "_seq": 4},
        ]
    }
    synth_calls = []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_h"], synth_calls=synth_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "夸我两句"})
        timed = []
        t0 = time.monotonic()
        for _ in range(80):
            m = ws.receive_json()
            timed.append((time.monotonic() - t0, m))
            if (any(x["type"] == "assistant.done" for _, x in timed)
                    and sum(1 for _, x in timed if x["type"] == "tts.segment") >= 2):
                break
        ws.send_json({"type": "playback.done", "run_id": "run_h"})
        recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))

    deltas = [(t, m["delta"]) for t, m in timed if m["type"] == "assistant.delta"]
    segs = [(t, m) for t, m in timed if m["type"] == "tts.segment"]
    assert [d for _, d in deltas] == [prefix, mid, end]
    assert [m["text"] for _, m in segs] == [prefix, mid + end]
    assert [m["seq"] for _, m in segs] == [0, 1]
    t_delta_mid, t_delta_end = deltas[1][0], deltas[2][0]
    t_seg0, t_seg1 = segs[0][0], segs[1][0]
    assert t_seg0 < t_delta_mid - 0.05, "首段仍需在第二句 delta 前立即下发"
    assert t_seg1 >= t_delta_end - 0.06, f"第二句被提前拆了：seg1={t_seg1:.3f} delta_end={t_delta_end:.3f}"
    assert t_seg1 - t_delta_mid > 0.15, "第二句不应在 mid 逗号处提前下发"
    assert synth_calls == [prefix, mid + end]


def test_ws_stop_mid_playback_four_sentences_no_later_segments(monkeypatch):
    """mock 慢流 4 句：收到第 2 句（播放中）后点 stop → 第 3/4 句不出现、不合成第 4 句。"""
    script = {
        "run_i": [
            {"event": "message.delta", "run_id": "run_i", "delta": "第一句。第二句。", "_seq": 1},
            0.15,
            {"event": "message.delta", "run_id": "run_i", "delta": "第三句。", "_seq": 2},
            0.60,
            {"event": "message.delta", "run_id": "run_i", "delta": "第四句。", "_seq": 3},
            {"event": "run.cancelled", "run_id": "run_i", "interrupted": True, "_seq": 4},
        ]
    }
    stop_calls, synth_calls = [], []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_i"], stop_calls=stop_calls,
                      synth_calls=synth_calls,
                      synth_delays={"第三句。": 0.5, "第四句。": 0.5})

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "讲四句"})
        msgs = recv_until(ws, lambda ms: sum(1 for m in ms if m["type"] == "tts.segment") >= 2)
        segs = [m for m in msgs if m["type"] == "tts.segment"]
        assert [s["text"] for s in segs] == ["第一句。", "第二句。"]
        assert [s["seq"] for s in segs] == [0, 1]

        ws.send_json({"type": "stop"})
        stopped = [ws.receive_json(), ws.receive_json()]
        assert stopped == [
            {"type": "status", "state": "idle", "run_id": "run_i"},
            {"type": "rig", "cmd": {"emote": "neutral"}},
        ]
        assert stop_calls == ["run_i"]

        # 等旧流走完 0.15s 后的第 3 句、0.6s 后的第 4 句和终态：期间不得漏出任何 tts.segment
        time.sleep(1.0)
        ws.send_json({"type": "hello"})
        probe = ws.receive_json()
        assert probe["type"] == "hello.ok", f"stop 后漏出消息: {probe}"
        assert "第四句。" not in synth_calls


def test_ws_stop_during_finish_cancels_inflight_synthesis(monkeypatch):
    """run.completed 等播完期间点 stop：在途合成（第 3 句）必须被取消，不产生迟到语音。"""
    script = {
        "run_f": [
            {"event": "message.delta", "run_id": "run_f", "delta": "第一句。第二句。第三句。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_f", "output": "第一句。第二句。第三句。", "_seq": 2},
        ]
    }
    synth_calls, synth_completed = [], []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_f"], synth_calls=synth_calls,
                      synth_delays={"第三句。": 0.5}, synth_completed=synth_completed)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "三句"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                          and sum(1 for m in ms if m["type"] == "tts.segment") >= 2)
        segs = [m for m in msgs if m["type"] == "tts.segment"]
        assert [s["text"] for s in segs] == ["第一句。", "第二句。"]
        assert synth_completed == ["第一句。", "第二句。"]

        ws.send_json({"type": "stop"})
        stopped = [ws.receive_json(), ws.receive_json()]
        assert stopped == [
            {"type": "status", "state": "idle", "run_id": "run_f"},
            {"type": "rig", "cmd": {"emote": "neutral"}},
        ]
        time.sleep(0.7)     # 若第 3 句合成未被取消，0.5s 后会完成并计入 synth_completed
        assert synth_completed == ["第一句。", "第二句。"]
        assert "第三句。" in synth_calls          # 曾派发过（说明确实是在途被取消）
        ws.send_json({"type": "hello"})
        assert ws.receive_json()["type"] == "hello.ok"   # 没有任何迟到的 tts.segment / playback 收尾
