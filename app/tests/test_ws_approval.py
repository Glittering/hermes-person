"""P3.1 工具细分表演 + 审批展示 WS 集成测试（FakeRuns，不碰真实 gateway/TTS）。"""
import asyncio

import pytest
from fastapi.testclient import TestClient

from app import server as server_mod
from app.config import get_settings
from app.hermes_runs import RunsAPIError
from app.server import app


class FakeClient:
    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


def install_ws_env(monkeypatch, *, script, run_ids=None, gates=None, resolve_calls=None, resolve_impl=None,
                   stop_calls=None, create_calls=None, tts=False):
    """替换 server 模块里的 hermes_runs 函数；script 里 ('wait', key) 会等 gates[key] 被 set。"""
    run_ids = run_ids if run_ids is not None else ["run_ap1"]
    state = {"n": 0}
    gates = gates if gates is not None else {}

    async def fake_create(client, *, input, session_id=None, instructions=None):
        idx = min(state["n"], len(run_ids) - 1)
        rid = run_ids[idx]
        state["n"] += 1
        if create_calls is not None:
            create_calls.append({"input": input, "session_id": session_id, "instructions": instructions})
        return {"run_id": rid, "status": "started"}

    async def fake_stream(client, run_id, last_seq=-1):
        for frame in script.get(run_id, []):
            if isinstance(frame, tuple) and frame and frame[0] == "wait":
                await gates.setdefault(frame[1], asyncio.Event()).wait()
                continue
            if isinstance(frame, float):
                await asyncio.sleep(frame)
                continue
            yield dict(frame)

    async def fake_stop(client, run_id):
        if stop_calls is not None:
            stop_calls.append(run_id)
        return {"status": "stopping"}

    async def fake_resolve(client, run_id, *, choice, request_id=None, execution_generation=None):
        if resolve_calls is not None:
            resolve_calls.append({"run_id": run_id, "choice": choice, "request_id": request_id,
                                  "execution_generation": execution_generation})
        if resolve_impl is not None:
            res = resolve_impl(run_id=run_id, choice=choice, request_id=request_id,
                               execution_generation=execution_generation)
            if asyncio.iscoroutine(res):
                res = await res
            return res
        # 等 50ms 再放行 SSE：保证服务端先发 approval resolved，测试顺序确定
        ev = gates.get("resolved")
        if ev is not None:
            asyncio.get_running_loop().call_later(0.05, ev.set)
        return {"run_id": run_id, "status": "resolved", "prompt_id": request_id}

    monkeypatch.setattr(server_mod, "make_client", lambda settings=None: FakeClient())
    monkeypatch.setattr(server_mod, "create_run", fake_create)
    monkeypatch.setattr(server_mod, "stream_events", fake_stream)
    monkeypatch.setattr(server_mod, "stop_run", fake_stop)
    monkeypatch.setattr(server_mod, "resolve_approval", fake_resolve)
    if not tts:
        def _disable_tts(_ws=None):
            sess = server_mod._acquire_session(server_mod.get_settings())
            sess.tts_enabled = False
            sess.director.tts_enabled = False
        _disable_tts()


def recv_until(ws, pred, limit=80):
    msgs = []
    for _ in range(limit):
        m = ws.receive_json()
        msgs.append(m)
        if pred(msgs):
            return msgs
    raise AssertionError(f"未在 {limit} 条消息内满足条件，最后几条: {msgs[-4:]}")


def recv_approval(ws):
    """收到 approval.request 且同一帧组里的 rig act:tilt 也已到达（director 连发两条）。"""
    return recv_until(ws, lambda ms: any(m.get("type") == "approval" and m.get("phase") == "request" for m in ms)
                      and any(m.get("type") == "rig" and m.get("cmd") == {"act": "tilt"} for m in ms))


def approval_frame(**over):
    frame = {
        "event": "approval.request", "run_id": "run_ap1", "kind": "approval",
        "prompt_id": "p1", "execution_generation": 2,
        "command": "write_file (new file) /private/tmp/hp/AGENTS.md\n+approval probe",
        "description": "Write to protected agent-instruction file(s): AGENTS.md.",
        "choices": ["once", "deny"],
    }
    frame.update(over)
    return frame


