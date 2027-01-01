"""按句 TTS：断句（split_sentences / SentenceStream）+ 合成缓存（synthesize）+ 流式合成（StreamJob/start_stream）。

D5：主通道 edge_tts 库直连流式（zh-CN-XiaoxuanNeural），失败降级到 config.yaml 里的
tts command 模板（{text_path} {output_path}）。产物落 app/cache/tts/<sha1(text)>.mp3，
原子改名，并发上限 2。
P4.1：IncrementalSplitter 支持即时子句软切；start_stream 边收 edge 音频块边写入 StreamJob，
浏览器通过 /api/tts/stream 渐进播放（首声不等整句合成完成）。
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import hashlib
import html
import json
import logging
import os
import shlex
import time
import uuid
import weakref
from collections import deque
from contextvars import ContextVar
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote

from app.config import Settings, get_settings

log = logging.getLogger("hermes_person.tts")

SENTENCE_END = "。！？；…!?;\n"
TONE_END = "~～"                       # P4.6：句尾语气波浪号（好呀~ / 美美的～），范围写法除外
CLOSERS = "”’」』）】》\"')"
SOFT_BREAK = "，,、：:"
MAX_SENTENCE_LEN = 40

# P6.4：WordBoundary 采集。Edge 的偏移/时长单位是 100ns tick（1ms = 10000 tick）；
# 用 ContextVar 把当前合成任务的 sink 传到底层流，保持 _iter_edge_audio(text, voice) 的旧签名不变。
_BOUNDARY_SINK: ContextVar[Optional[list[dict]]] = ContextVar("hermes_person_word_boundaries", default=None)


@contextlib.contextmanager
def capture_word_boundaries(sink: list[dict]):
    """在当前异步上下文内把 Edge WordBoundary 事件收集到 sink（退出时恢复原 sink）。"""
    token = _BOUNDARY_SINK.set(sink)
    try:
        yield sink
    finally:
        _BOUNDARY_SINK.reset(token)


def _record_word_boundary(text: str, offset, duration) -> None:
    """把一条 WordBoundary（tick 单位）换算成 {text, startMs, endMs} 追加到当前 sink。"""
    sink = _BOUNDARY_SINK.get()
    if sink is None:
        return
    if not text:
        return
    try:
        start_ticks = int(offset)
        duration_ticks = int(duration)
    except (TypeError, ValueError):
        return
    if start_ticks < 0 or duration_ticks < 0:
        return
    start_ms = round(start_ticks / 10000.0, 2)
    end_ms = round((start_ticks + duration_ticks) / 10000.0, 2)
    sink.append({"text": html.unescape(str(text)), "startMs": start_ms, "endMs": end_ms})


def _record_edge_metadata(raw_data) -> None:
    """解析 Edge audio.metadata 文本帧里的 WordBoundary 项（未知类型静默忽略）。"""
    try:
        if isinstance(raw_data, (bytes, bytearray)):
            raw_data = raw_data.decode("utf-8")
        payload = json.loads(raw_data)
    except (UnicodeDecodeError, ValueError, TypeError):
        return
    if not isinstance(payload, dict):
        return
    for item in payload.get("Metadata") or []:
        if not isinstance(item, dict) or item.get("Type") != "WordBoundary":
            continue
        data = item.get("Data") or {}
        if not isinstance(data, dict):
            continue
        text_field = data.get("text")
        if isinstance(text_field, dict):
            word = text_field.get("Text")
        else:
            word = text_field
        if word:
            _record_word_boundary(str(word), data.get("Offset", 0), data.get("Duration", 0))


def words_cache_path(settings: Settings, key: str) -> Path:
    return _cache_dir(settings) / f"{key}.words.json"


def load_cached_words(settings: Settings, key: str) -> Optional[list[dict]]:
    """读取缓存目录里的词边界 sidecar；不存在/损坏返回 None。"""
    path = words_cache_path(settings, key)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return None
    items = data.get("words") if isinstance(data, dict) else None
    if not isinstance(items, list):
        return None
    out: list[dict] = []
    for w in items:
        if not isinstance(w, dict):
            continue
        text = w.get("text")
        start = w.get("startMs")
        end = w.get("endMs")
        if not isinstance(text, str) or not text:
            continue
        if isinstance(start, bool) or isinstance(end, bool):
            continue
        if not isinstance(start, (int, float)) or not isinstance(end, (int, float)):
            continue
        out.append({"text": text, "startMs": start, "endMs": end})
    return out


def save_cached_words(settings: Settings, key: str, words: list[dict]) -> None:
    """把词边界原子写入 <key>.words.json；空词表不落盘（旧行为/降级路径目录保持干净）。"""
    if not words:
        return
    cache_dir = _cache_dir(settings)
    cache_dir.mkdir(parents=True, exist_ok=True)
    path = words_cache_path(settings, key)
    tmp = cache_dir / f".{key}.{uuid.uuid4().hex}.tmp.words.json"
    try:
        tmp.write_text(json.dumps({"version": 1, "key": key, "words": words}, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:  # noqa: BLE001 —— sidecar 失败不影响播放，前端会回退比例估时
        log.warning("词边界 sidecar 写入失败（%s: %s）", type(exc).__name__, exc)
        with contextlib.suppress(OSError):
            tmp.unlink(missing_ok=True)


def words_for_text(text: str, *, settings: Optional[Settings] = None) -> dict:
    """给 /api/tts/meta 的结果：有 sidecar → ready=True；合成中/未完成 → ready=False + 当前已收词。"""
    settings = settings or get_settings()
    key = cache_key(text)
    cached = load_cached_words(settings, key)
    if cached is not None:
        return {"key": key, "ready": True, "words": cached}
    job = None
    try:
        loop = asyncio.get_running_loop()
        job = _STREAMS.get((id(loop), key))
    except RuntimeError:
        pass
    current = list(getattr(job, "words", []) or []) if job is not None else []
    return {"key": key, "ready": False, "words": current}


# ---------------------------------------------------------------- 断句

def _is_tone_cut(text: str, i: int) -> bool:
    """P4.6：波浪号前一个字符不是 ASCII 数字/字母时才当语气句末。

    「好呀~」「美美的～」立即切句抢首声；「大概10~20分钟」「3～5天」「a~b」这类范围写法
    保持为句内文本，避免把数字/英文范围硬切成两段。
    """
    if i <= 0 or text[i] not in TONE_END:
        return False
    prev = text[i - 1]
    return not (prev.isascii() and prev.isalnum())


def _is_sentence_end_at(text: str, i: int) -> bool:
    ch = text[i]
    return ch in SENTENCE_END or _is_tone_cut(text, i)


def _cut_index(text: str) -> int:
    """第一句的结尾下标（exclusive）：终止符/语气波浪号 + 紧随的终止符/波浪号/收尾引号。"""
    for i in range(len(text)):
        if not _is_sentence_end_at(text, i):
            continue
        j = i + 1
        while j < len(text) and (_is_sentence_end_at(text, j) or text[j] in CLOSERS):
            j += 1
        return j
    return -1


def _split_long(piece: str) -> list[str]:
    """无终止符的长句（>40 字）在最近的逗号处切一刀；找不到逗号就不硬切。"""
    if len(piece) <= MAX_SENTENCE_LEN:
        return [piece]
    out: list[str] = []
    rest = piece
    while len(rest) > MAX_SENTENCE_LEN:
        window = rest[:MAX_SENTENCE_LEN]
        idx = max(window.rfind(ch) for ch in SOFT_BREAK)
        if idx <= 0:
            break
        out.append(rest[: idx + 1])
        rest = rest[idx + 1:]
    if rest:
        out.append(rest)
    return out


class SentenceStream:
    """增量断句器：feed(delta) 立即返回已完整的句子，flush() 吐出残尾。"""

    def __init__(self) -> None:
        self._buf = ""

    def feed(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._buf += delta
        out: list[str] = []
        while True:
            j = _cut_index(self._buf)
            if j < 0:
                break
            piece = self._buf[:j]
            self._buf = self._buf[j:]
            out.extend(s for s in _split_long(piece) if s.strip())
        return out

    def flush(self) -> list[str]:
        rest, self._buf = self._buf, ""
        if not rest:
            return []
        return [s for s in _split_long(rest) if s.strip()]


def split_sentences(text: str) -> list[str]:
    if not text:
        return []
    st = SentenceStream()
    return st.feed(text) + st.flush()


# ---------------------------------------------------------------- P2.2 增量切句（空闲软切）

IDLE_FLUSH_S = 0.8
IDLE_MIN_LEN = 18
SOFT_MIN_LEN = 6
FOLLOWUP_SOFT_MIN_LEN = 16
TAIL_IDLE_S = 0.9                     # P4.4：残尾静默提前切分窗口（秒），不等 run.completed 吊尾


class IncrementalSplitter:
    """P2.2 增量切句器（SentenceStream 的超集，供 _RunTTS 流式使用）：

    - feed(delta)：遇终止符立即吐句（与 split_sentences 一次性切分结果一致）；P4.1 起若缓冲开头
      到某个软停顿符（，,、：:）的前缀（去空白）≥ soft_min_len 字，也立即切出子句（不等 idle）；
      传入极大的 soft_min_len（如 10**9）可关闭即时软切、保留旧语义；
    - P4.1.2 混合分句：**首段**仍按上面的逗号子句立即快切（保证首声）；首段之后不再见逗号就拆，
      而是按整句（逗号保留在句内交给 TTS 自然语调）等终止符；只有后续缓冲达到
      followup_soft_min_len（默认 16 字，覆盖长句流式场景）且含软停顿符时，才在最近软停顿符处
      保底切一刀，避免长句合成拖慢进度；否则一直攒到终止符/idle/flush；
    - tick(now=...)：缓冲中最后一个软停顿符（，,、：:）及之前的部分 ≥ min_len 字，且距上次 delta
      ≥ idle_s 没有新内容 → 在该软停顿符处先切一刀提前合成（减少首声延迟）；
    - P4.4 尾句静默提前切分：残尾没有终止符/软停顿（如「心情自然美美的」），静默 ≥ tail_idle_s
      就把整个残余切出合成，不再干等 run.completed（Hermes gateway 自动语音会把 run.completed
      拖后 2~4s）；若软停顿 idle 条件也满足仍优先按原软停顿切法（保留后续整句语调）；
    - P4.6 语气波浪号：句末「~」/「～」（前一字符不是 ASCII 数字/字母）视同终止符立即切句，
      「好呀~」无需再等 0.9s 尾窗；「10~20」「a~b」等范围写法不误切；
    - flush()：流终吐残尾；
    - idle_remaining()：距离下一次可空闲切句还要等多少秒（无候选时 None），供后台定时器用。
    """

    def __init__(self, *, idle_s: float = IDLE_FLUSH_S, min_len: int = IDLE_MIN_LEN,
                 soft_min_len: int = SOFT_MIN_LEN,
                 followup_soft_min_len: int = FOLLOWUP_SOFT_MIN_LEN,
                 tail_idle_s: float = TAIL_IDLE_S,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.idle_s = idle_s
        self.min_len = min_len
        self.soft_min_len = soft_min_len
        self.followup_soft_min_len = followup_soft_min_len
        self.tail_idle_s = tail_idle_s
        self._clock = clock
        self._buf = ""
        self._last_delta = clock()
        self._emitted = False

    def feed(self, delta: str) -> list[str]:
        if not delta:
            return []
        self._buf += delta
        self._last_delta = self._clock()
        out: list[str] = []
        while True:
            j = _cut_index(self._buf)
            if j < 0:
                break
            piece = self._buf[:j]
            self._buf = self._buf[j:]
            pieces = [s for s in _split_long(piece) if s.strip()]
            out.extend(pieces)
            if pieces:
                self._emitted = True
        while True:
            idx = self._followup_soft_cut() if self._emitted else self._first_soft_cut()
            if idx < 0:
                break
            prefix, rest = self._buf[: idx + 1], self._buf[idx + 1:]
            pieces = [s for s in _split_long(prefix) if s.strip()]
            if not pieces:
                break
            self._buf = rest
            out.extend(pieces)
            self._emitted = True
        return out

    def _first_soft_cut(self) -> int:
        """缓冲中第一个满足即时软切条件（前缀去空白 ≥ soft_min_len 字）的软停顿符下标。"""
        if self.soft_min_len > 10**8:
            return -1
        for i, ch in enumerate(self._buf):
            if ch in SOFT_BREAK and len(self._buf[: i + 1].strip()) >= self.soft_min_len:
                return i
        return -1

    def _followup_soft_cut(self) -> int:
        """P4.1.2 首段之后：只有缓冲去空白 ≥ followup_soft_min_len 字且含软停顿符时，在最近软停顿符处保底切。"""
        if self.followup_soft_min_len > 10**8:
            return -1
        if len(self._buf.strip()) < self.followup_soft_min_len:
            return -1
        return self._soft_cut()

    def _soft_cut(self) -> int:
        """缓冲中最后一个软停顿符的下标；没有返回 -1。"""
        return max(self._buf.rfind(ch) for ch in SOFT_BREAK)

    def idle_remaining(self) -> Optional[float]:
        if not self._buf or not self._buf.strip():
            return None
        deadlines: list[float] = []
        idx = self._soft_cut()
        if idx >= 0 and idx + 1 >= self.min_len:
            deadlines.append(self._last_delta + self.idle_s)
        if self.tail_idle_s <= 10**8:
            deadlines.append(self._last_delta + self.tail_idle_s)
        if not deadlines:
            return None
        return max(0.0, min(deadlines) - self._clock())

    def tick(self, now: Optional[float] = None) -> list[str]:
        if not self._buf or not self._buf.strip():
            return []
        now = self._clock() if now is None else now
        elapsed = now - self._last_delta
        if elapsed + 1e-9 >= self.idle_s:
            idx = self._soft_cut()
            if idx >= 0 and idx + 1 >= self.min_len:
                prefix, rest = self._buf[: idx + 1], self._buf[idx + 1:]
                self._buf = rest
                pieces = [s for s in _split_long(prefix) if s.strip()]
                if pieces:
                    self._emitted = True
                return pieces
        if self.tail_idle_s <= 10**8 and elapsed + 1e-9 >= self.tail_idle_s:
            return self.flush()               # P4.4：尾句静默够久，整段残余提前切出
        return []

    def flush(self) -> list[str]:
        rest, self._buf = self._buf, ""
        if not rest:
            return []
        pieces = [s for s in _split_long(rest) if s.strip()]
        if pieces:
            self._emitted = True
        return pieces


# ---------------------------------------------------------------- 合成缓存

def cache_key(text: str) -> str:
    return hashlib.sha1(text.encode("utf-8")).hexdigest()


_SEM: dict[int, asyncio.Semaphore] = {}


def _get_sem(limit: int = 2) -> asyncio.Semaphore:
    """每个事件循环一个 Semaphore（模块级单例跨 asyncio.run 会绑错 loop）。"""
    loop = asyncio.get_running_loop()
    sem = _SEM.get(id(loop))
    if sem is None:
        sem = asyncio.Semaphore(limit)
        _SEM[id(loop)] = sem
    return sem


def _cache_dir(settings: Settings) -> Path:
    return Path(settings.tts_cache_dir)


async def _iter_edge_library_audio(text: str, voice: str):
    """edge_tts 库直连（每次新建 ClientSession + WebSocket，冷启动握手约 0.8s）；作回退通道与 synthesize 路径。"""
    import edge_tts  # 延迟导入：缺库/导入失败时走命令模板降级

    comm = edge_tts.Communicate(text, voice, boundary="WordBoundary")
    async for chunk in comm.stream():
        ctype = chunk.get("type")
        if ctype == "audio":
            data = chunk.get("data")
            if data:
                yield data
        elif ctype == "WordBoundary":
            _record_word_boundary(str(chunk.get("text") or ""), chunk.get("offset", 0), chunk.get("duration", 0))


# ---------------------------------------------------------------- P4.5 Edge TTS 长连接池

EDGE_POOL_IDLE_TARGET = 2             # 常驻预热连接数（覆盖同轮并发 2 路）
EDGE_POOL_MAX_WARMING = 2             # 后台同时预建上限
EDGE_POOL_CONNECT_COOLDOWN_S = 2.0    # 预建失败后的冷却，避免断网时反复握手
EDGE_POOL_STALE_S = 45.0              # 空闲连接超过该秒数：下次用户活动时后台换新（模型思考期间建好）
EDGE_POOL_CONNECT_TIMEOUT_S = 10
EDGE_POOL_RECV_TIMEOUT_S = 30
EDGE_POOL_MAX_TEXT_BYTES = 4000       # 超过单条 SSML 安全上限走 edge_tts 库自带分片


@functools.lru_cache(maxsize=1)
def _edge_proto() -> dict:
    """加载 edge_tts 协议助手与常量（版本不匹配/缺库时抛异常，由 _iter_edge_audio 回退库）。"""
    import ssl

    import aiohttp
    import certifi
    import edge_tts.communicate as ec
    from edge_tts.constants import SEC_MS_GEC_VERSION, WSS_HEADERS, WSS_URL
    from edge_tts.data_classes import TTSConfig
    from edge_tts.drm import DRM

    return {
        "aiohttp": aiohttp,
        "ssl_ctx": ssl.create_default_context(cafile=certifi.where()),
        "WSS_URL": WSS_URL,
        "WSS_HEADERS": WSS_HEADERS,
        "SEC_MS_GEC_VERSION": SEC_MS_GEC_VERSION,
        "DRM": DRM,
        "TTSConfig": TTSConfig,
        "connect_id": ec.connect_id,
        "date_to_string": ec.date_to_string,
        "escape": ec.escape,
        "get_headers_and_data": ec.get_headers_and_data,
        "mkssml": ec.mkssml,
        "remove_incompatible_characters": ec.remove_incompatible_characters,
        "ssml_headers_plus_data": ec.ssml_headers_plus_data,
    }


def _edge_config_message(proto: dict) -> str:
    return (
        f"X-Timestamp:{proto['date_to_string']()}\r\n"
        "Content-Type:application/json; charset=utf-8\r\n"
        "Path:speech.config\r\n\r\n"
        '{"context":{"synthesis":{"audio":{"metadataoptions":{'
        '"sentenceBoundaryEnabled":"false","wordBoundaryEnabled":"true"'
        "},"
        '"outputFormat":"audio-24khz-48kbitrate-mono-mp3"'
        "}}}}\r\n"
    )


class _EdgeConn:
    """一条已握手、已发 speech.config 的 Edge TTS WebSocket 长连接；可串行跑多轮 SSML。"""

    def __init__(self, *, session, ws, voice: str) -> None:
        self._session = session
        self._ws = ws
        self.voice = voice
        self.created_at = time.monotonic()
        self._broken = False

    def is_usable(self) -> bool:
        return not self._broken and not self._ws.closed

    async def close(self) -> None:
        self._broken = True
        with contextlib.suppress(Exception):
            await self._ws.close()
        with contextlib.suppress(Exception):
            await self._session.close()

    async def synthesize(self, text: str):
        proto = _edge_proto()
        aiohttp = proto["aiohttp"]
        cfg = proto["TTSConfig"](self.voice, "+0%", "+0%", "+0Hz", "WordBoundary")
        escaped = proto["escape"](proto["remove_incompatible_characters"](text))
        ssml = proto["mkssml"](cfg, escaped)
        complete = False
        try:
            await self._ws.send_str(proto["ssml_headers_plus_data"](
                proto["connect_id"](), proto["date_to_string"](), ssml))
            got_audio = False
            while True:
                msg = await self._ws.receive()
                if msg.type == aiohttp.WSMsgType.TEXT:
                    encoded = str(msg.data).encode("utf-8")
                    sep = encoded.find(b"\r\n\r\n")
                    if sep < 0:
                        raise RuntimeError("edge_tts 文本帧缺少头部分隔")
                    params, metadata = proto["get_headers_and_data"](encoded, sep)
                    path = params.get(b"Path")
                    if path == b"turn.end":
                        if not got_audio:
                            raise RuntimeError("NoAudioReceived: No audio was received.")
                        complete = True
                        return
                    if path == b"audio.metadata":
                        _record_edge_metadata(metadata)
                        continue
                    if path in (b"response", b"turn.start"):
                        continue
                    raise RuntimeError(f"edge_tts 未知消息 Path={path!r}")
                if msg.type == aiohttp.WSMsgType.BINARY:
                    raw = msg.data
                    if len(raw) < 2:
                        raise RuntimeError("edge_tts 音频帧缺少头部长度")
                    header_length = int.from_bytes(raw[:2], "big")
                    if header_length > len(raw):
                        raise RuntimeError("edge_tts 音频帧头部长度越界")
                    params, data = proto["get_headers_and_data"](raw, header_length)
                    if params.get(b"Path") != b"audio" or not data:
                        continue
                    got_audio = True
                    yield data
                    continue
                if msg.type == aiohttp.WSMsgType.ERROR:
                    raise RuntimeError(f"edge_tts WebSocket 错误: {msg.data!r}")
                raise RuntimeError(f"edge_tts WebSocket 已关闭（type={msg.type}）")
        finally:
            if not complete:
                self._broken = True


async def _connect_edge_conn(voice: str) -> _EdgeConn:
    """新建并预热一条 Edge TTS 长连接（ws 握手 + speech.config 已发）。"""
    proto = _edge_proto()
    aiohttp = proto["aiohttp"]
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=EDGE_POOL_CONNECT_TIMEOUT_S,
                                    sock_read=EDGE_POOL_RECV_TIMEOUT_S)
    session = aiohttp.ClientSession(trust_env=True, timeout=timeout)
    try:
        url = (f"{proto['WSS_URL']}&ConnectionId={proto['connect_id']()}"
               f"&Sec-MS-GEC={proto['DRM'].generate_sec_ms_gec()}"
               f"&Sec-MS-GEC-Version={proto['SEC_MS_GEC_VERSION']}")
        ws = await session.ws_connect(
            url, compress=15,
            headers=proto["DRM"].headers_with_muid(proto["WSS_HEADERS"]),
            ssl=proto["ssl_ctx"],
        )
        await ws.send_str(_edge_config_message(proto))
    except BaseException:
        with contextlib.suppress(Exception):
            await session.close()
        raise
    return _EdgeConn(session=session, ws=ws, voice=voice)


class _EdgePool:
    """每个事件循环、每个音色一个的 Edge 长连接池：目标常驻 EDGE_POOL_IDLE_TARGET 条预热连接。"""

    def __init__(self, *, connect, idle_target: int = EDGE_POOL_IDLE_TARGET,
                 max_warming: int = EDGE_POOL_MAX_WARMING) -> None:
        self._connect = connect
        self._idle_target = idle_target
        self._max_warming = max_warming
        self._idle: deque = deque()
        self._warming = 0
        self._bg: set[asyncio.Task] = set()
        self._closed = False
        self._fail_until = 0.0

    def stats(self) -> dict:
        return {"idle": len(self._idle), "warming": self._warming, "idle_target": self._idle_target}

    def _spawn(self, coro, name: str) -> asyncio.Task:
        task = asyncio.create_task(coro, name=name)
        self._bg.add(task)
        task.add_done_callback(self._bg.discard)
        return task

    def _bg_close(self, conn) -> None:
        self._spawn(self._close_safely(conn), "hermes-person-edge-close")

    @staticmethod
    async def _close_safely(conn) -> None:
        with contextlib.suppress(Exception):
            await conn.close()

    def warm(self, *, stale_after_s: Optional[float] = None) -> int:
        if self._closed:
            return 0
        if stale_after_s is not None and self._idle:
            now = time.monotonic()
            fresh: deque = deque()
            for conn in self._idle:
                if now - getattr(conn, "created_at", now) > stale_after_s:
                    self._bg_close(conn)
                else:
                    fresh.append(conn)
            self._idle = fresh
        if time.monotonic() < self._fail_until:
            return 0
        scheduled = 0
        while len(self._idle) + self._warming < self._idle_target and self._warming < self._max_warming:
            self._warming += 1
            scheduled += 1
            self._spawn(self._warm_one(), "hermes-person-edge-warm")
        return scheduled

    async def _warm_one(self) -> None:
        conn = None
        try:
            conn = await self._connect()
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._fail_until = time.monotonic() + EDGE_POOL_CONNECT_COOLDOWN_S
            log.debug("edge_tts 长连接预建失败（%s: %s）", type(exc).__name__, exc)
        finally:
            self._warming = max(0, self._warming - 1)
        if conn is None:
            return
        if self._closed or not conn.is_usable() or len(self._idle) >= self._idle_target:
            await self._close_safely(conn)
            return
        self._idle.append(conn)

    async def acquire(self):
        while self._idle:
            conn = self._idle.popleft()
            if conn.is_usable():
                self.warm()
                return conn
            self._bg_close(conn)
        conn = await self._connect()
        self.warm()
        return conn

    def release(self, conn) -> None:
        if self._closed or not conn.is_usable() or len(self._idle) >= self._idle_target:
            self._bg_close(conn)
        else:
            self._idle.append(conn)
        self.warm()

    def discard(self, conn) -> None:
        self._bg_close(conn)
        self.warm()

    async def synthesize(self, text: str):
        conn = await self.acquire()
        completed = False
        try:
            async for data in conn.synthesize(text):
                yield data
            completed = True
        finally:
            if completed:
                self.release(conn)
            else:
                self.discard(conn)

    async def aclose(self) -> None:
        self._closed = True
        tasks = list(self._bg)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self._bg.clear()
        while self._idle:
            await self._close_safely(self._idle.popleft())


_EDGE_POOLS: "weakref.WeakKeyDictionary[object, dict[str, _EdgePool]]" = weakref.WeakKeyDictionary()


def _edge_pool_for(voice: str) -> _EdgePool:
    loop = asyncio.get_running_loop()
    by_voice = _EDGE_POOLS.get(loop)
    if by_voice is None:
        by_voice = {}
        _EDGE_POOLS[loop] = by_voice
    pool = by_voice.get(voice)
    if pool is None or pool._closed:
        pool = _EdgePool(connect=lambda: _connect_edge_conn(voice))
        by_voice[voice] = pool
    return pool


async def _get_edge_pool(voice: str) -> _EdgePool:
    return _edge_pool_for(voice)


def _tts_warmup_enabled() -> bool:
    return os.environ.get("HERMES_PERSON_TTS_WARMUP", "1").strip().lower() not in ("0", "false", "no", "off")


def warm_edge_pool(voice: Optional[str] = None) -> int:
    """P4.5：在当前事件循环后台预热 Edge TTS 长连接（不阻塞）；返回本次安排的新建连接数。"""
    if not _tts_warmup_enabled():
        return 0
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return 0
    try:
        voice = voice or get_settings().tts_voice
        return _edge_pool_for(voice).warm(stale_after_s=EDGE_POOL_STALE_S)
    except Exception as exc:  # noqa: BLE001
        log.debug("edge_tts 长连接预热跳过（%s: %s）", type(exc).__name__, exc)
        return 0


async def close_edge_pools() -> None:
    """关闭当前事件循环上所有 Edge 连接池（服务退出/测试收尾）。"""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    by_voice = _EDGE_POOLS.pop(loop, None) or {}
    for pool in by_voice.values():
        with contextlib.suppress(Exception):
            await pool.aclose()


async def _iter_edge_audio(text: str, voice: str):
    """P4.5：流式合成主入口——优先复用进程内 Edge 长连接池（热连接首块约 0.2~0.3s）。

    - 文本超过 EDGE_POOL_MAX_TEXT_BYTES 或池在首块前失败：回退 `_iter_edge_library_audio`（edge_tts 库）；
    - 池已经产出过音频后失败：不回退库重跑（避免重复音频），异常原样抛出交上层；
    - 测试/上层通过 monkeypatch 本函数替换流式合成入口。
    """
    if len(text.encode("utf-8")) <= EDGE_POOL_MAX_TEXT_BYTES:
        got = False
        try:
            pool = await _get_edge_pool(voice)
            async for data in pool.synthesize(text):
                if not data:
                    continue
                got = True
                yield data
            return
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if got:
                raise
            log.warning("edge_tts 长连接池失败（%s: %s），回退 edge_tts 库", type(exc).__name__, exc)
    async for data in _iter_edge_library_audio(text, voice):
        if data:
            yield data


EDGE_FIRST_CHUNK_TIMEOUT_S = 3.0      # P4.4：单次 edge 流式首块超时（秒），避免卡死干等
EDGE_RETRY_ATTEMPTS = 2               # P4.4：首块前的瞬时失败（NoAudioReceived 等）先在进程内重试


async def _iter_edge_audio_retry(text: str, voice: str):
    """P4.4：`_iter_edge_audio` 的快速重试包装。

    - 单次尝试若在产出任何音频块之前失败（NoAudioReceived/网络错误/首块超过
      EDGE_FIRST_CHUNK_TIMEOUT_S），立刻新建 Communicate 重试，最多 EDGE_RETRY_ATTEMPTS 次；
      不先走慢速 CLI 降级（省掉一次 Python 进程启动 + 重新握手，实测 2~4s）；
    - 已经产出过音频块后失败：不重试（避免重复音频），异常原样抛出交上层收尾；
    - 全部尝试失败：抛出最后一次异常，由调用方继续降级 command 模板。
    """
    attempts = max(1, int(EDGE_RETRY_ATTEMPTS))
    last_exc: BaseException | None = None
    outer_sink = _BOUNDARY_SINK.get()
    for attempt in range(1, attempts + 1):
        got = False
        attempt_words: list[dict] = []
        sink_token = _BOUNDARY_SINK.set(attempt_words)
        gen = None
        try:
            gen = _iter_edge_audio(text, voice)
            while True:
                if got:
                    data = await gen.__anext__()
                else:
                    try:
                        async with asyncio.timeout(EDGE_FIRST_CHUNK_TIMEOUT_S):
                            data = await gen.__anext__()
                    except StopAsyncIteration:
                        break
                if not data:
                    continue
                got = True
                yield data
        except asyncio.CancelledError:
            raise
        except StopAsyncIteration:
            pass
        except Exception as exc:  # noqa: BLE001
            last_exc = exc
            if got:
                raise
        finally:
            if gen is not None:
                try:
                    await gen.aclose()
                except (Exception, asyncio.CancelledError):
                    pass
            _BOUNDARY_SINK.reset(sink_token)
        if got:
            if outer_sink is not None and attempt_words:
                outer_sink.extend(attempt_words)
            return
        if last_exc is None:
            last_exc = RuntimeError("TTS 产物为空")
        if attempt < attempts:
            log.warning("edge_tts 流式第 %d/%d 次失败（%s: %s），立即重试",
                        attempt, attempts, type(last_exc).__name__, last_exc)
            await asyncio.sleep(0.02)
    assert last_exc is not None
    raise last_exc


async def _synth_edge(text: str, voice: str, out_path: Path) -> None:
    with open(out_path, "wb") as f:
        async for data in _iter_edge_library_audio(text, voice):
            f.write(data)


async def _synth_command(text: str, settings: Settings, out_path: Path, timeout: float | None = None) -> None:
    """降级通道：按 config.yaml 的 tts command 模板起子进程（{text_path} {output_path}）。"""
    template = settings.tts_command
    if not template:
        raise RuntimeError("无可用 TTS 通道（edge_tts 失败且未配置 command 模板）")
    if timeout is None:
        timeout = settings.tts_command_timeout or 30.0
    cmd_dir = _cache_dir(settings)
    cmd_dir.mkdir(parents=True, exist_ok=True)
    text_path = cmd_dir / f".{uuid.uuid4().hex}.txt"
    text_path.write_text(text, encoding="utf-8")
    try:
        argv = [tok.replace("{text_path}", str(text_path)).replace("{output_path}", str(out_path))
                for tok in shlex.split(template)]
        if not any("{output_path}" in tok for tok in shlex.split(template)):
            argv.append(str(out_path))
        proc = await asyncio.create_subprocess_exec(
            *argv, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE
        )
        try:
            _, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.communicate()
            raise RuntimeError(f"TTS command 超时（>{timeout}s）")
        if proc.returncode != 0:
            raise RuntimeError(f"TTS command 失败（rc={proc.returncode}）: {stderr.decode('utf-8', 'replace')[:300]}")
    finally:
        text_path.unlink(missing_ok=True)


async def synthesize(text: str, *, settings: Optional[Settings] = None) -> tuple[str, Path]:
    """合成一句文本，返回 (sha1, mp3 路径)。命中缓存直接返回；落盘用临时文件 + 原子改名。"""
    settings = settings or get_settings()
    key = cache_key(text)
    cache_dir = _cache_dir(settings)
    out_path = cache_dir / f"{key}.mp3"

    def _hit() -> bool:
        try:
            return out_path.is_file() and out_path.stat().st_size > 0
        except OSError:
            return False

    if _hit():
        return key, out_path

    async with _get_sem(2):
        if _hit():  # 等锁期间别的任务已经合成好了
            return key, out_path
        cache_dir.mkdir(parents=True, exist_ok=True)
        tmp_path = cache_dir / f".{key}.{uuid.uuid4().hex}.tmp.mp3"
        try:
            try:
                await _synth_edge(text, settings.tts_voice, tmp_path)
            except Exception as exc:  # noqa: BLE001 —— 任何 edge 失败都降级命令模板
                log.warning("edge_tts 失败（%s: %s），降级 command 模板", type(exc).__name__, exc)
                await _synth_command(text, settings, tmp_path)
            if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
                raise RuntimeError("TTS 产物为空")
            os.replace(tmp_path, out_path)
        finally:
            tmp_path.unlink(missing_ok=True)
    return key, out_path


# ---------------------------------------------------------------- P4.1 流式合成（边收边播）

def stream_url(text: str) -> str:
    """浏览器 <audio> 渐进播放的 URL（文本完全 URL 编码）。"""
    return "/api/tts/stream?text=" + quote(text, safe="")


class StreamJob:
    """一条文本的流式合成任务：chunks 在合成过程中持续增长，done 表示收尾（成功或失败）。

    等待用 asyncio.Event 唤醒（只在事件循环线程内同步改状态/置位，无锁）；调用方按 index
    增量取块，可边取边喂给 StreamingResponse / <audio>，缓存文件在整句完成后原子落盘。
    """

    def __init__(self, *, text: str, key: str, cache_dir: Path, out_path: Path, registry_key: tuple[int, str]):
        self.text = text
        self.key = key
        self.registry_key = registry_key
        self.cache_path = out_path
        self.tmp_path = cache_dir / f".{key}.{uuid.uuid4().hex}.tmp.stream.mp3"
        self.chunks: list[bytes] = []
        self.words: list[dict] = []
        self.done = False
        self.error: str | None = None
        self.task: asyncio.Task | None = None
        self._event = asyncio.Event()
        self._write_error: OSError | None = None

    def _append(self, data: bytes) -> None:
        self.chunks.append(data)
        try:
            with open(self.tmp_path, "ab") as f:
                f.write(data)
        except OSError as exc:
            if self._write_error is None:
                self._write_error = exc
        self._event.set()

    def notify(self) -> None:
        self._event.set()

    def set_done(self, error: str | None = None) -> None:
        self.done = True
        if error is not None and self.error is None:
            self.error = error
        self._event.set()

    async def _wait_change(self) -> None:
        self._event.clear()
        await self._event.wait()

    async def wait_first(self) -> bool:
        """等到首个音频块或任务结束；有块且无错返回 True。"""
        while not self.chunks and not self.done:
            await self._wait_change()
        return bool(self.chunks) and self.error is None

    async def wait_from(self, index: int) -> tuple[list[bytes], bool]:
        """等 index 之后有新块或任务结束；返回 (新增块, 是否已结束且取完)。"""
        while len(self.chunks) <= index and not self.done:
            await self._wait_change()
        new = list(self.chunks[index:])
        finished = self.done and index + len(new) >= len(self.chunks)
        return new, finished

    async def wait_done(self) -> None:
        while not self.done:
            await self._wait_change()


_STREAMS: dict[tuple[int, str], StreamJob] = {}


def _stream_release(job: StreamJob, error: str | None = None) -> None:
    """结束任务：失败/取消清临时文件；从注册表摘除（仅当仍是自己）；置 done 唤醒等待者。"""
    if error is not None:
        with contextlib.suppress(OSError):
            job.tmp_path.unlink(missing_ok=True)
    if _STREAMS.get(job.registry_key) is job:
        _STREAMS.pop(job.registry_key, None)
    job.set_done(error)


def _job_task_done(task: asyncio.Task, job: StreamJob) -> None:
    """任务被取消而未跑到 runner 收尾（如刚创建就被 cancel）时，补做清理，避免注册表卡死。"""
    if not job.done:
        _stream_release(job, "cancelled")


def _cached_file(out_path: Path) -> bool:
    try:
        return out_path.is_file() and out_path.stat().st_size > 0
    except OSError:
        return False


async def _run_stream_job(job: StreamJob, settings: Settings) -> None:
    cache_dir = job.tmp_path.parent
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
        async with _get_sem(2):
            if _cached_file(job.cache_path):
                data = job.cache_path.read_bytes()
                for i in range(0, len(data), 16384):
                    job._append(data[i: i + 16384])
                _stream_release(job)
                return
            got_audio = False
            try:
                with capture_word_boundaries(job.words):
                    async for data in _iter_edge_audio_retry(job.text, settings.tts_voice):
                        if not data:
                            continue
                        got_audio = True
                        job._append(data)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                if got_audio:
                    raise
                log.warning("edge_tts 流式失败（%s: %s），降级 command 模板", type(exc).__name__, exc)
                cmd_tmp = cache_dir / f".{job.key}.{uuid.uuid4().hex}.cmd.mp3"
                try:
                    await _synth_command(job.text, settings, cmd_tmp)
                    if not cmd_tmp.is_file() or cmd_tmp.stat().st_size == 0:
                        raise RuntimeError("TTS 产物为空")
                    raw = cmd_tmp.read_bytes()
                finally:
                    with contextlib.suppress(OSError):
                        cmd_tmp.unlink(missing_ok=True)
                for i in range(0, len(raw), 16384):
                    job._append(raw[i: i + 16384])
            if job._write_error is not None:
                raise job._write_error
            if not job.chunks:
                raise RuntimeError("TTS 产物为空")
            if not job.tmp_path.is_file() or job.tmp_path.stat().st_size == 0:
                raise RuntimeError("TTS 临时文件为空")
            os.replace(job.tmp_path, job.cache_path)
            save_cached_words(settings, job.key, job.words)
            _stream_release(job)
    except asyncio.CancelledError:
        _stream_release(job, "cancelled")
        raise
    except Exception as exc:  # noqa: BLE001
        log.warning("流式 TTS 失败（%s: %s）", type(exc).__name__, exc)
        _stream_release(job, f"{type(exc).__name__}: {exc}")


def start_stream(text: str, *, settings: Optional[Settings] = None) -> Optional[StreamJob]:
    """开始（或复用）一条文本的流式合成；命中缓存返回 None。"""
    settings = settings or get_settings()
    key = cache_key(text)
    cache_dir = _cache_dir(settings)
    out_path = cache_dir / f"{key}.mp3"
    if _cached_file(out_path):
        return None
    loop = asyncio.get_running_loop()
    registry_key = (id(loop), key)
    existing = _STREAMS.get(registry_key)
    if existing is not None and not existing.done:
        return existing
    job = StreamJob(text=text, key=key, cache_dir=cache_dir, out_path=out_path, registry_key=registry_key)
    _STREAMS[registry_key] = job
    job.task = loop.create_task(_run_stream_job(job, settings), name=f"hermes-person-tts-stream-{key[:8]}")
    job.task.add_done_callback(lambda t: _job_task_done(t, job))
    return job
