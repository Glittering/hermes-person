"""P2.4 重连与异常兜底（FakeRuns + FakeTTS，不依赖真实 gateway/网络）。

- 人工断 WS 再连：服务端不取消 run、不 stop Hermes run；断线期间的出站消息进入每 run 缓冲；
  新连接 hello → resume{run_id,last_seq} 回放丢失的 delta（帧带 `_seq`）→ 末尾 resume.ok → live 继续。
- 断线时 run_id 还未知（thinking 阶段）：resume{run_id:null,last_seq} 用当前缓冲续传。
- 上游 Hermes SSE 中途断流：服务端用同一个 run_id + `?last_seq=<已处理的最后 hermes seq>` 续传，不重不漏。
- 重试次数耗尽：回退到既有 run.error 收尾。
- RunBuffer：每 run 最多 200 帧，被挤掉时 truncated=True。
- 前端接线：index.html 在 app.js 之前加载 reconnect.js；app.js 使用退避/seq 追踪/resume/localStorage session。
"""
import asyncio
import json
import time
from dataclasses import replace

import anyio
import httpx
import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.config import get_settings
from app.server import app


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    """每个用例用独立缓存目录，FakeTTS 不碰真实 app/cache/tts。"""
    s = replace(get_settings(), cache_dir=tmp_path)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    return s


class FakeClient:
    async def aclose(self):
        pass


def install_fake_tts(monkeypatch, *, calls=None):
    async def fake_edge(text, voice):
        if calls is not None:
            calls.append(text)
        yield b"ID3fake-mp3:" + text.encode("utf-8")

    async def fail_cmd(text, settings, out_path, timeout=None):
        raise RuntimeError("fake command failure")

    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)
    monkeypatch.setattr(tts_mod, "_synth_command", fail_cmd)


def install_fake_runs(monkeypatch, *, script, run_ids=None, stop_calls=None, stream_calls=None,
                      synth_calls=None, stream_fn=None):
    run_ids = run_ids if run_ids is not None else ["run_fake"]
    state = {"n": 0}

    async def fake_create(client, *, input, session_id=None, instructions=None):
        idx = min(state["n"], len(run_ids) - 1)
        rid = run_ids[idx]
        state["n"] += 1
        return {"run_id": rid, "status": "started"}

    async def default_stream(client, run_id, last_seq=-1):
        if stream_calls is not None:
            stream_calls.append((run_id, last_seq))
        for frame in script[run_id]:
            if isinstance(frame, float):
                await asyncio.sleep(frame)
                continue
            if isinstance(frame, BaseException):
                raise frame
            f = dict(frame)
            if last_seq >= 0 and isinstance(f.get("_seq"), int) and f["_seq"] <= last_seq:
                continue                      # Hermes ?last_seq=N 语义：只回放 seq > N
            yield f

    async def fake_stop(client, run_id):
        if stop_calls is not None:
            stop_calls.append(run_id)
        return {"status": "stopping"}

    monkeypatch.setattr(server_mod, "make_client", lambda settings=None: FakeClient())
    monkeypatch.setattr(server_mod, "create_run", fake_create)
    monkeypatch.setattr(server_mod, "stream_events", stream_fn or default_stream)
    monkeypatch.setattr(server_mod, "stop_run", fake_stop)
    install_fake_tts(monkeypatch, calls=synth_calls)


def recv_json(ws, timeout=4.0):
    """带超时的 receive_json（红测阶段服务端不回复时快速失败，而不是无限阻塞）。"""
    async def _recv():
        with anyio.fail_after(timeout):
            msg = await ws._send_rx.receive()
        ws._raise_on_close(msg)
        return json.loads(msg["text"])
    return ws.portal.call(_recv)


def recv_until(ws, pred, limit=120, timeout=4.0):
    msgs = []
    for _ in range(limit):
        m = recv_json(ws, timeout=timeout)
        msgs.append(m)
        if pred(msgs):
            return msgs
    raise AssertionError(f"未在 {limit} 条消息内满足条件，最后几条: {msgs[-4:]}")


# ------------------------------------------------------------------ 客户端重连 → resume 回放

