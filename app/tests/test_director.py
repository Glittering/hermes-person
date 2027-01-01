"""P1.4 Director：状态机 + 事件→表演映射 + 内联标签流式剥离（纯逻辑单测）。"""
import logging

import pytest

from app.catalog import ACTIONS, FX, MODEL_EMOTIONS, TILT
from app.director import Director


def types(msgs):
    return [m["type"] for m in msgs]


def rigs(msgs):
    return [m["cmd"] for m in msgs if m["type"] == "rig"]


def deltas(msgs):
    return "".join(m["delta"] for m in msgs if m["type"] == "assistant.delta")


def started_director(**kw):
    d = Director(**kw)
    d.on_chat("hi")
    d.set_run_id("r1")
    return d


# ---------------------------------------------------------------- 基本流程

def test_chat_start_triggers_thinking_and_think_act():
    d = Director()
    msgs = d.on_chat("你好")
    assert msgs == [
        {"type": "status", "state": "thinking", "run_id": None},
        {"type": "rig", "cmd": {"act": "think", "emote": "thinking"}},
    ]
    assert d.state == "thinking"


def test_delta_speaking_once_then_completed_sequence():
    d = started_director()
    m1 = d.on_frame({"event": "message.delta", "delta": "你好呀", "_seq": 1})
    assert m1 == [
        {"type": "status", "state": "speaking", "run_id": "r1"},
        {"type": "assistant.delta", "delta": "你好呀"},
    ]
    # 后续 delta 不再重复发 speaking
    assert d.on_frame({"event": "message.delta", "delta": "，今天"}) == [{"type": "assistant.delta", "delta": "，今天"}]
    # run.started（实测流里没有）不产生重复消息
    assert d.on_frame({"event": "run.started", "run_id": "r1"}) == []
    m = d.on_frame({"event": "run.completed", "run_id": "r1", "output": "你好呀，今天"})
    # 无模型 emote 标签：服务端语义兜底给“微笑+点头”，本轮已有 act 则不再补收尾 nod
    assert m == [
        {"type": "rig", "cmd": {"emote": "smile", "act": "nod"}},
        {"type": "assistant.done", "text": "你好呀，今天", "cues": [
            {"kind": "emote", "value": "smile", "offset": 0},
            {"kind": "act", "value": "nod", "offset": 0},
        ]},
        {"type": "status", "state": "idle", "run_id": "r1"},
    ]
    assert d.state == "idle"


def test_ignores_frames_of_other_run():
    d = started_director()
    assert d.on_frame({"event": "message.delta", "run_id": "other", "delta": "x"}) == []
    assert d.on_frame({"event": "run.completed", "run_id": "other"}) == []


def test_ignored_event_types_produce_nothing():
    d = started_director()
    for name in ("message.interim", "reasoning.available", "subagent.start",
                 "subagent.complete", "replay.truncated", "run.queued", "run.stopping", "run.steered"):
        assert d.on_frame({"event": name, "run_id": "r1"}) == []


# ---------------------------------------------------------------- P6.1 剧本锚点

def test_script_cues_anchor_to_clean_text_offsets():
    d = started_director()
    m = d.on_frame({"event": "message.delta",
                    "delta": "[emote:sad][act:lean]委屈就说给我听，[emote:shy]我先不急着哭。"})
    assert deltas(m) == "委屈就说给我听，我先不急着哭。"
    assert d.cues == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 0},
        {"kind": "emote", "value": "shy", "offset": 8},
    ]


def test_script_cues_skip_space_normalize_alias_and_drop_invalid(caplog):
    d = started_director()
    with caplog.at_level(logging.WARNING, logger="hermes_person.director"):
        m = d.on_frame({"event": "message.delta",
                        "delta": "好呀，[emote:question] 我想想 [act:fly][emote:nope] 嗯"})
    assert deltas(m) == "好呀， 我想想 嗯"
    # 别名归一为合法 emote；标签后的前导空格不算锚点，偏移指向真正开始的「我」
    assert d.cues == [{"kind": "emote", "value": "thinking", "offset": 4}]
    assert any("fly" in r.message or "nope" in r.message for r in caplog.records)


