"""P3.1 工具细分表演 + 审批展示（红测）：
- catalog：TOOL_MOVES / TOOL_MOVE_DEFAULT 可配置、受白名单约束、/api/catalog 暴露
- director：按 tool 名映射动作；approval.request → approval 消息 + act:tilt；approval.responded / on_approval_resolved 去重；stop 关闭审批
- frontend：index.html 审批条 DOM + app.js 协议接线
"""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.catalog import ACTIONS, FX, MODEL_EMOTIONS
from app.director import Director
from app.server import app

STATIC = Path(__file__).resolve().parents[1] / "static"


def rigs(msgs):
    return [m["cmd"] for m in msgs if m["type"] == "rig"]


# ---------------------------------------------------------------- catalog

def test_catalog_tool_moves_whitelisted_and_defaults():
    from app.catalog import TOOL_MOVE_DEFAULT, TOOL_MOVES
    # 计划里点名的三条映射
    assert TOOL_MOVES["terminal"] == {"act": "lean"}
    assert TOOL_MOVES["browser"] == {"emote": "thinking"}
    assert TOOL_MOVES["image_gen"] == {"fx": "sparkle"}
    # 所有映射值都必须是白名单里的合法 rig 指令子集
    allowed_keys = {"act", "emote", "fx"}
    for tool, cmd in TOOL_MOVES.items():
        assert tool == tool.lower() and tool, f"tool 名必须小写非空: {tool!r}"
        assert isinstance(cmd, dict) and cmd, f"{tool} 映射不能为空"
        assert set(cmd) <= allowed_keys, f"{tool} 含未知指令键: {set(cmd) - allowed_keys}"
        if "act" in cmd:
            assert cmd["act"] in ACTIONS, f"{tool} act 不在白名单: {cmd['act']}"
        if "emote" in cmd:
            assert cmd["emote"] in MODEL_EMOTIONS, f"{tool} emote 不在模型表情白名单: {cmd['emote']}"
        if "fx" in cmd:
            assert cmd["fx"] in FX, f"{tool} fx 不在白名单: {cmd['fx']}"
    assert TOOL_MOVE_DEFAULT == {"act": "lean"}


def test_catalog_api_exposes_tool_moves():
    from app.catalog import TOOL_MOVE_DEFAULT, TOOL_MOVES
    body = TestClient(app).get("/api/catalog").json()
    assert body["tool_moves"] == {k: dict(v) for k, v in TOOL_MOVES.items()}
    assert body["tool_move_default"] == dict(TOOL_MOVE_DEFAULT)
    # 返回的是拷贝：改响应体不影响模块常量
    body["tool_moves"]["terminal"]["act"] = "cheer"
    assert TOOL_MOVES["terminal"] == {"act": "lean"}


# ---------------------------------------------------------------- director: 工具映射

def started(**kw):
    d = Director(**kw)
    d.on_chat("hi")
    d.set_run_id("r1")
    return d


def test_tool_move_maps_by_tool_name():
    clock = {"t": 100.0}
    d = started(clock=lambda: clock["t"])
    m = d.on_frame({"event": "tool.started", "tool": "terminal", "preview": "ls", "tool_call_id": "c1"})
    assert [x["type"] for x in m] == ["tool", "rig"]
    assert m[1]["cmd"] == {"act": "lean"}

    clock["t"] = 103.0
    m2 = d.on_frame({"event": "tool.started", "tool": "browser", "preview": "", "tool_call_id": "c2"})
    assert m2[1]["cmd"] == {"emote": "thinking"}

    clock["t"] = 106.0
    m3 = d.on_frame({"event": "tool.started", "tool": "image_gen", "preview": "a cat", "tool_call_id": "c3"})
    assert m3[1]["cmd"] == {"fx": "sparkle"}


def test_tool_move_case_insensitive_and_default_for_unknown(monkeypatch):
    clock = {"t": 100.0}
    d = started(clock=lambda: clock["t"])
    m = d.on_frame({"event": "tool.started", "tool": "Browser", "preview": "", "tool_call_id": "c1"})
    assert m[1]["cmd"] == {"emote": "thinking"}

    clock["t"] = 103.0
    m2 = d.on_frame({"event": "tool.started", "tool": "mystery_tool", "preview": "", "tool_call_id": "c2"})
    assert m2[1]["cmd"] == {"act": "lean"}

    # 映射表可配置：运行时替换 catalog.TOOL_MOVES 即生效（director 每次按模块属性读取，不写死）
    import app.catalog as catalog_mod
    monkeypatch.setattr(catalog_mod, "TOOL_MOVES", {"custom_tool": {"act": "bounce"}})
    clock["t"] = 106.0
    m3 = d.on_frame({"event": "tool.started", "tool": "custom_tool", "preview": "", "tool_call_id": "c3"})
    assert m3[1]["cmd"] == {"act": "bounce"}


