"""P2.1/P6.13 本地 STT：mime→后缀 / 临时文件 / opencc t2s / 错误路径，
以及 P6.13 口语识别升级契约（项目内直连 faster-whisper small、缺失回退 base、预热/单测不碰网络）。
"""
import asyncio
import re
import time
from difflib import SequenceMatcher
from pathlib import Path

import pytest

import app.stt as stt_mod
from app.config import get_settings
from app.stt import STTError, suffix_for_mime, transcribe_bytes, transcribe_file
from app.tts import synthesize

LIVE_SAMPLE_TEXT = "今天天气不错，我想出去走走，顺便买杯咖啡，你觉得怎么样？"  # P0.2 同款 25 字样本
LIVE_COLLOQUIAL_TEXT = "哎，我跟你说啊，昨儿晚上我本来想早点儿睡，结果刷手机刷到凌晨一点多，今儿早上差点儿没起来。"


def _clean(s: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s or "")


def _sim(a: str, b: str) -> float:
    return SequenceMatcher(None, _clean(a), _clean(b)).ratio()


class _Seg:
    def __init__(self, text, no_speech_prob=0.02, avg_logprob=-0.2):
        self.text = text
        self.no_speech_prob = no_speech_prob
        self.avg_logprob = avg_logprob


class _Info:
    language = "zh"
    duration = 3.0


class _FakeModel:
    def __init__(self, segments, exc=None):
        self.segments = segments
        self.exc = exc
        self.calls = []

    def transcribe(self, path, **kwargs):
        self.calls.append({"path": path, "kwargs": kwargs, "exists": Path(path).exists(),
                           "suffix": Path(path).suffix, "data": Path(path).read_bytes()})
        if self.exc is not None:
            raise self.exc
        return iter(self.segments), _Info()


@pytest.fixture(autouse=True)
def _clear_model_cache():
    if hasattr(stt_mod, "reset_model_cache"):
        stt_mod.reset_model_cache()
    yield
    if hasattr(stt_mod, "reset_model_cache"):
        stt_mod.reset_model_cache()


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


def test_transcribe_bytes_uses_project_small_model_kwargs_and_opencc(monkeypatch):
    """P6.13 核心契约：默认用项目自己的 small（不是 Hermes 全局 base），显式 zh、beam 3、VAD 开、关跨段条件。"""
    seen_init = []
    fake = _FakeModel([_Seg("你好呀,今天開心嗎?")])

    def fake_create(model_name, *, cpu_threads=0):
        seen_init.append((model_name, cpu_threads))
        return fake

    monkeypatch.setattr(stt_mod, "_create_whisper_model", fake_create)
    text = transcribe_bytes(b"RIFFfake-audio", "audio/webm;codecs=opus")
    assert text == "你好呀,今天开心吗?"          # D6：opencc t2s 繁转简
    assert seen_init and seen_init[0][0] == "small"
    assert seen_init[0][1] >= 1
    call = fake.calls[0]
    assert call["suffix"] == ".webm"
    assert call["data"] == b"RIFFfake-audio"
    assert call["exists"] is True
    assert not Path(call["path"]).exists()        # 临时文件不残留
    kw = call["kwargs"]
    assert kw["language"] == "zh"
    assert kw["beam_size"] == 3
    assert kw["vad_filter"] is True
    assert kw["condition_on_previous_text"] is False
    assert "initial_prompt" not in kw, "initial_prompt 实测会让首句丢失，不能默认加"


def test_transcribe_joins_segments_and_drops_confident_silence(monkeypatch, tmp_path):
    fake = _FakeModel([
        _Seg("第一段话"),
        _Seg(" 第二段话"),
        _Seg("幻听", no_speech_prob=0.95, avg_logprob=-1.5),
    ])
    monkeypatch.setattr(stt_mod, "_create_whisper_model", lambda *a, **k: fake)
    wav = tmp_path / "x.wav"; wav.write_bytes(b"RIFF")
    assert transcribe_file(wav) == "第一段话 第二段话"