def test_resume_replays_missed_deltas_after_ws_disconnect(monkeypatch):
    script = {
        "run_res": [
            {"event": "message.delta", "run_id": "run_res", "delta": "第一段，", "_seq": 1},
            0.35,
            {"event": "message.delta", "run_id": "run_res", "delta": "第二段。", "_seq": 2},
            0.05,
            {"event": "run.completed", "run_id": "run_res", "output": "第一段，第二段。", "_seq": 3},
        ]
    }
    stop_calls, stream_calls, synth_calls = [], [], []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_res"], stop_calls=stop_calls,
                      stream_calls=stream_calls, synth_calls=synth_calls)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws1:
            ws1.send_json({"type": "hello"})
            assert recv_json(ws1)["type"] == "hello.ok"       # hello.ok 不进 run 缓冲
            ws1.send_json({"type": "chat", "text": "说两段"})
            got = recv_until(ws1, lambda ms: any(m.get("delta") == "第一段，" for m in ms))
            last_seq = len(got)          # 4 帧：status(thinking), rig(think), status(speaking), delta(第一段，)
            assert last_seq == 4
        # 人工断 WS：服务端不得取消 run、不得 stop Hermes run
        assert stop_calls == []
        time.sleep(0.8)                  # 断线期间：delta2 + run.completed + tts.segment 进缓冲

        with client.websocket_connect("/ws") as ws2:
            ws2.send_json({"type": "hello"})
            assert recv_json(ws2)["type"] == "hello.ok"
            ws2.send_json({"type": "resume", "run_id": "run_res", "last_seq": last_seq})
            replayed = recv_until(ws2, lambda ms: any(m["type"] == "resume.ok" for m in ms))

            ok = replayed[-1]
            frames = replayed[:-1]
            # 只回放丢失的帧：第一条是 seq=5 的 delta2，已收到的 1..4 不重发
            assert frames[0] == {"type": "assistant.delta", "delta": "第二段。", "_seq": 5, "run_id": "run_res"} or (
                frames[0].get("_seq") == 5 and frames[0].get("delta") == "第二段。")
            assert [f["_seq"] for f in frames] == [5, 6, 7]
            deltas = [f for f in frames if f["type"] == "assistant.delta"]
            assert [d["delta"] for d in deltas] == ["第二段。"]      # 无重复「第一段，」
            # P6.2：中性回复不再于文本到达时抢发 emote；分镜改由 tts.segment.cues 按音频时钟执行
            rigs = [f for f in frames if f["type"] == "rig"]
            assert rigs == []
            done = [f for f in frames if f["type"] == "assistant.done"]
            assert len(done) == 1 and done[0]["text"] == "第一段，第二段。"
            assert done[0]["cues"] == [{"kind": "emote", "value": "neutral", "offset": 0}]
            segs = [f for f in frames if f["type"] == "tts.segment"]
            assert len(segs) == 1 and segs[0]["text"] == "第一段，第二段。" and segs[0]["run_id"] == "run_res"
            assert segs[0]["seq"] == 0 and isinstance(segs[0]["_seq"], int)   # 业务 seq 与续传 _seq 不冲突
            assert segs[0]["cues"] == [{"kind": "emote", "value": "neutral", "offset": 0}]
            assert ok == {"type": "resume.ok", "run_id": "run_res", "from_seq": 5, "to_seq": 7,
                          "last_seq": 7, "replayed": 3, "truncated": False, "state": "speaking"}

            # resume 之后 live 继续：playback.done 收尾
            ws2.send_json({"type": "playback.done", "run_id": "run_res"})
            tail = [recv_json(ws2), recv_json(ws2)]
            assert tail == [
                {"type": "rig", "cmd": {"act": "nod"}},
                {"type": "status", "state": "idle", "run_id": "run_res"},
            ]
    assert stop_calls == []
    assert stream_calls == [("run_res", -1)]     # 全程只上游拉了一次（run 在断线期间持续消费）
    assert synth_calls == ["第一段，第二段。"]


def test_resume_without_run_id_uses_current_buffer(monkeypatch):
    """thinking 阶段断线（run_id 尚为 null）：resume{run_id:null} 用当前缓冲回放。"""
    script = {
        "run_n": [
            0.35,
            {"event": "message.delta", "run_id": "run_n", "delta": "慢慢来。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_n", "output": "慢慢来。", "_seq": 2},
        ]
    }
    install_fake_runs(monkeypatch, script=script, run_ids=["run_n"])

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws1:
            ws1.send_json({"type": "chat", "text": "慢点说"})
            first = [recv_json(ws1), recv_json(ws1)]
            assert first == [
                {"type": "status", "state": "thinking", "run_id": None},
                {"type": "rig", "cmd": {"act": "think", "emote": "thinking"}},
            ]
        time.sleep(0.8)

        with client.websocket_connect("/ws") as ws2:
            ws2.send_json({"type": "hello"})
            assert recv_json(ws2)["type"] == "hello.ok"
            ws2.send_json({"type": "resume", "run_id": None, "last_seq": 2})
            replayed = recv_until(ws2, lambda ms: any(m["type"] == "resume.ok" for m in ms))
            frames, ok = replayed[:-1], replayed[-1]
            assert frames[0] == {"type": "status", "state": "speaking", "run_id": "run_n", "_seq": 3}
            assert [f["_seq"] for f in frames] == list(range(3, 3 + len(frames)))
            deltas = [f["delta"] for f in frames if f["type"] == "assistant.delta"]
            assert deltas == ["慢慢来。"]
            assert ok["type"] == "resume.ok" and ok["run_id"] == "run_n" and ok["from_seq"] == 3
            assert ok["truncated"] is False and ok["replayed"] == len(frames)


def test_resume_unknown_run_returns_miss(monkeypatch):
    install_fake_runs(monkeypatch, script={})
    with TestClient(app) as ws_client:
        with ws_client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "resume", "run_id": "run_ghost", "last_seq": 3})
            assert recv_json(ws) == {"type": "resume.miss", "run_id": "run_ghost"}
            ws.send_json({"type": "resume", "run_id": None, "last_seq": 0})
            assert recv_json(ws) == {"type": "resume.miss", "run_id": None}
            ws.send_json({"type": "resume", "run_id": "run_ghost"})     # 缺 last_seq 按 0 处理
            assert recv_json(ws) == {"type": "resume.miss", "run_id": "run_ghost"}


