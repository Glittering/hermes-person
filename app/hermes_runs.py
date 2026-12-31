"""Hermes Gateway Runs API 客户端。

契约（已核对 Hermes v1.1.2 源码，见 docs/开发计划.md §2.2）：
- POST /v1/runs                body {input, session_id?, instructions?} → {run_id, status}
- GET  /v1/runs/{id}/events    SSE：帧 = `id: <seq>\\n data: <JSON>\\n\\n`（**无 event: 行**，事件名在 JSON 的 event 字段；
                               JSON 里也带 seq）；支持 `Last-Event-ID` 头或 `?last_seq=N` 续传；
                               `: keepalive` / `: open` / `: stream closed` 注释帧忽略
- GET  /v1/runs/{id}           查询状态/输出（status: started/running/completed/failed/cancelled/stopping）
- POST /v1/runs/{id}/stop      → {"status": "stopping"}；终态事件异步到达（run.cancelled / run.failed，interrupted=true）
- POST /v1/runs/{id}/approval  → 审批响应；P3.1：session-authority 模式 body 必须严格为
                                 {request_id=prompt_id, execution_generation, choice}；legacy 模式 {choice[, request_id]}

每帧对外统一成 dict：原 payload 字段 + `_seq`（来自 SSE id:，缺省取 payload.seq，再缺省 None）。
"""
from __future__ import annotations

import json
from typing import Any, AsyncIterator, Iterable, Iterator

import httpx

from app.config import Settings, get_settings

TERMINAL_EVENTS = frozenset({"run.completed", "run.failed", "run.cancelled"})


class RunsAPIError(RuntimeError):
    """Runs API 调用失败（带 HTTP 状态码，若有）。"""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


def make_client(settings: Settings | None = None) -> httpx.AsyncClient:
    """按 config 构造 httpx 客户端（Bearer 认证）。调用方负责 `async with` 关闭。"""
    settings = settings or get_settings()
    headers = {"Accept": "application/json"}
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"
    return httpx.AsyncClient(
        base_url=settings.api_url,
        headers=headers,
        timeout=httpx.Timeout(connect=3.0, read=300.0, write=30.0, pool=10.0),
    )


def _to_int(value: Any) -> int | None:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------------ SSE 解析

def _make_frame(text: str, ev_id: str | None) -> dict:
    try:
        payload = json.loads(text)
    except ValueError:
        payload = {"event": "_unparsed", "_raw": text[:200]}
    if not isinstance(payload, dict):
        payload = {"event": "_unparsed", "_raw": text[:200]}
    seq = _to_int(ev_id)
    if seq is None:
        seq = _to_int(payload.get("seq"))
    payload["_seq"] = seq
    return payload


class SSEParser:
    """逐行喂 SSE 文本，按空行分帧吐出 JSON dict（带 `_seq`）。"""

    def __init__(self) -> None:
        self._id: str | None = None
        self._data: list[str] = []

    def feed(self, line: str) -> list[dict]:
        line = line.rstrip("\r\n")
        if line == "":
            frame = self._flush()
            return [frame] if frame is not None else []
        if line.startswith(":"):
            return []  # 注释帧（keepalive / open / stream closed）
        if line.startswith("id:"):
            self._id = line[3:].strip()
        elif line.startswith("data:"):
            value = line[5:]
            if value.startswith(" "):
                value = value[1:]
            self._data.append(value)
        # event: / retry: / 其它未知字段：忽略（Hermes 事件名以 JSON 的 event 为准，兼容写了 event: 的流）
        return []

    def flush(self) -> list[dict]:
        """流结束时的残留帧（没有以空行收尾的最后一条）。"""
        frame = self._flush()
        return [frame] if frame is not None else []

    def _flush(self) -> dict | None:
        if not self._data:
            self._id = None
            return None
        text = "\n".join(self._data)
        ev_id = self._id
        self._id = None
        self._data = []
        return _make_frame(text, ev_id)


def parse_sse_frames(lines: Iterable[str]) -> Iterator[dict]:
    """同步便捷入口：把 SSE 行序列解析成帧（单元测试/离线回放用）。"""
    parser = SSEParser()
    for line in lines:
        for frame in parser.feed(line):
            yield frame
    for frame in parser.flush():
        yield frame


# ------------------------------------------------------------------ API 调用

def _check_response(resp: httpx.Response, what: str) -> None:
    if 200 <= resp.status_code < 300:
        return
    raise RunsAPIError(f"{what} -> HTTP {resp.status_code}: {resp.text[:300]}", resp.status_code)


