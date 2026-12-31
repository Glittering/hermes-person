"""P2.1 本地 STT：mime→后缀 / 临时文件 / opencc t2s / 错误路径 单测 + live 25 字样本转写。"""
import asyncio
import re
import time
from difflib import SequenceMatcher
from pathlib import Path

import pytest

import app.stt as stt_mod
from app.config import get_settings
from app.stt import STTError, suffix_for_mime, transcribe_bytes
from app.tts import synthesize

LIVE_SAMPLE_TEXT = "今天天气不错，我想出去走走，顺便买杯咖啡，你觉得怎么样？"  # P0.2 同款 25 字样本


def _clean(s: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s or "")


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, _clean(a), _clean(b)).ratio()


def test_suffix_for_mime():
    assert suffix_for_mime("audio/webm;codecs=opus") == ".webm"
    assert suffix_for_mime("audio/webm") == ".webm"
    assert suffix_for_mime("audio/mp4") == ".mp4"
    assert suffix_for_mime("audio/mp4;codecs=mp4a.40.2") == ".mp4"
    assert suffix_for_mime("audio/mpeg") == ".mp3"
    assert suffix_for_mime("audio/ogg;codecs=opus") == ".ogg"
    assert suffix_for_mime(None) == ".webm"
    assert suffix_for_mime("") == ".webm"
    assert suffix_for_mime("audio/unknown-x") == ".webm"


def test_transcribe_bytes_tempfile_opencc_and_cleanup(monkeypatch):
    seen = {}

    def fake_import(settings):
        def fake_transcribe(path, source=None):
            seen["path"] = path
            seen["source"] = source
            seen["data"] = Path(path).read_bytes()
            seen["suffix"] = Path(path).suffix
            return {"success": True, "transcript": "你好呀,今天開心嗎?"}
        return fake_transcribe

    monkeypatch.setattr(stt_mod, "_import_transcribe_audio", fake_import)
    text = transcribe_bytes(b"RIFFfake-audio", "audio/webm;codecs=opus")
    assert text == "你好呀,今天开心吗?"          # D6：opencc t2s 繁转简
    assert seen["suffix"] == ".webm"
    assert seen["data"] == b"RIFFfake-audio"
    assert seen["source"] == "hermes-person"
    assert not Path(seen["path"]).exists()        # 临时文件不残留


def test_transcribe_bytes_failure_raises(monkeypatch):
    monkeypatch.setattr(stt_mod, "_import_transcribe_audio",
                        lambda settings: (lambda path, source=None: {"success": False, "error": "bad audio"}))
    with pytest.raises(STTError, match="bad audio"):
        transcribe_bytes(b"x", "audio/webm")

    monkeypatch.setattr(stt_mod, "_import_transcribe_audio",
                        lambda settings: (lambda path, source=None: {"success": True, "transcript": "ok"}))
    with pytest.raises(STTError):
        transcribe_bytes(b"", "audio/webm")


@pytest.mark.live
def test_live_transcribe_bytes_25char_sample():
    key, mp3 = asyncio.run(synthesize(LIVE_SAMPLE_TEXT, settings=get_settings()))  # 同款 25 字样本（缓存复用）
    data = mp3.read_bytes()
    t0 = time.perf_counter()
    text = transcribe_bytes(data, "audio/mpeg")
    dt = time.perf_counter() - t0
    sim = _sim(LIVE_SAMPLE_TEXT, text)
    print(f"\n[live] transcribe_bytes(mp3 25字): {dt*1000:.0f}ms text={text!r} sim={sim:.3f}")
    assert sim >= 0.8, f"相似度 {sim:.3f} < 0.8: {text!r}"
