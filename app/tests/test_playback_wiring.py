"""P4.1.1 前端语音播放管线接线检查（红测）：
index.html 在 app.js 之前加载 playback.js；app.js 通过 WebAudio 解码裁剪、预取播放、打断丢弃，并按 assistant.done 收口 playback.done。
"""
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX = STATIC / "index.html"
APP_JS = STATIC / "app.js"
PLAYBACK_JS = STATIC / "playback.js"


def test_index_loads_playback_before_app():
    html = INDEX.read_text(encoding="utf-8")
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
