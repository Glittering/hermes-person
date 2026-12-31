"""hermes-person 本地后端（FastAPI）。

路由：
- GET /                   static/index.html 及静态资源（/rig.js /app.js /rig.css /assets/*）
- GET /api/health         Hermes 可达性（带 key 探 /v1/models）
- GET /api/catalog        表演白名单（app/catalog.py）
- WS  /ws                 聊天/表演唯一交互通道（docs/开发计划.md §3.2 的 JSON 协议）
- GET /api/tts/{sha1}.mp3  TTS 缓存音频（P1.5，未命中 404）
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import re
import time
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.catalog import catalog_dict
from app.config import APP_DIR, Settings, get_settings
from app.director import STAGE_INSTRUCTIONS, Director
from app.hermes_runs import (
    TERMINAL_EVENTS,
    create_run,
    make_client,
    stop_run,
    stream_events,
)
from app.stt import transcribe_bytes
from app.tts import IDLE_FLUSH_S, IDLE_MIN_LEN, IncrementalSplitter, synthesize

log = logging.getLogger("hermes_person.server")

STATIC_DIR = APP_DIR / "static"
_TTS_NAME_RE = re.compile(r"^[0-9a-f]{40}\.mp3$")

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


@app.get("/api/tts/{name}")
async def get_tts(name: str):
    """返回 app/cache/tts/<sha1>.mp3 缓存音频；非法名/未命中 404。"""
    if not _TTS_NAME_RE.match(name):
        raise HTTPException(status_code=404, detail="not found")
    path = get_settings().tts_cache_dir / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="not found")
    return FileResponse(
        path,
        media_type="audio/mpeg",
        headers={"Cache-Control": "public, max-age=31536000, immutable"},
    )


# ====================================================================== WS 会话

class _RunTTS:
    """一轮 run 的按句 TTS 流水线：增量断句（终止符立即吐句 + 空闲软切）→ 并发合成（≤2）→ 按 seq 有序发 tts.segment。

    - P2.2：IncrementalSplitter + 后台空闲定时器：缓冲里最后一个软停顿符之前 ≥ IDLE_MIN_LEN 字、
      且距上次 delta ≥ IDLE_S 秒没新内容 → 提前切出合成，不等终止符（降低首声延迟）。
    - seq 在句子派发时分配；合成完成可能乱序，必须等下一个待发 seq 就绪才往前发。
    - 失败的句子记 None 占位（跳过但不堵后面的 seq）。
    - 生成代号 gen 与 ChatSession._gen 不一致时（stop/新消息/按住说话）结果一律丢弃；
      cancel() 取消全部在途合成与空闲定时器并清空待发队列。
    """

    IDLE_S = IDLE_FLUSH_S
    MIN_LEN = IDLE_MIN_LEN

    def __init__(self, session: "ChatSession", run_id: str | None, gen: int):
        self.session = session
        self.run_id = run_id
        self.gen = gen
        self.splitter = IncrementalSplitter(idle_s=self.IDLE_S, min_len=self.MIN_LEN)
        self.next_seq = 0
        self.next_send = 0
        self.ready: dict[int, dict | None] = {}
        self.tasks: set[asyncio.Task] = set()
        self.sent = 0
        self._pump_lock = asyncio.Lock()
        self._wake = asyncio.Event()
        self._ticker: asyncio.Task | None = asyncio.create_task(
            self._idle_loop(), name=f"hermes-person-tts-idle-{gen}-{run_id}"
        )

    def feed(self, delta: str) -> None:
        self._dispatch(self.splitter.feed(delta))
        self._wake.set()

    def flush(self) -> None:
        self._dispatch(self.splitter.flush())

    async def _idle_loop(self) -> None:
        """空闲软切定时器：等 splitter 的空闲窗口到点就 tick 一次并派发。"""
        try:
            while True:
                rem = self.splitter.idle_remaining()
                if rem is None:
                    self._wake.clear()
                    await self._wake.wait()
                    continue
                self._wake.clear()
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=rem)
                    continue                      # 有新 delta：重新计算空闲窗口
                except asyncio.TimeoutError:
                    pass
                self._dispatch(self.splitter.tick())
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("TTS 空闲切句定时器异常: %s: %s", type(exc).__name__, exc)

    def _dispatch(self, sentences: list[str]) -> None:
        for sentence in sentences:
            seq = self.next_seq
            self.next_seq += 1
            if self.gen != self.session._gen:
                self.ready[seq] = None
                continue
            self.session.director.note_tts_segment()
            task = asyncio.create_task(self._synth(seq, sentence), name=f"hermes-person-tts-{self.gen}-{seq}")
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    def cancel(self) -> None:
        """stop / 新消息 / 按住说话：清空待发队列，取消在途合成与空闲定时器。"""
        self.ready.clear()
        for task in list(self.tasks):
            task.cancel()
        if self._ticker is not None and not self._ticker.done():
            self._ticker.cancel()

    async def _synth(self, seq: int, text: str) -> None:
        segment: dict | None
        try:
            key, _path = await synthesize(text, settings=self.session.settings)
            segment = {
                "type": "tts.segment",
                "seq": seq,
                "text": text,
                "url": f"/api/tts/{key}.mp3",
                "run_id": self.run_id,
            }
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("TTS 合成失败（seq=%s）: %s: %s", seq, type(exc).__name__, exc)
            segment = None
        if self.gen != self.session._gen:
            return
        self.ready[seq] = segment
        await self._pump()

    async def _pump(self) -> None:
        async with self._pump_lock:
            while self.next_send in self.ready:
                segment = self.ready.pop(self.next_send)
                self.next_send += 1
                if segment is None:
                    continue
                if self.gen != self.session._gen:
                    return
                self.sent += 1
                await self.session.send(segment)

    async def _stop_ticker(self) -> None:
        ticker, self._ticker = self._ticker, None
        if ticker is not None and not ticker.done():
            ticker.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await ticker

    async def finish(self) -> int:
        """等全部合成任务收尾并返回实际发出的段数（用于判断是否需要等前端 playback.done）。"""
        await self._stop_ticker()
        self.flush()                      # 幂等：_run 已在 run.completed 前 flush 过
        tasks = list(self.tasks)
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self._pump()
        return self.sent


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
        self.tts_enabled = True
        self.director = Director(tts_enabled=self.tts_enabled)
        self.client: httpx.AsyncClient | None = None
        self.run_task: asyncio.Task | None = None
        self.run_id: str | None = None
        self._tts: _RunTTS | None = None
        self._voice: dict | None = None          # P2.1: {"mime": str, "buf": bytearray}
        self._voice_task: asyncio.Task | None = None
        self._gen = 0
        self._send_lock = asyncio.Lock()
        self._closed = False

    async def start(self) -> None:
        self.client = make_client(self.settings)

    async def close(self) -> None:
        self._closed = True
        self._gen += 1
        self._cancel_tts()
        self._cancel_voice_task()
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
        elif mtype == "voice.start":
            await self.on_voice_start(msg.get("mime"))
        elif mtype == "voice.chunk":
            await self.on_voice_chunk(msg.get("data"))
        elif mtype == "voice.end":
            await self.on_voice_end(msg.get("mime"))
        # 未知类型忽略

    async def _stop_run_quietly(self, run_id: str | None) -> None:
        if run_id and self.client is not None:
            with contextlib.suppress(Exception):
                await stop_run(self.client, run_id)

    def _cancel_tts(self) -> None:
        """取消当前轮还没完成的合成任务 / 空闲切句定时器，清空待发队列（stop / 新消息打断时调）。"""
        tts, self._tts = self._tts, None
        if tts is not None:
            tts.cancel()

    # ---------------------------------------------------------- 用户动作

    async def on_chat(self, text: str) -> None:
        await self.submit_chat(text)

    async def submit_chat(self, text: str) -> None:
        text = (text or "").strip()
        if not text:
            return
        old_run = self.run_id
        self.run_id = None
        self._gen += 1                      # 旧 run 作废：后续帧全部丢弃
        gen = self._gen
        self._cancel_tts()
        await self._stop_run_quietly(old_run)
        await self.send_many(self.director.on_chat(text))
        self.run_task = asyncio.create_task(self._run(text, gen), name=f"hermes-person-run-{gen}")

    async def on_stop(self) -> None:
        run = self.run_id
        self.run_id = None
        self._gen += 1
        self._cancel_tts()
        await self._stop_run_quietly(run)
        await self.send_many(self.director.on_stop())

    # ---------------------------------------------------------- 语音输入（P2.1）

    MAX_VOICE_BYTES = 15 * 1024 * 1024

    def _cancel_voice_task(self) -> None:
        task, self._voice_task = self._voice_task, None
        if task is not None and not task.done():
            task.cancel()

    async def on_voice_start(self, mime: Any) -> None:
        """按住说话开始：兜底打断当前 run（前端通常已先发 stop），重置录音缓冲。"""
        if self.run_id:
            await self.on_stop()
        self._cancel_voice_task()
        self._voice = {"mime": str(mime or ""), "buf": bytearray()}

    async def on_voice_chunk(self, data: Any) -> None:
        v = self._voice
        if v is None or not isinstance(data, str):
            return
        try:
            chunk = base64.b64decode(data)
        except Exception:  # noqa: BLE001 —— 坏 base64 直接忽略
            return
        v["buf"].extend(chunk)
        if len(v["buf"]) > self.MAX_VOICE_BYTES:
            self._voice = None
            self._cancel_voice_task()
            await self.send_many(self.director.on_error("录音过长（超过 15MB）"))

    async def on_voice_end(self, mime: Any) -> None:
        v, self._voice = self._voice, None
        if not v or not v["buf"]:
            self._cancel_voice_task()
            await self.send_many(self.director.on_error("没有收到录音数据"))
            return
        self._cancel_voice_task()
        gen = self._gen
        self._voice_task = asyncio.create_task(
            self._voice_recognize(bytes(v["buf"]), str(mime or v["mime"] or ""), gen),
            name=f"hermes-person-stt-{gen}",
        )

    async def _voice_recognize(self, data: bytes, mime: str, gen: int) -> None:
        """后台转写：成功后发 transcript 并自动起 run；失败/空转写回 run.error + speechless。"""
        try:
            text = await asyncio.to_thread(transcribe_bytes, data, mime, settings=self.settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("STT 失败: %s: %s", type(exc).__name__, exc)
            if gen == self._gen and not self._closed:
                await self.send_many(self.director.on_error(f"STT 失败: {type(exc).__name__}: {str(exc)[:150]}"))
            return
        if gen != self._gen or self._closed:
            return
        text = (text or "").strip()
        await self.send({"type": "transcript", "text": text, "final": True})
        if not text:
            await self.send_many(self.director.on_error("没有听清，请再说一次"))
            return
        await self.submit_chat(text)

    # ---------------------------------------------------------- run 任务

    async def _run(self, text: str, gen: int) -> None:
        try:
            resp = await create_run(
                self.client,
                input=text,
                session_id=self.settings.session_id,
                instructions=STAGE_INSTRUCTIONS,   # D3：舞台标签协议随每次 run 附加（不改 Hermes 全局人格）
            )
            run_id = resp["run_id"]
            if gen != self._gen:            # create_run 期间已被新消息/stop 取代
                await self._stop_run_quietly(run_id)
                return
            self.run_id = run_id
            self.director.set_run_id(run_id)
            tts = _RunTTS(self, run_id, gen) if self.tts_enabled else None
            self._tts = tts
            async for frame in stream_events(self.client, run_id):
                name = frame.get("event")
                if gen != self._gen:
                    if name in TERMINAL_EVENTS:
                        break
                    continue                # 过期 run：丢弃文本/事件，只等终态
                if tts is not None and name == "run.completed":
                    # 残尾必须在 director 判断「本轮有没有 TTS 段」之前派发并计数
                    tts.flush()
                for msg in self.director.on_frame(frame):
                    if tts is not None and msg.get("type") == "assistant.delta":
                        tts.feed(msg["delta"])
                    await self.send(msg)
                if name in TERMINAL_EVENTS:
                    break
            if gen == self._gen:
                self.run_id = None
                if tts is not None:
                    # 保持 self._tts 指向 tts 直到 finish 结束：期间 stop/新消息能取消在途合成
                    delivered = await tts.finish()
                    if self._tts is tts:
                        self._tts = None
                    # 一条都没合成出来（全失败/空回复）：不等前端 playback.done，直接收尾
                    if gen == self._gen and delivered == 0 and self.director.state == "speaking":
                        await self.send_many(self.director.on_playback_done(run_id))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("run 失败: %s: %s", type(exc).__name__, exc)
            if gen == self._gen:
                self.run_id = None
                self._cancel_tts()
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
