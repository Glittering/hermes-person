"""P1.3 Runs 客户端：SSE 解析单测 + MockTransport 协议单测 + 真机 live 用例。"""
import asyncio
import json
import time
from pathlib import Path

import httpx
import pytest

from app import hermes_runs as hr
from app.hermes_runs import (
    TERMINAL_EVENTS,
    RunsAPIError,
    SSEParser,
    create_run,
    get_run,
    make_client,
    parse_sse_frames,
    stop_run,
    stream_events,
)

FIXTURE = Path(__file__).parent / "fixtures" / "sse_sample.txt"


# ---------------------------------------------------------------- SSE 解析（纯单测）

def test_parse_fixture_frames():
    frames = list(parse_sse_frames(FIXTURE.read_text(encoding="utf-8").splitlines()))
    assert [f["event"] for f in frames] == [
        "run.started",
        "message.delta",
        "message.delta",
        "message.delta",
        "message.delta",
        "replay.truncated",
        "run.completed",
    ]
    # id: 行 → _seq；无 id 且 JSON 无 seq → None；只有 data: 的帧也能解析
    assert [f["_seq"] for f in frames] == [0, 1, None, 3, None, 10, 11]
    deltas = "".join(f.get("delta", "") for f in frames if f["event"] == "message.delta")
    assert deltas == "你好，世界！多行"
    assert frames[5]["oldest_retained_seq"] == 5 and frames[5]["requested_seq"] == 2
    assert frames[6]["output"] == "你好，世界！多行"


def test_parse_eof_flush_and_tolerant_cases():
    p = SSEParser()
    got = []
    for line in ['id: 7', 'data: {"event":"message.delta","delta":"尾"}']:  # 没有结尾空行
        got += p.feed(line)
    assert got == []
    tail = p.flush()
    assert len(tail) == 1 and tail[0]["event"] == "message.delta" and tail[0]["delta"] == "尾" and tail[0]["_seq"] == 7

    # 非法 JSON 不崩，标 _unparsed；retry:/注释/空 data 行被忽略
    frames = list(parse_sse_frames([": keepalive", "retry: 3000", "data: not-json", "", ""]))
    assert len(frames) == 1 and frames[0]["event"] == "_unparsed" and frames[0]["_raw"] == "not-json"
    assert frames[0]["_seq"] is None

    # payload 自带 seq 时作为 _seq 兜底
    frames = list(parse_sse_frames(['data: {"event":"message.delta","seq":9,"delta":"x"}', ""]))
    assert frames[0]["_seq"] == 9


def test_stream_events_mock_transport():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["accept"] = request.headers.get("accept")
        return httpx.Response(200, content=FIXTURE.read_bytes(), headers={"content-type": "text/event-stream"})

    async def collect(last_seq):
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://hermes.test") as client:
            return [f async for f in stream_events(client, "run_abc", last_seq=last_seq)]

    frames = asyncio.run(collect(-1))
    assert len(frames) == 7 and frames[-1]["event"] == "run.completed"
    assert [f["_seq"] for f in frames] == [0, 1, None, 3, None, 10, 11]
    assert seen["url"] == "http://hermes.test/v1/runs/run_abc/events"
    assert seen["accept"] == "text/event-stream"

    frames2 = asyncio.run(collect(5))
    assert len(frames2) == 7 and "last_seq=5" in seen["url"]


# ---------------------------------------------------------------- 请求/响应（MockTransport）

def test_create_run_payload_and_auth():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["path"] = request.url.path
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"run_id": "run_1", "status": "started"})

    async def go(**kw):
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://hermes.test",
                                     headers={"Authorization": "Bearer k123"}) as client:
            return await create_run(client, **kw)

    r = asyncio.run(go(input="hi", session_id="s1", instructions="inst"))
    assert r["run_id"] == "run_1" and r["status"] == "started"
    assert seen["path"] == "/v1/runs" and seen["auth"] == "Bearer k123"
    assert seen["body"] == {"input": "hi", "session_id": "s1", "instructions": "inst"}

    asyncio.run(go(input="only"))
    assert seen["body"] == {"input": "only"}  # 可选字段不传就不出现在 body


