"""hermes-person 本地后端（FastAPI）。

路由：
- GET /                   static/index.html 及静态资源（/rig.js /app.js /rig.css /assets/*）
- GET /api/health         Hermes 可达性（带 key 探 /v1/models）
- GET /api/catalog        表演白名单（app/catalog.py）
- WS  /ws                 聊天/表演/审批唯一交互通道（docs/开发计划.md §3.2 的 JSON 协议）
- GET /api/tts/{sha1}.mp3  TTS 缓存音频（P1.5，未命中 404）
- GET /api/tts/stream?text=  P4.1 流式 TTS 渐进播放（首块边合成边播，整句完成后落缓存）
"""
from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import os
import re
import time
from collections import OrderedDict, deque
from dataclasses import replace
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from app.catalog import catalog_dict
from app.config import APP_DIR, STT_ENGINE_CHOICES, Settings, get_settings, normalize_stt_engine
from app.director import APPROVAL_CHOICES, STAGE_INSTRUCTIONS, Director
from app.hermes_runs import (
    TERMINAL_EVENTS,
    create_run,
    make_client,
    resolve_approval,
    stop_run,
    stream_events,
)
import app.stt as stt_mod
import app.tinyasr_stt as tinyasr_stt
import app.tts as tts_mod
from app.stt import transcribe_bytes
from app.tts import FOLLOWUP_SOFT_MIN_LEN, IDLE_FLUSH_S, IDLE_MIN_LEN, TAIL_IDLE_S, IncrementalSplitter, SOFT_MIN_LEN, cache_key, start_stream, stream_url, words_for_text

log = logging.getLogger("hermes_person.server")


def _configure_diag_logging() -> None:
    """P4.3：HERMES_PERSON_DIAG=1 时把语音/播放诊断日志（INFO）输出到 stderr，便于排查真实设备问题。"""
    if os.environ.get("HERMES_PERSON_DIAG", "").strip().lower() not in ("1", "true", "yes", "on"):
        return
    # 挂在包日志器上，让 hermes_person.stt / director / tts 等子模块的 INFO/WARNING 也能输出。
    pkg_log = logging.getLogger("hermes_person")
    if any(getattr(h, "_hp_diag", False) for h in pkg_log.handlers):
        return
    handler = logging.StreamHandler()
    handler._hp_diag = True
    handler.setFormatter(logging.Formatter("[hermes-person] %(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))
    pkg_log.addHandler(handler)
    pkg_log.setLevel(logging.INFO)
    pkg_log.propagate = False


_configure_diag_logging()

STATIC_DIR = APP_DIR / "static"
_TTS_NAME_RE = re.compile(r"^[0-9a-f]{40}\.mp3$")



@contextlib.asynccontextmanager
async def lifespan(_app: FastAPI):
    """启动时后台预热本地 STT 模型（Gate P2 补丁）：不阻塞服务就绪，让服务刚起后的第一次按住说话也 ≤2s。
    HERMES_PERSON_STT_WARMUP=0 可关闭（测试 conftest 默认关）。"""
    task: asyncio.Task | None = None
    if os.environ.get("HERMES_PERSON_STT_WARMUP", "1") != "0":
        async def _warm() -> None:
            t0 = time.monotonic()
            ok = await asyncio.to_thread(stt_mod.warm_up)
            log.info("STT warm-up %s in %.0fms", "done" if ok else "failed", (time.monotonic() - t0) * 1000)

        task = asyncio.create_task(_warm())
    # P4.5：后台预热 Edge TTS 长连接（不阻塞启动；HERMES_PERSON_TTS_WARMUP=0 可关）
    if os.environ.get("HERMES_PERSON_TTS_WARMUP", "1").strip().lower() not in ("0", "false", "no", "off"):
        try:
            tts_mod.warm_edge_pool()
        except Exception as exc:  # noqa: BLE001
            log.debug("TTS pool warm-up skipped: %s: %s", type(exc).__name__, exc)
    try:
        yield
    finally:
        if task is not None and not task.done():
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await tts_mod.close_edge_pools()


app = FastAPI(title="hermes-person", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)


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


def _needs_full_file(request: Request) -> bool:
    """Safari/WebKit 或任何带 Range 的请求不能收 chunked 流式 mp3：
    Safari 会得到 duration=Infinity、MediaElementSource 无信号（无声）且不触发 ended（队列卡死）；
    需等整句落盘后用 FileResponse 返回（有限 Content-Length、支持 Range 206）。"""
    if request.headers.get("range"):
        return True
    ua = request.headers.get("user-agent", "")
    return ("Safari" in ua and "Chrome" not in ua and "Chromium" not in ua
            and "Edg" not in ua and "OPR" not in ua)


@app.get("/api/tts/stream")
async def stream_tts(request: Request, text: str = ""):
    """P4.1 流式 TTS：缓存命中直接回文件；Safari/Range 等整句落盘回 FileResponse；其余浏览器边合成边流式回 mp3。"""
    if not text or not text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    if len(text) > 500:
        raise HTTPException(status_code=400, detail="text too long (max 500)")
    settings = get_settings()
    key = cache_key(text)
    path = settings.tts_cache_dir / f"{key}.mp3"
    try:
        if path.is_file() and path.stat().st_size > 0:
            return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "no-cache"})
    except OSError:
        pass
    try:
        job = start_stream(text, settings=settings)
    except Exception as exc:  # noqa: BLE001
        log.warning("流式 TTS 启动失败: %s: %s", type(exc).__name__, exc)
        raise HTTPException(status_code=503, detail="TTS unavailable") from exc
    if job is None:
        try:
            if path.is_file() and path.stat().st_size > 0:
                return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "no-cache"})
        except OSError:
            pass
        raise HTTPException(status_code=503, detail="TTS unavailable")

    if _needs_full_file(request):
        await job.wait_done()
        try:
            ok_file = path.is_file() and path.stat().st_size > 0
        except OSError:
            ok_file = False
        if job.error is not None or not ok_file:
            raise HTTPException(status_code=502, detail=job.error or "TTS failed")
        return FileResponse(path, media_type="audio/mpeg", headers={"Cache-Control": "no-cache"})

    ok = await job.wait_first()
    if not ok:
        raise HTTPException(status_code=502, detail=job.error or "TTS failed")

    async def _gen():
        idx = 0                                   # 块下标（不是字节数）：wait_from 按 chunks 列表切片
        while True:
            chunks, finished = await job.wait_from(idx)
            idx += len(chunks)
            for chunk in chunks:
                yield chunk
            if finished:
                break

    return StreamingResponse(
        _gen(),
        media_type="audio/mpeg",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )


