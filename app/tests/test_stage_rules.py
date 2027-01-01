"""P5.2 服务端舞台语义兜底：纯规则分类器单测（不依赖模型标签）。"""
import pytest

from app.catalog import ACTIONS, FX, MODEL_EMOTIONS
from app.stage_rules import anchor_for_action, classify_performance, pick_micro


@pytest.mark.parametrize(
    ("text", "emote", "act", "fx"),
    [
        ("我的眼角有点热，主人你别哭呀。", "sad", "shake", "sweat"),
        ("听起来好难过，抱抱你。", "sad", "lean", "sweat"),
        ("好呀，主人，靠一靠～我在这儿。", "sad", "lean", None),
        ("来，抱你。软软地抱着你，什么事跟我说一声。", "sad", "lean", None),
        ("哈哈，笑得我也跟着乐起来了～", "happy", "bounce", None),
        ("好呀！", "happy", "bounce", None),
        ("我笑了。", "happy", None, "sparkle"),
        ("为什么图书馆里最闹？因为书都太沉了，谁也不想碰。", "happy", "sway", None),
        ("你好，主人～", "smile", "nod", None),
        ("谢谢你呀。", "smile", "nod", None),
        ("人家才没有害羞呢……", "shy", "shy", None),
        ("哼，不理你了！", "angry", "shake", "anger"),
        ("哇，真的吗？好厉害！", "surprised", "surprise", None),
        ("晚安，做个好梦。", "sleepy", "doze", None),
        ("额，我无语了。", "speechless", None, "sweat"),
        ("让我想想，这是为什么呢？", "thinking", "think", None),
        # P6.3：动作库里的 cheer / peek 首次接入服务端语义导演
        ("加油，你一定可以的！", "happy", "cheer", None),
        ("我来啦，让我看看～", "smile", "peek", None),
        # P6.3：否定式安慰边界，不能被“难过/生气/担心”抢成负面或生气
        ("别难过，我一直都在。", "sad", "lean", None),
        ("别生气啦，我会陪着你的。", "sad", "lean", None),
        ("不要担心，慢慢来。", "sad", "lean", None),
    ],
)
def test_classify_common_cues(text, emote, act, fx):
    plan = classify_performance(text)
    assert plan is not None
    assert plan.get("emote") == emote
    assert plan.get("act") == act
    assert plan.get("fx") == fx


def test_neutral_text_returns_none_for_director_default():
    assert classify_performance("今天周五，多云转晴。") is None
    assert classify_performance("   ") is None
    assert classify_performance("") is None


def test_all_outputs_are_in_catalog_whitelist():
    samples = [
        "我的眼角有点热，主人你别哭呀。", "哈哈，笑得我也跟着乐起来了～", "我笑了。",
        "为什么天会下雨？因为云太重了。", "你好，主人～", "谢谢你呀。", "人家好害羞……",
        "气死我了！", "哇，真的吗？", "晚安，好困。", "无语，随便吧。", "为什么呢？",
    ]
    for s in samples:
        p = classify_performance(s)
        if p is None:
            continue
        if "emote" in p:
            assert p["emote"] in MODEL_EMOTIONS, (s, p)
        if "act" in p:
            assert p["act"] in ACTIONS, (s, p)
        if "fx" in p:
            assert p["fx"] in FX, (s, p)


def test_joke_beats_question_cue():
    # “为什么…？因为…”是笑话结构，不应被“为什么/？”拉去 thinking
    plan = classify_performance("为什么图书馆里最闹？因为书都太沉了，谁也不想碰。")
    assert plan == {"emote": "happy", "act": "sway"}


def test_comfort_wins_over_greeting_word():
    # “主人”是招呼词，但整句在安慰不要哭，不能让招呼压过难过
    plan = classify_performance("我的眼角有点热，主人你别哭呀。")
    assert plan["emote"] == "sad" and plan["act"] == "shake"


def test_comfort_reply_beats_greeting_happy_word():
    # 实测召回：用户说难过，模型回“好呀，主人，靠一靠～我在这儿。”
    # 不能因为“好呀”判成开心蹦跳，应识别成安慰（难过底色 + 凑近）
    plan = classify_performance("好呀，主人，靠一靠～我在这儿。")
    assert plan == {"emote": "sad", "act": "lean"}


# ---------------------------------------------------------------- P5.3 句级微动作

@pytest.mark.parametrize(
    ("seq", "text", "emote", "want"),
    [
        (0, "你想继续吗？", "thinking", None),      # 首段由整轮主表演负责
        (1, "", "happy", None),
        (1, "嗯", "happy", None),
        (1, "晚安，做个好梦。", "sleepy", None),    # 困倦时不做轻快小动作
        (1, "你想继续吗？", "thinking", "tilt"),
        (1, "好不好？", "sad", "tilt"),             # 疑问语气优先于情绪
        (1, "我会一直陪着你。", "sad", "nod"),
        (2, "太好了！", "happy", "nod"),
        (1, "人家害羞啦。", "shy", "tilt"),
        (2, "哼，不理你了！", "angry", "nod"),
        (1, "今天周五，多云转晴。", None, "nod"),
        (2, "明天也是周末。", None, "tilt"),
        (3, "后天还能休息。", None, "sway"),
        (4, "大后天也轻松。", None, "nod"),
    ],
)
def test_pick_micro_actions(seq, text, emote, want):
    assert pick_micro(seq, text, emote) == want


def test_pick_micro_outputs_are_known_whitelist():
    for seq in range(0, 8):
        for text in ("你想继续吗？", "太好了！", "我会一直陪着你。", "今天周五。"):
            v = pick_micro(seq, text, None)
            assert v in (None, "nod", "tilt", "sway")


# ---------------------------------------------------------------- P6.3 分镜语义与锚点边界

def test_anchor_for_action_does_not_match_inside_yaobuyao_question():
    """“要不要”是疑问，不是否定劝阻的“不要”。"""
    assert anchor_for_action("周末要不要出门？", "shake") is None
    assert anchor_for_action("好吧，不要哭。", "shake") == 3


def test_comfort_negation_action_anchors_to_phrase():
    assert anchor_for_action("别难过，我一直都在。", "lean") == 0
    assert anchor_for_action("别生气啦，我会陪着你的。", "lean") == 0
