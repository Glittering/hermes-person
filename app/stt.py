"""本地 STT（P2.1 / P6.13）：浏览器录音字节 → 临时文件 → 项目内直连 faster-whisper small → opencc t2s 归一。

- P6.13：用户反馈口语识别一堆错别字、语义都错。实测 Hermes 全局默认 faster-whisper `base`
  6 条口语样本 CER 19.8%，其中「晚饭都没赶上→改善」「瞅瞅→丑丑」「网又断了→网友断了」
  「周末→周末…快递给去了」等改写语义。项目改为自己直连 faster-whisper `small`（仍复用
  Hermes venv 已装的 faster-whisper，不改 ~/.hermes/config.yaml，不影响 Hermes 其他通道），
  同 6 条样本 CER 降到 3.0%（opencc 后）。
- 模型按需在进程内缓存；启动预热（warm_up）触发加载。`small` 未缓存/加载失败时回退 `base`
  并只警告一次，回退结果也缓存，避免每次语音都重试缺失模型。
- 模型加载先 `local_files_only=True`：未缓存立即失败回退，绝不在语音链路里联网下载卡住；
  需要 small 时按 README 用 HF 镜像预先下载。
- 同步阻塞实现；server 用 asyncio.to_thread 调，避免卡住 WS 循环。
"""
from __future__ import annotations

import contextlib
import io
import logging
import os
import sys
import tempfile
import threading
import time
import wave
from pathlib import Path
from typing import Any, Optional

from app import tinyasr_stt
from app.config import DEFAULT_STT_BEAM_SIZE, DEFAULT_STT_ENGINE, DEFAULT_STT_MODEL, Settings, get_settings

log = logging.getLogger("hermes_person.stt")

FALLBACK_STT_MODEL = "base"
_BEAM_SIZE = DEFAULT_STT_BEAM_SIZE

_NO_SPEECH_THRESHOLD = 0.6
_LOGPROB_THRESHOLD = -1.0
_VAD_MIN_SILENCE_MS = 500


class STTError(RuntimeError):
    """转写失败（音频不合法 / 模型不可用 / 识别返回失败 / 空数据）。"""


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


# ---------------------------------------------------------------- 模型加载（P6.13）

_MODEL_LOCK = threading.Lock()
_MODEL_CACHE: dict[str, tuple[Any, str]] = {}


def reset_model_cache() -> None:
    """测试/诊断用：清空进程内 faster-whisper 与 TinyASR 模型缓存。"""
    with _MODEL_LOCK:
        _MODEL_CACHE.clear()
    tinyasr_stt.reset_cache()


def _thread_count(settings: Settings) -> int:
    configured = int(settings.stt_cpu_threads or 0)
    if configured > 0:
        return configured
    return max(1, min(8, os.cpu_count() or 4))


def _create_whisper_model(model_name: str, *, cpu_threads: int = 0):
    """只从本机 HuggingFace 缓存加载 faster-whisper（离线优先，避免语音链路联网卡住）。"""
    from faster_whisper import WhisperModel  # type: ignore

    return WhisperModel(
        model_name,
        device="cpu",
        compute_type="int8",
        cpu_threads=cpu_threads or max(1, min(8, os.cpu_count() or 4)),
        local_files_only=True,
    )


def _get_model(settings: Settings) -> tuple[Any, str]:
    """按 settings.stt_model 取缓存模型；不可用时回退 base，并缓存回退结果。"""
    requested = (settings.stt_model or DEFAULT_STT_MODEL).strip() or DEFAULT_STT_MODEL
    threads = _thread_count(settings)
    key = f"{requested}:{threads}"
    with _MODEL_LOCK:
        cached = _MODEL_CACHE.get(key)
        if cached is not None:
            return cached

        candidates = [requested]
        if requested != FALLBACK_STT_MODEL:
            candidates.append(FALLBACK_STT_MODEL)
        last_exc: Optional[BaseException] = None
        for idx, name in enumerate(candidates):
            try:
                model = _create_whisper_model(name, cpu_threads=threads)
            except Exception as exc:  # noqa: BLE001 —— 缺失缓存/加载失败都走回退
                last_exc = exc
                if idx + 1 < len(candidates):
                    log.warning(
                        "STT 模型 %s 不可用，回退 %s: %s（口语识别准确率会下降；可按 README 用 HF 镜像预下载 %s）",
                        name, candidates[idx + 1], exc, name,
                    )
                else:
                    log.warning("STT 模型 %s 也不可用: %s", name, exc)
                continue
            _MODEL_CACHE[key] = (model, name)
            if name != requested:
                log.warning("STT 实际使用回退模型 %s（请求 %s，cpu_threads=%d）", name, requested, threads)
            else:
                log.info("STT 模型已加载: %s（cpu_threads=%d, compute=int8, language=%s）",
                         name, threads, settings.stt_language or "zh")
            return model, name

        raise STTError(f"STT 模型不可用: {', '.join(candidates)} ({type(last_exc).__name__}: {last_exc})")