def test_tool_move_still_throttled_per_run():
    clock = {"t": 100.0}
    d = started(clock=lambda: clock["t"])
    d.on_frame({"event": "tool.started", "tool": "terminal", "preview": "", "tool_call_id": "c1"})
    clock["t"] = 101.0
    m = d.on_frame({"event": "tool.started", "tool": "browser", "preview": "", "tool_call_id": "c2"})
    assert [x["type"] for x in m] == ["tool"]          # 2.5s 内不再触发动作（避免狂跳）
    clock["t"] = 103.6
    m2 = d.on_frame({"event": "tool.started", "tool": "browser", "preview": "", "tool_call_id": "c3"})
    assert [x["type"] for x in m2] == ["tool", "rig"]


# ---------------------------------------------------------------- director: 审批

def approval_frame(**over):
    frame = {
        "event": "approval.request", "run_id": "r1", "kind": "approval",
        "prompt_id": "p1", "execution_generation": 2,
        "command": "write_file (new file) /private/tmp/x/AGENTS.md\n+approval probe",
        "description": "Write to protected agent-instruction file(s): AGENTS.md.",
        "choices": ["once", "deny"],
    }
    frame.update(over)
    return frame


def test_approval_request_emits_bar_message_and_tilt():
    d = started()
    m = d.on_frame(approval_frame())
    assert m[0] == {
        "type": "approval", "phase": "request", "request_id": "p1",
        "command": "write_file (new file) /private/tmp/x/AGENTS.md\n+approval probe",
        "description": "Write to protected agent-instruction file(s): AGENTS.md.",
        "choices": ["once", "deny"], "execution_generation": 2,
    }
    assert rigs(m[1:]) == [{"act": "tilt"}]
    assert d.approval_request_id == "p1"


def test_approval_request_legacy_request_id_and_filters():
    d = started()
    m = d.on_frame({"event": "approval.request", "run_id": "r1", "request_id": "legacy-9",
                    "command": "chmod 777 x", "description": "危险命令", "choices": ["once", "session", "bogus", "always", "deny"]})
    msg = m[0]
    assert msg["request_id"] == "legacy-9"
    assert msg["choices"] == ["once", "session", "always", "deny"]
    assert "execution_generation" not in msg
    assert d.approval_request_id == "legacy-9"

    # choices 缺失/全非法 → 兜底 once/deny；超长 command 截断
    d2 = started()
    m2 = d2.on_frame({"event": "approval.request", "run_id": "r1", "prompt_id": "p2",
                      "command": "x" * 2000, "description": "d" * 800, "choices": ["nope"]})
    assert m2[0]["choices"] == ["once", "deny"]
    assert len(m2[0]["command"]) == 600
    assert len(m2[0]["description"]) == 300


def test_approval_resolved_and_dedupe_sse_frame():
    d = started()
    d.on_frame(approval_frame())
    m = d.on_approval_resolved("p1", "once")
    assert m == [
        {"type": "approval", "phase": "resolved", "request_id": "p1", "choice": "once"},
        {"type": "rig", "cmd": {"act": "nod"}},       # P5.3：同意 → 轻点头确认
    ]
    assert d.approval_request_id is None
    assert d._last_act == "nod"
    # Hermes SSE 随后推来的 approval.responded 与本地 resolved 重复 → 不再发
    assert d.on_frame({"event": "approval.responded", "run_id": "r1", "action": "SELECT", "choice": "once"}) == []
    # 第二次本地 resolved 也去重
    assert d.on_approval_resolved("p1", "deny") == []

    # 非本客户端处理（比如别处/超时）的 approval.responded 仍能关闭审批条
    d.on_frame(approval_frame(request_id=None, prompt_id="p3", kind="approval"))
    m2 = d.on_frame({"event": "approval.responded", "run_id": "r1", "request_id": "p3", "choice": "deny"})
    assert m2 == [
        {"type": "approval", "phase": "resolved", "request_id": "p3", "choice": "deny"},
        {"type": "rig", "cmd": {"act": "shake"}},     # P5.3：拒绝/超时 → 摇头
    ]
    assert d.approval_request_id is None


