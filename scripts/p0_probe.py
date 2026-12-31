#!/usr/bin/env python3
"""P0.1 前置验证探针：验证 Hermes Gateway API Server 的 Runs API。

用法:
    python3 scripts/p0_probe.py                  # 跑全部用例
    python3 scripts/p0_probe.py --only T0.1,T0.4 # 只跑指定用例
    python3 scripts/p0_probe.py --list           # 列出用例

用例:
    T0.1 简单回复 + SSE 事件序列（记录 TTFT / 总耗时）
    T0.2 工具轮（tool.started / tool.completed 事件）
    T0.3 运行中 /stop 打断
    T0.4 同一 session_id 两轮续聊
    T0.5 instructions 语义（附加 or 覆盖）

退出码: 0 = 全部 PASS；1 = 有 FAIL 或连不上 API Server。
依赖: 仅标准库。密钥/端口从 ~/.hermes/.env 读取（API_SERVER_KEY / API_SERVER_PORT）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))
ENV_PATH = HERMES_HOME / ".env"
TERMINAL = {"run.completed", "run.failed", "run.cancelled"}


def read_env() -> dict:
    out: dict = {}
    if not ENV_PATH.exists():
        return out
    for raw in ENV_PATH.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, _, v = line.partition("=")
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


ENV = read_env()
HOST = os.environ.get("HERMES_API_HOST", "127.0.0.1")
PORT = int(os.environ.get("HERMES_API_PORT") or ENV.get("API_SERVER_PORT") or 8642)
KEY = os.environ.get("HERMES_API_KEY") or ENV.get("API_SERVER_KEY", "")
BASE = f"http://{HOST}:{PORT}"


class ProbeError(RuntimeError):
    pass


# ---------------------------------------------------------------- HTTP helpers

def _req(method: str, path: str, body=None, timeout: float = 60):
    headers = {"Authorization": f"Bearer {KEY}", "Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, (json.loads(raw) if raw.strip() else {})
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace")[:500]
        raise ProbeError(f"{method} {path} -> HTTP {exc.code}: {raw}") from None
    except urllib.error.URLError as exc:
        raise ProbeError(f"{method} {path} -> 无法连接 {BASE}: {exc.reason}") from None


def create_run(payload: dict):
    _, body = _req("POST", "/v1/runs", payload)
    run_id = body.get("run_id") or body.get("id")
    if not run_id:
        raise ProbeError(f"POST /v1/runs 未返回 run_id: {body}")
    return run_id, body


def get_run(run_id: str) -> dict:
    return _req("GET", f"/v1/runs/{run_id}")[1]


def stop_run(run_id: str) -> dict:
    try:
        return _req("POST", f"/v1/runs/{run_id}/stop", {})[1]
    except ProbeError as exc:
        return {"_error": str(exc)}


def stream_events(run_id: str, timeout: float = 180):
    """读取 /v1/runs/{id}/events 的 SSE 帧。

    帧格式（已核对源码）: id: <seq>\\n data: <JSON>\\n\\n —— 没有 event: 行，事件名在 JSON 的 event 字段。
    产出 {"ts": 绝对单调秒, "t": 相对流打开秒, "id": "seq", "payload": {...}}。
    """
    headers = {"Authorization": f"Bearer {KEY}", "Accept": "text/event-stream"}
    req = urllib.request.Request(f"{BASE}/v1/runs/{run_id}/events", headers=headers)
    t0 = time.monotonic()
    try:
        resp = urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.HTTPError as exc:
        raise ProbeError(
            f"GET /v1/runs/{run_id}/events -> HTTP {exc.code}: "
            f"{exc.read().decode('utf-8', 'replace')[:300]}"
        ) from None
    except urllib.error.URLError as exc:
        raise ProbeError(f"GET /v1/runs/{run_id}/events -> 无法连接 {BASE}: {exc.reason}") from None
    ev_id, data_lines = None, []
    try:
        while True:
            raw = resp.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line == "":
                if data_lines:
                    text = "\n".join(data_lines)
                    try:
                        payload = json.loads(text)
                    except json.JSONDecodeError:
                        payload = {"event": "_unparsed", "_raw": text[:200]}
                    yield {"ts": time.monotonic(), "t": round(time.monotonic() - t0, 3),
                           "id": ev_id, "payload": payload}
                ev_id, data_lines = None, []
                continue
            if line.startswith(":"):
                continue
            if line.startswith("id:"):
                ev_id = line[3:].strip()
            elif line.startswith("data:"):
                data_lines.append(line[5:].lstrip(" "))
    finally:
        resp.close()


def collect_run(payload: dict, timeout: float = 180):
    """创建 run 并消费到终态事件。返回 (run_id, events, t0_abs)。"""
    t0 = time.monotonic()
    run_id, _ = create_run(payload)
    events = []
    for ev in stream_events(run_id, timeout=timeout):
        events.append(ev)
        if ev["payload"].get("event") in TERMINAL:
            break
    return run_id, events, t0


def ev_names(events) -> list:
    return [e["payload"].get("event") for e in events]


def delta_text(events) -> str:
    return "".join(e["payload"].get("delta", "") for e in events
                   if e["payload"].get("event") == "message.delta")


def terminal_event(events):
    for e in reversed(events):
        if e["payload"].get("event") in TERMINAL:
            return e
    return None


def result(tid, name, checks, metrics=None, note=""):
    ok = all(c[0] for c in checks)
    return {"id": tid, "name": name, "pass": ok, "checks": checks,
            "metrics": metrics or {}, "note": note}


# ------------------------------------------------------------------- 用例

def t01_simple_reply():
    run_id, events, t0 = collect_run({"input": "只回复两个字：你好"}, timeout=120)
    names = ev_names(events)
    text = delta_text(events)
    term = terminal_event(events)
    final = get_run(run_id)
    output = final.get("output") or ""
    first_delta = next((e for e in events if e["payload"].get("event") == "message.delta"), None)
    ttft = round(first_delta["ts"] - t0, 3) if first_delta else None
    total = round(term["ts"] - t0, 3) if term else None
    checks = [
        (bool(run_id), "run 创建成功"),
        (term is not None and term["payload"].get("event") == "run.completed",
         f"终态事件为 run.completed（实际: {names[-1] if names else '无'}）"),
        ("你好" in text, f"delta 拼接含『你好』: {text!r}"),
        ("你好" in output, f"GET /v1/runs/{{id}} output 含『你好』: {output!r}"),
    ]
    return result("T0.1", "简单回复", checks,
                  metrics={"ttft_s": ttft, "total_s": total, "event_seq": names,
                           "delta_chunks": sum(1 for n in names if n == "message.delta"),
                           "run_status": final.get("status"),
                           "final_keys": sorted(final.keys()),
                           "completed_payload_keys": sorted(term["payload"].keys()) if term else []},
                  note=f"events={names}")


def t02_tool_call():
    # 命令输出是随机 token，模型不实际调用终端就不可能答对（首版用 echo 固定串，模型会直接“猜”答案而不调工具）
    prompt = ("用终端工具运行这条命令：python3 -c 'import secrets; print(\"p0-\" + secrets.token_hex(3))' 。"
              "必须实际执行，然后把命令输出原样告诉我，不要猜测。")
    run_id, events, t0 = collect_run({"input": prompt}, timeout=240)
    names = ev_names(events)
    term = terminal_event(events)
    tools_started = [e["payload"].get("tool") for e in events if e["payload"].get("event") == "tool.started"]
    tools_done = [(e["payload"].get("tool"), e["payload"].get("error")) for e in events
                  if e["payload"].get("event") == "tool.completed"]
    previews = [e["payload"].get("preview", "")[:80] for e in events
                if e["payload"].get("event") == "tool.started"]
    text = delta_text(events)
    total = round(term["ts"] - t0, 3) if term else None
    has_token = re.search(r"p0-[0-9a-f]{6}", text) is not None
    checks = [
        (bool(tools_started), f"出现 tool.started（实际: {tools_started}）"),
        (bool(tools_done), f"出现 tool.completed（实际: {tools_done}）"),
        (term is not None and term["payload"].get("event") == "run.completed",
         f"终态 run.completed（实际: {names[-1] if names else '无'}）"),
        (has_token, f"最终文本含随机命令输出 p0-xxxxxx: {text[:120]!r}"),
    ]
    return result("T0.2", "工具轮", checks,
                  metrics={"total_s": total, "tools_started": tools_started,
                           "tools_completed": tools_done, "tool_previews": previews,
                           "tool_event_samples": [e["payload"] for e in events
                                                  if (e["payload"].get("event") or "").startswith("tool.")][:2],
                           "event_seq": names},
                  note=f"events={names}")


def t03_stop():
    prompt = "写一篇关于长江的 800 字文章，分多段输出，不要使用任何工具。"
    run_id, _ = create_run({"input": prompt})
    events, stopped, stop_resp, t_stop = [], False, None, None
    delta_before = delta_after = 0
    for ev in stream_events(run_id, timeout=120):
        events.append(ev)
        name = ev["payload"].get("event")
        if name == "message.delta":
            if stopped:
                delta_after += 1
            else:
                delta_before += 1
            if not stopped:
                time.sleep(0.5)
                stop_resp = stop_run(run_id)
                stopped, t_stop = True, time.monotonic()
        if name in TERMINAL:
            break
    term = terminal_event(events)
    term_name = term["payload"].get("event") if term else None
    term_payload = term["payload"] if term else {}
    stop_to_terminal = round(term["ts"] - t_stop, 3) if (term and t_stop) else None
    final = get_run(run_id)
    checks = [
        (stopped, "首个 message.delta 后发出了 /stop"),
        (term_name in ("run.cancelled", "run.failed"),
         f"终态为 cancelled/failed（实际: {term_name}）"),
        (bool(term_payload.get("interrupted")), f"终态 payload interrupted=true: {term_payload.get('interrupted')}"),
        (stop_to_terminal is not None and stop_to_terminal < 8,
         f"stop→终态耗时 < 8s（实际: {stop_to_terminal}）"),
        (final.get("status") in ("cancelled", "failed"), f"GET run status: {final.get('status')}"),
    ]
    return result("T0.3", "运行中打断", checks,
                  metrics={"stop_response": stop_resp, "stop_to_terminal_s": stop_to_terminal,
                           "deltas_before_stop": delta_before, "deltas_after_stop": delta_after,
                           "terminal": term_name, "terminal_keys": sorted(term_payload.keys()),
                           "event_seq_tail": ev_names(events)[-8:]},
                  note=f"stop_resp={stop_resp}")


def t04_session_continuity():
    sid = "hermes-person-web-p0"
    r1, ev1, _ = collect_run({"input": "我叫赵士诚，请记住这个名字。只回复：好的。", "session_id": sid}, timeout=120)
    out1 = (get_run(r1).get("output") or delta_text(ev1)).strip()
    r2, ev2, _ = collect_run({"input": "我刚才告诉你我叫什么名字？只回复名字。", "session_id": sid}, timeout=120)
    st2 = get_run(r2)
    out2 = (st2.get("output") or delta_text(ev2)).strip()
    checks = [
        (terminal_event(ev1) is not None and terminal_event(ev2) is not None, "两轮都有终态事件"),
        ("赵士诚" in out2, f"第二轮复述出名字『赵士诚』: {out2!r}"),
    ]
    return result("T0.4", "session_id 续聊", checks,
                  metrics={"session_id": sid, "turn1_output": out1[:120], "turn2_output": out2[:120],
                           "turn1_status_session": st2.get("session_id")},
                  note="若 FAIL → D1 决策：改用 previous_response_id 或后端自持 conversation_history")


def t05_instructions():
    instr = "在回复的最后加上口令 ZEBRA，不要解释口令。"
    r_a, ev_a, _ = collect_run({"input": "只回复：你好"}, timeout=120)
    out_a = (get_run(r_a).get("output") or delta_text(ev_a)).strip()
    r_b, ev_b, _ = collect_run({"input": "只回复：你好", "instructions": instr}, timeout=120)
    out_b = (get_run(r_b).get("output") or delta_text(ev_b)).strip()
    r_c, ev_c, _ = collect_run(
        {"input": "用终端工具执行命令：echo ZEBRA-TOOL 。然后把命令输出原样告诉我。", "instructions": instr},
        timeout=240)
    out_c = (get_run(r_c).get("output") or delta_text(ev_c)).strip()
    names_c = ev_names(ev_c)
    checks = [
        ("ZEBRA" not in out_a, f"未带 instructions 的回复不含口令: {out_a!r}"),
        ("ZEBRA" in out_b, f"带 instructions 的回复含口令: {out_b!r}"),
        ("tool.started" in names_c and "tool.completed" in names_c,
         f"带 instructions 时工具仍可用（tool.started/completed 出现）: {[n for n in names_c if n.startswith('tool.')]}"),
        ("ZEBRA" in out_c, f"带 instructions 的工具轮回复也含口令: {out_c!r}"),
    ]
    return result("T0.5", "instructions 语义", checks,
                  metrics={"out_a": out_a[:120], "out_b": out_b[:120], "out_c": out_c[:160],
                           "events_c": names_c},
                  note="全部 PASS → instructions 为『附加』语义，可用于舞台标签协议（P1.6）")


CASES = [t01_simple_reply, t02_tool_call, t03_stop, t04_session_continuity, t05_instructions]


def main() -> int:
    parser = argparse.ArgumentParser(description="P0.1 Hermes Runs API 探针")
    parser.add_argument("--only", default="", help="逗号分隔的用例 id，如 T0.1,T0.4")
    parser.add_argument("--list", action="store_true", help="列出用例")
    parser.add_argument("--json", default="", help="把结果 JSON 写到指定路径")
    args = parser.parse_args()

    if args.list:
        for c in CASES:
            print(c.__doc__ or c.__name__)
        return 0

    wanted = {s.strip().upper() for s in args.only.split(",") if s.strip()}
    print(f"API base: {BASE}  key: {'set(' + str(len(KEY)) + ' chars)' if KEY else 'MISSING'}")
    results = []
    for case in CASES:
        cid = case.__name__[1:3].upper()  # t01 -> T01
        tid = f"T0.{int(cid[1:])}"
        if wanted and tid not in wanted:
            continue
        t = time.monotonic()
        try:
            res = case()
        except ProbeError as exc:
            res = result(tid, case.__name__, [(False, f"ProbeError: {exc}")])
        except Exception as exc:  # noqa: BLE001
            res = result(tid, case.__name__, [(False, f"{type(exc).__name__}: {exc}")])
        res["elapsed_s"] = round(time.monotonic() - t, 2)
        results.append(res)
        mark = "PASS" if res["pass"] else "FAIL"
        print(f"\n[{mark}] {res['id']} {res['name']}  ({res['elapsed_s']}s)")
        for ok, desc in res["checks"]:
            print(f"   {'✓' if ok else '✗'} {desc}")
        if res.get("note"):
            print(f"   note: {res['note'][:300]}")
        if res["metrics"]:
            print("   metrics: " + json.dumps(res["metrics"], ensure_ascii=False)[:900])

    failed = [r for r in results if not r["pass"]]
    print("\n==== 汇总 ====")
    for r in results:
        print(f"{'PASS' if r['pass'] else 'FAIL'}  {r['id']}  {r['name']}  {r['elapsed_s']}s")
    if args.json:
        Path(args.json).write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"results -> {args.json}")
    return 0 if results and not failed else 1


if __name__ == "__main__":
    sys.exit(main())