def _join_segments(segments: Any) -> str:
    """拼接可信片段：丢弃「高 no_speech 且低 logprob」的静音幻听段（AND 门，与 faster-whisper 一致）。"""
    parts: list[str] = []
    for seg in segments:
        try:
            if float(getattr(seg, "no_speech_prob", 0.0)) > _NO_SPEECH_THRESHOLD and \
                    float(getattr(seg, "avg_logprob", 0.0)) < _LOGPROB_THRESHOLD:
                continue
        except (TypeError, ValueError):
            pass
        text = (getattr(seg, "text", None) or "").strip()
        if text:
            parts.append(text)
    return " ".join(parts).strip()


def _transcribe_whisper_file(path: str | Path, settings: Settings) -> str:
    """对磁盘音频文件跑项目 faster-whisper，返回 opencc 规范化后的文本（可能为空串）。"""
    model, model_name = _get_model(settings)
    language = (settings.stt_language or "zh").strip() or "zh"
    beam = max(1, int(settings.stt_beam_size or _BEAM_SIZE))
    t0 = time.monotonic()
    try:
        segments, info = model.transcribe(
            str(path),
            language=language,
            beam_size=beam,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": _VAD_MIN_SILENCE_MS},
            condition_on_previous_text=False,
            no_speech_threshold=_NO_SPEECH_THRESHOLD,
            log_prob_threshold=_LOGPROB_THRESHOLD,
        )
        # faster-whisper 的 transcribe() 是惰性的，解码在迭代 segments 时才发生。
        segments = list(segments)
    except STTError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise STTError(f"STT 识别失败: {exc}") from exc

    raw = _join_segments(segments)
    elapsed = (time.monotonic() - t0) * 1000
    log.debug("STT %s lang=%s beam=%d %.0fms audio=%.1fs chars=%d",
              model_name, language, beam, elapsed, float(getattr(info, "duration", 0.0) or 0.0), len(raw))
    if not raw:
        return ""
    return _opencc().convert(raw).strip()


def _transcribe_tinyasr_file(path: str | Path, settings: Settings) -> Optional[str]:
    """尝试用 TinyASR；成功返回转写文本（空串表示静音无文本），失败返回 None 以便回退 whisper。"""
    available = tinyasr_stt.is_available(settings)
    engine = (settings.stt_engine or DEFAULT_STT_ENGINE).strip().lower() or DEFAULT_STT_ENGINE
    if not available:
        if engine == "tinyasr":
            log.warning(
                "TinyASR 未安装或模型不完整（%s），回退 faster-whisper；可运行 scripts/install_tinyasr.sh 安装",
                settings.stt_tinyasr_dir,
            )
        return None
    t0 = time.monotonic()
    try:
        raw = tinyasr_stt.transcribe_file(path, settings=settings)
    except Exception as exc:  # noqa: BLE001
        log.warning("TinyASR 转写失败，回退 faster-whisper: %s: %s", type(exc).__name__, exc)
        return None
    raw = raw or ""
    log.debug("STT tinyasr %.0fms chars=%d", (time.monotonic() - t0) * 1000, len(raw))
    if not raw:
        return ""
    return _opencc().convert(raw).strip()


def transcribe_file(path: str | Path, *, settings: Optional[Settings] = None) -> str:
    """磁盘音频 → 项目 STT（默认 faster-whisper small；tinyasr/auto 可用时优先 TinyASR，失败回退）。"""
    settings = settings or get_settings()
    engine = (settings.stt_engine or DEFAULT_STT_ENGINE).strip().lower() or DEFAULT_STT_ENGINE
    if engine in ("tinyasr", "auto"):
        result = _transcribe_tinyasr_file(path, settings)
        if result is not None:
            return result
    return _transcribe_whisper_file(path, settings)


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
    """服务启动预热：0.3s 静音 WAV 走一遍 transcribe_bytes 全链路，触发当前 STT 引擎模型加载。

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
