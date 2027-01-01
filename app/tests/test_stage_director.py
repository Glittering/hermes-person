"""P6.2 服务端具身导演：干净台词协议 + 服务端生成分镜锚点 + TTS 段映射（测试先行）。"""
from app.catalog import ACTIONS, FX, MODEL_EMOTIONS
from app.director import STAGE_INSTRUCTIONS, Director
from app.stage_rules import build_stage_cues, anchor_for_action


def _started(**kw):
    d = Director(**kw)
    d.on_chat("用户消息")
    d.set_run_id("r1")
    return d


def test_clean_speech_instructions_do_not_ask_model_to_write_tags():
    """新方向：模型只输出干净台词，表演分镜由服务端导演生成。"""
    assert len(STAGE_INSTRUCTIONS) <= 300
    assert "只输出" in STAGE_INSTRUCTIONS and "台词" in STAGE_INSTRUCTIONS
    assert "方括号" in STAGE_INSTRUCTIONS or "标签" in STAGE_INSTRUCTIONS
    for marker in ("[emote:", "[act:", "[fx:", "[tilt:"):
        assert marker not in STAGE_INSTRUCTIONS
    for token in ACTIONS + FX + MODEL_EMOTIONS:
        assert token not in STAGE_INSTRUCTIONS, f"干净台词提示不应再列表演白名单: {token}"


def test_build_stage_cues_anchors_act_to_trigger_phrase():
    text = "别哭，我陪着你。"
    cues = build_stage_cues(text, {"emote": "sad", "act": "lean"})
    assert cues == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": text.index("我陪着你")},
    ]


def test_build_stage_cues_includes_fx_and_anchors_to_actual_words():
    text = "我的眼角有点热，主人你别哭呀。"
    cues = build_stage_cues(text, {"emote": "sad", "act": "shake", "fx": "sweat"})
    assert cues == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "fx", "value": "sweat", "offset": 0},
        {"kind": "act", "value": "shake", "offset": text.index("别哭")},
    ]


def test_question_think_action_anchors_to_question_phrase():
    text = "周末要不要出门？"
    assert anchor_for_action(text, "think") == text.index("要不要")
    cues = build_stage_cues(text, {"emote": "thinking", "act": "think"})
    assert cues[-1] == {"kind": "act", "value": "think", "offset": text.index("要不要")}


def test_build_stage_cues_without_trigger_falls_back_to_start():
    text = "嗯。"
    cues = build_stage_cues(text, {"emote": "smile", "act": "nod"})
    assert cues == [
        {"kind": "emote", "value": "smile", "offset": 0},
        {"kind": "act", "value": "nod", "offset": 0},
    ]


def test_segment_cues_emote_once_and_act_waits_for_spoken_phrase():
    d = _started(tts_enabled=True)
    d.on_frame({"event": "message.delta", "delta": "别哭，我陪着你。"})
    first = d.segment_cues(0, "别哭，")
    second = d.segment_cues(1, "我陪着你。")
    third = d.segment_cues(2, "还有我在。")
    assert first == [{"kind": "emote", "value": "sad", "offset": 0}]
    assert second == [{"kind": "act", "value": "lean", "offset": 0}]
    assert third == []


def test_single_segment_cues_carry_in_segment_offset():
    d = _started(tts_enabled=True)
    d.on_frame({"event": "message.delta", "delta": "别哭，我陪着你。"})
    assert d.segment_cues(0, "别哭，我陪着你。") == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 3},
    ]


def test_segment_cues_emit_emote_change_when_plan_resolves_later():
    """流式先到中性前半句、后到疑问句：方案落定后在新段首补发表情切换。"""
    d = _started(tts_enabled=True)
    d.on_frame({"event": "message.delta", "delta": "今天多云，风有点大。"})
    assert d.segment_cues(0, "今天多云，风有点大。") == [
        {"kind": "emote", "value": "neutral", "offset": 0},
    ]
    d.on_frame({"event": "message.delta", "delta": "周末要不要出门？"})
    assert d.segment_cues(1, "周末要不要出门？") == [
        {"kind": "emote", "value": "thinking", "offset": 0},
        {"kind": "act", "value": "think", "offset": 2},
    ]


def test_build_stage_cues_multi_sentence_emotion_shift():
    """P6.3：安慰后转成疑问，在一轮分镜里产生第二个情绪节拍与锚定动作。"""
    text = "别哭，我陪着你。周末要不要一起出门？"
    cues = build_stage_cues(text, {"emote": "sad", "act": "lean"})
    assert cues == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": text.index("我陪着你")},
        {"kind": "emote", "value": "thinking", "offset": text.index("周末")},
        {"kind": "act", "value": "think", "offset": text.index("要不要")},
    ]