def test_script_cues_only_keep_accepted_tags_and_reset_each_turn():
    d = started_director()
    d.on_frame({"event": "message.delta", "delta": "[act:nod]你好 [act:sway]再见"})
    assert d.cues == [{"kind": "act", "value": "nod", "offset": 0}]  # 单轮只采纳第一个 act

    d.on_chat("下一轮")
    assert d.cues == []
    d.set_run_id("r2")
    msgs = d.on_frame({"event": "message.delta", "delta": "收到。"})
    msgs += d.on_frame({"event": "run.completed", "run_id": "r2"})
    done = next(m for m in msgs if m["type"] == "assistant.done")
    # P6.2：即使模型没写标签，done 也带服务端导演为干净正文生成的分镜
    assert done["cues"] == [
        {"kind": "emote", "value": "smile", "offset": 0},
        {"kind": "act", "value": "nod", "offset": 0},
    ]


def test_done_message_carries_script_cue_timeline():
    d = started_director()
    d.on_frame({"event": "message.delta", "delta": "[emote:sad]别难过，[act:lean]我陪着你。"})
    msgs = d.on_frame({"event": "run.completed", "run_id": "r1"})
    done = next(m for m in msgs if m["type"] == "assistant.done")
    assert done["text"] == "别难过，我陪着你。"
    # P6.3：否定式安慰“别难过”本身也是凑近安抚锚点（此前只锚到“难过” offset 1）
    assert done["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 0},
    ]


# ---------------------------------------------------------------- 标签剥离

def test_inline_tags_become_rig_messages_and_strip_from_text():
    d = started_director()
    m = d.on_frame({"event": "message.delta", "delta": "[emote:happy][act:bounce][fx:sparkle] 好呀！"})
    assert types(m) == ["status", "rig", "rig", "rig", "assistant.delta"]
    assert rigs(m) == [{"emote": "happy"}, {"act": "bounce"}, {"fx": "sparkle"}]
    assert deltas(m) == "好呀！"  # 标签后的前导空格被吃掉
    assert d.text == "好呀！"


def test_tag_split_across_deltas():
    d = started_director()
    m1 = d.on_frame({"event": "message.delta", "delta": "[emo"})
    assert types(m1) == ["status"]  # 暂存，不产出文本
    m2 = d.on_frame({"event": "message.delta", "delta": "te:happy] 你好"})
    assert rigs(m2) == [{"emote": "happy"}]
    assert deltas(m2) == "你好"


def test_unclosed_tail_flushed_at_stream_end():
    d = Director()
    d.on_chat("hi")
    d.set_run_id("r1")
    m1 = d.on_frame({"event": "message.delta", "delta": "前缀 [emo"})
    assert deltas(m1) == "前缀 "
    m2 = d.on_frame({"event": "run.completed", "run_id": "r1"})
    # 流终 flush 的残尾先作为 delta 吐出，再补默认微笑 / nod / done / idle
    assert types(m2) == ["assistant.delta", "rig", "rig", "assistant.done", "status"]
    assert m2[0]["delta"] == "[emo"
    assert m2[3]["text"] == "前缀 [emo"


def test_long_unclosed_or_long_value_released_as_text():
    d = started_director()
    tail = "[emote:" + "a" * 40
    m = d.on_frame({"event": "message.delta", "delta": "看 " + tail})
    assert deltas(m) == "看 " + tail

    d2 = started_director()
    long_val = "[emote:" + "a" * 20 + "] 哦"   # 值长 20 > 16 → 不是标签，原样文本
    m2 = d2.on_frame({"event": "message.delta", "delta": long_val})
    assert deltas(m2) == long_val


def test_unknown_type_passes_as_text_invalid_value_dropped(caplog):
    d = started_director()
    with caplog.at_level(logging.WARNING, logger="hermes_person.director"):
        m = d.on_frame({"event": "message.delta", "delta": "[foo:bar] 你好 [emote:nope] 世界"})
    assert deltas(m) == "[foo:bar] 你好 世界"
    assert rigs(m) == []
    assert any("nope" in r.message for r in caplog.records)


def test_invalid_values_and_model_whitelist(caplog):
    d = started_director()
    with caplog.at_level(logging.WARNING, logger="hermes_person.director"):
        m = d.on_frame({"event": "message.delta",
                        "delta": "[emote:talk] 嗯 [act:fly] [fx:boom] [tilt:abc] 好"})
    assert rigs(m) == []           # talk 不开放给模型；act/fx 非白名单；tilt 非数字
    assert deltas(m) == "嗯 好"
    assert len(caplog.records) >= 4


