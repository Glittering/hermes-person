"""表情/动作/特效/倾角白名单 —— 前后端唯一来源。

必须与 app/static/rig.js 里的 EMOTIONS / ACTIONS / FX / TILT 常量双向一致，
由 app/tests/test_catalog_consistency.py 守护（改一边不改另一边测试会红）。

P3.1 新增 TOOL_MOVES / TOOL_MOVE_DEFAULT：Hermes tool 名 → rig 指令子集（工具细分表演）。
可按需增删映射；值里的 act/emote/fx 必须来自下面的白名单，由 test_catalog_consistency.py 守护。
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

# P3.1 工具细分表演：Hermes tool 名（小写精确匹配）→ rig 指令子集（act / emote / fx）
# 例子：terminal→凑近 lean、browser→思考 thinking、image_gen→星星 sparkle
TOOL_MOVES = {
    "terminal": {"act": "lean"},
    "browser": {"emote": "thinking"},
    "browser_navigate": {"emote": "thinking"},
    "web_search": {"act": "peek"},
    "read_file": {"act": "peek"},
    "search_files": {"act": "peek"},
    "write_file": {"act": "nod"},
    "patch": {"act": "nod"},
    "image_gen": {"fx": "sparkle"},
    "image_search": {"emote": "thinking"},
}

# 未命中 TOOL_MOVES 的工具：沿用 P1 行为（凑近 lean）
TOOL_MOVE_DEFAULT = {"act": "lean"}


def catalog_dict() -> dict:
    """GET /api/catalog 的响应体（§3.1 契约；model 段是给模型/标签校验用的子集）。"""
    return {
        "emotions": list(EMOTIONS),
        "actions": list(ACTIONS),
        "fx": list(FX),
        "tilt": dict(TILT),
        "model": {"emotions": list(MODEL_EMOTIONS)},
        "tool_moves": {k: dict(v) for k, v in TOOL_MOVES.items()},
        "tool_move_default": dict(TOOL_MOVE_DEFAULT),
    }