def test_ws_approval_request_respond_resolved_and_continue(monkeypatch):
    gates = {"resolved": asyncio.Event()}
    resolve_calls, stop_calls = [], []
    script = {
        "run_ap1": [
            {"event": "tool.started", "run_id": "run_ap1", "tool": "write_file",
             "preview": "/tmp/hp/AGENTS.md", "tool_call_id": "c1", "_seq": 1},
            dict(approval_frame(), _seq=2),
            ("wait", "resolved"),
            {"event": "tool.completed", "run_id": "run_ap1", "tool": "write_file",
             "error": True, "duration": 0, "tool_call_id": "c1", "_seq": 3},
            {"event": "message.delta", "run_id": "run_ap1", "delta": "没写成功，系统拦截了。", "_seq": 4},
            {"event": "run.completed", "run_id": "run_ap1", "_seq": 5},
        ]
    }
    install_ws_env(monkeypatch, script=script, gates=gates, resolve_calls=resolve_calls, stop_calls=stop_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "测审批"})
        msgs = recv_approval(ws)
        req = [m for m in msgs if m.get("type") == "approval"][0]
        assert req == {
            "type": "approval", "phase": "request", "request_id": "p1",
            "command": "write_file (new file) /private/tmp/hp/AGENTS.md\n+approval probe",
            "description": "Write to protected agent-instruction file(s): AGENTS.md.",
            "choices": ["once", "deny"], "execution_generation": 2,
        }
        # 工具细分表演：write_file → act:nod；随后审批请求 → act:tilt
        rig_cmds = [m["cmd"] for m in msgs if m.get("type") == "rig"]
        assert {"act": "nod"} in rig_cmds
        assert msgs[-2]["type"] == "approval" and msgs[-1] == {"type": "rig", "cmd": {"act": "tilt"}}
        # 还没响应：run 卡在 waiting_for_approval，不应有 run 收尾
        assert not any(m.get("type") == "status" and m.get("state") == "idle" for m in msgs)

        ws.send_json({"type": "approval.respond", "request_id": "p1", "choice": "once"})
        tail = recv_until(ws, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
        assert resolve_calls == [{"run_id": "run_ap1", "choice": "once", "request_id": "p1",
                                  "execution_generation": 2}]
        types = [m["type"] for m in tail]
        assert tail[0] == {"type": "approval", "phase": "resolved", "request_id": "p1", "choice": "once"}
        assert tail[1] == {"type": "rig", "cmd": {"act": "nod"}}   # P5.3：允许后点头确认
        res_i = 0
        tool_i = next(i for i, m in enumerate(tail) if m["type"] == "tool" and m.get("phase") == "completed")
        assert res_i < tool_i, "resolved 应先于 run 继续执行后的 tool.completed 发出"
        assert any(m["type"] == "assistant.delta" and "拦截" in m["delta"] for m in tail)
        assert any(m["type"] == "assistant.done" for m in tail)
        assert stop_calls == []


def test_ws_approval_invalid_choice_and_wrong_request_id(monkeypatch):
    gates = {"resolved": asyncio.Event()}
    resolve_calls = []
    script = {
        "run_ap1": [
            dict(approval_frame(prompt_id="p1", choices=["once", "deny"]), _seq=1),
            ("wait", "resolved"),
            {"event": "run.completed", "run_id": "run_ap1", "_seq": 2},
        ]
    }
    install_ws_env(monkeypatch, script=script, gates=gates, resolve_calls=resolve_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "测审批"})
        recv_approval(ws)

        ws.send_json({"type": "approval.respond", "request_id": "p1", "choice": "yolo"})
        err1 = ws.receive_json()
        assert err1["type"] == "approval" and err1["phase"] == "error" and err1["request_id"] == "p1"
        assert "yolo" in err1["message"]

        # 这个审批只允许 once/deny：session 超出 choices 也要拒绝
        ws.send_json({"type": "approval.respond", "request_id": "p1", "choice": "session"})
        err2 = ws.receive_json()
        assert err2["phase"] == "error" and "session" in err2["message"]

        ws.send_json({"type": "approval.respond", "request_id": "other-id", "choice": "deny"})
        err3 = ws.receive_json()
        assert err3["phase"] == "error" and "失效" in err3["message"]

        assert resolve_calls == []
        # 正确响应仍可提交
        ws.send_json({"type": "approval.respond", "request_id": "p1", "choice": "deny"})
        tail = recv_until(ws, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
        assert tail[0] == {"type": "approval", "phase": "resolved", "request_id": "p1", "choice": "deny"}
        assert tail[1] == {"type": "rig", "cmd": {"act": "shake"}}   # P5.3：拒绝后摇头
        assert len(resolve_calls) == 1 and resolve_calls[0]["choice"] == "deny"


def test_ws_approval_api_error_reported_and_can_retry(monkeypatch):
    gates = {"resolved": asyncio.Event()}
    resolve_calls = []
    attempts = {"n": 0}

    async def flaky_resolve(run_id, choice, request_id, execution_generation):
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RunsAPIError("POST /v1/runs/run_ap1/approval -> HTTP 409: approval_not_pending", 409)
        asyncio.get_running_loop().call_later(0.05, gates["resolved"].set)
        return {"run_id": run_id, "status": "resolved", "prompt_id": request_id}

    script = {
        "run_ap1": [
            dict(approval_frame(), _seq=1),
            ("wait", "resolved"),
            {"event": "run.completed", "run_id": "run_ap1", "_seq": 2},
        ]
    }
    install_ws_env(monkeypatch, script=script, gates=gates, resolve_calls=resolve_calls, resolve_impl=flaky_resolve)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "测审批错误"})
        recv_approval(ws)

        ws.send_json({"type": "approval.respond", "request_id": "p1", "choice": "deny"})
        err = ws.receive_json()
        assert err["type"] == "approval" and err["phase"] == "error"
        assert err["request_id"] == "p1" and "409" in err["message"]
        assert len(resolve_calls) == 1

        # 审批条还在：再次点击仍可提交成功
        ws.send_json({"type": "approval.respond", "request_id": "p1", "choice": "deny"})
        tail = recv_until(ws, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
        assert tail[0] == {"type": "approval", "phase": "resolved", "request_id": "p1", "choice": "deny"}
        assert len(resolve_calls) == 2


def test_ws_approval_stop_closes_bar_and_clears_pending(monkeypatch):
    resolve_calls, stop_calls = [], []
    script = {"run_ap1": [dict(approval_frame(), _seq=1), ("wait", "never")]}
    install_ws_env(monkeypatch, script=script, resolve_calls=resolve_calls, stop_calls=stop_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "测停止"})
        recv_approval(ws)
        ws.send_json({"type": "stop"})
        msgs = recv_until(ws, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms)
                          and any(m.get("type") == "rig" and m.get("cmd") == {"emote": "neutral"} for m in ms))
        assert msgs[0] == {"type": "approval", "phase": "closed", "reason": "stopped", "request_id": "p1"}
        assert msgs[1:] == [
            {"type": "status", "state": "idle", "run_id": "run_ap1"},
            {"type": "rig", "cmd": {"emote": "neutral"}},
        ]
        assert stop_calls == ["run_ap1"]

        # 停止后再点审批：已没有待确认请求
        ws.send_json({"type": "approval.respond", "request_id": "p1", "choice": "once"})
        err = ws.receive_json()
        assert err["type"] == "approval" and err["phase"] == "error" and "没有待确认" in err["message"]
        assert resolve_calls == []