async def create_run(
    client: httpx.AsyncClient,
    *,
    input: str,
    session_id: str | None = None,
    instructions: str | None = None,
) -> dict:
    """POST /v1/runs 创建一轮 run，返回响应 dict（含 run_id）。"""
    payload: dict[str, Any] = {"input": input}
    if session_id:
        payload["session_id"] = session_id
    if instructions:
        payload["instructions"] = instructions
    resp = await client.post("/v1/runs", json=payload)
    _check_response(resp, "POST /v1/runs")
    try:
        data = resp.json()
    except ValueError:
        raise RunsAPIError(f"POST /v1/runs 返回非 JSON: {resp.text[:200]}", resp.status_code) from None
    if not isinstance(data, dict):
        raise RunsAPIError(f"POST /v1/runs 返回格式异常: {str(data)[:200]}", resp.status_code)
    run_id = data.get("run_id") or data.get("id")
    if not run_id:
        raise RunsAPIError(f"POST /v1/runs 未返回 run_id: {str(data)[:200]}", resp.status_code)
    data["run_id"] = run_id
    return data


async def get_run(client: httpx.AsyncClient, run_id: str) -> dict:
    """GET /v1/runs/{run_id} 查询状态/输出。"""
    resp = await client.get(f"/v1/runs/{run_id}")
    _check_response(resp, f"GET /v1/runs/{run_id}")
    return resp.json()


async def stop_run(client: httpx.AsyncClient, run_id: str) -> dict:
    """POST /v1/runs/{run_id}/stop → 通常 {"status": "stopping"}（终态事件稍后到达）。"""
    resp = await client.post(f"/v1/runs/{run_id}/stop", json={})
    _check_response(resp, f"POST /v1/runs/{run_id}/stop")
    try:
        return resp.json()
    except ValueError:
        return {}


async def resolve_approval(
    client: httpx.AsyncClient,
    run_id: str,
    *,
    choice: str,
    request_id: str | None = None,
    execution_generation: int | None = None,
) -> dict:
    """POST /v1/runs/{run_id}/approval 提交审批选择（once/session/always/deny）。

    两种 Hermes 部署形态：
    - session-authority（本机实测）：body 严格等于 {request_id, execution_generation, choice}（多/少键都 400 invalid_params），
      request_id 取 approval.request 的 prompt_id；返回 {"run_id","status":"resolved","prompt_id"}。
    - legacy：body {choice[, request_id]}；返回 {"object":"hermes.run.approval_response",...,"resolved": N}。
    """
    payload: dict[str, Any] = {"choice": choice}
    if isinstance(execution_generation, int) and not isinstance(execution_generation, bool):
        payload["request_id"] = request_id or ""
        payload["execution_generation"] = execution_generation
    elif request_id:
        payload["request_id"] = request_id
    resp = await client.post(f"/v1/runs/{run_id}/approval", json=payload)
    _check_response(resp, f"POST /v1/runs/{run_id}/approval")
    try:
        data = resp.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


async def stream_events(
    client: httpx.AsyncClient,
    run_id: str,
    last_seq: int = -1,
) -> AsyncIterator[dict]:
    """GET /v1/runs/{run_id}/events 的 SSE 流，逐帧 yield（带 `_seq`）。

    last_seq >= 0 时带 `?last_seq=N` 续传（Hermes 也认 Last-Event-ID 头，这里统一走 query）。
    """
    params: dict[str, str] = {}
    if last_seq is not None and last_seq >= 0:
        params["last_seq"] = str(last_seq)
    # 流式读：不设总超时，但保留读超时（Hermes 有周期 keepalive，真卡死时要能报错）
    timeout = httpx.Timeout(connect=3.0, read=120.0, write=10.0, pool=5.0)
    async with client.stream(
        "GET",
        f"/v1/runs/{run_id}/events",
        params=params,
        headers={"Accept": "text/event-stream"},
        timeout=timeout,
    ) as resp:
        if resp.status_code != 200:
            body = (await resp.aread()).decode("utf-8", "replace")[:300]
            raise RunsAPIError(f"GET /v1/runs/{run_id}/events -> HTTP {resp.status_code}: {body}", resp.status_code)
        parser = SSEParser()
        async for line in resp.aiter_lines():
            for frame in parser.feed(line):
                yield frame
        for frame in parser.flush():
            yield frame
