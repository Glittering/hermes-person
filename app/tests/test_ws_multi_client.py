"""P6.6 多连接会话安全：不同标签页按 client_id 隔离，同 client_id 多连接广播运行帧、直达回包不抢线。"""
import asyncio
import json
import time
from dataclasses import replace
from pathlib import Path

import anyio
import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app import server as server_mod
from app.config import get_settings
from app.server import app

STATIC = Path(__file__).resolve().parents[1] / "static"


@pytest.fixture(autouse=True)
def _isolated_cache(tmp_path, monkeypatch):
    s = replace(get_settings(), cache_dir=tmp_path)
    monkeypatch.setattr(server_mod, "get_settings", lambda: s)
    return s


class FakeClient:
    async def aclose(self):
        pass


def install_fake_runs(monkeypatch, *, script, run_ids=None):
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
                await asyncio.sleep(frame)
                continue
            yield dict(frame)

    async def fake_stop(client, run_id):
        return {"status": "stopping"}

    async def fake_edge(text, voice):
        yield b"ID3fake-mp3:" + text.encode("utf-8")

    async def fail_cmd(text, settings, out_path, timeout=None):
        raise RuntimeError("fake command failure")

    monkeypatch.setattr(server_mod, "make_client", lambda settings=None: FakeClient())
    monkeypatch.setattr(server_mod, "create_run", fake_create)
    monkeypatch.setattr(server_mod, "stream_events", fake_stream)
    monkeypatch.setattr(server_mod, "stop_run", fake_stop)
    monkeypatch.setattr(tts_mod, "_iter_edge_audio", fake_edge)
    monkeypatch.setattr(tts_mod, "_synth_command", fail_cmd)


def recv_json(ws, timeout=3.0):
    async def _recv():
        with anyio.fail_after(timeout):
            msg = await ws._send_rx.receive()
        ws._raise_on_close(msg)
        return json.loads(msg["text"])
    return ws.portal.call(_recv)


def recv_until(ws, pred, limit=80, timeout=3.0):
    msgs = []
    for _ in range(limit):
        m = recv_json(ws, timeout=timeout)
        msgs.append(m)
        if pred(msgs):
            return msgs
    raise AssertionError(f"未在 {limit} 条消息内满足条件，最后几条: {msgs[-4:]}")


def expect_none(ws, timeout=0.35):
    try:
        m = recv_json(ws, timeout=timeout)
    except TimeoutError:
        return
    raise AssertionError(f"本连接不应收到消息，却收到: {m}")


