"""可选本地 STT（P6.15）：TinyASR v10 INT4 Zipformer 中文包 + ctypes 封装。

- 仅在 `HERMES_PERSON_STT_ENGINE=tinyasr|auto` 时由 app.stt 调用；默认引擎仍是 faster-whisper small。
- 运行时目录（默认 app/cache/tinyasr，可用 HERMES_PERSON_TINYASR_DIR 覆盖）需包含：
  - 平台动态库：macOS `libtinyasr.dylib` / Linux `libtinyasr.so`（由 scripts/install_tinyasr.sh 构建）
  - `zh.tzf`（解压后的中文包，支持 zh-Hans/zh-Hant）
  - `silero_vad.onnx`（Silero VAD）
  - 可选 `tinypar.tpar`（分段/段落模型，缺失时自动跳过）
- 音频解码复用 faster-whisper 已带的 `decode_audio`（PyAV）：mp3/webm/opus/wav → 16k 单声道 float32。
- 模型按目录+线程数在进程内缓存；文件 API 整段识别（beam 4，4 线程）；说明见 D37/P6.14 基准。
- 所有 ctypes 函数显式声明 argtypes/restype（尤其 free 系列），避免 64 位指针截断崩溃。
"""
from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
from pathlib import Path
from typing import Any, Optional

from app.config import DEFAULT_TINYASR_BEAM, Settings, get_settings

log = logging.getLogger("hermes_person.tinyasr")

_LANG = "zh-Hans"
_DEFAULT_THREADS = 4
_ERR_BUF = 512

_LOCK = threading.RLock()
_MODEL_CACHE: dict[str, "_LoadedModel"] = {}


class TinyASRError(RuntimeError):
    """TinyASR 动态库/模型缺失、加载失败、解码或推理失败。"""


class _LoadedModel:
    __slots__ = ("lib", "model", "label")

    def __init__(self, lib: Any, model: Any, label: str):
        self.lib = lib
        self.model = model
        self.label = label


def library_filename(platform: Optional[str] = None) -> str:
    """按平台返回 TinyASR 动态库文件名；暂不支持 Windows。"""
    p = (platform or sys.platform).lower()
    if p.startswith("darwin"):
        return "libtinyasr.dylib"
    if p.startswith("linux"):
        return "libtinyasr.so"
    raise TinyASRError(f"TinyASR 暂不支持当前平台: {platform or sys.platform}")


def _tinyasr_dir(settings: Settings) -> Path:
    return Path(settings.stt_tinyasr_dir).expanduser()


def _paths(settings: Settings) -> dict[str, Path]:
    d = _tinyasr_dir(settings)
    return {
        "dir": d,
        "lib": d / library_filename(),
        "asr": d / "zh.tzf",
        "vad": d / "silero_vad.onnx",
        "para": d / "tinypar.tpar",
    }


def is_available(settings: Settings) -> bool:
    """目录里动态库、中文模型和 VAD 都存在才认为 TinyASR 可用（tinypar 可选）。"""
    try:
        paths = _paths(settings)
    except TinyASRError:
        return False
    return all(paths[k].is_file() for k in ("lib", "asr", "vad"))


def join_words(words: Any) -> str:
    """按 TinyASR 词对象规则拼接：join=true 直接拼接，否则词前补一个空格（空词忽略）。"""
    out = ""
    if not isinstance(words, list):
        return ""
    for w in words:
        if not isinstance(w, dict):
            continue
        text = w.get("text")
        if not isinstance(text, str) or not text:
            continue
        if w.get("join"):
            out += text
        else:
            if out and not out.endswith((" ", "\n")):
                out += " "
            out += text
    return out.strip()


def _declare_lib(lib: Any) -> Any:
    """为所有用到的 C API 显式绑定签名（64 位指针与 c_char_p 返回值必须设置）。"""
    c = ctypes
    lib.tinyasr_version.argtypes = []
    lib.tinyasr_version.restype = c.c_uint32
    lib.tinyasr_load_file.argtypes = [c.c_char_p, c.c_char_p, c.c_char_p, c.c_size_t]
    lib.tinyasr_load_file.restype = c.c_void_p
    lib.tinyasr_set_para_file.argtypes = [c.c_void_p, c.c_char_p, c.c_char_p, c.c_size_t]
    lib.tinyasr_set_para_file.restype = c.c_int
    lib.tinyasr_set_threads.argtypes = [c.c_void_p, c.c_uint32]
    lib.tinyasr_set_threads.restype = None
    lib.tinyasr_free.argtypes = [c.c_void_p]
    lib.tinyasr_free.restype = None
    lib.tinyasr_file_new.argtypes = [c.c_void_p, c.c_char_p, c.c_uint32, c.c_char_p, c.c_size_t]
    lib.tinyasr_file_new.restype = c.c_void_p
    lib.tinyasr_file_push.argtypes = [c.c_void_p, c.POINTER(c.c_float), c.c_size_t]
    lib.tinyasr_file_push.restype = None
    lib.tinyasr_file_finish.argtypes = [c.c_void_p]
    lib.tinyasr_file_finish.restype = None
    lib.tinyasr_file_next.argtypes = [c.c_void_p]
    lib.tinyasr_file_next.restype = c.c_char_p
    lib.tinyasr_file_free.argtypes = [c.c_void_p]
    lib.tinyasr_file_free.restype = None
    return lib


def _create_library(lib_path: Path) -> Any:
    try:
        lib = ctypes.CDLL(str(lib_path))
    except OSError as exc:
        raise TinyASRError(f"TinyASR 动态库加载失败 {lib_path}: {exc}") from exc
    return _declare_lib(lib)