def test_tilt_clamped_and_float_ok():
    d = started_director()
    assert rigs(d.on_frame({"event": "message.delta", "delta": "[tilt:99] x"})) == [{"tilt": float(TILT["max"])}]
    assert rigs(d.on_frame({"event": "message.delta", "delta": "[tilt:-99] x"})) == [{"tilt": float(TILT["min"])}]
    assert rigs(d.on_frame({"event": "message.delta", "delta": "[tilt:3.5] x"})) == [{"tilt": 3.5}]


def test_single_act_per_run_and_last_emote_wins():
    d = started_director()
    m1 = d.on_frame({"event": "message.delta", "delta": "[act:bounce][emote:happy] 跳"})
    m2 = d.on_frame({"event": "message.delta", "delta": "[act:cheer][emote:shy] 再跳"})
    m3 = d.on_frame({"event": "message.delta", "delta": "[fx:heart][fx:sparkle] 完"})
    assert rigs(m1) == [{"act": "bounce"}, {"emote": "happy"}]
    assert rigs(m2) == [{"emote": "shy"}]            # 第二个 act 被丢弃；emote 逐个执行、最后一个生效
    assert rigs(m3) == [{"fx": "heart"}, {"fx": "sparkle"}]
    assert deltas(m1 + m2 + m3) == "跳 再跳 完"


def test_catalog_whitelists_used():
    # 白名单来源就是 catalog（防止 director 写死一套）
    assert set(MODEL_EMOTIONS) == {"smile", "neutral", "happy", "shy", "surprised", "sad",
                                   "angry", "thinking", "speechless", "sleepy"}
    assert len(ACTIONS) == 12 and len(FX) == 9


# ---------------------------------------------------------------- 工具事件

def test_tool_events_and_lean_throttle():
    clock = {"t": 100.0}
    d = Director(clock=lambda: clock["t"])
    d.on_chat("x")
    d.set_run_id("r1")
    m = d.on_frame({"event": "tool.started", "tool": "terminal", "preview": "echo hi", "tool_call_id": "c1"})
    assert types(m) == ["tool", "rig"]
    assert m[0] == {"type": "tool", "phase": "started", "tool": "terminal", "preview": "echo hi"}
    assert m[1]["cmd"] == {"act": "lean"}

    clock["t"] = 101.0  # 2.5s 内不重复 lean
    m2 = d.on_frame({"event": "tool.started", "tool": "browser", "preview": "", "tool_call_id": "c2"})
    assert types(m2) == ["tool"]

    clock["t"] = 103.6  # 超过 2.5s 再次触发
    m3 = d.on_frame({"event": "tool.started", "tool": "terminal", "preview": "x", "tool_call_id": "c3"})
    assert types(m3) == ["tool", "rig"] and m3[1]["cmd"] == {"act": "lean"}

    m4 = d.on_frame({"event": "tool.completed", "tool": "terminal", "duration": 1.2, "error": True, "tool_call_id": "c3"})
    assert m4 == [
        {"type": "tool", "phase": "completed", "tool": "terminal", "error": True, "duration": 1.2},
        {"type": "rig", "cmd": {"emote": "sad", "fx": "sweat"}},
    ]
    m5 = d.on_frame({"event": "tool.completed", "tool": "terminal", "duration": 0.5, "error": False, "tool_call_id": "c1"})
    assert m5 == [{"type": "tool", "phase": "completed", "tool": "terminal", "error": False, "duration": 0.5}]


def test_new_chat_resets_per_run_flags():
    d = started_director()
    d.on_frame({"event": "message.delta", "delta": "[act:bounce] 一"})
    d.on_frame({"event": "run.completed", "run_id": "r1"})
    d.on_chat("再来")
    d.set_run_id("r2")
    m = d.on_frame({"event": "message.delta", "delta": "[act:cheer] 二"})
    assert rigs(m) == [{"act": "cheer"}]  # 新 run 的 act 重新可用


# ---------------------------------------------------------------- 失败 / 打断 / 错误