def test_two_client_ids_have_isolated_sessions_and_own_pongs(monkeypatch):
    """不同标签页（tabA/tabB）各有独立会话：hello/pong 直达本人，A 的 run 不会串到 B。"""
    script = {
        "run_a": [
            {"event": "message.delta", "run_id": "run_a", "delta": "甲回答。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_a", "_seq": 2},
        ],
        "run_b": [
            {"event": "message.delta", "run_id": "run_b", "delta": "乙回答。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_b", "_seq": 2},
        ],
    }
    install_fake_runs(monkeypatch, script=script, run_ids=["run_a", "run_b"])
    with TestClient(app) as client:
        with client.websocket_connect("/ws?client_id=tabA") as a:
            a.send_json({"type": "hello"})
            assert recv_json(a)["type"] == "hello.ok"
            with client.websocket_connect("/ws?client_id=tabB") as b:
                b.send_json({"type": "hello"})
                assert recv_json(b)["type"] == "hello.ok"

                # 红测关键：B 后连后，A 的 ping 仍必须由 A 自己收到 pong（旧实现会发给 B）
                b.send_json({"type": "ping", "id": 22})
                expect_none(a)
                assert recv_json(b) == {"type": "pong", "id": 22}
                a.send_json({"type": "ping", "id": 11})
                assert recv_json(a) == {"type": "pong", "id": 11}
                expect_none(b)

                # A 发起对话：所有 run 帧只到 A，B 完全不受影响
                a.send_json({"type": "chat", "text": "问甲"})
                got = recv_until(a, lambda ms: any(m.get("type") == "assistant.done" for m in ms))
                assert any(m.get("delta") == "甲回答。" for m in got)
                assert any(m.get("type") == "tts.segment" for m in got)
                expect_none(b)

                a.send_json({"type": "playback.done", "run_id": "run_a"})
                tail = recv_until(a, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
                assert {"type": "rig", "cmd": {"act": "nod"}} in tail
                expect_none(b)

                # B 仍能独立发起自己的回合并正常收尾
                b.send_json({"type": "chat", "text": "问乙"})
                got_b = recv_until(b, lambda ms: any(m.get("type") == "assistant.done" for m in ms))
                assert any(m.get("delta") == "乙回答。" for m in got_b)
                b.send_json({"type": "playback.done", "run_id": "run_b"})
                tail_b = recv_until(b, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
                assert {"type": "rig", "cmd": {"act": "nod"}} in tail_b
                expect_none(a)


def test_same_client_id_duplicate_tabs_broadcast_run_and_keep_pongs_direct(monkeypatch):
    """同一 client_id 被复制标签页共用时：run 帧广播给两端，ping 的 pong 只回请求方，收尾广播且只收一次。"""
    script = {
        "run_dup": [
            {"event": "message.delta", "run_id": "run_dup", "delta": "同步回答。", "_seq": 1},
            {"event": "run.completed", "run_id": "run_dup", "_seq": 2},
        ],
    }
    install_fake_runs(monkeypatch, script=script, run_ids=["run_dup"])
    with TestClient(app) as client:
        with client.websocket_connect("/ws?client_id=dup") as w1:
            w1.send_json({"type": "hello"})
            assert recv_json(w1)["type"] == "hello.ok"
            with client.websocket_connect("/ws?client_id=dup") as w2:
                w2.send_json({"type": "hello"})
                assert recv_json(w2)["type"] == "hello.ok"

                w1.send_json({"type": "ping", "id": 1})
                assert recv_json(w1) == {"type": "pong", "id": 1}
                expect_none(w2)

                w1.send_json({"type": "chat", "text": "问双开"})
                got1 = recv_until(w1, lambda ms: any(m.get("type") == "assistant.done" for m in ms))
                got2 = recv_until(w2, lambda ms: any(m.get("type") == "assistant.done" for m in ms))
                assert any(m.get("delta") == "同步回答。" for m in got1)
                assert any(m.get("delta") == "同步回答。" for m in got2)
                assert any(m.get("type") == "tts.segment" for m in got1)
                assert any(m.get("type") == "tts.segment" for m in got2)

                w1.send_json({"type": "playback.done", "run_id": "run_dup"})
                tail1 = recv_until(w1, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
                tail2 = recv_until(w2, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
                assert {"type": "rig", "cmd": {"act": "nod"}} in tail1
                assert {"type": "rig", "cmd": {"act": "nod"}} in tail2
                expect_none(w1, 0.25)
                expect_none(w2, 0.25)


def test_client_id_reconnect_resumes_but_other_client_id_sees_miss(monkeypatch):
    """同一 client_id 刷新可 resume 续传；换到另一个 client_id 不能偷看别个标签页的 run。"""
    script = {
        "run_res": [
            {"event": "message.delta", "run_id": "run_res", "delta": "第一段，", "_seq": 1},
            0.25,
            {"event": "message.delta", "run_id": "run_res", "delta": "第二段。", "_seq": 2},
            {"event": "run.completed", "run_id": "run_res", "_seq": 3},
        ],
    }
    install_fake_runs(monkeypatch, script=script, run_ids=["run_res"])
    with TestClient(app) as client:
        with client.websocket_connect("/ws?client_id=resume-tab") as w1:
            w1.send_json({"type": "chat", "text": "说两段"})
            got = recv_until(w1, lambda ms: any(m.get("delta") == "第一段，" for m in ms))
            last_seq = len(got)

        time.sleep(0.6)          # 断线期间第二段 + run.completed 进入缓冲
        # 另一个标签页不能 resume 这轮 run
        with client.websocket_connect("/ws?client_id=other-tab") as other:
            other.send_json({"type": "resume", "run_id": "run_res", "last_seq": last_seq})
            miss = recv_json(other)
            assert miss == {"type": "resume.miss", "run_id": "run_res"}

        # 同一 client_id 刷新重连：正常回放丢失的第二段 + resume.ok
        with client.websocket_connect("/ws?client_id=resume-tab") as w2:
            w2.send_json({"type": "resume", "run_id": "run_res", "last_seq": last_seq})
            replayed = recv_until(w2, lambda ms: any(m.get("type") == "resume.ok" for m in ms))
            assert any(m.get("delta") == "第二段。" for m in replayed)
            assert replayed[-1]["type"] == "resume.ok"


def test_frontend_ws_url_carries_stable_per_tab_client_id():
    """前端 app.js：按标签页在 sessionStorage 生成稳定 client_id，并拼到 /ws?client_id=，刷新不变。"""
    src = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "sessionStorage" in src
    assert "client_id=" in src
    assert "hp_client_id" in src