@app.get("/api/tts/meta")
async def tts_meta(text: str = ""):
    """P6.4：返回某个 TTS 文本的 WordBoundary 词时间戳 sidecar（缓存完成前 ready=False，前端回退比例估时）。"""
    if not text or not text.strip():
        raise HTTPException(status_code=400, detail="text is required")
    if len(text) > 500:
        raise HTTPException(status_code=400, detail="text too long (max 500)")
    return words_for_text(text, settings=get_settings())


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

# P2.4/P6.6：按 (session_id, client_id) 持久化的会话。
# 同一标签页刷新（client_id 存 sessionStorage）仍复用同一 ChatSession，run 与出站缓冲不丢；
# 不同标签页/窗口各有自己的会话与 WS，不再互相覆盖 session.ws 导致 hello/pong/收尾帧被抢走。
_SESSIONS: dict[tuple[str, str], "ChatSession"] = {}


class RunBuffer:
    """单个 run 的服务端出站消息缓冲（断线重连 resume 回放用，只保留最近 MAX_FRAMES=200 帧）。

    - seq 从 1 开始单调递增；超出 200 帧时最老的帧被挤掉，since() 返回 truncated=True。
    - 只记录 run 相关消息（record=True 的 send）；hello.ok / transcript / resume.* 不进入缓冲。
    """

    MAX_FRAMES = 200

    def __init__(self, run_id: str | None = None):
        self.run_id = run_id
        self.items: deque[tuple[int, dict]] = deque(maxlen=self.MAX_FRAMES)
        self.next_seq = 1

    def append(self, msg: dict) -> int:
        seq = self.next_seq
        self.next_seq += 1
        self.items.append((seq, msg))
        return seq

    @property
    def last_seq(self) -> int:
        return self.next_seq - 1

    @property
    def oldest_seq(self) -> int:
        return self.items[0][0] if self.items else self.next_seq

    def since(self, last_seq: int) -> tuple[list[tuple[int, dict]], bool]:
        """返回 seq > last_seq 的帧快照；若中间有帧已被挤掉则 truncated=True。"""
        items = [(seq, msg) for seq, msg in self.items if seq > last_seq]
        truncated = bool(items) and items[0][0] > last_seq + 1
        return items, truncated


