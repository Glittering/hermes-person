"""对话导演：Runs 事件流 + 正文内联标签 → 表演指令 / 前端消息。

纯逻辑、无 IO，便于单测（docs/开发计划.md §3.3）：
- 状态机：idle → thinking（on_chat 本地立即触发，实测 SSE 没有 run.started）→ speaking（首个 delta）→ idle
- 表演映射：chat→act:think；tool.started→按 catalog.TOOL_MOVES 映射动作（未命中回退 act:lean，同 run 2.5s 节流）；
  tool.completed(error)→emote:sad+fx:sweat；approval.request→approval 审批条消息 + act:tilt（P3.1）；
  run.completed→act:nod；run.failed/cancelled→emote:speechless+fx:sweat；stop→status idle + rig emote neutral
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

log = logging.getLogger("hermes_person.director")

TAG_RE = re.compile(r"\[(emote|act|fx|tilt):([^\]]{1,16})\]")
TAG_TYPES = ("emote", "act", "fx", "tilt")
MAX_PENDING = 32
LEAN_THROTTLE_S = 2.5
APPROVAL_CHOICES = ("once", "session", "always", "deny")
APPROVAL_COMMAND_MAX = 600
APPROVAL_DESC_MAX = 300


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
    """P1.6 舞台协议（D3）：作为 /v1/runs 的 instructions 附加给模型（≤300 字，白名单取自 catalog）。"""
    return (
        "舞台协议：回复中可插入隐藏标签（不朗读）\n"
        f"[emote:表情] {'/'.join(MODEL_EMOTIONS)}\n"
        f"[act:动作] {'/'.join(ACTIONS)}\n"
        f"[fx:特效] {'/'.join(FX)}\n"
        f"[tilt:角度] {TILT['min']}~{TILT['max']}\n"
        "规则：最多1个act+1个emote；放句首/句尾；不确定不加；不解释。"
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
        self._saw_delta = False
        self._act_used = False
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
        self._saw_delta = False
        self._act_used = False
        self._last_lean = None
        self.approval_request_id = None
        self._resolved_approvals = set()
        self.state = "thinking"
        return [
            {"type": "status", "state": "thinking", "run_id": None},
            _rig(act="think"),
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

    def on_playback_done(self, run_id: str | None = None) -> list[dict]:
        """前端播完该轮全部 TTS：收尾 act:nod + idle（不匹配或已 idle 则忽略）。"""
        if run_id and self.run_id and run_id != self.run_id:
            return []
        if self.state == "idle":
            return []
        self.state = "idle"
        return [_rig(act="nod"), {"type": "status", "state": "idle", "run_id": self.run_id}]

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
        self.text += chunk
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
            if value in MODEL_EMOTIONS:
                return [_rig(emote=value)]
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
            return [_rig(act=value)]
        if kind == "fx":
            if value in FX:
                return [_rig(fx=value)]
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
            return [_rig(tilt=n)]
        return []

    def _flush(self) -> list[dict]:
        if not self._buf:
            return []
        rest = self._buf
        self._buf = ""
        return self._emit_text(rest)

    # ------------------------------------------------------------ 工具事件

    def _on_tool_started(self, frame: dict) -> list[dict]:
        tool = frame.get("tool") or ""
        out = [{"type": "tool", "phase": "started", "tool": tool,
                "preview": frame.get("preview") or ""}]
        now = self._clock()
        if self._last_lean is None or now - self._last_lean >= LEAN_THROTTLE_S:
            self._last_lean = now
            out.append(_rig(**_tool_move(tool)))
        return out

    def _on_tool_completed(self, frame: dict) -> list[dict]:
        error = bool(frame.get("error"))
        out = [{"type": "tool", "phase": "completed", "tool": frame.get("tool") or "",
                "error": error, "duration": frame.get("duration")}]
        if error:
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
        return [msg, _rig(act="tilt")]

    def on_approval_resolved(self, request_id: str, choice: str) -> list[dict]:
        """本客户端 POST 审批成功 / 外部（超时、别处）已处理：发 resolved 并关闭审批条（同号去重）。"""
        rid = str(request_id or "")[:128]
        key = rid or "_"
        if key in self._resolved_approvals:
            return []
        self._resolved_approvals.add(key)
        if self.approval_request_id == rid:
            self.approval_request_id = None
        return [{"type": "approval", "phase": "resolved", "request_id": rid, "choice": str(choice or "")[:32]}]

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
        return {"type": "assistant.done", "text": self.text.strip()}

    def _finish_completed(self) -> list[dict]:
        out = self._close_pending_approval("completed") + self._flush()
        done = self._done_msg()
        if self.tts_enabled and self.tts_segments > 0:
            out.append(done)          # 还有语音句子没播完：等前端 playback.done 再 nod + idle
            return out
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