def test_create_run_errors():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/runs":
            body = json.loads(request.content)
            if body["input"] == "no-id":
                return httpx.Response(200, json={"status": "started"})
            return httpx.Response(500, text="boom")
        return httpx.Response(404)

    async def go(text):
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://hermes.test") as client:
            return await create_run(client, input=text)

    with pytest.raises(RunsAPIError) as e1:
        asyncio.run(go("no-id"))
    assert "run_id" in str(e1.value)
    with pytest.raises(RunsAPIError) as e2:
        asyncio.run(go("err"))
    assert e2.value.status_code == 500 and "HTTP 500" in str(e2.value)


def test_stop_run_and_get_run():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, request.url.path))
        if request.url.path == "/v1/runs/run_1/stop":
            return httpx.Response(200, json={"status": "stopping"})
        if request.url.path == "/v1/runs/run_1":
            return httpx.Response(200, json={"run_id": "run_1", "status": "completed", "output": "ok"})
        return httpx.Response(404)

    async def go():
        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport, base_url="http://hermes.test") as client:
            s = await stop_run(client, "run_1")
            g = await get_run(client, "run_1")
            return s, g

    s, g = asyncio.run(go())
    assert s == {"status": "stopping"}
    assert g["status"] == "completed" and g["output"] == "ok"
    assert seen == [("POST", "/v1/runs/run_1/stop"), ("GET", "/v1/runs/run_1")]


def test_terminal_events_set():
    assert TERMINAL_EVENTS == frozenset({"run.completed", "run.failed", "run.cancelled"})


# ---------------------------------------------------------------- live（需要本机 Hermes gateway 在线）

@pytest.mark.live
def test_live_simple_run():
    async def go():
        async with make_client() as client:
            r = await create_run(client, input="只回复两个字：你好", session_id="hermes-person-selftest")
            run_id = r["run_id"]
            frames = []
            async for ev in stream_events(client, run_id):
                frames.append(ev)
                if ev.get("event") in TERMINAL_EVENTS:
                    break
            final = await get_run(client, run_id)
            return run_id, frames, final

    run_id, frames, final = asyncio.run(go())
    assert final["status"] == "completed"
    assert frames[-1]["event"] == "run.completed"
    # 所有帧都带 _seq 且随事件流单调递增
    seqs = [f["_seq"] for f in frames]
    assert all(isinstance(s, int) for s in seqs), seqs
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    delta = "".join(f.get("delta", "") for f in frames if f.get("event") == "message.delta")
    assert "你好" in delta, delta
    assert delta.strip() == (final.get("output") or "").strip()


@pytest.mark.live
def test_live_stop_run():
    async def go():
        async with make_client() as client:
            r = await create_run(client,
                                 input="写一篇关于长江的 800 字文章，分多段输出，不要使用任何工具。",
                                 session_id="hermes-person-selftest")
            run_id = r["run_id"]
            frames, stop_resp, t_stop = [], None, None
            async for ev in stream_events(client, run_id):
                frames.append(ev)
                name = ev.get("event")
                if name in TERMINAL_EVENTS:
                    break
                if name == "message.delta" and stop_resp is None:
                    stop_resp = await stop_run(client, run_id)
                    t_stop = time.monotonic()
            return frames, stop_resp, t_stop

    frames, stop_resp, t_stop = asyncio.run(go())
    assert stop_resp is not None and stop_resp.get("status") == "stopping"
    term = frames[-1]
    assert term["event"] in ("run.cancelled", "run.failed"), term
    assert term.get("interrupted") is True, term
    assert time.monotonic() - t_stop < 12.0  # P0 实测 stop→终态约 4–5s，留余量
