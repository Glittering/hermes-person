"""表情/动作/特效/倾角白名单 —— 前后端唯一来源。

必须与 app/static/rig.js 里的 EMOTIONS / ACTIONS / FX / TILT 常量双向一致，
由 app/tests/test_catalog_consistency.py 守护（改一边不改另一边测试会红）。
"""

# 全部表情（含 talk 说话帧 / blink 眨眼帧）
EMOTIONS = [
    "smile", "neutral", "happy", "shy", "surprised", "sad",
    "angry", "thinking", "speechless", "sleepy", "talk", "blink",
]

# talk/blink 是说话/眨眼专用帧，不开放给模型当表情（P1.4 director 校验用）
MODEL_EMOTIONS = [e for e in EMOTIONS if e not in ("talk", "blink")]

ACTIONS = [
    "nod", "shake", "tilt", "bounce", "cheer", "surprise",
    "shy", "think", "lean", "sway", "doze", "peek",
]

FX = ["heart", "sparkle", "sweat", "question", "exclaim", "anger", "zzz", "music", "flower"]

TILT = {"min": -16, "max": 6, "def": -10}  # 度；-10=扶正（默认），0=原图姿势，正值=更歪


def catalog_dict() -> dict:
    """GET /api/catalog 的响应体（§3.1 契约；model 段是给模型/标签校验用的子集）。"""
    return {
        "emotions": list(EMOTIONS),
        "actions": list(ACTIONS),
        "fx": list(FX),
        "tilt": dict(TILT),
        "model": {"emotions": list(MODEL_EMOTIONS)},
    }
