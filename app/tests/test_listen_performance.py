"""P6.7 倾听态具身反馈接线检查（红测）：
用户开口时角色不再切「无语 speechless」侧目，而是进入倾听态：neutral 表情 + lean 凑近 +
listen:true 的加密点头/歪头；退出倾听（录音结束、连续断句、关闭连续、断线、进入说话）必须清理倾听态。
"""
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
APP_JS = STATIC / "app.js"
RIG_JS = STATIC / "rig.js"


def _slice(js, start, end):
    i = js.index(start)
    j = js.index(end, i + len(start))
    return js[i:j]


def test_app_js_uses_attentive_listening_preset_not_speechless():
    js = APP_JS.read_text(encoding="utf-8")
    helper = _slice(js, "function applyListeningPreset()", "function beginVoice()")
    assert "listen: true" in helper and "act: 'lean'" in helper and "emote: 'neutral'" in helper
    assert "emote: 'speechless'" not in js, "倾听态不能再切无语侧目表情"
    assert "applyListeningPreset()" in _slice(js, "function beginVoice()", "function endVoice()")
    assert "applyListeningPreset()" in _slice(js, "function onContinuousInterrupt()", "function onContinuousState")
    assert "applyListeningPreset()" in _slice(js, "function onContinuousState(state, info)", "function sendContinuousUtterance")
    assert "applyListeningPreset()" in _slice(js, "case 'status':", "case 'rig':")


def test_app_js_clears_listening_on_exit_paths():
    js = APP_JS.read_text(encoding="utf-8")
    assert "function clearListeningPreset()" in js
    assert "clearListeningPreset()" in _slice(js, "function abortVoice()", "function beginVoice()")
    assert "clearListeningPreset()" in _slice(js, "function finishVoiceRecord()", "/* ---------------- 连续对话")
    assert "clearListeningPreset()" in _slice(js, "function onContinuousState(state, info)", "function sendContinuousUtterance")
    assert "clearListeningPreset()" in _slice(js, "function disableContinuous()", "function toggleContinuous()")


def test_rig_js_listen_mode_keeps_public_surface():
    rig = RIG_JS.read_text(encoding="utf-8")
    assert "const LISTEN" in rig
    assert "cmd.listen" in rig
    assert "window.rig = { apply, setTalking, setCatalog, setMouthLevel, setMouthOpen }" in rig
