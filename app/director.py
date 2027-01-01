"""对话导演：Runs 事件流 + 正文内联标签 → 表演指令 / 前端消息。

纯逻辑、无 IO，便于单测（docs/开发计划.md §3.3）：
- 状态机：idle → thinking（on_chat 本地立即触发，实测 SSE 没有 run.started）→ speaking（首个 delta）→ idle
- 表演映射：chat→act:think+emote:thinking（思考底色持续到回复表演）；tool.started→按 catalog.TOOL_MOVES 映射动作
  （未命中回退 act:lean，同 run 2.5s 节流）；tool.completed(error)→emote:sad+fx:sweat；approval.request→
  approval 审批条消息 + act:tilt（P3.1）；run.completed→act:nod；run.failed/cancelled→emote:speechless+fx:sweat；
  stop→status idle + rig emote neutral
- P5.2 语义导演：首句末/16 字处用 app.stage_rules 分类器按正文定表演方案（正文优先，可纠正模型
  错误 emote/重复 act），流终无线索且模型没给合法 emote 则默认 emote:smile；emote 别名归一 thinking。
- P5.3 自然化：跨轮 mood 延续/衰减（强情绪结束后中性回复保留短暂余色，默认 TTL=2 轮）；长回复
  后续段在真正开播时触发轻量 micro 动作（nod/tilt/sway）；审批允许/拒绝后点头/摇头反馈。
- P6.1 剧本锚点：提示词要求模型把标签紧贴触发短语之前；解析时把合法标签记成
  `{"kind","value","offset"}` 时间表（offset = 干净正文中的字符起点，别名归一、前导空格跳过），
  `assistant.done.cues` 仅在模型写过剧本标签时附带；旧即时 rig 行为暂保留，P6.2 再交给播放时钟调度。
- 标签流式剥离：正文里的 `[emote|act|fx|tilt:值]` 立刻转成 rig 消息，不进气泡/朗读文本。
  未闭合的 `[` 尾巴（≤32 字符）暂存等下一个 delta；超长 / 非白名单类型当普通文本原样放行；非法值丢弃并 warn。
- 白名单（唯一来源 app/catalog.py）：emote 只开放 MODEL_EMOTIONS（talk/blink 不行）；act 每轮只采纳第一个；
  emote 立即逐个执行（最后一个生效）；fx 可多个；tilt 越界 clamp 到 [min, max]。
- P1.5 预留：tts_enabled=True 时 run.completed 不立即收尾（nod+idle），等前端 on_playback_done(run_id)。
"""
from __future__ import annotations

import logging
import math
import re
import time
from typing import Callable

from app import catalog as catalog_mod
from app.catalog import ACTIONS, FX, MODEL_EMOTIONS, TILT
from app.stage_rules import (
    anchor_for_action,
    build_stage_cues,
    classify_performance,
    pick_micro,
    sentence_beat,
)

log = logging.getLogger("hermes_person.director")

TAG_RE = re.compile(r"\[(emote|act|fx|tilt):([^\]]{1,16})\]")
TAG_TYPES = ("emote", "act", "fx", "tilt")
MAX_PENDING = 32
LEAN_THROTTLE_S = 2.5
APPROVAL_CHOICES = ("once", "session", "always", "deny")
APPROVAL_COMMAND_MAX = 600
APPROVAL_DESC_MAX = 300
EMOTE_ALIASES = {"question": "thinking", "think": "thinking", "疑问": "thinking"}
_SENTENCE_END_RE = re.compile(r"[。！？!?~～…\n]")
MOOD_CARRY_TURNS = 2
MOOD_EMOTES = ("sad", "happy", "shy", "angry", "surprised", "sleepy")


def _tool_move(tool: str) -> dict:
    """按 tool 名取 rig 指令（catalog.TOOL_MOVES 可配置；未知工具回退默认）。每次读模块属性保证运行时替换生效。"""
    moves = catalog_mod.TOOL_MOVES
    default = catalog_mod.TOOL_MOVE_DEFAULT
    move = moves.get((tool or "").lower(), default)
    return dict(move)


