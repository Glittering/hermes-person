"""P6.15 可选 TinyASR 引擎：配置、可用性、ctypes 封装与 faster-whisper 自动回退契约。"""
import asyncio
import dataclasses
import logging
import re
import time
from difflib import SequenceMatcher
from types import SimpleNamespace

import numpy as np
import pytest

import app.stt as stt_mod
import app.tinyasr_stt as tiny_mod
from app.config import DEFAULT_STT_ENGINE, DEFAULT_TINYASR_BEAM, load_settings
from app.stt import transcribe_bytes, transcribe_file

LIVE_TINY_TEXT = "你帮我瞅瞅呗，我这个微信语音怎么半天发不出去啊，是不是网又断了？"


def _clean(s: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s or "")


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, _clean(a), _clean(b)).ratio()


class _FakeWhisperModel:
    def __init__(self, text="旧引擎结果"):
        self.text = text
        self.calls = []

    def transcribe(self, path, **kwargs):
        self.calls.append((path, kwargs))

        class _Seg:
            no_speech_prob = 0.0
            avg_logprob = -0.1
            text = self.text

        return [_Seg()], SimpleNamespace(language="zh", duration=1.0)


_ENV_KEYS = (
    "HERMES_PERSON_STT_ENGINE",
    "HERMES_PERSON_TINYASR_DIR",
    "HERMES_PERSON_TINYASR_BEAM",
    "HERMES_PERSON_STT_MODEL",
    "HERMES_PERSON_STT_BEAM",
    "HERMES_PERSON_STT_THREADS",
)


def _settings(tmp_path, monkeypatch, **env):
    for k in _ENV_KEYS:
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    return load_settings(tmp_path)


def _fake_whisper(monkeypatch, text="旧引擎结果"):
    fake = _FakeWhisperModel(text)
    monkeypatch.setattr(stt_mod, "_create_whisper_model", lambda *a, **k: fake)
    stt_mod.reset_model_cache()
    return fake


@pytest.fixture(autouse=True)
def _clear_engine_caches():
    stt_mod.reset_model_cache()
    yield
    stt_mod.reset_model_cache()


def test_settings_stt_engine_defaults_and_overrides(tmp_path, monkeypatch):
    assert DEFAULT_STT_ENGINE == "faster_whisper"
    s = _settings(tmp_path, monkeypatch)
    assert s.stt_engine == "faster_whisper"
    assert s.stt_tinyasr_dir.name == "tinyasr"
    assert s.stt_tinyasr_beam == DEFAULT_TINYASR_BEAM == 4

    s2 = _settings(
        tmp_path, monkeypatch,
        HERMES_PERSON_STT_ENGINE="TINYASR",
        HERMES_PERSON_TINYASR_DIR=str(tmp_path / "ta"),
        HERMES_PERSON_TINYASR_BEAM="2",
    )
    assert s2.stt_engine == "tinyasr"
    assert s2.stt_tinyasr_dir == tmp_path / "ta"
    assert s2.stt_tinyasr_beam == 2

    s3 = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="auto")
    assert s3.stt_engine == "auto"
    s4 = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="faster-whisper")
    assert s4.stt_engine == "faster_whisper"

    s5 = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="bogus", HERMES_PERSON_TINYASR_BEAM="0")
    assert s5.stt_engine == "faster_whisper"
    assert s5.stt_tinyasr_beam == 4


def test_library_filename_by_platform():
    assert tiny_mod.library_filename("darwin") == "libtinyasr.dylib"
    assert tiny_mod.library_filename("linux") == "libtinyasr.so"
    with pytest.raises(tiny_mod.TinyASRError):
        tiny_mod.library_filename("win32")


def test_is_available_requires_lib_asr_and_vad(tmp_path, monkeypatch):
    settings = _settings(tmp_path, monkeypatch, HERMES_PERSON_TINYASR_DIR=str(tmp_path / "ta"))
    d = tmp_path / "ta"
    d.mkdir()
    assert tiny_mod.is_available(settings) is False
    (d / tiny_mod.library_filename()).write_bytes(b"x")
    (d / "zh.tzf").write_bytes(b"x")
    assert tiny_mod.is_available(settings) is False
    (d / "silero_vad.onnx").write_bytes(b"x")
    assert tiny_mod.is_available(settings) is True


