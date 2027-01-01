"""P5.2 服务端舞台语义兜底（纯规则、无 IO）。

模型的内联 `[emote|act|fx]` 标签是“增强项”：模型给了合法标签就优先用模型的；
模型没给或只给了非法值时，由这里按回复文本给出一个稳定的表演方案，保证角色每轮
都有符合语气的表情/动作，而不是停在“思考”或永远微笑。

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
