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
