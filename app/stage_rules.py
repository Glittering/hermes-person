"""P5.2/P5.3 服务端舞台语义导演（纯规则、无 IO）。

模型的内联 `[emote|act|fx]` 标签是“增强项”：正文命中规则时以这里的语义方案为准
（模型给错标签会被纠正，相同则不重复发）；正文无线索时才保留模型给的合法 emote，
仍没有则在流终兜底默认微笑。另提供长回复后续句的轻量微动作 `pick_micro`。

设计约束：
- 返回值里的 emote/act/fx 必须都在 app/catalog.py 白名单内；
- 命中不了任何情绪线索时返回 None（由 Director 在流终兜底为默认微笑底色）；
- 动作优先选“自带特效”的动作（bounce→sparkle、shy→heart、think→question、
  surprise→exclaim、sway→music、doze→zzz），避免再额外叠一遍 fx；
- 多线索按命中次数加权，笑话（为什么…？因为…）和安慰（别哭）有专门优先级。
"""
from __future__ import annotations

import re
from typing import Callable


def _hits(text: str, patterns: list[str]) -> int:
    return sum(1 for p in patterns if re.search(p, text, re.IGNORECASE))


def _plan_sad(text: str) -> dict:
    # “别哭/不要哭”是安慰口吻，配摇头更自然；其余难过配凑近/倾听感
    act = "shake" if re.search(r"(?:别|不要|不)哭", text) else "lean"
    return {"emote": "sad", "act": act, "fx": "sweat"}


def _plan_happy(text: str) -> dict:
    strong = re.search(r"哈哈|嘿嘿|嘻嘻|太棒|好耶|(?<!你)好呀|好棒|恭喜|开心", text)
    hits = _hits(text, _HAPPY_PATTERNS)
    if strong or hits >= 2:
        return {"emote": "happy", "act": "bounce"}
    return {"emote": "happy", "fx": "sparkle"}


_JOKE_PATTERNS = [
    r"为什么[^。！？!?\n]{0,30}[？?][^。！？!?\n]{0,20}因为",
    r"(?:讲|说|来)[^。！？!?\n]{0,4}笑话",
]
_SAD_PATTERNS = ["哭", "难过", "伤心", "委屈", "眼泪", "眼角", "心疼", "抱抱",
                 "呜呜", "遗憾", "对不起", "抱歉", "唉"]
_COMFORT_PATTERNS = ["靠一靠", "靠着我", "靠过来", "陪着你", "陪着你呢", "别怕", "不怕",
                     "慢慢来", "辛苦", "乖", "安慰", "我陪着你", "抱着你", "抱着", "抱你"]
_SHY_PATTERNS = ["害羞", "脸红", "可爱", "漂亮", "真好看", "夸", "心动",
                 "喜欢你", "爱你", "讨厌啦", "人家才"]
_ANGRY_PATTERNS = ["生气", "气死", "哼", "讨厌你", "好烦", "烦死", "可恶",
                   "过分", "欺负", "不理你"]
_SURPRISED_PATTERNS = ["哇", "天哪", "天啊", "竟然", "居然", "没想到", "真的假的",
                       "真的吗", "吓我一跳", "不会吧", "好厉害"]
_SLEEPY_PATTERNS = ["晚安", "困", "好累", "睡觉", "睡前", "睡着", "睡去", "睡了",
                    "闭上眼", "哈欠", "做梦", "早点睡", "去休息"]
_SPEECHLESS_PATTERNS = ["无语", "好吧", "随便", "服了", "算你狠", "呃", "额", "不知道说什么",
                        r"request was not processed"]
_HAPPY_PATTERNS = ["哈哈", "嘿嘿", "嘻嘻", "开心", "高兴", "快乐", r"(?<!玩)笑(?!话)", "乐",
                   "太棒", "好耶", r"(?<!你)好呀", "好棒", "恭喜", "成功", "真好", "幸福"]
_GREET_PATTERNS = ["你好", "嗨", "哈喽", "早安", "早上好", "晚上好", "在吗", "主人",
                   "欢迎", "我回来了", "谢谢", "多谢", "感谢", "不客气", "好的",
                   "没问题", "收到", "当然",
                   r"\bhi\b", r"\bhello\b", r"\bhey\b", r"i'm here", r"what do you need",
                   r"what's on your mind", r"how can i help"]
_THINKING_PATTERNS = ["为什么", "怎么", "是什么", "哪里", "哪个", "吗", "呢",
                      r"[？?]", "让我想想", "我想想", "这个嘛"]

# (权重, 线索, 方案)：命中分 = 权重 × min(命中数, 2)；分高者胜，平分取靠前者
_RULES: list[tuple[float, list[str], dict | Callable[[str], dict]]] = [
    (3.2, _JOKE_PATTERNS, {"emote": "happy", "act": "sway"}),
    (2.0, _SAD_PATTERNS, _plan_sad),
    (2.6, _COMFORT_PATTERNS, {"emote": "sad", "act": "lean"}),
    (2.0, _SHY_PATTERNS, {"emote": "shy", "act": "shy"}),
    (2.0, _ANGRY_PATTERNS, {"emote": "angry", "act": "shake", "fx": "anger"}),
    (1.8, _SURPRISED_PATTERNS, {"emote": "surprised", "act": "surprise"}),
    (2.0, _SLEEPY_PATTERNS, {"emote": "sleepy", "act": "doze"}),
    (1.5, _SPEECHLESS_PATTERNS, {"emote": "speechless", "fx": "sweat"}),
    (1.6, _HAPPY_PATTERNS, _plan_happy),
    (0.8, _GREET_PATTERNS, {"emote": "smile", "act": "nod"}),
    (0.8, _THINKING_PATTERNS, {"emote": "thinking", "act": "think"}),
]


