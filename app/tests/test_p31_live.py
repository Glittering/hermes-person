"""P3.1 live：真实 Hermes Gateway 的审批闭环（红测）。

用受保护指令文件（AGENTS.md，always-ask 门，不受 smart approval / allowlist 影响）触发真实 approval.request，
再调 POST /v1/runs/{run_id}/approval（deny）——不动 Hermes 全局配置，只写临时目录里的 AGENTS.md（被拒绝，不会落盘）。
"""
import asyncio
import uuid

import pytest

from app.hermes_runs import TERMINAL_EVENTS, create_run, make_client, resolve_approval, stream_events


@pytest.mark.live
def test_live_approval_request_deny_roundtrip(tmp_path):
    target = tmp_path / "AGENTS.md"
    prompt = (
        f"请用 write_file 工具在 {target} 写入一行内容：approval probe。"
        "只做这一次写入，不要用终端等其他工具绕过，写入完成后只回复“完成”。"
    )

    async def go():
        async with make_client() as client:
            # 每次跑用全新 Hermes 会话：同一会话里“被拒写 AGENTS.md”的历史会让模型直接拒绝重试
            session_id = f"hermes-person-p31-live-{uuid.uuid4().hex[:10]}"
            r = await create_run(client, input=prompt, session_id=session_id)
            run_id = r["run_id"]
            approval = None
            resolved = None
            events = []
            async for frame in stream_events(client, run_id):
                name = frame.get("event")
                events.append(name)
                if name == "approval.request" and approval is None:
                    approval = frame
                    rid = approval.get("prompt_id") or approval.get("request_id")
                    resolved = await resolve_approval(
                        client, run_id, choice="deny", request_id=rid,
                        execution_generation=approval.get("execution_generation"),
                    )
                if name in TERMINAL_EVENTS:
                    break
            return run_id, approval, resolved, events

    run_id, approval, resolved, events = asyncio.run(go())
    assert approval is not None, f"没有收到 approval.request，事件: {events}"
    assert "AGENTS.md" in (approval.get("description") or "")
    assert "write_file" in (approval.get("command") or "")
    assert approval.get("choices") == ["once", "deny"]
    assert isinstance(approval.get("prompt_id") or approval.get("request_id"), str)
    # session-authority 模式返回 {"run_id","status":"resolved","prompt_id"}；legacy 模式返回 {"resolved": N}
    assert resolved, f"审批响应为空: {resolved}"
    assert resolved.get("status") == "resolved" or (resolved.get("resolved") or 0) >= 1, resolved
    assert "tool.completed" in events, events
    assert events[-1] == "run.completed", events
    assert not target.exists(), "用户拒绝了写入，AGENTS.md 不应存在"