def test_approval_resolved_rig_reacts_by_choice():
    allowed = Director().on_approval_resolved("p1", "once")
    assert allowed == [
        {"type": "approval", "phase": "resolved", "request_id": "p1", "choice": "once"},
        {"type": "rig", "cmd": {"act": "nod"}},
    ]
    denied = Director().on_approval_resolved("p2", "deny")
    assert denied == [
        {"type": "approval", "phase": "resolved", "request_id": "p2", "choice": "deny"},
        {"type": "rig", "cmd": {"act": "shake"}},
    ]
    other = Director().on_approval_resolved("p3", "timeout")
    assert other == [{"type": "approval", "phase": "resolved", "request_id": "p3", "choice": "timeout"}]


def test_approval_pending_closed_on_stop_and_reset_on_new_chat():
    d = started()
    d.on_frame(approval_frame())
    m = d.on_stop()
    assert m[0] == {"type": "approval", "phase": "closed", "reason": "stopped", "request_id": "p1"}
    assert m[1:] == [
        {"type": "status", "state": "idle", "run_id": "r1"},
        {"type": "rig", "cmd": {"emote": "neutral"}},
    ]
    assert d.approval_request_id is None

    # 新对话重置审批状态与去重集合
    d.on_chat("再来")
    d.set_run_id("r2")
    m2 = d.on_frame(approval_frame(prompt_id="p1", run_id="r2"))
    assert m2[0]["phase"] == "request"


# ---------------------------------------------------------------- 前端静态接线（红测时缺失）

def test_index_html_has_approval_bar_dom():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    for frag in ('id="approvalBar"', 'id="approvalDesc"', 'id="approvalCmd"',
                 'id="approvalBtns"', 'id="approvalErr"'):
        assert frag in html, f"index.html 缺审批条元素 {frag}"
    # 审批条在消息区和工具行/输入栏之间
    assert html.index('id="messages"') < html.index('id="approvalBar"') < html.index('id="chatForm"')
    assert ".approval-bar" in html or "approval-bar" in (STATIC / "rig.css").read_text(encoding="utf-8")


def test_app_js_wires_approval_protocol():
    js = (STATIC / "app.js").read_text(encoding="utf-8")
    assert "approval.respond" in js
    assert re.search(r"case\s+['\"]approval['\"]\s*:", js), "app.js 缺 switch case 'approval'"
    for label in ("允许本次", "本会话允许", "始终允许", "拒绝"):
        assert label in js, f"app.js 缺审批按钮文案 {label}"


# ---------------------------------------------------------------- hermes_runs.resolve_approval（MockTransport）

def test_resolve_approval_authority_and_legacy_payloads():
    import asyncio
    import json

    import httpx

    from app import hermes_runs as hr

    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, json={"run_id": "r1", "status": "resolved"})

    async def go(**kw):
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://hermes.test") as client:
            return await hr.resolve_approval(client, "r1", **kw)

    # session-authority 模式：body 必须严格等于这三个键（Hermes respond_run 校验 set(body)）
    out = asyncio.run(go(choice="deny", request_id="p1", execution_generation=2))
    assert out["status"] == "resolved"
    assert seen[-1] == ("/v1/runs/r1/approval",
                        {"request_id": "p1", "execution_generation": 2, "choice": "deny"})

    # legacy 模式：无 execution_generation → 只发 choice（有 request_id 时才带）
    asyncio.run(go(choice="once"))
    assert seen[-1] == ("/v1/runs/r1/approval", {"choice": "once"})
    asyncio.run(go(choice="session", request_id="req-1"))
    assert seen[-1] == ("/v1/runs/r1/approval", {"choice": "session", "request_id": "req-1"})


def test_resolve_approval_error_raises_runs_api_error():
    import asyncio

    import httpx

    from app import hermes_runs as hr
    from app.hermes_runs import RunsAPIError

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(409, json={"error": {"code": "approval_not_pending", "message": "no pending"}})

    async def go():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://hermes.test") as client:
            await hr.resolve_approval(client, "r1", choice="deny", request_id="p1", execution_generation=1)

    try:
        asyncio.run(go())
        raise AssertionError("应当抛 RunsAPIError")
    except RunsAPIError as exc:
        assert exc.status_code == 409
        assert "409" in str(exc)
