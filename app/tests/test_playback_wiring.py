"""P4.1.1 前端语音播放管线接线检查（红测）：
index.html 在 app.js 之前加载 playback.js；app.js 通过 WebAudio 解码裁剪、预取播放、打断丢弃，并按 assistant.done 收口 playback.done。
"""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX = STATIC / "index.html"
APP_JS = STATIC / "app.js"
PLAYBACK_JS = STATIC / "playback.js"


def test_index_loads_playback_before_app():
    html = re.sub(r'\?v=[^"]*', '', INDEX.read_text(encoding="utf-8"))
    assert PLAYBACK_JS.is_file(), "缺少 app/static/playback.js"
    assert '<script src="playback.js"></script>' in html
    assert html.index('<script src="playback.js"></script>') < html.index('<script src="app.js"></script>')


def test_app_js_uses_webaudio_clip_engine_and_interrupt_clear():
    js = APP_JS.read_text(encoding="utf-8")
    assert "hpPlayback.createPlaybackEngine" in js
    assert "decodeAudioData" in js
    assert "fetch(url" in js or "fetch(seg.url" in js
    assert "playbackEngine.clear()" in js
    assert "eng.enqueue(msg)" in js or "playbackEngine.enqueue" in js
    # 播放完成收口必须等 assistant.done（避免两段之间提前 playback.done 让服务端误以为本轮结束）
    assert "assistantDone" in js
    assert "pendingLocalDrain" in js


def test_app_js_has_interrupt_fade_and_configurable_playback():
    """P4.1.2：打断用 GainNode 做 25ms 淡出而不是硬切；停顿/裁剪/淡出可通过 window.hpPlaybackConfig 覆盖。"""
    js = APP_JS.read_text(encoding="utf-8")
    assert "createGain" in js, "需要 GainNode 淡出防爆音"
    assert "linearRampToValueAtTime" in js, "打断需要短淡出包络"
    assert "FADE_OUT_MS" in js and "fadeOutMs" in js
    assert "hpPlaybackConfig" in js
    assert "pauses:" in js and "trim:" in js
    # 停止时不再立即 stop(0)+disconnect，而是排到淡出之后
    assert "src.stop(now + fadeS" in js or "src.stop(t + fadeS" in js


def test_playback_start_applies_segment_micro_beat():
    """P5.3：播放引擎/降级 audio 在该段真正开播时应用 tts.segment.micro。"""
    js = APP_JS.read_text(encoding="utf-8")
    assert "onPlayStart: function (seg" in js
    assert "seg.micro" in js
    assert "rig.apply({ micro: seg.micro })" in js
    # 旧 <audio> 降级路径同样在 onplay 时触发
    assert "audio.onplay" in js and js.count("seg.micro") >= 2
    rig = (STATIC / "rig.js").read_text(encoding="utf-8")
    assert "const MICRO" in rig
    assert "function playMicro" in rig
    assert "cmd.micro" in rig


def test_index_loads_stage_clock_and_app_wires_audio_clock_scheduler():
    """P6.2：stage.js 先于 app.js 加载；播放器把 clip 时长交给舞台时钟，按段内偏移执行 cues。"""
    html = re.sub(r'\?v=[^"]*', '', INDEX.read_text(encoding="utf-8"))
    stage_js = STATIC / "stage.js"
    assert stage_js.is_file(), "缺少 app/static/stage.js"
    assert '<script src="stage.js"></script>' in html
    assert html.index('<script src="stage.js"></script>') < html.index('<script src="app.js"></script>')
    js = APP_JS.read_text(encoding="utf-8")
    assert "hpStage.createRunner" in js
    assert "startSegmentStage" in js and "stopSegmentStage" in js
    assert "onPlayStart: function (seg, clip)" in js
    assert "clip.end - clip.start" in js
    assert "stopSegmentStage()" in js
    pb = PLAYBACK_JS.read_text(encoding="utf-8")
    assert "onPlayStart(entry.seg, entry.clip)" in pb


def test_app_js_fetches_word_boundaries_and_passes_clip_start_to_stage_clock():
    """P6.4：加载音频时并行取 /api/tts/meta 词时间戳，播放时把裁剪起点交给舞台时钟。"""
    js = APP_JS.read_text(encoding="utf-8")
    assert "/api/tts/meta" in js
    assert "loadWordTimings" in js
    assert "seg.words" in js or ".words =" in js
    assert "clip.start" in js and "clipStartMs" in js
    pb = PLAYBACK_JS.read_text(encoding="utf-8")
    assert "load(e.seg.url, e.ctrl ? e.ctrl.signal : undefined, e.seg)" in pb
    stage = (STATIC / "stage.js").read_text(encoding="utf-8")
    assert "words" in stage and "clipStartMs" in stage
    assert "wordTimeMs" in stage or "wordCue" in stage