def _approval_request_id(frame: dict) -> str:
    """Hermes approval.request 的请求号：session-authority 模式叫 prompt_id，legacy 模式叫 request_id。"""
    return str(frame.get("prompt_id") or frame.get("request_id") or "")[:128]


def _build_stage_instructions() -> str:
    """P6.2 干净台词协议：模型只负责说人话，表演分镜由服务端具身导演按台词生成并用音频时钟执行。"""
    return (
        "像朋友口语聊天一样自然回复：先接住对方的情绪，再给简短、具体、有温度的回应。\n"
        "只输出你要说出口的台词；不要输出表情、动作、特效、角度或任何方括号标签——表演由服务端统一安排。"
    )

STAGE_INSTRUCTIONS = _build_stage_instructions()


def _rig(**cmd) -> dict:
    return {"type": "rig", "cmd": cmd}


class Director:
    def __init__(self, *, tts_enabled: bool = False, clock: Callable[[], float] = time.monotonic):
        self.tts_enabled = tts_enabled
        self._clock = clock
        self.run_id: str | None = None
        self.state = "idle"
        self.text = ""            # 已产出的纯文本（累计）
        self.tts_segments = 0     # 本轮 TTS 句数（P1.5 由 server 调 note_tts_segment）
        self._buf = ""
        self._clean_text = ""     # 已剥离标签的正文（供 P5.2 语义兜底分类）
        self._saw_delta = False
        self._act_used = False
        self._saw_emote = False
        self._saw_fx = False
        self._fallback_done = False
        self.cues: list[dict] = []           # P6.1：本轮模型剧本锚点（grow-only，on_chat 重置）
        self._stage_plan: dict | None = None  # P6.2：服务端具身导演定下的整轮表演方案
        self._stage_emote_sent: str | None = None  # P6.2：已通过 TTS 段下发的表情底色（变化时在段首补发）
        self._stage_act_emitted = False       # P6.2：整轮主 act 是否已经挂到某段 TTS
        self._mood: str | None = None       # P5.3：跨轮情绪余韵（底色）
        self._mood_left = 0                  # 还能延续几个中性回合
        self._mood_carried = False           # 本轮是否用了延续 mood 作为默认表情
        self._last_lean: float | None = None
        self.approval_request_id: str | None = None   # P3.1：当前待用户确认的审批请求号
        self._resolved_approvals: set[str] = set()    # 本轮已处理过的审批号（去重 approvals.responded）

    # ------------------------------------------------------------ 生命周期

    def on_chat(self, text: str = "") -> list[dict]:
        """收到用户消息（server 已负责 stop 旧 run）。先回 thinking + act:think。"""
        self.run_id = None
        self.text = ""
        self.tts_segments = 0
        self._buf = ""
        self._clean_text = ""
        self._saw_delta = False
        self._act_used = False
        self._saw_emote = False
        self._saw_fx = False
        self._last_emote = "thinking"
        self._last_act = "think"
        self._fallback_done = False
        self.cues = []
        self._stage_plan = None
        self._stage_emote_sent = None
        self._stage_act_emitted = False
        self._mood_carried = False
        self._last_lean = None
        self.approval_request_id = None
        self._resolved_approvals = set()
        self.state = "thinking"
        return [
            {"type": "status", "state": "thinking", "run_id": None},
            _rig(act="think", emote="thinking"),
        ]

    def set_run_id(self, run_id: str | None) -> None:
        self.run_id = run_id

    def note_tts_segment(self) -> None:
        """P1.5：server 每触发一句 TTS 记一次，决定 run.completed 是否等 playback.done。"""
        self.tts_segments += 1

    def on_frame(self, frame: dict) -> list[dict]:
        """消费一条 Runs API SSE 帧 → 前端消息列表。"""
        name = frame.get("event")
        run_id = frame.get("run_id")
        if self.state == "idle":
            return []           # 已收尾/已 stop：残留帧一律忽略
        if run_id and self.run_id and run_id != self.run_id:
            return []
        if name == "message.delta":
            return self._on_delta(frame.get("delta") or "")
        if name == "tool.started":
            return self._on_tool_started(frame)
        if name == "tool.completed":
            return self._on_tool_completed(frame)
        if name == "approval.request":
            return self._on_approval_request(frame)
        if name == "approval.responded":
            return self._on_approval_responded(frame)
        if name == "run.completed":
            return self._finish_completed()
        if name == "run.failed":
            return self._finish_failed(frame)
        if name == "run.cancelled":
            return self._finish_cancelled()
        # run.started（实测无故不发重复消息）/ message.interim / reasoning.available /
        # subagent.* / replay.truncated 等：忽略
        return []

    def on_playback_done(self, run_id: str | None = None, *, stage_played: bool = True) -> list[dict]:
        """前端播完该轮全部 TTS：收尾 act:nod + idle（不匹配或已 idle 则忽略）。

        P6.2：stage_played=False 表示本轮没有任何音频下发（TTS 全失败），先补最终表情底色再收尾。
        """
        if run_id and self.run_id and run_id != self.run_id:
            return []
        if self.state == "idle":
            return []
        self.state = "idle"
        out: list[dict] = []
        if not stage_played and self._last_emote:
            out.append(_rig(emote=self._last_emote))
        out += [_rig(act="nod"), {"type": "status", "state": "idle", "run_id": self.run_id}]
        return out

    def on_stop(self) -> list[dict]:
        """用户点停止：立刻回 idle + neutral，丢弃未完成文本（有审批在等则先关闭审批条）。"""
        out = self._close_pending_approval("stopped")
        self._buf = ""
        self.state = "idle"
        out += [
            {"type": "status", "state": "idle", "run_id": self.run_id},
            _rig(emote="neutral"),
        ]
        return out

    def on_error(self, message: str) -> list[dict]:
        """创建 run / 消费事件流异常（非用户 stop）。"""
        out = self._close_pending_approval("error")
        self._buf = ""
        self.state = "idle"
        out += [
            {"type": "run.error", "message": str(message)[:300]},
            _rig(emote="speechless", fx="sweat"),
            {"type": "status", "state": "idle", "run_id": self.run_id},
        ]
        return out

    # ------------------------------------------------------------ 文本 / 标签流

    def _on_delta(self, delta: str) -> list[dict]:
        out: list[dict] = []
        if not self._saw_delta:
            self._saw_delta = True
            if self.state != "speaking":
                self.state = "speaking"
                out.append({"type": "status", "state": "speaking", "run_id": self.run_id})
        out += self._feed_text(delta)
        return out

    def _feed_text(self, chunk: str) -> list[dict]:
        self._buf += chunk
        out: list[dict] = []
        while True:
            m = TAG_RE.search(self._buf)
            if m:
                before = self._buf[:m.start()]
                if before:
                    out += self._emit_text(before.rstrip(" \t"))
                out += self._handle_tag(m.group(1), m.group(2))
                self._buf = self._buf[m.end():]
                continue
            idx = self._buf.rfind("[")
            if idx != -1 and self._is_pending_tag(self._buf[idx:]):
                if idx > 0:
                    out += self._emit_text(self._buf[:idx])
                self._buf = self._buf[idx:]   # 暂存，等下一个 delta
            elif self._buf:
                out += self._emit_text(self._buf)
                self._buf = ""
            break
        out += self._maybe_fallback()
        return out

    def _emit_text(self, chunk: str) -> list[dict]:
        if not chunk:
            return []
        chunk = chunk.replace("\r\n", "\n")
        if not self.text:
            chunk = chunk.lstrip(" \t")
        elif self.text.endswith((" ", "\n")) and chunk[0] in " \t":
            chunk = chunk.lstrip(" \t")
        if not chunk:
            return []
        # P6.1：标签后若跟空格再起短语，锚点跳过前导空格，指向真正开始的第一个字
        before_len = len(self._clean_text)
        lead = len(chunk) - len(chunk.lstrip(" \t"))
        if lead:
            for cue in self.cues:
                if cue["offset"] == before_len:
                    cue["offset"] += lead
        self.text += chunk
        self._clean_text += chunk
        return [{"type": "assistant.delta", "delta": chunk}]

    @staticmethod
    def _is_pending_tag(tail: str) -> bool:
        """这段 `[...` 是否可能是还没闭合的合法标签（≤32 字符、无 ] / 换行 / 嵌套 [）。"""
        if len(tail) > MAX_PENDING or "]" in tail or "\n" in tail:
            return False
        inner = tail[1:]
        if inner == "":
            return True
        if "[" in inner:
            return False
        for t in TAG_TYPES:
            if t.startswith(inner) or inner.startswith(t + ":"):
                return True
        return False

    def _handle_tag(self, kind: str, value: str) -> list[dict]:
        value = value.strip()
        if kind == "emote":
            raw = value
            value = EMOTE_ALIASES.get(raw, value)
            if value in MODEL_EMOTIONS:
                self._saw_emote = True
                self._last_emote = value
                self._record_cue("emote", value)
                if raw in EMOTE_ALIASES and not self._act_used:
                    # 模型写 emote:question/think 本意是“疑惑/思考”，顺手补托腮动作
                    self._act_used = True
                    self._last_act = "think"
                    return self._content_rig(emote=value, act="think")
                return self._content_rig(emote=value)
            log.warning("忽略非法 emote 标签: %r", value)
            return []
        if kind == "act":
            if value not in ACTIONS:
                log.warning("忽略非法 act 标签: %r", value)
                return []
            if self._act_used:
                log.warning("单轮只采纳第一个 act，忽略: %r", value)
                return []
            self._act_used = True
            self._last_act = value
            self._record_cue("act", value)
            return self._content_rig(act=value)
        if kind == "fx":
            if value in FX:
                self._saw_fx = True
                self._record_cue("fx", value)
                return self._content_rig(fx=value)
            log.warning("忽略非法 fx 标签: %r", value)
            return []
        if kind == "tilt":
            try:
                n = float(value)
            except ValueError:
                log.warning("忽略非法 tilt 标签: %r", value)
                return []
            if not math.isfinite(n):
                log.warning("忽略非法 tilt 标签: %r", value)
                return []
            n = max(float(TILT["min"]), min(float(TILT["max"]), n))
            self._record_cue("tilt", n)
            return self._content_rig(tilt=n)
        return []

    def _content_rig(self, **cmd) -> list[dict]:
        """P6.2：TTS 开启时正文表演不即时抢演，交给 tts.segment.cues 按音频时钟执行。"""
        if self.tts_enabled:
            return []
        return [_rig(**cmd)]

    def _record_cue(self, kind: str, value) -> None:
        """P6.1：记下合法剧本标签的锚点（干净正文字符偏移，指向标签后第一个短语）。"""
        self.cues.append({"kind": kind, "value": value, "offset": len(self._clean_text)})

    def _flush(self) -> list[dict]:
        if not self._buf:
            return []
        rest = self._buf
        self._buf = ""
        return self._emit_text(rest)

    def _maybe_fallback(self, *, force: bool = False) -> list[dict]:
        """P5.2/P6.2：服务端语义导演（每轮最多一次，按正文语义为最终依据）。

        - 模型标签只是增强线索：正文命中语义规则时，以语义方案为准；若与模型已发的
          emote/act 不同会补发纠正指令（相同则不重复发）；
        - 正文没有命中规则时：流式阶段不动；force=True 收尾时，模型给过 emote 就保留，
          否则补默认 smile，避免停在 thinking 底色；
        - P6.2：无论有没有即时指令，都把方案记到 `_stage_plan`，供 TTS 段分镜使用；
          TTS 开启时即时指令被 `_content_rig` 抑制，真正表演交给音频时钟。
        """
        if self._fallback_done:
            return []
        text = self._clean_text.strip()
        if not text:
            return []
        if not force:
            has_end = bool(_SENTENCE_END_RE.search(text))
            if not ((has_end and len(text) >= 2) or len(text) >= 16):
                return []
        plan = classify_performance(text)
        if plan is None:
            if not force:
                return []
            low_conf_model_tag = self._saw_emote and self._last_emote in ("smile", "neutral")
            if self._saw_emote and not (self._mood and self._mood_left > 0 and low_conf_model_tag):
                self._stage_plan = {"emote": self._last_emote}
                self._fallback_done = True
                return []                 # 模型自身的合法强 emote 保留，不覆盖
            if self._mood and self._mood_left > 0:
                # P5.3：中性回复延续上一轮情绪余韵；模型不确定时默认贴的 smile/neutral
                # 视为低置信标签，不冲掉上一轮 mood
                plan = {"emote": self._mood}
                self._mood_carried = True
            else:
                plan = {"emote": "smile"}
        plan = dict(plan)
        self._stage_plan = plan
        cmd: dict = {}
        want_emote = plan.get("emote")
        if want_emote and want_emote != self._last_emote:
            cmd["emote"] = want_emote
            self._last_emote = want_emote
            self._saw_emote = True
        want_act = plan.get("act")
        if want_act and want_act != self._last_act:
            cmd["act"] = want_act
            self._last_act = want_act
            self._act_used = True
        if plan.get("fx") and not self._saw_fx:
            cmd["fx"] = plan["fx"]
            self._saw_fx = True
        self._fallback_done = True
        if not cmd:
            return []
        return self._content_rig(**cmd)

    def _remember_mood(self) -> None:
        """P5.3：一轮正常收尾后记录/衰减跨轮情绪余韵（不用于 stop/error/failed）。"""
        emote = self._last_emote
        if self._mood_carried or emote not in MOOD_EMOTES:
            if self._mood and self._mood_left > 0:
                self._mood_left -= 1
                if self._mood_left <= 0:
                    self._mood = None
            return
        self._mood = emote
        self._mood_left = MOOD_CARRY_TURNS

    def micro_for_segment(self, seq: int, text: str, *, has_act: bool = False) -> str | None:
        """P5.3/P6.3：多段回复第 seq 段开播时的轻量微动作（server 写入 tts.segment.micro）。

        本段已有锚定的主 act cue 时不再叠 micro：否则 micro 在开播瞬间播放，很快被同段
        锚定主动作打断，既浪费又会产生头部骨骼抖动。
        """
        if has_act:
            return None
        return pick_micro(seq, text, self._last_emote)

    def _plan_for_stage_segment(self, text: str) -> dict:
        if self._stage_plan:
            return dict(self._stage_plan)
        if not self._fallback_done:
            self._maybe_fallback(force=False)
            if self._stage_plan:
                return dict(self._stage_plan)
        plan = classify_performance(self._clean_text.strip() or text)
        if plan is None:
            if self._saw_emote and self._last_emote not in ("thinking", "neutral", None):
                em = self._last_emote
            elif self._mood and self._mood_left > 0:
                em = self._mood
            else:
                em = "smile"
            plan = {"emote": em}
        return dict(plan)

    def segment_cues(self, seq: int, text: str) -> list[dict]:
        """P6.2/P6.3：服务端具身导演为某段 TTS 生成段内锚点（offset 相对该段 text）。

        - 首段带 emote（及方案 fx）在 offset 0：音频真正开口时才换表情；
        - P6.3 多拍：后续完整句若本地语义命中不同情绪，在新段首切到该情绪并在本句内
          锚定它自己的动作；半句（逗号结尾）不另起节拍；
        - 主动作只在触发短语出现在本段时下发；已有本地新节拍时不再补旧情绪动作；
        - 后续段沿用当前底色；段级 micro 由 micro_for_segment 按是否已有主动作决定。
        """
        text = text or ""
        if not text.strip():
            return []
        plan = self._plan_for_stage_segment(text)
        current = self._stage_emote_sent
        base_em = plan.get("emote") or self._last_emote or "smile"
        is_first = current is None
        beat = sentence_beat(text, plan, current or base_em, is_first=is_first)
        cues: list[dict] = []
        if is_first:
            if base_em != current:
                cues.append({"kind": "emote", "value": base_em, "offset": 0})
                self._stage_emote_sent = base_em
        elif beat.get("beat_changed"):
            em = beat.get("emote")
            if em and em != current:
                cues.append({"kind": "emote", "value": em, "offset": 0})
                self._stage_emote_sent = em
        if seq == 0 and plan.get("fx"):
            cues.append({"kind": "fx", "value": plan["fx"], "offset": 0})
        if beat.get("beat_changed"):
            # 新情绪节拍：本段动作独立锚定；没有本地动作则不再补旧情绪动作
            self._stage_act_emitted = True
            act = beat.get("act")
            if act:
                pos = anchor_for_action(text, act)
                cues.append({"kind": "act", "value": act,
                             "offset": pos if pos is not None else 0})
        elif not self._stage_act_emitted:
            act = beat.get("act")
            if act:
                pos = anchor_for_action(text, act)
                if pos is not None:
                    cues.append({"kind": "act", "value": act, "offset": pos})
                    self._stage_act_emitted = True
        return cues

    # ------------------------------------------------------------ 工具事件

    def _on_tool_started(self, frame: dict) -> list[dict]:
        tool = frame.get("tool") or ""
        out = [{"type": "tool", "phase": "started", "tool": tool,
                "preview": frame.get("preview") or ""}]
        now = self._clock()
        if self._last_lean is None or now - self._last_lean >= LEAN_THROTTLE_S:
            self._last_lean = now
            move = _tool_move(tool)
            if move.get("emote"):
                self._last_emote = move["emote"]
            if move.get("act"):
                self._last_act = move["act"]
            out.append(_rig(**move))
        return out

    def _on_tool_completed(self, frame: dict) -> list[dict]:
        error = bool(frame.get("error"))
        out = [{"type": "tool", "phase": "completed", "tool": frame.get("tool") or "",
                "error": error, "duration": frame.get("duration")}]
        if error:
            self._saw_emote = True     # 工具失败已是本轮底色，中性正文不覆盖成 smile
            self._last_emote = "sad"
            out.append(_rig(emote="sad", fx="sweat"))
        return out

    # ------------------------------------------------------------ 审批（P3.1）

    def _on_approval_request(self, frame: dict) -> list[dict]:
        """approval.request → 审批条消息 + 角色歪头（act:tilt）。"""
        rid = _approval_request_id(frame)
        raw_choices = frame.get("choices")
        choices = [str(c) for c in raw_choices if str(c) in APPROVAL_CHOICES] if isinstance(raw_choices, list) else []
        if not choices:
            choices = ["once", "deny"]
        msg: dict = {
            "type": "approval", "phase": "request", "request_id": rid,
            "command": str(frame.get("command") or "")[:APPROVAL_COMMAND_MAX],
            "description": str(frame.get("description") or "")[:APPROVAL_DESC_MAX],
            "choices": choices,
        }
        gen = frame.get("execution_generation")
        if isinstance(gen, int) and not isinstance(gen, bool):
            msg["execution_generation"] = gen
        self.approval_request_id = rid
        self._resolved_approvals.discard(rid)
        self._last_act = "tilt"
        return [msg, _rig(act="tilt")]

    def on_approval_resolved(self, request_id: str, choice: str) -> list[dict]:
        """本客户端 POST 审批成功 / 外部（超时、别处）已处理：发 resolved 并关闭审批条（同号去重）。

        P5.3：允许（once/session/always）补一个点头确认，拒绝（deny）补摇头；其他 choice 只关条。
        """
        rid = str(request_id or "")[:128]
        key = rid or "_"
        if key in self._resolved_approvals:
            return []
        self._resolved_approvals.add(key)
        if self.approval_request_id == rid:
            self.approval_request_id = None
        c = str(choice or "")[:32]
        out = [{"type": "approval", "phase": "resolved", "request_id": rid, "choice": c}]
        if c in ("once", "session", "always"):
            self._last_act = "nod"
            out.append(_rig(act="nod"))
        elif c == "deny":
            self._last_act = "shake"
            out.append(_rig(act="shake"))
        return out

    def _on_approval_responded(self, frame: dict) -> list[dict]:
        """Hermes SSE 的 approval.responded（legacy 模式会发；authority 模式可能不发）。无请求号的帧忽略。"""
        rid = _approval_request_id(frame)
        if not rid:
            return []
        return self.on_approval_resolved(rid, str(frame.get("choice") or ""))

    def _close_pending_approval(self, reason: str) -> list[dict]:
        """有审批在等时关闭审批条（stop / 出错 / 收尾）。"""
        rid, self.approval_request_id = self.approval_request_id, None
        if rid is None:
            return []
        return [{"type": "approval", "phase": "closed", "reason": reason, "request_id": rid}]

    # ------------------------------------------------------------ 终态

    def _done_msg(self) -> dict:
        text = self.text.strip()
        msg = {"type": "assistant.done", "text": text}
        if text:
            plan = self._stage_plan or classify_performance(text)
            if plan is None:
                if self._saw_emote and self._last_emote not in ("thinking", "neutral", None):
                    em = self._last_emote
                elif self._mood and self._mood_left > 0:
                    em = self._mood
                else:
                    em = "smile"
                plan = {"emote": em}
            cues = build_stage_cues(text, dict(plan))
            if cues:
                # P6.2：assistant.done 附带服务端导演生成的整轮分镜（干净正文全局字符偏移）
                msg["cues"] = cues
        return msg

    def _finish_completed(self) -> list[dict]:
        out = self._close_pending_approval("completed") + self._flush()
        fb = self._maybe_fallback(force=True)
        out += fb
        self._remember_mood()
        fb_has_act = any("act" in (m.get("cmd") or {}) for m in fb)
        done = self._done_msg()
        if self.tts_enabled and self.tts_segments > 0:
            out.append(done)          # 还有语音句子没播完：等前端 playback.done 再 nod + idle
            return out
        if self.tts_enabled:
            # TTS 开启但本轮没有任何段可播：没有音频时钟，直接补最终底色 + 收尾 nod
            cmd = {"act": "nod"}
            if self._last_emote:
                cmd["emote"] = self._last_emote
            out.append(_rig(**cmd))
        elif not fb_has_act:          # 兜底刚给过 act（如 greet 的 nod）就不立刻重复 nod
            out.append(_rig(act="nod"))
        out.append(done)
        self.state = "idle"
        out.append({"type": "status", "state": "idle", "run_id": self.run_id})
        return out

    def _finish_failed(self, frame: dict) -> list[dict]:
        out = self._close_pending_approval("failed") + self._flush()
        if self.text.strip():
            out.append(self._done_msg())
        msg = frame.get("error") or frame.get("message") or "run failed"
        out.append({"type": "run.error", "message": str(msg)[:300]})
        out.append(_rig(emote="speechless", fx="sweat"))
        self.state = "idle"
        out.append({"type": "status", "state": "idle", "run_id": self.run_id})
        return out

    def _finish_cancelled(self) -> list[dict]:
        out = self._close_pending_approval("cancelled") + self._flush()
        if self.text.strip():
            out.append(self._done_msg())
        out.append(_rig(emote="speechless", fx="sweat"))
        self.state = "idle"
        out.append({"type": "status", "state": "idle", "run_id": self.run_id})
        return out