def test_run_failed_sequence():
    d = started_director()
    d.on_frame({"event": "message.delta", "delta": "半句"})
    m = d.on_frame({"event": "run.failed", "run_id": "r1", "error": "boom"})
    assert types(m) == ["assistant.done", "run.error", "rig", "status"]
    assert m[0]["text"] == "半句"
    assert "boom" in m[1]["message"]
    assert m[2]["cmd"] == {"emote": "speechless", "fx": "sweat"}
    assert m[3] == {"type": "status", "state": "idle", "run_id": "r1"}
    assert d.state == "idle"


def test_run_cancelled_sequence():
    d = started_director()
    m = d.on_frame({"event": "run.cancelled", "run_id": "r1", "interrupted": True})
    assert types(m) == ["rig", "status"]           # 没有文本 → 不发 done
    assert m[0]["cmd"] == {"emote": "speechless", "fx": "sweat"}
    assert m[1] == {"type": "status", "state": "idle", "run_id": "r1"}


def test_on_stop_idle_neutral_and_discards_buffer():
    d = started_director()
    d.on_frame({"event": "message.delta", "delta": "说到一半 [emo"})
    m = d.on_stop()
    assert m == [
        {"type": "status", "state": "idle", "run_id": "r1"},
        {"type": "rig", "cmd": {"emote": "neutral"}},
    ]
    assert d.state == "idle"
    assert d._buf == ""
    # stop 之后残留 delta 也不该再产出文本
    assert d.on_frame({"event": "message.delta", "delta": "残余"}) == []


def test_on_error_sequence():
    d = Director()
    d.on_chat("x")
    d.set_run_id("r1")
    m = d.on_error("ConnectError: refused")
    assert types(m) == ["run.error", "rig", "status"]
    assert "ConnectError" in m[0]["message"]
    assert m[1]["cmd"] == {"emote": "speechless", "fx": "sweat"}
    assert m[2]["state"] == "idle"


# ---------------------------------------------------------------- P1.5 预留：TTS 等待 playback.done

def test_tts_enabled_waits_for_playback_done():
    d = Director(tts_enabled=True)
    d.on_chat("x")
    d.set_run_id("r1")
    d.note_tts_segment()
    d.on_frame({"event": "message.delta", "delta": "第一句。第二句。"})
    m = d.on_frame({"event": "run.completed", "run_id": "r1"})
    # P6.2：TTS 开启时正文表演不即时抢演；done 带服务端分镜（表情在首段开播时生效），仍等 playback.done 收尾
    assert m == [
        {"type": "assistant.done", "text": "第一句。第二句。", "cues": [
            {"kind": "emote", "value": "smile", "offset": 0},
        ]},
    ]
    assert d.state == "speaking"

    assert d.on_playback_done("other_run") == []   # 非本轮忽略
    m2 = d.on_playback_done("r1")
    assert m2 == [
        {"type": "rig", "cmd": {"act": "nod"}},
        {"type": "status", "state": "idle", "run_id": "r1"},
    ]
    assert d.state == "idle"
    assert d.on_playback_done("r1") == []          # 已 idle 不重复


def test_tts_enabled_without_segments_finishes_immediately():
    d = Director(tts_enabled=True)
    d.on_chat("x")
    d.set_run_id("r1")
    m = d.on_frame({"event": "run.completed", "run_id": "r1"})
    assert types(m) == ["rig", "assistant.done", "status"]


# ---------------------------------------------------------------- P5.2 服务端语义兜底

def test_fallback_fills_missing_model_tags_on_first_sentence():
    d = started_director()
    m = d.on_frame({"event": "message.delta", "delta": "我的眼角有点热，主人你别哭呀。"})
    assert types(m) == ["status", "assistant.delta", "rig"]
    assert rigs(m) == [{"emote": "sad", "act": "shake", "fx": "sweat"}]
    # 后续句子不再重复发兜底表演
    assert rigs(d.on_frame({"event": "message.delta", "delta": "我会陪着你的。"})) == []
    done = d.on_frame({"event": "run.completed", "run_id": "r1"})
    assert rigs(done) == [{"act": "nod"}]
    assert done[-1] == {"type": "status", "state": "idle", "run_id": "r1"}


