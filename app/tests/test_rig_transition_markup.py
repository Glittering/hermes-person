"""P6.9 表情/动作/动画衔接自然化（红测）：
- 说话口型用独立覆盖层 #talkMouth（叠加在底帧之上，蒙版限定嘴部），不再拿整张 talk 脸替换表情底帧；
- 表情切换使用 leaving 叠层交接（旧帧留在下方淡出），眨眼叠加在底帧之上；
- rig.js 统一用平滑接续 helper，在途动画被接替时从当前姿态起手。
"""
from pathlib import Path

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX_HTML = STATIC / "index.html"
RIG_JS = STATIC / "rig.js"
RIG_CSS = STATIC / "rig.css"


def test_mouth_overlay_markup_and_mask():
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "id=\"talkMouth\"" in html, "缺少独立口型覆盖层 #talkMouth"
    assert "mouth-layer" in html
    assert "rig-head-talk.webp" in html
    css = RIG_CSS.read_text(encoding="utf-8")
    assert ".mouth-layer" in css
    assert "mask-image" in css and "radial-gradient" in css, "口型覆盖层必须用蒙版只覆盖嘴部区域"


def test_layered_head_transition_and_smooth_handoff_in_rig_js():
    rig = RIG_JS.read_text(encoding="utf-8")
    assert "leaving" in rig, "表情切换需要 leaving 叠层交接"
    assert "talkMouth" in rig, "rig.js 需要绑定 #talkMouth 口型覆盖层"
    assert "readTransform" in rig or "getComputedStyle" in rig, "在途动画接替需要读取当前计算姿态"


def test_blink_overlay_is_eye_only_soft_mask():
    """P6.10：blink 原图其实是「闭眼大笑」整脸，必须只用双眼椭圆蒙版叠眼睑，不能再整脸闪现微笑。"""
    css = RIG_CSS.read_text(encoding="utf-8")
    assert '.head[data-expr="blink"]' in css
    start = css.index('.head[data-expr="blink"]')
    block = css[start:css.index('}', start)]
    assert 'mask-image' in block and '-webkit-mask-image' in block, "blink 帧必须加眼部蒙版"
    assert block.count('radial-gradient') >= 2, "蒙版应分别覆盖左右两只眼睛"
    assert '41.6%' in block and '58.4%' in block, "双眼蒙版中心需按 957×1276 原图标定"


def test_idle_removes_head_life_and_softens_breath():
    """P6.10：待机不再自动做整头动作（LIFE 移除，headLife 只留给倾听）；呼吸幅度减半。"""
    rig = RIG_JS.read_text(encoding="utf-8")
    assert 'const LIFE' not in rig and 'playLifeEvent' not in rig, "待机整头 LIFE 动画必须移除"
    assert 'const LISTEN' in rig and 'cmd.listen' in rig, "倾听态 LISTEN 动画保留"
    css = RIG_CSS.read_text(encoding="utf-8")
    assert 'var(--breath-y, -3px) * .5)' in css, "呼吸上下幅度应减半"
    assert 'scale(1.0022)' in css, "呼吸缩放应更克制（原 1.004）"


def test_body_actions_use_waapi_motion_for_smooth_handoff():
    """P6.10：身体动作从 CSS act-* 类改为 WAAPI（BODY_MOTION），接替时才能从当前姿态起手。"""
    rig = RIG_JS.read_text(encoding="utf-8")
    assert 'const BODY_MOTION' in rig
    assert "classList.add('act-'" not in rig and "classList.remove('act-'" not in rig, "不再通过增删 act-* 类触发身体动作"
    for frag in ('bounce:', 'cheer:', 'surprise:', 'shy:', 'lean:', 'sway:', 'doze:', 'peek:'):
        assert frag in rig, f"BODY_MOTION 缺 {frag}"


def test_p611_initial_rest_face_is_neutral_not_grinning_smile():
    """P6.11：刚打开/空闲基线是平静 neutral（轻微微笑闭嘴），不再默认露齿笑 smile。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert '<span id="statusEmote">平静 neutral</span>' in html, "状态条初始文案应为平静 neutral"
    assert 'class="lyr head on" data-expr="neutral"' in html, "初始立绘头像应为 neutral"
    assert 'class="lyr head on" data-expr="smile"' not in html, "初始不能默认咧嘴笑 smile"
    rig = RIG_JS.read_text(encoding="utf-8")
    assert "emote: 'neutral'" in rig, "rig state 初始 emote 必须为 neutral"
    assert "setEmotion('neutral')" in rig and "setEmotion('smile')" not in rig, "rig.init 应初始化为 neutral"
    assert "BREATH[state.emote] || BREATH.neutral" in rig, "呼吸兜底也应走 neutral"


def test_p611_presence_controller_is_wired_into_conversation_lifecycle():
    """P6.11：对话层 presence 控制器接进 app.js：思考等待回落、开播、倾听、说完余温。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert 'presence.js?v=20270102-15' in html, "index.html 需加载 presence.js（-13 版本）"
    assert html.index('presence.js') < html.index('app.js'), "presence.js 必须在 app.js 之前加载"
    assert 'rig.js?v=20270102-15' in html and 'app.js?v=20270102-15' in html
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    for token in ("hpPresence", "presence.enterThinking()", "presence.enterSpeaking()",
                  "presence.enterListening()", "presence.enterIdle()", "presence.noteEmote("):
        assert token in app, f"app.js 缺少 presence 接线 {token}"
    assert "case 'approval':" in app and "applyRig({ emote: 'neutral' })" in app, "审批等待时应切回 neutral 专注脸"


def test_p612_idle_self_activities_are_wired():
    """P6.12：闲时小活动 idle.js 独立调度，加载顺序 presence < idle < app，rig 支持 fx:null 与 idle stretch。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert 'idle.js?v=20270102-15' in html, "index.html 需加载 idle.js（-14 版本）"
    assert html.index('presence.js') < html.index('idle.js') < html.index('app.js')
    assert 'app.js?v=20270102-15' in html
    app = (STATIC / "app.js").read_text(encoding="utf-8")
    for token in ("hpIdle", "createIdle", "wakeIdle(", "armIdle(", "enterIdleActivity()", "startIdleActivity", "endIdleActivity"):
        assert token in app, f"app.js 缺少闲时小活动接线 {token}"
    rig = RIG_JS.read_text(encoding="utf-8")
    for token in ("const IDLE_MOTION", "function playIdleMotion", "cmd.fx === null", "idle: 'stretch'", "idle: 'think'", "idle: 'doze'"):
        assert token in app or token in rig, f"缺少 P6.12 实现标记 {token}"
