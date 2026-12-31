"""按句 TTS：断句（split_sentences / SentenceStream）+ 合成缓存（synthesize）。

D5：主通道 edge_tts 库直连流式（zh-CN-XiaoxuanNeural），失败降级到 config.yaml 里的
tts command 模板（{text_path} {output_path}）。产物落 app/cache/tts/<sha1(text)>.mp3，
原子改名，并发上限 2。
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import shlex
import time
import uuid
from pathlib import Path
from typing import Callable, Optional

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


class IncrementalSplitter:
    """P2.2 增量切句器（SentenceStream 的超集，供 _RunTTS 流式使用）：

    - feed(delta)：遇终止符立即吐句（与 split_sentences 一次性切分结果一致）；
    - tick(now=...)：缓冲中最后一个软停顿符（，,、：:）及之前的部分 ≥ min_len 字，且距上次 delta
      ≥ idle_s 没有新内容 → 在该软停顿符处先切一刀提前合成（减少首声延迟）；
    - flush()：流终吐残尾；
    - idle_remaining()：距离下一次可空闲切句还要等多少秒（无候选时 None），供后台定时器用。
    """

    def __init__(self, *, idle_s: float = IDLE_FLUSH_S, min_len: int = IDLE_MIN_LEN,
                 clock: Callable[[], float] = time.monotonic) -> None:
        self.idle_s = idle_s
        self.min_len = min_len
        self._clock = clock
        self._buf = ""
        self._last_delta = clock()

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
            out.extend(s for s in _split_long(piece) if s.strip())
        return out

    def _soft_cut(self) -> int:
        """缓冲中最后一个软停顿符的下标；没有返回 -1。"""
        return max(self._buf.rfind(ch) for ch in SOFT_BREAK)

    def idle_remaining(self) -> Optional[float]:
        if not self._buf:
            return None
        idx = self._soft_cut()
        if idx < 0 or idx + 1 < self.min_len:
            return None
        return max(0.0, self._last_delta + self.idle_s - self._clock())

    def tick(self, now: Optional[float] = None) -> list[str]:
        if not self._buf:
            return []
        now = self._clock() if now is None else now
        if now - self._last_delta + 1e-9 < self.idle_s:
            return []
        idx = self._soft_cut()
        if idx < 0 or idx + 1 < self.min_len:
            return []
        prefix, rest = self._buf[: idx + 1], self._buf[idx + 1:]
        self._buf = rest
        return [s for s in _split_long(prefix) if s.strip()]

    def flush(self) -> list[str]:
        rest, self._buf = self._buf, ""
        if not rest:
            return []
        return [s for s in _split_long(rest) if s.strip()]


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


async def _synth_edge(text: str, voice: str, out_path: Path) -> None:
    import edge_tts  # 延迟导入：缺库/导入失败时走命令模板降级

    comm = edge_tts.Communicate(text, voice)
    with open(out_path, "wb") as f:
        async for chunk in comm.stream():
            if chunk.get("type") == "audio":
                data = chunk.get("data")
                if data:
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