def test_fallback_waits_until_sentence_end_or_16_chars():
    d = started_director()
    assert rigs(d.on_frame({"event": "message.delta", "delta": "我的眼角"})) == []
    assert rigs(d.on_frame({"event": "message.delta", "delta": "有点热"})) == []
    m = d.on_frame({"event": "message.delta", "delta": "，真的好难过。"})
    assert rigs(m) == [{"emote": "sad", "act": "lean", "fx": "sweat"}]


def test_semantic_plan_overrides_wrong_model_emote():
    # 语义导演以正文为准：模型把安慰写成 [emote:smile] 时，按正文纠正成 sad
    d = started_director()
    m = d.on_frame({"event": "message.delta", "delta": "[emote:smile] 我的眼角有点热，主人你别哭呀。"})
    assert rigs(m) == [{"emote": "smile"}, {"emote": "sad", "act": "shake", "fx": "sweat"}]
    done = d.on_frame({"event": "run.completed", "run_id": "r1"})
    assert rigs(done) == [{"act": "nod"}]


def test_semantic_plan_same_as_model_tags_emits_no_extra_rigs():
    d = started_director()
    m = d.on_frame({"event": "message.delta", "delta": "[act:shy][emote:shy] 人家害羞啦。"})
    assert rigs(m) == [{"act": "shy"}, {"emote": "shy"}]
    done = d.on_frame({"event": "run.completed", "run_id": "r1"})
    assert rigs(done) == [{"act": "nod"}]


def test_real_comfort_turn_overrides_model_happy_to_sad_without_duplicate_lean():
    # 2027-01-01 实测召回：用户说累，模型原文 [act:lean][emote:happy] 累了就放下来，主人，我抱你～
    d = started_director()
    m = d.on_frame({"event": "message.delta",
                    "delta": "[act:lean] [emote:happy] 累了就放下来，主人，我抱你～"})
    assert rigs(m) == [{"act": "lean"}, {"emote": "happy"}, {"emote": "sad"}]  # 不重复发 lean
    assert d._last_emote == "sad" and d._last_act == "lean"


def test_invalid_emote_aliases_question_and_think_are_normalized():
    d = started_director()
    m = d.on_frame({"event": "message.delta", "delta": "[emote:question] 这是什么呢？"})
    # 别名转成合法 thinking+think；正文语义同为疑惑，不重复发
    assert rigs(m) == [{"emote": "thinking", "act": "think"}]
    d.on_frame({"event": "run.completed", "run_id": "r1"})

    d2 = started_director()
    m2 = d2.on_frame({"event": "message.delta", "delta": "[emote:think] 这是为什么呢？"})
    assert rigs(m2) == [{"emote": "thinking", "act": "think"}]


def test_explicit_act_without_emote_gets_fallback_emote_only():
    d = started_director()
    m = d.on_frame({"event": "message.delta", "delta": "[act:bounce] 好呀！"})
    assert rigs(m) == [{"act": "bounce"}, {"emote": "happy"}]   # act 已被模型用掉，不再补 act/fx


def test_neutral_reply_gets_default_smile_at_completion():
    d = started_director()
    assert rigs(d.on_frame({"event": "message.delta", "delta": "今天周五，多云转晴。"})) == []
    m = d.on_frame({"event": "run.completed", "run_id": "r1"})
    assert rigs(m) == [{"emote": "smile"}, {"act": "nod"}]


def test_short_reply_fallback_at_completion_skips_duplicate_nod():
    d = started_director()
    assert rigs(d.on_frame({"event": "message.delta", "delta": "好的"})) == []
    m = d.on_frame({"event": "run.completed", "run_id": "r1"})
    assert rigs(m) == [{"emote": "smile", "act": "nod"}]        # 兜底已含 nod，不立刻再 nod 一次
    assert types(m) == ["rig", "assistant.done", "status"]


def test_fallback_triggers_at_16_chars_without_sentence_end():
    d = started_director()
    m = d.on_frame({"event": "message.delta", "delta": "今天心情真的超级特别开心呀好想和你分享"})
    assert len(d.text) == 19
    assert rigs(m) == [{"emote": "happy", "act": "bounce"}]


# ---------------------------------------------------------------- P5.3 跨轮 mood / 句级微动作