def test_ws_approval_resume_replays_request_and_tilt(monkeypatch):
    gates = {"resolved": asyncio.Event()}
    resolve_calls = []
    script = {
        "run_ap1": [
            dict(approval_frame(), _seq=1),
            ("wait", "resolved"),
            {"event": "message.delta", "run_id": "run_ap1", "delta": "拒了。", "_seq": 2},
            {"event": "run.completed", "run_id": "run_ap1", "_seq": 3},
        ]
    }
    install_ws_env(monkeypatch, script=script, gates=gates, resolve_calls=resolve_calls)

    with TestClient(app) as client:
        # 第一次连接：起 run，收到审批请求后断线
        with client.websocket_connect("/ws") as ws1:
            ws1.send_json({"type": "chat", "text": "测续传审批"})
            first = recv_approval(ws1)
            assert first[-1] == {"type": "rig", "cmd": {"act": "tilt"}}

        # 重连：resume 从 last_seq=0 回放 → 必须看到 approval request 和 rig tilt（都带 _seq）
        with client.websocket_connect("/ws") as ws2:
            ws2.send_json({"type": "resume", "run_id": "run_ap1", "last_seq": 0})
            replayed = recv_until(ws2, lambda ms: any(m.get("type") == "resume.ok" for m in ms))
            ok = replayed[-1]
            assert ok["type"] == "resume.ok" and ok["state"] == "thinking"
            by_type = [m for m in replayed if m.get("type") == "approval" and m.get("phase") == "request"]
            assert len(by_type) == 1 and by_type[0]["request_id"] == "p1" and isinstance(by_type[0].get("_seq"), int)
            tilts = [m for m in replayed if m.get("type") == "rig" and m.get("cmd") == {"act": "tilt"}]
            assert len(tilts) == 1 and isinstance(tilts[0].get("_seq"), int)

            ws2.send_json({"type": "approval.respond", "request_id": "p1", "choice": "deny"})
            tail = recv_until(ws2, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
            assert tail[0] == {"type": "approval", "phase": "resolved", "request_id": "p1", "choice": "deny"}
            assert resolve_calls == [{"run_id": "run_ap1", "choice": "deny", "request_id": "p1",
                                      "execution_generation": 2}]


def test_ws_tool_moves_follow_catalog_mapping(monkeypatch):
    script = {
        "run_browser": [
            {"event": "tool.started", "run_id": "run_browser", "tool": "browser", "preview": "打开页面", "_seq": 1},
            {"event": "run.completed", "run_id": "run_browser", "_seq": 2},
        ],
        "run_image": [
            {"event": "tool.started", "run_id": "run_image", "tool": "image_gen", "preview": "画一只猫", "_seq": 1},
            {"event": "run.completed", "run_id": "run_image", "_seq": 2},
        ],
    }
    install_ws_env(monkeypatch, script=script, run_ids=["run_browser", "run_image"])

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "搜索一下"})
        msgs = recv_until(ws, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
        assert {"type": "rig", "cmd": {"emote": "thinking"}} in msgs

        ws.send_json({"type": "chat", "text": "画张图"})
        msgs2 = recv_until(ws, lambda ms: any(m.get("type") == "status" and m.get("state") == "idle" for m in ms))
        assert {"type": "rig", "cmd": {"fx": "sparkle"}} in msgs2
