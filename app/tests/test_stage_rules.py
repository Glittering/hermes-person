"""P5.2 服务端舞台语义兜底：纯规则分类器单测（不依赖模型标签）。"""
import pytest

from app.catalog import ACTIONS, FX, MODEL_EMOTIONS
from app.stage_rules import classify_performance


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