# ------------------------------------------------------------------ 上游 SSE 断流 → ?last_seq= 续传

def test_upstream_stream_error_resumes_with_last_seq_and_no_duplicate(monkeypatch):
    monkeypatch.setattr(server_mod.ChatSession, "UPSTREAM_RETRY_DELAYS", (0.01, 0.01))
    calls = []

    async def flaky_stream(client, run_id, last_seq=-1):
        calls.append((run_id, last_seq))
        if len(calls) == 1:
            yield {"event": "message.delta", "run_id": run_id, "delta": "上半", "_seq": 10}
            raise httpx.ReadError("simulated upstream drop")
        # 第二/三次调用：先故意回放 seq==last_seq 的旧帧（防御去重），再给新帧
        yield {"event": "message.delta", "run_id": run_id, "delta": "上半", "_seq": 10}
        yield {"event": "message.delta", "run_id": run_id, "delta": "下半。", "_seq": 11}
        yield {"event": "run.completed", "run_id": run_id, "output": "上半下半。", "_seq": 12}

    synth_calls = []
    install_fake_runs(monkeypatch, script={}, run_ids=["run_up"], stream_fn=flaky_stream,
                      synth_calls=synth_calls)

    with TestClient(app) as client:
        with client.websocket_connect("/ws") as ws:
            ws.send_json({"type": "chat", "text": "续传测试"})
            msgs = recv_until(ws, lambda ms: any(m["type"] == "assistant.done" for m in ms)
                              and sum(1 for m in ms if m["type"] == "tts.segment") >= 1)
            deltas = [m["delta"] for m in msgs if m["type"] == "assistant.delta"]
            assert deltas == ["上半", "下半。"]               # 旧帧 seq=10 被跳过，不重复
            assert not any(m["type"] == "run.error" for m in msgs)
            ws.send_json({"type": "playback.done", "run_id": "run_up"})
            tail = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
            assert tail == [
                {"type": "rig", "cmd": {"act": "nod"}},
                {"type": "status", "state": "idle", "run_id": "run_up"},
            ]
    assert calls == [("run_up", -1), ("run_up", 10)]          # 第二次带 ?last_seq=10
    assert synth_calls == ["上半下半。"]


def test_upstream_retry_exhausted_reports_run_error(monkeypatch):
    monkeypatch.setattr(server_mod.ChatSession, "UPSTREAM_RETRY_DELAYS", (0.01,))
    calls = []

    async def always_boom(client, run_id, last_seq=-1):
        calls.append((run_id, last_seq))
        raise httpx.ConnectError("gateway unreachable")
        yield  # pragma: no cover

    install_fake_runs(monkeypatch, script={}, run_ids=["run_x"], stream_fn=always_boom)
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "hi"})
        msgs = recv_until(ws, lambda ms: any(m["type"] == "status" and m["state"] == "idle" for m in ms))
    assert [m["type"] for m in msgs] == ["status", "rig", "run.error", "rig", "status"]
    assert "ConnectError" in msgs[2]["message"] and "gateway unreachable" in msgs[2]["message"]
    assert len(calls) == 2                 # 首次 + 1 次续传重试


# ------------------------------------------------------------------ RunBuffer 200 帧上限

def test_run_buffer_keeps_last_200_frames():
    assert server_mod.RunBuffer.MAX_FRAMES == 200
    buf = server_mod.RunBuffer("run_b")
    for i in range(250):
        assert buf.append({"type": "assistant.delta", "delta": str(i)}) == i + 1
    assert len(buf.items) == 200
    assert buf.last_seq == 250
    assert buf.oldest_seq == 51

    items, truncated = buf.since(0)        # 客户端只到 0：最老的 1..50 已被挤掉
    assert len(items) == 200 and items[0][0] == 51 and items[-1][0] == 250 and truncated is True
    items, truncated = buf.since(50)       # 刚好接上 51：不算截断
    assert items[0][0] == 51 and truncated is False
    items, truncated = buf.since(248)
    assert [s for s, _ in items] == [249, 250] and truncated is False
    items, truncated = buf.since(250)
    assert items == [] and truncated is False


# ------------------------------------------------------------------ 前端接线

def test_reconnect_wired_in_page():
    static = server_mod.STATIC_DIR
    html = (static / "index.html").read_text(encoding="utf-8")
    app_js = (static / "app.js").read_text(encoding="utf-8")
    assert (static / "reconnect.js").is_file()
    assert html.index("mouth.js") < html.index("reconnect.js") < html.index("app.js")
    for token in ("hpReconnect.createBackoff", "hpReconnect.createSeqTracker", "hpReconnect.resumeMessage",
                  "resume.ok", "resume.miss", "hermes-person.session.v1", "pendingResume"):
        assert token in app_js, f"app.js 缺少 {token}"
