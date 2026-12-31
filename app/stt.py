"""本地 STT（P2.1）：浏览器录音字节 → 临时文件 → Hermes transcribe_audio → opencc t2s 归一。

- 复用 Hermes 安装的 speech.transcription（D2）：sys.path 注入 <HERMES_HOME>/hermes-agent。
- D6：faster-whisper base 中文会混繁体 → 结果用 vendored opencc（app/vendor/opencc）做 t2s。
- 同步阻塞实现；server 用 asyncio.to_thread 调，避免卡住 WS 循环。
"""
from __future__ import annotations

import contextlib
import io
import logging
import os
import sys
import tempfile
import wave
from pathlib import Path
from typing import Optional

from app.config import Settings, get_settings

log = logging.getLogger("hermes_person.stt")


class STTError(RuntimeError):
    """转写失败（音频不合法 / Hermes transcribe 返回失败 / 空数据）。"""


_MIME_SUFFIX = {
    "audio/webm": ".webm",
    "video/webm": ".webm",
    "audio/mp4": ".mp4",
    "audio/m4a": ".m4a",
    "audio/x-m4a": ".m4a",
    "audio/ogg": ".ogg",
    "audio/opus": ".opus",
    "audio/wav": ".wav",
    "audio/x-wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
}


def suffix_for_mime(mime: Optional[str]) -> str:
    """audio/webm;codecs=opus → .webm；未知/空 → .webm（MediaRecorder 默认容器）。"""
    base = (mime or "").split(";")[0].strip().lower()
    return _MIME_SUFFIX.get(base, ".webm")


_cc = None


def _opencc():
    global _cc
    if _cc is None:
        vendor = Path(__file__).resolve().parent / "vendor"
        if str(vendor) not in sys.path:
            sys.path.insert(0, str(vendor))
        from opencc import OpenCC  # type: ignore

        _cc = OpenCC("t2s")
    return _cc


def _import_transcribe_audio(settings: Settings):
    """注入 Hermes 源码路径并返回 transcribe_audio（测试可 monkeypatch 本函数）。"""
    home = Path(settings.hermes_home).expanduser()
    agent = home / "hermes-agent"
    if agent.is_dir() and str(agent) not in sys.path:
        sys.path.insert(0, str(agent))
    os.environ.setdefault("HERMES_HOME", str(home))
    from speech.transcription.transcriber import transcribe_audio  # type: ignore

    return transcribe_audio


def transcribe_file(path: str | Path, *, settings: Optional[Settings] = None) -> str:
    """对磁盘音频文件跑 Hermes STT，返回 opencc 规范化后的文本（可能为空串）。"""
    settings = settings or get_settings()
    transcribe_audio = _import_transcribe_audio(settings)
    result = transcribe_audio(str(path), source="hermes-person")
    if not isinstance(result, dict) or not result.get("success"):
        err = result.get("error") if isinstance(result, dict) else None
        raise STTError(str(err or "STT 识别失败"))
    raw = (result.get("transcript") or "").strip()
    if not raw:
        return ""
    return _opencc().convert(raw).strip()


def _silent_wav(seconds: float = 0.3, sample_rate: int = 16000) -> bytes:
    """标准 16k 单声道 16bit PCM 静音 WAV（预热用）。"""
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sample_rate)
        w.writeframes(b"\x00\x00" * int(sample_rate * seconds))
    return buf.getvalue()


def warm_up(*, settings: Optional[Settings] = None) -> bool:
    """服务启动预热：0.3s 静音 WAV 走一遍 transcribe_bytes 全链路，触发本地 faster-whisper 模型加载（一次性 ~1.5–2.5s）。

    失败只记 warning 并返回 False，不阻塞/不影响服务（首次语音识别时再冷加载）。
    """
    try:
        settings = settings or get_settings()
        transcribe_bytes(_silent_wav(), "audio/wav", settings=settings)
        return True
    except Exception:
        log.warning("STT warm-up failed; first voice press will cold-load the model", exc_info=True)
        return False


def transcribe_bytes(data: bytes, mime: Optional[str] = None, *, settings: Optional[Settings] = None) -> str:
    """录音字节 → 临时音频文件（后缀按 mime）→ transcribe_file，用完即删。"""
    if not data:
        raise STTError("录音数据为空")
    suffix = suffix_for_mime(mime)
    fd, tmp = tempfile.mkstemp(prefix="hermes-person-voice-", suffix=suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        return transcribe_file(tmp, settings=settings)
    finally:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
