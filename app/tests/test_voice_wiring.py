"""P4.2 连续语音对话接线检查（红测）：
index.html 在 app.js 之前加载 voice.js 并提供「连续」开关；app.js 用 WebAudio 采集 + VAD 自动断句，
以 audio/wav 走现有 voice.start/chunk/end 协议；播报/思考中检测到开口立即 stop，关掉/断线释放麦克风。
"""
import re
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX = STATIC / "index.html"
APP_JS = STATIC / "app.js"
VOICE_JS = STATIC / "voice.js"


def test_index_loads_voice_module_and_has_continuous_toggle():
    html = re.sub(r'\?v=[^"]*', '', INDEX.read_text(encoding="utf-8"))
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


def test_p43_level_meter_tab_title_and_watchdog_wiring():
    html = INDEX.read_text(encoding="utf-8")
    js = APP_JS.read_text(encoding="utf-8")
    # 连续按钮内嵌实时电平条（CSS 变量 --contLvl 由采集帧驱动）
    assert "cont-meter" in html
    assert "--contLvl" in html
    assert "setContLevel" in js
    assert "--contLvl" in js
    # 标签页标题反映连续监听/正在收录状态，关闭后恢复原标题
    assert "baseTitle" in js
    assert "[连续]" in js and "[听你说]" in js
    # 识别看门狗 + 错误/空转写恢复状态，不再卡在「识别中…」
    assert "sttTimeoutMs" in js
    assert "armSttWatchdog" in js and "clearSttWatchdog" in js
    assert "识别超时了，请再说一次" in js
    err = js[js.index("case 'run.error':"):]
    err = err[:err.index("case 'transcript':")]
    assert "restoreConn()" in err
    tr = js[js.index("case 'transcript':"):]
    tr = tr[:tr.index("case 'tts.segment':")]
    assert "clearSttWatchdog()" in tr
    assert "restoreConn()" in tr
    # 发送完整性检查：voice.start 发出后 chunk/end 失败必须恢复状态
    send = js[js.index("function sendContinuousUtterance"):]
    send = send[:send.index("function enableContinuous")]
    assert "voice.end" in send and "armSttWatchdog()" in send and "没发完整" in send


def test_p43_short_speech_feedback_and_echo_tail_wiring():
    js = APP_JS.read_text(encoding="utf-8")
    # 短句阈值下调后的「太短了」提示（只在有明显人声峰值时提示，避免环境噪声刷屏）
    assert "too_short" in js
    assert "刚才太短了" in js
    assert "peakRms" in js
    # 播放回声门限与「是否在忙（需要打断）」分离：思考期不抬门限，播放结束后有回声尾
    assert "isPlaybackEchoActive" in js
    assert "isEchoActive" in js
    assert "echoTailMs" in js
    # 发送失败处理：ws.send 抛错不能让连续录音卡住
    sj = js[js.index("function sendJson"):]
    sj = sj[:sj.index("/* ---------------- 用户操作")]
    assert "try" in sj and "catch" in sj