def test_fallback_to_base_when_small_unavailable_and_caches_fallback(monkeypatch, caplog):
    created = []
    fake_base = _FakeModel([_Seg("回退也能识别")])

    def fake_create(model_name, *, cpu_threads=0):
        created.append(model_name)
        if model_name == "small":
            raise RuntimeError("small not cached")
        return fake_base

    monkeypatch.setattr(stt_mod, "_create_whisper_model", fake_create)
    with caplog.at_level("WARNING", logger="hermes_person.stt"):
        assert transcribe_bytes(b"a", "audio/wav") == "回退也能识别"
        assert transcribe_bytes(b"b", "audio/wav") == "回退也能识别"
    assert created == ["small", "base"], "回退成功后应记住 base，不要在每次语音都重试缺失的 small"
    assert any("base" in r.getMessage() for r in caplog.records)


def test_all_models_fail_raises_stt_error(monkeypatch, caplog):
    def fake_create(model_name, *, cpu_threads=0):
        raise RuntimeError(f"{model_name} boom")

    monkeypatch.setattr(stt_mod, "_create_whisper_model", fake_create)
    with caplog.at_level("WARNING", logger="hermes_person.stt"):
        with pytest.raises(STTError, match="STT 模型不可用"):
            transcribe_bytes(b"x", "audio/webm")


def test_transcribe_exception_wrapped_and_empty_transcript_allowed(monkeypatch, tmp_path):
    wav = tmp_path / "x.wav"; wav.write_bytes(b"RIFF")
    monkeypatch.setattr(stt_mod, "_create_whisper_model", lambda *a, **k: _FakeModel([], exc=RuntimeError("bad audio")))
    with pytest.raises(STTError, match="bad audio"):
        transcribe_file(wav)

    stt_mod.reset_model_cache()
    monkeypatch.setattr(stt_mod, "_create_whisper_model", lambda *a, **k: _FakeModel([]))
    assert transcribe_file(wav) == ""
    with pytest.raises(STTError):
        transcribe_bytes(b"", "audio/webm")


def test_settings_stt_overrides_and_defaults(tmp_path, monkeypatch):
    from app.config import load_settings

    for var in ("HERMES_PERSON_STT_MODEL", "HERMES_PERSON_STT_BEAM", "HERMES_PERSON_STT_THREADS", "HERMES_HOME"):
        monkeypatch.delenv(var, raising=False)
    s = load_settings(tmp_path)
    assert s.stt_model == "small"
    assert s.stt_beam_size == 3
    assert s.stt_cpu_threads == 0

    monkeypatch.setenv("HERMES_PERSON_STT_MODEL", "base")
    monkeypatch.setenv("HERMES_PERSON_STT_BEAM", "1")
    monkeypatch.setenv("HERMES_PERSON_STT_THREADS", "4")
    s2 = load_settings(tmp_path)
    assert s2.stt_model == "base"
    assert s2.stt_beam_size == 1
    assert s2.stt_cpu_threads == 4

    monkeypatch.setenv("HERMES_PERSON_STT_BEAM", "not-a-number")
    monkeypatch.setenv("HERMES_PERSON_STT_THREADS", "-3")
    s3 = load_settings(tmp_path)
    assert s3.stt_beam_size == 3
    assert s3.stt_cpu_threads == 0


@pytest.mark.live
def test_live_transcribe_bytes_25char_sample():
    key, mp3 = asyncio.run(synthesize(LIVE_SAMPLE_TEXT, settings=get_settings()))  # 同款 25 字样本（缓存复用）
    data = mp3.read_bytes()
    t0 = time.perf_counter()
    text = transcribe_bytes(data, "audio/mpeg")
    dt = time.perf_counter() - t0
    sim = _sim(LIVE_SAMPLE_TEXT, text)
    print(f"\n[live] transcribe_bytes(mp3 25字): {dt*1000:.0f}ms text={text!r} sim={sim:.3f}")
    assert sim >= 0.9, f"相似度 {sim:.3f} < 0.9: {text!r}"


@pytest.mark.live
def test_live_transcribe_bytes_colloquial():
    """用户反馈「口语一堆错别字」的回归样本：small 需要把口语长句识别到高相似度。"""
    key, mp3 = asyncio.run(synthesize(LIVE_COLLOQUIAL_TEXT, settings=get_settings()))
    data = mp3.read_bytes()
    t0 = time.perf_counter()
    text = transcribe_bytes(data, "audio/mpeg")
    dt = time.perf_counter() - t0
    sim = _sim(LIVE_COLLOQUIAL_TEXT, text)
    print(f"\n[live] transcribe_bytes(口语长句): {dt*1000:.0f}ms text={text!r} sim={sim:.3f}")
    assert sim >= 0.85, f"口语相似度 {sim:.3f} < 0.85: {text!r}"
