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
import hashlib
import logging
import os
import shlex
import time
import uuid
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import quote

from app.config import Settings, get_settings

log = logging.getLogger("hermes_person.tts")

SENTENCE_END = "。！？；…!?;\n"
CLOSERS = "”’」』）】》\"')"
SOFT_BREAK = "，,、：:"
MAX_SENTENCE_LEN = 40


# ---------------------------------------------------------------- 断句

def _cut_index(text: str) -> int:
    """第一句的结尾下标（exclusive）：终止符 + 紧随的终止符/收尾引号。没有完整句子返回 -1。"""
    for i, ch in enumerate(text):
        if ch in SENTENCE_END:
            j = i + 1
            while j < len(text) and (text[j] in SENTENCE_END or text[j] in CLOSERS):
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
    - P4.4 尾句静默提前切分：残尾没有终止符/软停顿（如「心情自然美美的~」），静默 ≥ tail_idle_s
      就把整个残余切出合成，不再干等 run.completed（Hermes gateway 自动语音会把 run.completed
      拖后 2~4s）；若软停顿 idle 条件也满足仍优先按原软停顿切法（保留后续整句语调）；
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


async def _iter_edge_audio(text: str, voice: str):
    """逐块产出 edge_tts 的音频 byte 块（测试可 monkeypatch 本函数）。"""
    import edge_tts  # 延迟导入：缺库/导入失败时走命令模板降级

    comm = edge_tts.Communicate(text, voice)
    async for chunk in comm.stream():
        if chunk.get("type") == "audio":
            data = chunk.get("data")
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
    for attempt in range(1, attempts + 1):
        got = False
        gen = _iter_edge_audio(text, voice)
        try:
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
            try:
                await gen.aclose()
            except (Exception, asyncio.CancelledError):
                pass
        if got:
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
        async for data in _iter_edge_audio(text, voice):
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