def classify_performance(text: str) -> dict | None:
    """从回复正文（已剥离标签）推断表演方案；无线索返回 None。"""
    t = (text or "").strip()
    if not t:
        return None
    best_score = 0.0
    best_plan: dict | None = None
    for weight, patterns, plan in _RULES:
        hits = _hits(t, patterns)
        if not hits:
            continue
        score = weight * min(hits, 2)
        if score > best_score:
            best_score = score
            best_plan = plan(t) if callable(plan) else dict(plan)
    return best_plan


# ---------------------------------------------------------------- P5.3 句级微动作

MICRO_ACTIONS = ("nod", "tilt", "sway")
_MICRO_QUESTION_RE = re.compile(r"[?？]|吗|呢|怎么|为什么|什么")
_MICRO_EXCLAIM_RE = re.compile(r"[!！]")


def pick_micro(seq: int, text: str, emote: str | None = None) -> str | None:
    """为多段回复的后续段选择轻量头部微动作（首段 seq=0 返回 None，由整轮主表演负责）。

    - 困倦/过短文本不做；
    - 疑问语气 → 轻歪头；难过/生气 → 轻点头（安抚/克制）；害羞 → 轻歪头；
    - 感叹或其余长回复按 seq 轮换 nod/tilt/sway，避免每句都做同一个动作。
    """
    if seq <= 0:
        return None
    t = (text or "").strip()
    if len(t) < 2:
        return None
    if emote == "sleepy":
        return None
    if _MICRO_QUESTION_RE.search(t):
        return "tilt"
    if emote == "sad":
        return "nod"
    if emote == "shy":
        return "tilt"
    if emote == "angry":
        return "nod"
    if _MICRO_EXCLAIM_RE.search(t):
        return "nod"
    return MICRO_ACTIONS[(seq - 1) % len(MICRO_ACTIONS)]


# ---------------------------------------------------------------- P6.2 具身导演分镜

# 动作锚点：让动作卡在“说到那个词/短语”时触发，而不是整轮开头就做完。
# 对齐 P5.2 规则里的触发词；没命中任何锚点的动作由调用方回退到 offset=0。
_ACT_ANCHOR_PATTERNS: dict[str, list[str]] = {
    "lean": _COMFORT_PATTERNS + ["委屈", "难过", "伤心", "心疼", "陪着", "陪你",
                                  "听你说", "靠", "抱", "我在"],
    "shake": ["别哭", "不要哭", "不哭", "不行", "不对", "不可以", "不能", "不要", "不许",
              "别这样", "讨厌你", "不理你"],
    "bounce": ["哈哈", "嘿嘿", "嘻嘻", "太棒", "好耶", "好棒", "恭喜", "开心", "高兴", "快乐", "成功"],
    "cheer": ["加油", "你可以", "别放弃", "坚持", "相信你", "最棒"],
    "sway": _JOKE_PATTERNS + ["哼歌", "摇摆", "开心", "快乐", "哈哈"],
    "surprise": _SURPRISED_PATTERNS,
    "shy": _SHY_PATTERNS,
    "doze": _SLEEPY_PATTERNS,
    "think": ["为什么", "怎么", "是什么", "哪里", "哪个", "让我想想", "我想想", "这个嘛",
              "要不要", "能不能", "可不可以", "是否", "吗", "呢", r"[？?]"],
    "nod": _GREET_PATTERNS + ["收到", "好的", "没问题", "当然", "是的", "对的", "点头"],
    "tilt": ["为什么", "怎么", "是什么", "哪里", "哪个", "要不要", "能不能", "吗", "呢", r"[？?]"],
    "peek": ["我来啦", "上线", "出现", "探头", "看看"],
}


def anchor_for_action(text: str, act: str) -> int | None:
    """返回动作锚点短语在 text 中最早出现的字符下标；没有命中返回 None。"""
    t = text or ""
    patterns = _ACT_ANCHOR_PATTERNS.get(act) or []
    best: int | None = None
    for pattern in patterns:
        m = re.search(pattern, t, re.IGNORECASE)
        if m is None:
            continue
        if best is None or m.start() < best:
            best = m.start()
    return best


def build_stage_cues(text: str, plan: dict | None = None, *, emote: str | None = None) -> list[dict]:
    """P6.2：服务端导演把干净台词编排成带字符锚点的分镜时间表。

    返回按执行顺序排列的 cues（offset 相对传入 text 的起点）：
    - emote 永远在 offset 0（台词开口时的情绪底色）；
    - fx 若方案里有，贴在表情同一拍（offset 0）；
    - act 贴近触发它的短语（找不到锚点回退 0），避免动作与台词错位。
    """
    t = text or ""
    if not t.strip():
        return []
    p = dict(plan or classify_performance(t) or {})
    em = emote or p.get("emote") or "smile"
    cues: list[dict] = [{"kind": "emote", "value": em, "offset": 0}]
    fx = p.get("fx")
    if fx:
        cues.append({"kind": "fx", "value": fx, "offset": 0})
    act = p.get("act")
    if act:
        pos = anchor_for_action(t, act)
        cues.append({"kind": "act", "value": act, "offset": pos if pos is not None else 0})
    return cues
