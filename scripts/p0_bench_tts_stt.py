#!/usr/bin/env python3
"""P0.2 语音链路基准：TTS 单句耗时（T0.6） + 本地 STT 耗时（T0.7）。

运行（需 Hermes 安装 venv 的 python —— 能 import yaml 和 speech.transcription）:
    "$HERMES_PY" scripts/p0_bench_tts_stt.py --json docs/p0_bench_results.json

T0.6 TTS: 读 ~/.hermes/config.yaml 的 tts.providers.<provider>.command 模板（当前 cute = edge-tts
          zh-CN-XiaoxuanNeural），对 10 / 25 / 50 字 3 个中文样本各跑 3 次，记录墙钟耗时、产物大小、格式。
T0.7 STT: 用 T0.6 的 25 字音频调 speech.transcription.transcriber.transcribe_audio(source="hermes-person")，
          冷/热各测一次；再对 10 / 50 字音频各热测一次；与原文做去标点字符重合率比对。

门禁:
    T0.6: 每次 rc==0、产物为 MP3、大小 > 1KB；25 字样本中位耗时 > 1500ms → 提示触发 D5（回退）。
    T0.7: success==True 且 25 字样本去标点相似度 >= 0.8。
退出码: 0 = 全部 PASS。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import statistics
import subprocess
import sys
import tempfile
import time
from difflib import SequenceMatcher
from pathlib import Path

HERMES_HOME = Path(os.environ.get("HERMES_HOME", str(Path.home() / ".hermes")))
SAMPLES = {
    "short_10": "你好呀，今天开心吗？",
    "medium_25": "今天天气不错，我想出去走走，顺便买杯咖啡，你觉得怎么样？",
    "long_50": "其实我一直觉得，一个好的助手不只是回答问题，更要在你需要的时候陪在身边，听你说说话，帮你把琐碎的小事理清楚，这样才算是真正有用。",
}
TTS_D5_THRESHOLD_MS = 1500.0
STT_MIN_SIMILARITY = 0.8


def load_config() -> dict:
    import yaml  # Hermes venv 才有

    with open(HERMES_HOME / "config.yaml", encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


def sniff_audio(path: Path) -> str:
    head = path.read_bytes()[:16]
    if head[:3] == b"ID3":
        return "mp3(ID3)"
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return "mp3(sync)"
    if head[:4] == b"RIFF":
        return "wav"
    if head[:4] == b"OggS":
        return "ogg"
    return f"unknown({head[:8]!r})"


def build_tts_argv(template: str, text_path: str, out_path: str) -> list[str]:
    parts = shlex.split(template)
    return [p.replace("{text_path}", text_path).replace("{output_path}", out_path) for p in parts]


def bench_tts(cfg: dict, workdir: Path) -> dict:
    tts = cfg.get("tts") or {}
    provider = tts.get("provider")
    tpl = (((tts.get("providers") or {}).get(provider) or {}).get("command")) if provider else None
    if not tpl:
        return {"pass": False, "error": f"config.yaml 里没有 tts.providers.{provider}.command"}
    rows, per_sample = [], {}
    for name, text in SAMPLES.items():
        times, sizes, formats = [], [], []
        for i in range(3):
            text_path = workdir / f"{name}_{i}.txt"
            out_path = workdir / f"{name}_{i}.mp3"
            text_path.write_text(text, encoding="utf-8")
            argv = build_tts_argv(tpl, str(text_path), str(out_path))
            t0 = time.perf_counter()
            try:
                proc = subprocess.run(argv, capture_output=True, timeout=60)
                rc, err = proc.returncode, proc.stderr.decode("utf-8", "replace")[:200]
            except subprocess.TimeoutExpired:
                rc, err = -9, "timeout 60s"
            dt_ms = round((time.perf_counter() - t0) * 1000, 1)
            exists = out_path.exists()
            size = out_path.stat().st_size if exists else 0
            fmt = sniff_audio(out_path) if exists and size else "missing"
            ok_run = rc == 0 and exists and size > 1024 and fmt.startswith("mp3")
            times.append(dt_ms)
            if ok_run:
                sizes.append(size)
                formats.append(fmt)
            rows.append({"sample": name, "i": i, "ok": ok_run, "rc": rc, "ms": dt_ms,
                         "bytes": size, "format": fmt, "err": err if rc != 0 else ""})
        per_sample[name] = {
            "chars": len(text), "text": text,
            "times_ms": times,
            "median_ms": round(statistics.median(times), 1),
            "mean_ms": round(statistics.mean(times), 1),
            "min_ms": min(times), "max_ms": max(times),
            "median_bytes": round(statistics.median(sizes), 1) if sizes else 0,
            "formats": sorted(set(formats)),
            "all_ok": all(r["ok"] for r in rows if r["sample"] == name),
        }
    t06_pass = all(v["all_ok"] for v in per_sample.values())
    med25 = per_sample["medium_25"]["median_ms"]
    return {
        "pass": t06_pass,
        "provider": provider,
        "command_template": tpl,
        "samples": per_sample,
        "runs": rows,
        "median_25char_ms": med25,
        "d5_triggered": med25 > TTS_D5_THRESHOLD_MS,
        "files": {name: str(workdir / f"{name}_0.mp3") for name in SAMPLES},
    }


def bench_tts_direct(runs: int = 3) -> dict:
    """D5 备选证据：edge_tts 库直连（不经命令子进程）的 TTFA / 总耗时。

    音色与 cute 命令脚本一致：zh-CN-XiaoxuanNeural（见 ~/.hermes/scripts/tts_cute_voice.sh）。
    注：cute 命令走的是同一个 edge-tts 库，差别只在「是否起子进程 + 等落盘」。
    """
    import asyncio
    try:
        import edge_tts  # type: ignore
    except Exception as exc:  # noqa: BLE001
        return {"pass": False, "error": f"edge_tts 不可用: {exc}"}
    voice = "zh-CN-XiaoxuanNeural"
    text = SAMPLES["medium_25"]

    async def _one():
        t0 = time.perf_counter()
        first, total_bytes = None, 0
        comm = edge_tts.Communicate(text, voice)
        async for chunk in comm.stream():
            if chunk["type"] == "audio":
                if first is None:
                    first = time.perf_counter() - t0
                total_bytes += len(chunk["data"])
        return {"ttfa_ms": round(first * 1000, 1), "total_ms": round((time.perf_counter() - t0) * 1000, 1),
                "bytes": total_bytes}

    rows = asyncio.run(_runner(_one, runs))
    ok = all(r["bytes"] > 1024 for r in rows)
    return {"pass": ok, "voice": voice, "sample": "medium_25", "runs": rows,
            "ttfa_median_ms": round(statistics.median(r["ttfa_ms"] for r in rows), 1),
            "total_median_ms": round(statistics.median(r["total_ms"] for r in rows), 1)}


async def _runner(fn, n):
    out = []
    for _ in range(n):
        out.append(await fn())
    return out


def clean_text(s: str) -> str:
    return re.sub(r"[^\w\u4e00-\u9fff]", "", s or "")


def similarity(a: str, b: str) -> float:
    return round(SequenceMatcher(None, clean_text(a), clean_text(b)).ratio(), 3)


def bench_stt(workdir: Path) -> dict:
    sys.path.insert(0, str(HERMES_HOME / "hermes-agent"))
    os.environ.setdefault("HERMES_HOME", str(HERMES_HOME))
    from speech.transcription.transcriber import transcribe_audio  # type: ignore
    # P0.2 实测发现：faster-whisper base 中文转写会混出繁体（如「開心嗎」「其實」）。
    # 归一方案：用项目内 vendored opencc (Apache-2.0) 做 t2s，再算相似度（与 P2.1 实际链路一致）。
    vendor = Path(__file__).resolve().parents[1] / "app" / "vendor"
    if str(vendor) not in sys.path:
        sys.path.insert(0, str(vendor))
    from opencc import OpenCC  # type: ignore
    cc = OpenCC("t2s")

    calls = []
    for label, sample in (("cold", "medium_25"), ("warm", "medium_25"),
                          ("warm", "short_10"), ("warm", "long_50")):
        mp3 = workdir / f"{sample}_0.mp3"
        if not mp3.exists():
            calls.append({"label": label, "sample": sample, "ok": False, "error": "missing audio"})
            continue
        t0 = time.perf_counter()
        res = transcribe_audio(str(mp3), source="hermes-person")
        dt_ms = round((time.perf_counter() - t0) * 1000, 1)
        t1 = time.perf_counter()
        raw = res.get("transcript") or ""
        norm = cc.convert(raw) if raw else raw
        t2s_ms = round((time.perf_counter() - t1) * 1000, 2)
        ref = SAMPLES[sample]
        calls.append({
            "label": label, "sample": sample, "ms": dt_ms,
            "success": bool(res.get("success")),
            "raw_transcript": raw,
            "transcript": norm,
            "t2s_changed": bool(raw and raw != norm),
            "t2s_ms": t2s_ms,
            "error": res.get("error"),
            "similarity": similarity(ref, norm),
            "provider": res.get("provider"), "model": res.get("model"),
            "result_keys": sorted(res.keys()),
        })
    medium = [c for c in calls if c.get("sample") == "medium_25" and "success" in c]
    all_ok = all(c.get("success") for c in calls) and all(c.get("similarity", 0) >= STT_MIN_SIMILARITY for c in calls)
    return {"pass": all_ok, "calls": calls, "t2s": "opencc t2s (vendored app/vendor/opencc)",
            "medium_warm_ms": next((c["ms"] for c in medium if c["label"] == "warm"), None),
            "medium_cold_ms": next((c["ms"] for c in medium if c["label"] == "cold"), None)}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", default="")
    args = parser.parse_args()

    cfg = load_config()
    workdir = Path(tempfile.mkdtemp(prefix="p0_tts_"))
    print(f"HERMES_HOME={HERMES_HOME}  workdir={workdir}")

    print("\n==== T0.6 TTS 单句耗时（cute 命令 = edge-tts）====")
    t06 = bench_tts(cfg, workdir)
    if "error" in t06:
        print("FAIL:", t06["error"])
    else:
        for name, s in t06["samples"].items():
            print(f"  {name:9s} {s['chars']:2d}字  times_ms={s['times_ms']}  median={s['median_ms']}ms "
                  f"bytes={s['median_bytes']}  fmt={s['formats']}  ok={s['all_ok']}")
        print(f"  => 25 字中位耗时 = {t06['median_25char_ms']}ms  "
              f"(D5 阈值 {TTS_D5_THRESHOLD_MS}ms, triggered={t06['d5_triggered']})")
        print(f"  => T0.6 {'PASS' if t06['pass'] else 'FAIL'}")

    print("\n==== T0.6b D5 备选：edge_tts 库直连（同音色 zh-CN-XiaoxuanNeural，28 字样本 x3）====")
    t06b = bench_tts_direct(3)
    if "error" in t06b:
        print("  FAIL:", t06b["error"])
    else:
        for i, r in enumerate(t06b["runs"]):
            print(f"  run{i}: TTFA={r['ttfa_ms']}ms total={r['total_ms']}ms bytes={r['bytes']}")
        print(f"  => TTFA 中位 {t06b['ttfa_median_ms']}ms, 总耗时中位 {t06b['total_median_ms']}ms")
        print(f"  => T0.6b {'PASS' if t06b['pass'] else 'FAIL'}")

    print("\n==== T0.7 本地 STT（faster-whisper，stt.provider=local）====")
    t07 = bench_stt(workdir)
    for c in t07["calls"]:
        print(f"  [{c.get('label')}] {c.get('sample')}: ms={c.get('ms')} success={c.get('success')} "
              f"sim={c.get('similarity')} provider={c.get('provider')} model={c.get('model')}")
        if c.get("t2s_changed"):
            print(f"      raw(繁体)={c.get('raw_transcript')!r}")
        print(f"      transcript(t2s)={c.get('transcript')!r} err={c.get('error')!r}")
    print(f"  => medium cold={t07.get('medium_cold_ms')}ms warm={t07.get('medium_warm_ms')}ms")
    print(f"  => T0.7 {'PASS' if t07['pass'] else 'FAIL'}")

    if args.json:
        out = {"t06_tts": {k: v for k, v in t06.items() if k != "runs"} | {"runs": t06.get("runs", [])},
               "t06b_tts_direct": t06b,
               "t07_stt": t07}
        Path(args.json).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"results -> {args.json}")

    ok = t06.get("pass") and t07.get("pass") and t06b.get("pass")
    print("\n==== 汇总 ====")
    print(f"T0.6 {'PASS' if t06.get('pass') else 'FAIL'}   T0.6b {'PASS' if t06b.get('pass') else 'FAIL'}   "
          f"T0.7 {'PASS' if t07.get('pass') else 'FAIL'}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