def test_join_words_respects_join_flag_and_empty_tokens():
    words = [
        {"text": "你好"},
        {"text": "，", "join": True},
        {"text": "世界", "join": True},
        {"text": ""},
        {"text": "Hello"},
        {"text": "world"},
        {"text": "\n", "join": True},
        {"text": "下一句", "join": True},
    ]
    assert tiny_mod.join_words(words) == "你好，世界 Hello world\n下一句"


def test_tinyasr_transcribe_file_decodes_audio_and_passes_settings(tmp_path, monkeypatch):
    arr = np.array([0.1, -0.2, 0.3], dtype=np.float32)
    seen = {}

    monkeypatch.setattr(tiny_mod, "_decode_audio", lambda path: arr)

    def fake_pcm(pcm, *, settings=None):
        seen["pcm"] = pcm
        seen["settings"] = settings
        return "结果文本"

    monkeypatch.setattr(tiny_mod, "_transcribe_pcm", fake_pcm)
    s = _settings(tmp_path, monkeypatch)
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    assert tiny_mod.transcribe_file(path, settings=s) == "结果文本"
    assert seen["pcm"] is not None and len(seen["pcm"]) == 3
    assert seen["settings"] is s


def test_tinyasr_transcribe_file_empty_audio_returns_empty_without_model_call(tmp_path, monkeypatch):
    monkeypatch.setattr(tiny_mod, "_decode_audio", lambda path: np.array([], dtype=np.float32))
    monkeypatch.setattr(tiny_mod, "_transcribe_pcm", lambda *a, **k: (_ for _ in ()).throw(AssertionError("空音频不应调用模型")))
    s = _settings(tmp_path, monkeypatch)
    assert tiny_mod.transcribe_file(tmp_path / "a.wav", settings=s) == ""


def test_default_engine_is_faster_whisper_and_never_probes_tinyasr(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch)
    fake = _fake_whisper(monkeypatch, "旧引擎结果")
    monkeypatch.setattr(tiny_mod, "is_available", lambda *a, **k: (_ for _ in ()).throw(AssertionError("默认不应探测 TinyASR")))
    monkeypatch.setattr(tiny_mod, "transcribe_file", lambda *a, **k: (_ for _ in ()).throw(AssertionError("默认不应调用 TinyASR")))
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    assert transcribe_file(path, settings=s) == "旧引擎结果"
    assert fake.calls


def test_tinyasr_engine_uses_tinyasr_and_opencc(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="tinyasr", HERMES_PERSON_TINYASR_DIR=str(tmp_path / "ta"))
    seen = {}

    monkeypatch.setattr(tiny_mod, "is_available", lambda *a: True)

    def fake_tiny(path, settings):
        seen["path"] = path
        seen["settings"] = settings
        return "測試 結果"

    monkeypatch.setattr(tiny_mod, "transcribe_file", fake_tiny)
    monkeypatch.setattr(stt_mod, "_create_whisper_model", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不应调用 faster-whisper")))
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    assert transcribe_file(path, settings=s) == "测试 结果"
    assert seen["settings"].stt_engine == "tinyasr"


def test_tinyasr_missing_falls_back_to_whisper_with_warning(tmp_path, monkeypatch, caplog):
    s = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="tinyasr", HERMES_PERSON_TINYASR_DIR=str(tmp_path / "missing"))
    fake = _fake_whisper(monkeypatch, "whisper兜底")
    monkeypatch.setattr(tiny_mod, "is_available", lambda *a: False)
    monkeypatch.setattr(tiny_mod, "transcribe_file", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不可用时不应调用 TinyASR")))
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    with caplog.at_level(logging.WARNING, logger="hermes_person.stt"):
        assert transcribe_file(path, settings=s) == "whisper兜底"
    assert fake.calls
    assert any("TinyASR" in r.getMessage() and "回退" in r.getMessage() for r in caplog.records)


def test_tinyasr_exception_falls_back_to_whisper_with_warning(tmp_path, monkeypatch, caplog):
    s = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="tinyasr", HERMES_PERSON_TINYASR_DIR=str(tmp_path / "ta"))
    fake = _fake_whisper(monkeypatch, "whisper兜底")
    monkeypatch.setattr(tiny_mod, "is_available", lambda *a: True)

    def boom(*a, **k):
        raise RuntimeError("模型损坏")

    monkeypatch.setattr(tiny_mod, "transcribe_file", boom)
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    with caplog.at_level(logging.WARNING, logger="hermes_person.stt"):
        assert transcribe_file(path, settings=s) == "whisper兜底"
    assert fake.calls
    assert any("TinyASR" in r.getMessage() and "回退" in r.getMessage() and "模型损坏" in r.getMessage() for r in caplog.records)