class _RunTTS:
    """一轮 run 的按句 TTS 流水线：增量断句（终止符立即吐句 + 即时子句软切 + 空闲软切）→ 并发流式合成（≤2）→ 按 seq 有序发 tts.segment。

    - P2.2：IncrementalSplitter + 后台空闲定时器：缓冲里最后一个软停顿符之前 ≥ IDLE_MIN_LEN 字、
      且距上次 delta ≥ IDLE_S 秒没新内容 → 提前切出合成，不等终止符（降低首声延迟）。
    - P4.1：≥ SOFT_MIN_LEN（6）字的逗号子句一到就切；派发时立即 start_stream 预取，等首个音频块
      到达就发 tts.segment（url=/api/tts/stream?text=...），浏览器边收边播，不等整句合成落盘。
    - P4.1.2 混合分句：首段按上述逗号快切；后续按整句合成（保留自然语调），仅长句缓冲 ≥
      FOLLOWUP_SOFT_MIN_LEN（16 字）时在最近软停顿处保底切分。
    - seq 在句子派发时分配；首块到达可能乱序，必须等下一个待发 seq 就绪才往前发。
    - 缓存命中直接发 segment；失败的句子记 None 占位（跳过但不堵后面的 seq）。
    - 生成代号 gen 与 ChatSession._gen 不一致时（stop/新消息/按住说话）结果一律丢弃；
      cancel() 取消全部流式合成、等待任务与空闲定时器并清空待发队列。
    """

    IDLE_S = IDLE_FLUSH_S
    MIN_LEN = IDLE_MIN_LEN
    SOFT_MIN_LEN = SOFT_MIN_LEN
    FOLLOWUP_SOFT_MIN_LEN = FOLLOWUP_SOFT_MIN_LEN
    TAIL_IDLE_S = TAIL_IDLE_S               # P4.4：残尾静默提前切分（不等 gateway 拖后的 run.completed）

    def __init__(self, session: "ChatSession", run_id: str | None, gen: int):
        self.session = session
        self.run_id = run_id
        self.gen = gen
        self.splitter = IncrementalSplitter(idle_s=self.IDLE_S, min_len=self.MIN_LEN,
                                            soft_min_len=self.SOFT_MIN_LEN,
                                            followup_soft_min_len=self.FOLLOWUP_SOFT_MIN_LEN,
                                            tail_idle_s=self.TAIL_IDLE_S)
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

    def _segment(self, seq: int, text: str) -> dict:
        # P6.3：先只建基础段；段内分镜/micro 必须等 _pump 按 seq 顺序发送时再生成。
        # 并发 TTS（≤2）下后一句可能先出首块，若在 _await_first 里调 director.segment_cues，
        # 会把“首段表情/已发动作”状态顺序打乱（真实验收已复现）。
        return {
            "type": "tts.segment",
            "seq": seq,
            "text": text,
            "url": stream_url(text),
            "run_id": self.run_id,
        }

    def _attach_stage(self, seg: dict) -> dict:
        seq = seg["seq"]
        text = seg["text"]
        # P6.2/P6.3：服务端具身导演为这一段生成段内锚点（offset 相对本段 text），前端按音频时钟执行
        cues = self.session.director.segment_cues(seq, text)
        if cues:
            seg["cues"] = cues
        # P5.3/P6.3：后续句在真正开播时触发轻量 micro 动作；本段已有锚定主动作时不再叠发 micro
        has_act = any(c.get("kind") == "act" for c in cues)
        micro = self.session.director.micro_for_segment(seq, text, has_act=has_act)
        if micro:
            seg["micro"] = micro
        return seg

    def _track(self, task: asyncio.Task) -> asyncio.Task:
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)
        return task

    def _dispatch(self, sentences: list[str]) -> None:
        for sentence in sentences:
            seq = self.next_seq
            self.next_seq += 1
            if self.gen != self.session._gen:
                self.ready[seq] = None
                continue
            self.session.director.note_tts_segment()
            job = None
            try:
                job = start_stream(sentence, settings=self.session.settings)
            except Exception as exc:  # noqa: BLE001
                log.warning("TTS 流启动失败（seq=%s）: %s: %s", seq, type(exc).__name__, exc)
                self.ready[seq] = None
                self._track(asyncio.create_task(self._pump(), name=f"hermes-person-tts-pump-{self.gen}-{seq}"))
                continue
            if job is None:                       # 缓存命中：无需等首块，直接发 segment
                self.ready[seq] = self._segment(seq, sentence)
                self._track(asyncio.create_task(self._pump(), name=f"hermes-person-tts-pump-{self.gen}-{seq}"))
                continue
            if job.task is not None:
                self._track(job.task)
            self._track(asyncio.create_task(
                self._await_first(seq, sentence, job),
                name=f"hermes-person-tts-wait-{self.gen}-{seq}",
            ))

    def cancel(self) -> None:
        """stop / 新消息 / 按住说话：清空待发队列，取消在途流式合成、等待任务与空闲定时器。"""
        self.ready.clear()
        for task in list(self.tasks):
            task.cancel()
        if self._ticker is not None and not self._ticker.done():
            self._ticker.cancel()

    async def _await_first(self, seq: int, text: str, job) -> None:
        segment: dict | None = None
        try:
            ok = await job.wait_first()
            if ok:
                segment = self._segment(seq, text)
            else:
                log.warning("TTS 首块不可用（seq=%s）: %s", seq, job.error)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("TTS 流等待失败（seq=%s）: %s: %s", seq, type(exc).__name__, exc)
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
                await self.session.send(self._attach_stage(segment))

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

    RUN_HISTORY = 8                          # 内存里保留最近多少个 run 的出站缓冲（供晚到的 resume）
    UPSTREAM_RETRY_DELAYS = (0.3, 0.8, 2.0)  # 上游 Hermes 事件流中断后的续传退避（?last_seq=）

    def __init__(self, websocket: WebSocket | None = None, settings: Settings | None = None):
        self._clients: list[WebSocket] = [websocket] if websocket is not None else []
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
        self._record: RunBuffer | None = None    # P2.4：当前（或最近一轮）run 的出站缓冲
        self._runs: "OrderedDict[str, RunBuffer]" = OrderedDict()
        # P3.1：当前待确认的 Hermes 审批 {run_id, request_id, execution_generation, choices}
        self._approval: dict | None = None

    @property
    def ws(self) -> WebSocket | None:
        """当前最新挂接的连接（仅用于判空/兼容旧逻辑；广播走 _clients，直达走 _raw_send_to）。"""
        return self._clients[-1] if self._clients else None

    async def start(self) -> None:
        self.client = make_client(self.settings)

    def attach(self, websocket: WebSocket) -> None:
        """把连接挂到这个会话（P6.6：可同时挂多个连接；同 client_id 复制标签页时 run 帧广播给所有连接）。"""
        if websocket not in self._clients:
            self._clients.append(websocket)

    def _drop_client(self, websocket: WebSocket) -> None:
        """摘掉一个已断连接；仅当会话再无任何连接时才放弃未完成语音识别。"""
        with contextlib.suppress(ValueError):
            self._clients.remove(websocket)
        if not self._clients:
            self._voice = None
            self._cancel_voice_task()

    def detach(self, websocket: WebSocket) -> None:
        """连接断开：只摘该连接（run / TTS / 缓冲继续，供重连 resume）；最后一个连接断开时放弃未完成语音识别。"""
        if websocket not in self._clients:
            return
        self._drop_client(websocket)

    async def close(self) -> None:
        """彻底关闭会话（进程收尾/测试清理）：取消任务并 stop 当前 Hermes run。"""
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

    async def send(self, msg: dict, *, record: bool = True) -> None:
        """串行发送一条消息；record=True 且存在当前 run 缓冲时先入缓冲（同一把锁内，保证序号=发送顺序）。"""
        async with self._send_lock:
            if record and self._record is not None:
                self._record.append(msg)
            await self._raw_send(msg)

    async def _raw_send_to(self, websocket: WebSocket | None, msg: dict) -> None:
        """向指定连接发送（不经过 run 缓冲）；发送失败只摘掉该连接，不影响其他连接/会话。"""
        if websocket is None:
            return
        try:
            await websocket.send_json(msg)
        except Exception:  # 连接已断：摘掉该连接（若已是最后一个连接则放弃未完成识别），会话/缓冲保留
            self._drop_client(websocket)

    async def _send_direct(self, websocket: WebSocket | None, msg: dict) -> None:
        """直达回包（hello.ok / pong）：只发给请求方连接，不广播、不入 run 缓冲、不占续传 seq。"""
        target = websocket if websocket is not None else self.ws
        async with self._send_lock:
            await self._raw_send_to(target, msg)

    async def _raw_send(self, msg: dict) -> None:
        """持锁广播到本会话所有已挂接连接（无连接时静默丢弃：已入缓冲的帧之后由 resume 回放）。"""
        for ws in list(self._clients):
            await self._raw_send_to(ws, msg)

    async def send_many(self, msgs: list[dict], *, record: bool = True) -> None:
        for m in msgs:
            await self.send(m, record=record)

    def stt_state(self) -> dict:
        """P6.16：当前会话的 STT 下拉框状态；tinyasr 可用性按文件是否存在实时探测。"""
        return {
            "engine": self.settings.stt_engine,
            "choices": list(STT_ENGINE_CHOICES),
            "tinyasr_available": bool(tinyasr_stt.is_available(self.settings)),
        }

    def set_stt_engine(self, engine: Any) -> str | None:
        """切换本会话 STT 引擎；返回归一后的引擎名，非法返回 None。不修改全局 get_settings()。"""
        normalized = normalize_stt_engine(engine)
        if normalized is None:
            return None
        if normalized != self.settings.stt_engine:
            self.settings = replace(self.settings, stt_engine=normalized)
            log.info("ws stt.set engine=%s", normalized)
        return normalized

    async def handle(self, msg: Any, websocket: WebSocket | None = None) -> None:
        if not isinstance(msg, dict):
            return
        mtype = msg.get("type")
        if mtype == "hello":
            if "stt_engine" in msg:
                self.set_stt_engine(msg.get("stt_engine"))
            await self._send_direct(websocket, {
                "type": "hello.ok", "catalog": catalog_dict(), "session_id": self.settings.session_id,
                "stt": self.stt_state(),
            })
        elif mtype == "ping":
            # P4.7/P6.6：前端常驻心跳；立即回 pong 给请求方，不进入 run 缓冲、不占续传 seq、不写日志
            await self._send_direct(websocket, {"type": "pong", "id": msg.get("id")})
        elif mtype == "resume":
            await self.on_resume(msg.get("run_id"), msg.get("last_seq"), websocket=websocket)
        elif mtype == "chat":
            log.info("ws chat len=%d", len(str(msg.get("text") or "")))
            await self.on_chat(str(msg.get("text") or ""))
        elif mtype == "stop":
            log.info("ws stop")
            await self.on_stop()
        elif mtype == "playback.done":
            log.info("ws playback.done run_id=%s", msg.get("run_id"))
            await self.send_many(self.director.on_playback_done(msg.get("run_id")))
        elif mtype == "approval.respond":
            await self.on_approval_respond(msg.get("request_id"), msg.get("choice"))
        elif mtype == "voice.start":
            log.info("ws voice.start mime=%s", msg.get("mime"))
            await self.on_voice_start(msg.get("mime"))
        elif mtype == "voice.chunk":
            await self.on_voice_chunk(msg.get("data"))
        elif mtype == "voice.end":
            await self.on_voice_end(msg.get("mime"))
        elif mtype == "stt.set":
            engine = self.set_stt_engine(msg.get("engine"))
            if engine is None:
                await self._send_direct(websocket, {
                    "type": "stt.error", "message": "不支持的语音识别引擎",
                })
            else:
                await self._send_direct(websocket, {"type": "stt.state", **self.stt_state()})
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
        tts_mod.warm_edge_pool(self.settings.tts_voice)   # P4.5：趁模型思考先建好 TTS 长连接
        old_run = self.run_id
        self.run_id = None
        self._approval = None
        self._gen += 1                      # 旧 run 作废：后续帧全部丢弃
        gen = self._gen
        self._cancel_tts()
        await self._stop_run_quietly(old_run)
        self._record = RunBuffer()          # 新 run 的出站缓冲：从 status thinking 起逐条编号（1 基）
        await self.send_many(self.director.on_chat(text))
        self.run_task = asyncio.create_task(self._run(text, gen), name=f"hermes-person-run-{gen}")

    def _bind_run(self, run_id: str) -> None:
        """create_run 返回 run_id 后，把当前缓冲挂到该 run_id 名下（保留最近 RUN_HISTORY 个）。"""
        buf = self._record
        if buf is None or buf.run_id is not None:
            return
        buf.run_id = run_id
        self._runs[run_id] = buf
        while len(self._runs) > self.RUN_HISTORY:
            self._runs.popitem(last=False)

    async def on_resume(self, run_id: Any, last_seq: Any, websocket: WebSocket | None = None) -> None:
        """断线重连：持锁原子地只向重连方回放缓冲里 seq > last_seq 的帧（各带 `_seq`），末尾发 resume.ok。

        持锁期间 live 的 send 会排队等回放结束，保证客户端收到的帧严格有序且不重不漏。
        找不到缓冲（服务重启/缓冲已过窗口/别的标签页的 run）→ resume.miss，由前端复位界面。
        """
        target = websocket if websocket is not None else self.ws
        rid = run_id if isinstance(run_id, str) and run_id else None
        buf = self._runs.get(rid) if rid else self._record
        if buf is None:
            async with self._send_lock:
                await self._raw_send_to(target, {"type": "resume.miss", "run_id": rid})
            return
        try:
            ls = int(last_seq) if last_seq is not None else 0
        except (TypeError, ValueError):
            ls = 0
        if ls < 0:
            ls = 0
        async with self._send_lock:
            items, truncated = buf.since(ls)
            for seq, msg in items:
                replay = dict(msg)
                replay["_seq"] = seq
                await self._raw_send_to(target, replay)
            await self._raw_send_to(target, {
                "type": "resume.ok",
                "run_id": buf.run_id,
                "from_seq": items[0][0] if items else None,
                "to_seq": items[-1][0] if items else ls,
                "last_seq": buf.last_seq,
                "replayed": len(items),
                "truncated": truncated,
                "state": self.director.state,
            })

    async def on_stop(self) -> None:
        run = self.run_id
        self.run_id = None
        self._approval = None
        self._gen += 1
        self._cancel_tts()
        await self._stop_run_quietly(run)
        await self.send_many(self.director.on_stop())

    # ---------------------------------------------------------- 审批（P3.1）

    async def on_approval_respond(self, request_id: Any, choice: Any) -> None:
        """前端点了审批条：校验后调 POST /v1/runs/{run_id}/approval，成功发 approval resolved。"""
        rid = request_id if isinstance(request_id, str) else ""
        choice = choice if isinstance(choice, str) else ""
        ap = self._approval
        if self.run_id is None or ap is None:
            await self.send({"type": "approval", "phase": "error", "request_id": rid,
                             "message": "当前没有待确认的审批"}, record=False)
            return
        expected = ap.get("request_id") or ""
        if rid and expected and rid != expected:
            await self.send({"type": "approval", "phase": "error", "request_id": rid,
                             "message": "审批请求已失效（可能已超时或被处理）"}, record=False)
            return
        rid = expected or rid
        allowed = [c for c in (ap.get("choices") or []) if c in APPROVAL_CHOICES] or ["once", "deny"]
        if choice not in allowed:
            await self.send({"type": "approval", "phase": "error", "request_id": rid,
                             "message": f"不支持的审批选项：{choice!r}（可用：{', '.join(allowed)}）"}, record=False)
            return
        gen = self._gen
        try:
            await resolve_approval(
                self.client,
                ap.get("run_id") or self.run_id,
                choice=choice,
                request_id=expected or None,
                execution_generation=ap.get("execution_generation"),
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("审批响应失败: %s: %s", type(exc).__name__, exc)
            await self.send({"type": "approval", "phase": "error", "request_id": rid,
                             "message": str(exc)[:300]}, record=False)
            return
        if gen != self._gen:
            return                          # 等 POST 期间被 stop/新消息取代：审批条已由 closed 处理
        if self._approval is ap:
            self._approval = None
        await self.send_many(self.director.on_approval_resolved(rid, choice))

    def _note_approval_frame(self, frame: dict) -> None:
        """记录/清除当前待确认审批（来自 Hermes SSE 帧；session-authority 用 prompt_id，legacy 用 request_id）。"""
        name = frame.get("event")
        if name == "approval.request":
            rid = str(frame.get("prompt_id") or frame.get("request_id") or "")[:128]
            gen = frame.get("execution_generation")
            raw_choices = frame.get("choices")
            choices = [str(c) for c in raw_choices] if isinstance(raw_choices, list) else []
            self._approval = {
                "run_id": frame.get("run_id") or self.run_id,
                "request_id": rid,
                "execution_generation": gen if isinstance(gen, int) and not isinstance(gen, bool) else None,
                "choices": choices,
            }
        elif name == "approval.responded":
            rid = str(frame.get("prompt_id") or frame.get("request_id") or "")[:128]
            if self._approval is not None and (not rid or rid == self._approval.get("request_id")):
                self._approval = None

    # ---------------------------------------------------------- 语音输入（P2.1）

    MAX_VOICE_BYTES = 15 * 1024 * 1024

    def _cancel_voice_task(self) -> None:
        task, self._voice_task = self._voice_task, None
        if task is not None and not task.done():
            task.cancel()

    async def on_voice_start(self, mime: Any) -> None:
        """按住说话开始：兜底打断当前 run（前端通常已先发 stop），重置录音缓冲。"""
        tts_mod.warm_edge_pool(self.settings.tts_voice)   # P4.5：录音/识别期间预热 TTS 长连接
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
            await self.send_many(self.director.on_error("录音过长（超过 15MB）"), record=False)

    async def on_voice_end(self, mime: Any) -> None:
        v, self._voice = self._voice, None
        if not v or not v["buf"]:
            log.warning("voice.end 无录音数据 mime=%s", mime)
            self._cancel_voice_task()
            await self.send_many(self.director.on_error("没有收到录音数据"), record=False)
            return
        log.info("voice.end mime=%s bytes=%d", str(mime or v["mime"] or ""), len(v["buf"]))
        self._cancel_voice_task()
        gen = self._gen
        self._voice_task = asyncio.create_task(
            self._voice_recognize(bytes(v["buf"]), str(mime or v["mime"] or ""), gen),
            name=f"hermes-person-stt-{gen}",
        )

    async def _voice_recognize(self, data: bytes, mime: str, gen: int) -> None:
        """后台转写：成功后发 transcript 并自动起 run；失败/空转写回 run.error + speechless。"""
        t0 = time.monotonic()
        try:
            text = await asyncio.to_thread(transcribe_bytes, data, mime, settings=self.settings)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("STT 失败 %.0fms: %s: %s", (time.monotonic() - t0) * 1000, type(exc).__name__, exc)
            if gen == self._gen and self.ws is not None:
                await self.send_many(self.director.on_error(f"STT 失败: {type(exc).__name__}: {str(exc)[:150]}"),
                                     record=False)
            return
        text = (text or "").strip()
        log.info("STT ok %.0fms chars=%d", (time.monotonic() - t0) * 1000, len(text))
        if gen != self._gen or self.ws is None:
            log.info("STT 结果已过期（gen %s→%s），丢弃", gen, self._gen)
            return
        await self.send({"type": "transcript", "text": text, "final": True}, record=False)
        if not text:
            await self.send_many(self.director.on_error("没有听清，请再说一次"), record=False)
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
            self._bind_run(run_id)
            self.director.set_run_id(run_id)
            tts = _RunTTS(self, run_id, gen) if self.tts_enabled else None
            self._tts = tts
            await self._consume_run(run_id, gen, tts)
            if gen == self._gen:
                self.run_id = None
                if tts is not None:
                    # 保持 self._tts 指向 tts 直到 finish 结束：期间 stop/新消息能取消在途合成
                    delivered = await tts.finish()
                    if self._tts is tts:
                        self._tts = None
                    # 一条都没合成出来（全失败/空回复）：不等前端 playback.done，直接收尾
                    if gen == self._gen and delivered == 0 and self.director.state == "speaking":
                        await self.send_many(self.director.on_playback_done(run_id, stage_played=False))
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            log.warning("run 失败: %s: %s", type(exc).__name__, exc)
            if gen == self._gen:
                self.run_id = None
                self._cancel_tts()
                await self.send_many(self.director.on_error(f"{type(exc).__name__}: {str(exc)[:200]}"))

    async def _consume_run(self, run_id: str, gen: int, tts: _RunTTS | None) -> None:
        """消费 Hermes 事件流直到终态；中途断流时从 `?last_seq=<已处理的最大 _seq>` 续传（不重不漏）。"""
        last_hermes_seq = -1
        attempt = 0
        while True:
            try:
                async for frame in stream_events(self.client, run_id, last_seq=last_hermes_seq):
                    name = frame.get("event")
                    fseq = frame.get("_seq")
                    if isinstance(fseq, int) and last_hermes_seq >= 0 and fseq <= last_hermes_seq:
                        continue                # 防御：续传回放里出现已处理过的帧
                    if gen != self._gen:
                        if isinstance(fseq, int) and fseq > last_hermes_seq:
                            last_hermes_seq = fseq
                        if name in TERMINAL_EVENTS:
                            break
                        continue                # 过期 run：丢弃文本/事件，只等终态
                    if tts is not None and name == "run.completed":
                        # 残尾必须在 director 判断「本轮有没有 TTS 段」之前派发并计数
                        tts.flush()
                    if name in ("approval.request", "approval.responded"):
                        self._note_approval_frame(frame)
                    for msg in self.director.on_frame(frame):
                        if tts is not None and msg.get("type") == "assistant.delta":
                            tts.feed(msg["delta"])
                        await self.send(msg)
                    if isinstance(fseq, int) and fseq > last_hermes_seq:
                        last_hermes_seq = fseq
                    if name in TERMINAL_EVENTS:
                        break
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if gen != self._gen:
                    log.warning("旧 run 事件流中断（已作废，不再续传）: %s: %s", type(exc).__name__, exc)
                    return
                if attempt >= len(self.UPSTREAM_RETRY_DELAYS):
                    raise
                delay = self.UPSTREAM_RETRY_DELAYS[attempt]
                attempt += 1
                log.warning("Hermes 事件流中断（%s: %s），%.2fs 后从 ?last_seq=%s 续传（%d/%d）",
                            type(exc).__name__, str(exc)[:120], delay, last_hermes_seq,
                            attempt, len(self.UPSTREAM_RETRY_DELAYS))
                await asyncio.sleep(delay)


def _acquire_session(settings: Settings, client_id: str = "") -> ChatSession:
    """按 (session_id, client_id) 取/建会话：同标签页刷新复用原 ChatSession（run 与缓冲不丢），
    不同标签页/窗口互不抢线；不传 client_id（旧客户端/测试）回退到共享的空 client_id 会话。"""
    cid = str(client_id or "").strip()[:64]
    key = (settings.session_id, cid)
    session = _SESSIONS.get(key)
    if session is None:
        session = ChatSession(settings=settings)
        _SESSIONS[key] = session
    return session


def reset_sessions() -> None:
    """取消并清空所有会话的后台任务（测试隔离 / 进程收尾用）。"""
    for sess in list(_SESSIONS.values()):
        with contextlib.suppress(Exception):
            sess._gen += 1
            sess._cancel_tts()
            sess._cancel_voice_task()
            task = sess.run_task
            if task is not None and not task.done():
                task.cancel()
    _SESSIONS.clear()


@app.websocket("/ws")
async def ws_endpoint(websocket: WebSocket) -> None:
    await websocket.accept()
    settings = get_settings()
    client_id = websocket.query_params.get("client_id") or ""
    session = _acquire_session(settings, client_id)
    if session.client is None:
        await session.start()
    session.attach(websocket)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                msg = json.loads(raw)
            except ValueError:
                continue
            await session.handle(msg, websocket)
    except WebSocketDisconnect:
        pass
    except Exception as exc:  # noqa: BLE001
        log.warning("ws 异常: %s: %s", type(exc).__name__, exc)
    finally:
        session.detach(websocket)


# 静态站点放最后挂载，避免 "/" 抢先匹配 /api/*、/ws。
# P4.7.1：HTML/JS/CSS 必须每次重新校验，避免 Safari 把旧 reconnect.js 和新 app.js 混用后整页卡死。
class NoCacheStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache, must-revalidate"
        return response


if STATIC_DIR.is_dir():
    app.mount("/", NoCacheStaticFiles(directory=STATIC_DIR, html=True), name="static")