def _reply(d, run_id, text):
    """在同一位 Director 上跑一轮文字回复，返回全部 rig 指令（不启用 TTS）。"""
    out = d.on_chat("继续")
    d.set_run_id(run_id)
    out += d.on_frame({"event": "message.delta", "run_id": run_id, "delta": text})
    out += d.on_frame({"event": "run.completed", "run_id": run_id})
    return rigs(out)


def test_mood_carries_into_next_neutral_reply_then_decays():
    d = Director()
    r1 = _reply(d, "r1", "我的眼角有点热，主人你别哭呀。")
    assert any(r.get("emote") == "sad" for r in r1)
    assert d._mood == "sad" and d._mood_left == 2

    # 下一轮中性内容：不立刻切回微笑，而是延续上一轮难过底色
    r2 = _reply(d, "r2", "今天周五，多云转晴。")
    assert any(r.get("emote") == "sad" for r in r2)
    assert not any(r.get("emote") == "smile" for r in r2)
    assert d._mood == "sad" and d._mood_left == 1

    # 第二个中性回合仍保留短暂余韵，随后衰减
    r3 = _reply(d, "r3", "明天也是周末。")
    assert any(r.get("emote") == "sad" for r in r3)
    assert d._mood is None and d._mood_left == 0

    # 余韵用尽后回到默认微笑
    r4 = _reply(d, "r4", "后天也轻松。")
    assert any(r.get("emote") == "smile" for r in r4)
    assert not any(r.get("emote") == "sad" for r in r4)


def test_new_strong_emotion_replaces_carried_mood():
    d = Director()
    _reply(d, "r1", "我的眼角有点热，主人你别哭呀。")
    assert d._mood == "sad"
    r2 = _reply(d, "r2", "哈哈，笑得我也跟着乐起来了～")
    assert any(r.get("emote") == "happy" for r in r2)
    assert d._mood == "happy" and d._mood_left == 2
    r3 = _reply(d, "r3", "今天周五，多云转晴。")
    assert any(r.get("emote") == "happy" for r in r3)
    assert not any(r.get("emote") == "smile" for r in r3)


def test_carried_mood_overrides_model_uncertain_smile_on_neutral_text():
    # 模型收到“不确定选 smile”指令，常在普通文本上贴 [emote:smile]；此时不能让默认微笑冲掉余韵
    d = Director()
    _reply(d, "r1", "我的眼角有点热，主人你别哭呀。")
    _reply(d, "r2", "[emote:smile] 今天周五，多云转晴。")
    assert d._last_emote == "sad"
    assert d._mood_left == 1
    assert d._mood == "sad"

    # 模型给出强情绪（非 smile/neutral）则可信，会替换 mood
    d2 = Director()
    _reply(d2, "r1", "我的眼角有点热，主人你别哭呀。")
    r = _reply(d2, "r2", "[emote:happy] 今天周五，多云转晴。")
    assert any(x.get("emote") == "happy" for x in r)
    assert d2._mood == "happy" and d2._mood_left == 2


def test_mood_survives_thinking_phase_and_stop_does_not_set_mood():
    d = Director()
    _reply(d, "r1", "我的眼角有点热，主人你别哭呀。")
    d.on_chat("继续")
    assert d._mood == "sad" and d._mood_left == 2   # 新一轮思考不清空 mood
    d.set_run_id("r2")
    d.on_stop()
    assert d._mood == "sad" and d._mood_left == 2   # stop 不写入新 mood / 不消耗余韵
    r3 = _reply(d, "r3", "今天周五，多云转晴。")
    assert any(r.get("emote") == "sad" for r in r3)


def test_micro_for_segment_uses_seq_text_and_current_emote():
    d = started_director()
    assert d.micro_for_segment(0, "我会一直陪着你。") is None
    assert d.micro_for_segment(1, "你想继续吗？") == "tilt"
    # 喂入难过语义后，后续陈述句用轻点头安抚
    d.on_frame({"event": "message.delta", "delta": "我的眼角有点热，主人你别哭呀。"})
    assert d.micro_for_segment(1, "我会一直陪着你。") == "nod"
    assert d.micro_for_segment(2, "你先别难过。") == "nod"
    # 非难过中性文本按 seq 轮换
    d2 = started_director()
    assert [d2.micro_for_segment(i, "今天周五，多云转晴。") for i in (1, 2, 3, 4)] == [
        "nod", "tilt", "sway", "nod",
    ]