def test_segment_cues_switch_emote_on_later_sentence_beat():
    """P6.3：TTS 分段与 build_stage_cues 的多拍分镜保持一致。"""
    d = _started(tts_enabled=True)
    d.on_frame({"event": "message.delta", "delta": "别哭，我陪着你。周末要不要一起出门？"})
    assert d.segment_cues(0, "别哭，我陪着你。") == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 3},
    ]
    assert d.segment_cues(1, "周末要不要一起出门？") == [
        {"kind": "emote", "value": "thinking", "offset": 0},
        {"kind": "act", "value": "think", "offset": 2},
    ]


def test_incomplete_comma_clause_does_not_trigger_local_beat():
    """半句（逗号结尾）不按本地语义另起节拍，避免“好呀，”把安慰底色抢成开心。"""
    d = _started(tts_enabled=True)
    d.on_frame({"event": "message.delta", "delta": "别哭，我陪着你。周末要不要一起出门？"})
    assert d.segment_cues(0, "别哭，") == [{"kind": "emote", "value": "sad", "offset": 0}]
    assert d.segment_cues(1, "我陪着你。") == [{"kind": "act", "value": "lean", "offset": 0}]
    assert d.segment_cues(2, "周末要不要一起出门？") == [
        {"kind": "emote", "value": "thinking", "offset": 0},
        {"kind": "act", "value": "think", "offset": 2},
    ]


def test_micro_suppressed_when_segment_has_act_cue():
    """P6.3：本段已有锚定主动作时分镜不再叠发 micro，避免开播即被主动作打断。"""
    d = _started(tts_enabled=True)
    assert d.micro_for_segment(2, "周末要不要出门？", has_act=True) is None
    assert d.micro_for_segment(2, "周末要不要出门？") == "tilt"


def test_tts_enabled_defers_content_rig_and_done_carries_stage_cues():
    d = _started(tts_enabled=True)
    d.note_tts_segment()
    m = d.on_frame({"event": "message.delta", "delta": "别哭，我陪着你。"})
    assert [x["type"] for x in m] == ["status", "assistant.delta"]     # 文本到达不再立刻抢演
    assert d.segment_cues(0, "别哭，我陪着你。") == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 3},
    ]
    tail = d.on_frame({"event": "run.completed", "run_id": "r1"})
    done = next(x for x in tail if x["type"] == "assistant.done")
    assert done["cues"] == [
        {"kind": "emote", "value": "sad", "offset": 0},
        {"kind": "act", "value": "lean", "offset": 3},
    ]
    assert not any(x["type"] == "rig" for x in tail)                    # 等音频播完再收尾
    assert d.on_playback_done("r1") == [
        {"type": "rig", "cmd": {"act": "nod"}},
        {"type": "status", "state": "idle", "run_id": "r1"},
    ]


def test_model_tags_are_stripped_but_do_not_override_stage_director():
    d = _started(tts_enabled=True)
    m = d.on_frame({"event": "message.delta", "delta": "[emote:happy]别哭，我陪着你。"})
    assert "".join(x["delta"] for x in m if x["type"] == "assistant.delta") == "别哭，我陪着你。"
    assert not any(x["type"] == "rig" for x in m)
    assert d.segment_cues(0, "别哭，我陪着你。")[0] == {"kind": "emote", "value": "sad", "offset": 0}


def test_stage_cues_always_use_catalog_whitelist():
    samples = [
        "我的眼角有点热，主人你别哭呀。", "听起来好难过，抱抱你。", "哈哈，笑得我也跟着乐起来了～",
        "为什么图书馆里最闹？因为书都太沉了，谁也不想碰。", "你好，主人～", "谢谢你呀。",
        "人家才没有害羞呢……", "哼，不理你了！", "哇，真的吗？好厉害！", "晚安，做个好梦。",
        "额，我无语了。", "让我想想，这是为什么呢？", "今天天气不错。",
        "加油，你一定可以的！", "我来啦，让我看看～",
    ]
    for s in samples:
        d = _started(tts_enabled=True)
        d.on_frame({"event": "message.delta", "delta": s})
        d.on_frame({"event": "run.completed", "run_id": "r1"})
        cues = d.segment_cues(0, s) + [
            c for c in d._done_msg().get("cues", []) if c["kind"] == "act"
        ]
        for c in cues:
            if c["kind"] == "emote":
                assert c["value"] in MODEL_EMOTIONS, (s, c)
            elif c["kind"] == "act":
                assert c["value"] in ACTIONS, (s, c)
            elif c["kind"] == "fx":
                assert c["value"] in FX, (s, c)
