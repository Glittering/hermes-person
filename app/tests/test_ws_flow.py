"""P1.4 WS 协议 + 文字对话闭环（FakeRuns 回放，不依赖真实 gateway）。"""
import asyncio

from fastapi.testclient import TestClient

from app import server as server_mod
from app.server import app


class FakeClient:
    def __init__(self):
        self.closed = False

    async def aclose(self):
        self.closed = True


def install_fake_runs(monkeypatch, *, script, run_ids=None, stop_calls=None, create_calls=None, stream_calls=None):
    """把 server 里的 hermes_runs 函数替换成脚本化 Fake。

    script: {run_id: [frames...]} 或 callable(run_id) -> list[frame]（stream_events 用）
    """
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


def test_ws_hello(monkeypatch):
    install_fake_runs(monkeypatch, script={})
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "hello"})
        msg = ws.receive_json()
        assert msg["type"] == "hello.ok"
        assert msg["session_id"] == "hermes-person-web"
        assert msg["catalog"]["actions"][0] == "nod"
        assert "emote:happy" not in str(msg["catalog"]["model"]["emotions"])
        assert "happy" in msg["catalog"]["model"]["emotions"]


def test_ws_chat_full_flow(monkeypatch):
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
    create_calls, stop_calls, stream_calls = [], [], []
    install_fake_runs(monkeypatch, script=script, create_calls=create_calls, stop_calls=stop_calls, stream_calls=stream_calls)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "你好"})
        msgs = []
        while True:
            m = ws.receive_json()
            msgs.append(m)
            if m["type"] == "status" and m["state"] == "idle":
                break

    assert [m["type"] for m in msgs] == [
        "status", "rig", "status",
        "assistant.delta", "assistant.delta", "assistant.delta",
        "tool", "rig", "tool", "rig", "assistant.done", "status",
    ]
    assert msgs[0] == {"type": "status", "state": "thinking", "run_id": None}
    assert msgs[1] == {"type": "rig", "cmd": {"act": "think"}}
    assert msgs[2] == {"type": "status", "state": "speaking", "run_id": "run_fake"}
    assert "".join(m["delta"] for m in msgs[3:6]) == "你好，我是测试。"
    assert msgs[6] == {"type": "tool", "phase": "started", "tool": "terminal", "preview": "echo hi"}
    assert msgs[7] == {"type": "rig", "cmd": {"act": "lean"}}
    assert msgs[8] == {"type": "tool", "phase": "completed", "tool": "terminal", "error": False, "duration": 0.2}
    assert msgs[9] == {"type": "rig", "cmd": {"act": "nod"}}
    assert msgs[10] == {"type": "assistant.done", "text": "你好，我是测试。"}
    assert msgs[11] == {"type": "status", "state": "idle", "run_id": "run_fake"}
    assert create_calls and create_calls[0]["input"] == "你好" and create_calls[0]["session_id"] == "hermes-person-web"
    assert stream_calls == ["run_fake"] and stop_calls == []


def test_ws_stop_then_new_chat_discards_stale_run(monkeypatch):
    script = {
        "run_1": [
            {"event": "message.delta", "run_id": "run_1", "delta": "旧1", "_seq": 1},
            0.35,
            {"event": "message.delta", "run_id": "run_1", "delta": "旧2", "_seq": 2},
            0.15,
            {"event": "message.delta", "run_id": "run_1", "delta": "旧3", "_seq": 3},
            {"event": "run.cancelled", "run_id": "run_1", "interrupted": True, "_seq": 4},
        ],
        "run_2": [
            {"event": "message.delta", "run_id": "run_2", "delta": "新回复", "_seq": 1},
            {"event": "run.completed", "run_id": "run_2", "_seq": 2},
        ],
    }
    create_calls, stop_calls = [], []
    install_fake_runs(monkeypatch, script=script, run_ids=["run_1", "run_2"], stop_calls=stop_calls, create_calls=create_calls)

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

        # 立刻发第二轮：旧 run 的 旧2/旧3 不得漏进来
        ws.send_json({"type": "chat", "text": "第二轮"})
        second = []
        while True:
            m = ws.receive_json()
            second.append(m)
            if m["type"] == "status" and m["state"] == "idle":
                break
        assert [m["type"] for m in second] == [
            "status", "rig", "status", "assistant.delta", "rig", "assistant.done", "status",
        ]
        deltas = "".join(m["delta"] for m in second if m["type"] == "assistant.delta")
        assert deltas == "新回复"
        assert second[3]["delta"] == "新回复"
        assert second[4] == {"type": "rig", "cmd": {"act": "nod"}}
        assert second[5] == {"type": "assistant.done", "text": "新回复"}
        assert second[6] == {"type": "status", "state": "idle", "run_id": "run_2"}
        assert [c["input"] for c in create_calls] == ["第一轮", "第二轮"]
        assert stop_calls == ["run_1"]   # 第二轮没有重复去 stop 旧 run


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
    monkeypatch.setattr(server_mod, "stop_run", lambda client, run_id: None)

    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "chat", "text": "hi"})
        msgs = []
        while True:
            m = ws.receive_json()
            msgs.append(m)
            if m["type"] == "status" and m["state"] == "idle":
                break
    assert [m["type"] for m in msgs] == ["status", "rig", "run.error", "rig", "status"]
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