def _err_text(err: Any) -> str:
    try:
        raw = err.value
        return (raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)).strip()
    except Exception:  # noqa: BLE001
        return ""


def _tinyasr_threads(settings: Settings) -> int:
    configured = int(settings.stt_cpu_threads or 0)
    return configured if configured > 0 else _DEFAULT_THREADS


def _tinyasr_beam(settings: Settings) -> int:
    try:
        return max(1, int(settings.stt_tinyasr_beam or DEFAULT_TINYASR_BEAM))
    except (TypeError, ValueError):
        return DEFAULT_TINYASR_BEAM


def _get_model_locked(settings: Settings) -> _LoadedModel:
    paths = _paths(settings)
    if not is_available(settings):
        missing = [str(paths[k]) for k in ("lib", "asr", "vad") if not paths[k].is_file()]
        raise TinyASRError(f"TinyASR 文件不完整，缺少: {', '.join(missing)}（运行 scripts/install_tinyasr.sh 安装）")
    threads = _tinyasr_threads(settings)
    key = f"{paths['dir']}:{threads}"
    cached = _MODEL_CACHE.get(key)
    if cached is not None:
        return cached

    lib = _create_library(paths["lib"])
    err = ctypes.create_string_buffer(_ERR_BUF)
    model = lib.tinyasr_load_file(
        os.fsencode(str(paths["asr"])), os.fsencode(str(paths["vad"])), err, _ERR_BUF
    )
    if not model:
        raise TinyASRError(f"TinyASR 模型加载失败: {_err_text(err) or '未知错误'}")
    lib.tinyasr_set_threads(model, threads)
    if paths["para"].is_file():
        err2 = ctypes.create_string_buffer(_ERR_BUF)
        if lib.tinyasr_set_para_file(model, os.fsencode(str(paths["para"])), err2, _ERR_BUF) != 1:
            log.warning("TinyASR 分段模型加载失败（继续无分段）: %s", _err_text(err2) or "未知错误")
    version = 0
    try:
        version = int(lib.tinyasr_version())
    except Exception:  # noqa: BLE001
        pass
    holder = _LoadedModel(lib, model, f"tinyasr-v{version}")
    _MODEL_CACHE[key] = holder
    log.info(
        "TinyASR 模型已加载: %s（api=v%s, lang=%s, beam=%d, threads=%d, para=%s）",
        paths["dir"], version, _LANG, _tinyasr_beam(settings), threads, paths["para"].is_file(),
    )
    return holder


def reset_cache() -> None:
    """测试/诊断用：释放并清空已加载 TinyASR 模型。"""
    with _LOCK:
        for holder in _MODEL_CACHE.values():
            try:
                holder.lib.tinyasr_free(holder.model)
            except Exception:  # noqa: BLE001
                pass
        _MODEL_CACHE.clear()


def _decode_audio(path: str) -> Any:
    """复用 faster-whisper 的 PyAV 解码：任意受支持音频 → 16k 单声道 float32 numpy 数组。"""
    from faster_whisper.audio import decode_audio  # type: ignore

    return decode_audio(str(path), sampling_rate=16000)


def _collect_next(lib: Any, handle: Any, out: list[Any]) -> None:
    while True:
        raw = lib.tinyasr_file_next(handle)
        if not raw:
            break
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        try:
            items = json.loads(raw)
        except Exception as exc:  # noqa: BLE001
            raise TinyASRError(f"TinyASR 返回了无法解析的 JSON: {exc}") from exc
        if isinstance(items, list):
            out.extend(items)


def _transcribe_pcm(pcm: Any, *, settings: Optional[Settings] = None) -> str:
    """把 16k 单声道 float32 PCM 喂给 TinyASR file API，返回原始文本（未 opencc）。"""
    settings = settings or get_settings()
    if pcm is None or len(pcm) == 0:
        return ""
    import numpy as np  # faster-whisper 依赖已带 numpy

    arr = np.ascontiguousarray(pcm, dtype=np.float32).reshape(-1)
    if arr.size == 0:
        return ""

    with _LOCK:
        holder = _get_model_locked(settings)
        lib = holder.lib
        beam = _tinyasr_beam(settings)
        err = ctypes.create_string_buffer(_ERR_BUF)
        handle = lib.tinyasr_file_new(holder.model, _LANG.encode("utf-8"), beam, err, _ERR_BUF)
        if not handle:
            raise TinyASRError(f"TinyASR 识别会话创建失败: {_err_text(err) or '未知错误'}")
        words: list[Any] = []
        try:
            ptr = arr.ctypes.data_as(ctypes.POINTER(ctypes.c_float))
            lib.tinyasr_file_push(handle, ptr, int(arr.size))
            _collect_next(lib, handle, words)
            lib.tinyasr_file_finish(handle)
            _collect_next(lib, handle, words)
        except TinyASRError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise TinyASRError(f"TinyASR 识别失败: {exc}") from exc
        finally:
            lib.tinyasr_file_free(handle)
    return join_words(words)


def transcribe_file(path: str | Path, *, settings: Optional[Settings] = None) -> str:
    """磁盘音频文件 → 解码为 PCM → TinyASR 整段识别；返回原始文本（可为空串，未 opencc）。"""
    settings = settings or get_settings()
    try:
        pcm = _decode_audio(str(path))
    except Exception as exc:  # noqa: BLE001
        raise TinyASRError(f"音频解码失败: {exc}") from exc
    if pcm is None or len(pcm) == 0:
        return ""
    return _transcribe_pcm(pcm, settings=settings)
