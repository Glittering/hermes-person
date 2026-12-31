"""hermes-person 本地后端（FastAPI）。

路由：
- GET /                   static/index.html 及静态资源（/rig.js /app.js /rig.css /assets/*）
- GET /api/health         Hermes 可达性（带 key 探 /v1/models）
- GET /api/catalog        表演白名单（app/catalog.py）
- WS  /ws                 聊天/表演唯一交互通道（docs/开发计划.md §3.2 的 JSON 协议）
（P1.5 增：GET /api/tts/{sha1}.mp3）
"""
from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from typing import Any

import httpx
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.staticfiles import StaticFiles

from app.catalog import catalog_dict
from app.config import APP_DIR, Settings, get_settings
from app.director import Director
from app.hermes_runs import (
    TERMINAL_EVENTS,
    create_run,
    make_client,
    stop_run,
    stream_events,
)

log = logging.getLogger("hermes_person.server")

STATIC_DIR = APP_DIR / "static"

app = FastAPI(title="hermes-person", docs_url=None, redoc_url=None, openapi_url=None)


# ====================================================================== HTTP

async def probe_hermes_api(settings: Settings, timeout: float = 1.0) -> dict:
    """带 Bearer 探 Hermes API Server 的 /v1/models（1s 超时），不泄露密钥。"""
    result: dict = {"url": settings.api_url, "reachable": False, "model": None}
    headers = {"Authorization": f"Bearer {settings.api_key}"} if settings.api_key else {}
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout)) as client:
            resp = await client.get(f"{settings.api_url}/v1/models", headers=headers)
    except httpx.HTTPError as exc:
        result["error"] = f"{type(exc).__name__}: {str(exc)[:120]}"
        return result
    if resp.status_code != 200:
        result["error"] = f"HTTP {resp.status_code}"
        return result
    model = None
    try:
        data = resp.json()
        models = data.get("data") if isinstance(data, dict) else None
        if isinstance(models, list) and models and isinstance(models[0], dict):
            model = models[0].get("id")
    except ValueError:
        pass
    result["reachable"] = True
    result["model"] = model
    return result


@app.get("/api/health")
async def health() -> dict:
    settings = get_settings()
    hermes = await probe_hermes_api(settings)
    return {
        "ok": bool(hermes["reachable"]),
        "hermes_api": hermes,
        "session_id": settings.session_id,
        "ts": time.time(),
    }


@app.get("/api/catalog")
async def catalog() -> dict:
    """表情/动作/特效/倾角白名单（唯一来源 app/catalog.py）。"""
    return catalog_dict()


# ====================================================================== WS 会话

class ChatSession:
    """一条 WebSocket 连接的会话：串行化发送、维护当前 run、处理 stop/新消息打断。

    竞态约定（来自 P0.1 实测）：
    - 实测 SSE 不会推 run.started → thinking 状态在收到 chat 时就本地发出（director.on_chat）。
    - /stop 是异步的（约 4–5s 才到 run.cancelled，期间还会继续推 delta）→ 用递增代号 `_gen`，
      旧 run 的后续帧一律丢弃、只等终态收尾；新一轮的 create_run 返回后若代号已变也立刻 stop。
    """

    def __init__(self, websocket: WebSocket, settings: Settings | None = None):
        self.ws = websocket
        self.settings = settings or get_settings()
        self.director = Director(tts_enabled=False)
        self.client: httpx.AsyncClient | None = None
        self.run_task: asyncio.Task | None = None
        self.run_id: str | None = None
        self._gen = 0
        self._send_lock = asyncio.Lock()
        self._closed = False

    async def start(self) -> None:
        self.client = make_client(self.settings)

    async def close(self) -> None:
        self._closed = True
        self._gen += 1
        if self.run_task and not self.run_task.done():
            self.run_task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self.run_task
        if self.client is not None:
            if self.run_id:
                with contextlib.suppress(Exception):
                    await stop_run(self.client, self.run_id)
            with contextlib.suppress(Exception):
                await self.client.aclose()

    # ---------------------------------------------------------- 发送 / 分发

    async def send(self, msg: dict) -> None:
        if self._closed:
            return
        try:
            async with self._send_lock:
                await self.ws.send_json(msg)
        except Exception:  # 连接已断：后续静默
            self._closed = True

    async def send_many(self, msgs: list[dict]) -> None:
        for m in msgs:
            await self.send(m)

    async def handle(self, msg: Any) -> None:
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        if mtype == "hello":
            await self.send({"type": "hello.ok", "catalog": catalog_dict(), "session_id": self.settings.session_id})
        elif mtype == "chat":
            await self.on_chat(str(msg.get("text") or ""))
        elif mtype == "stop":
            await self.on_stop()
        elif mtype == "playback.done":
            await self.send_many(self.director.on_playback_done(msg.get("run_id")))
        # 未知类型忽略（P2 再加 voice.*）

    async def _stop_run_quietly(self, run_id: str | None) -> None:
        if run_id and self.client is not None:
            with contextlib.suppress(Exception):
                await stop_run(self.client, run_id)

    # ---------------------------------------------------------- 用户动作

    async def on_chat(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        old_run = self.run_id
        self.run_id = None
        self._gen += 1                      # 旧 run 作废：后续帧全部丢弃
        gen = self._gen
        await self._stop_run_quietly(old_run)
        await self.send_many(self.director.on_chat(text))
        self.run_task = asyncio.create_task(self._run(text, gen), name=f"hermes-person-run-{gen}")

    async def on_stop(self) -> None:
        run = self.run_id
        self.run_id = None
        self._gen += 1
        await self._stop_run_quietly(run)
        await self.send_many(self.director.on_stop())

    # ---------------------------------------------------------- run 任务

    async def _run(self, text: str, gen: int) -> None:
        try:
            resp = await create_run(
                self.client,
                input=text,
                session_id=self.settings.session_id,
            )
            run_id = resp["run_id"]
            if gen != self._gen:            # create_run 期间已被新消息/stop 取代
                await self._stop_run_quietly(run_id)
                return
            self.run_id = run_id
            self.director.set_run_id(run_id)
            async for frame in stream_events(self.client, run_id):
                name = frame.get("event")
                if gen != self._gen:
                    if name in TERMINAL_EVENTS:
                        break
                    continue                # 过期 run：丢弃文本/事件，只等终态
                await self.send_many(self.director.on_frame(frame))
                if name in TERMINAL_EVENTS:
                    break
            if gen == self._gen:
                self.run_id = None
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("run 失败: %s: %s", type(exc).__name__, exc)
            if gen == self._gen:
                self.run_id = None
                await self.send_many(self.director.on_error(f"{type(exc).__name__}: {str(exc)[:200]}"))


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    session = ChatSession(websocket)
    try:
        await session.start()
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            await session.handle(msg)
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.warning("ws 异常: %s: %s", type(exc).__name__, exc)
    finally:
        await session.close()


# 静态站点放最后挂载，避免 "/" 抢先匹配 /api/*、/ws。
if STATIC_DIR.is_dir():
    app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