def test_auto_engine_prefers_tinyasr_when_available(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="auto", HERMES_PERSON_TINYASR_DIR=str(tmp_path / "ta"))
    monkeypatch.setattr(tiny_mod, "is_available", lambda *a: True)
    monkeypatch.setattr(tiny_mod, "transcribe_file", lambda path, settings: "自动选择 TinyASR")
    monkeypatch.setattr(stt_mod, "_create_whisper_model", lambda *a, **k: (_ for _ in ()).throw(AssertionError("可用时不应回退")))
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    assert transcribe_file(path, settings=s) == "自动选择 TinyASR"


def test_auto_engine_falls_back_quietly_when_unavailable(tmp_path, monkeypatch, caplog):
    s = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="auto", HERMES_PERSON_TINYASR_DIR=str(tmp_path / "missing"))
    fake = _fake_whisper(monkeypatch, "自动回退结果")
    monkeypatch.setattr(tiny_mod, "is_available", lambda *a: False)
    monkeypatch.setattr(tiny_mod, "transcribe_file", lambda *a, **k: (_ for _ in ()).throw(AssertionError("不可用时不应调用 TinyASR")))
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    with caplog.at_level(logging.WARNING, logger="hermes_person.stt"):
        assert transcribe_file(path, settings=s) == "自动回退结果"
    assert fake.calls
    assert not any("TinyASR" in r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING)


def test_tinyasr_empty_transcript_returns_empty_without_whisper_fallback(tmp_path, monkeypatch):
    s = _settings(tmp_path, monkeypatch, HERMES_PERSON_STT_ENGINE="tinyasr", HERMES_PERSON_TINYASR_DIR=str(tmp_path / "ta"))
    monkeypatch.setattr(tiny_mod, "is_available", lambda *a: True)
    monkeypatch.setattr(tiny_mod, "transcribe_file", lambda path, settings: "")
    monkeypatch.setattr(stt_mod, "_create_whisper_model", lambda *a, **k: (_ for _ in ()).throw(AssertionError("空转写不应回退")))
    path = tmp_path / "a.wav"
    path.write_bytes(b"RIFF")
    assert transcribe_file(path, settings=s) == ""


def test_reset_model_cache_also_resets_tinyasr(monkeypatch):
    calls = {"n": 0}
    monkeypatch.setattr(tiny_mod, "reset_cache", lambda: calls.__setitem__("n", calls["n"] + 1))
    stt_mod.reset_model_cache()
    assert calls["n"] == 1


@pytest.mark.live
def test_live_tinyasr_transcribe_bytes_on_real_tts_audio(tmp_path, monkeypatch):
    from app.tts import synthesize

    settings = dataclasses.replace(load_settings(), stt_engine="tinyasr")
    if not tiny_mod.is_available(settings):
        pytest.skip(f"TinyASR 未安装: {settings.stt_tinyasr_dir}（运行 scripts/install_tinyasr.sh）")
    _, mp3 = asyncio.run(synthesize(LIVE_TINY_TEXT))
    t0 = time.perf_counter()
    text = transcribe_bytes(mp3.read_bytes(), "audio/mpeg", settings=settings)
    dt = time.perf_counter() - t0
    sim = _sim(LIVE_TINY_TEXT, text)
    print(f"\n[live] tinyasr mp3 口语样本: {dt*1000:.0f}ms text={text!r} sim={sim:.3f}")
    assert sim >= 0.9, f"相似度 {sim:.3f} < 0.9: {text!r}"
