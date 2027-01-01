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
