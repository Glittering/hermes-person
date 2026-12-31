"""P4.2 连续语音对话接线检查（红测）：
index.html 在 app.js 之前加载 voice.js 并提供「连续」开关；app.js 用 WebAudio 采集 + VAD 自动断句，
以 audio/wav 走现有 voice.start/chunk/end 协议；播报/思考中检测到开口立即 stop，关掉/断线释放麦克风。
"""
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX = STATIC / "index.html"
APP_JS = STATIC / "app.js"
VOICE_JS = STATIC / "voice.js"


def test_index_loads_voice_module_and_has_continuous_toggle():
    html = INDEX.read_text(encoding="utf-8")
    assert VOICE_JS.is_file(), "缺少 app/static/voice.js"
    assert '<script src="voice.js"></script>' in html
    assert html.index('<script src="voice.js"></script>') < html.index('<script src="app.js"></script>')
    assert 'id="contBtn"' in html
    assert '连续' in html
    assert 'id="voiceBtn"' in html


def test_app_js_continuous_capture_wiring():
    js = APP_JS.read_text(encoding="utf-8")
    # 连续模式独立采集链路：WebAudio PCM + ScriptProcessor + 回声抑制约束
    assert "hpVoice.createContinuousVoice" in js
    assert "createScriptProcessor" in js
    assert "createMediaStreamSource" in js
    assert "echoCancellation: true" in js
    assert "noiseSuppression: true" in js
    assert "autoGainControl: true" in js
    assert "hpVoiceConfig" in js
    # 自动断句 → 现有语音协议（WAV）
    assert "audio/wav" in js
    assert "voice.start" in js and "voice.end" in js
    assert "onUtterance" in js
    # 播报/思考中开口 → stop + 停止本地播放（打断）
    assert "onInterrupt" in js
    assert "type: 'stop'" in js or 'type: "stop"' in js
    assert "stopPlayback()" in js
    # 连续对话开关、状态提示、耳机提示、断线/关闭时释放麦克风
    assert "contBtn" in js
    assert "连续对话" in js
    assert "戴耳机" in js
    assert "disableContinuous" in js or "stopContinuous" in js
    assert "getTracks()" in js


def test_app_js_continuous_barge_in_and_idle_state_text():
    js = APP_JS.read_text(encoding="utf-8")
    # 播报期间仍监听；有连续对话状态提示；状态恢复逻辑覆盖连续模式
    assert "连续对话中" in js
    assert "听你说" in js
    assert "abortVoice()" in js
    # 手动停止或断线后不能残留连续采集：onSocketClosed 里要关闭连续模式
    closed = js[js.index("function onSocketClosed()"):]
    closed = closed[:closed.index("function connect()")]
    assert "Continuous" in closed or "continuous" in closed or "cont" in closed
