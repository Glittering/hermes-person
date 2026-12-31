#!/usr/bin/env bash
# 启动 hermes-person 本地后端（默认 http://127.0.0.1:8790）。
# D2：不建独立 venv，复用 Hermes 安装环境里的 venv python。
# 用法：bash app/run.sh            （可用 HERMES_PY / HERMES_PERSON_PORT / HERMES_HOME 覆盖）
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
cd "$ROOT"

HOST="${HERMES_PERSON_HOST:-127.0.0.1}"
PORT="${HERMES_PERSON_PORT:-8790}"

check_basic() {  # 能 import fastapi + uvicorn
  [ -x "$1" ] && "$1" -c 'import fastapi, uvicorn' >/dev/null 2>&1
}
check_full() {   # 再加 yaml / edge_tts / Hermes STT 模块（P1.5、P2.1 需要）
  check_basic "$1" && "$1" -c 'import yaml, edge_tts, speech.transcription.transcriber' >/dev/null 2>&1
}

resolve_hermes_py() {
  if [ -n "${HERMES_PY:-}" ]; then
    if check_basic "$HERMES_PY"; then printf '%s\n' "$HERMES_PY"; return 0; fi
    echo "[hermes-person] HERMES_PY=$HERMES_PY 不可用（需能 import fastapi, uvicorn）" >&2
    return 1
  fi
  local home="${HERMES_HOME:-$HOME/.hermes}"
  local py
  # 1) 优先完整环境（yaml + edge_tts + speech.transcription.transcriber）
  while IFS= read -r py; do
    if check_full "$py"; then printf '%s\n' "$py"; return 0; fi
  done < <(ls -1 "$home"/installs/*/environments/*/venv/bin/python 2>/dev/null | sort)
  # 2) 退而求其次：只要 fastapi + uvicorn
  while IFS= read -r py; do
    if check_basic "$py"; then printf '%s\n' "$py"; return 0; fi
  done < <(ls -1 "$home"/installs/*/environments/*/venv/bin/python 2>/dev/null | sort)
  return 1
}

if ! HERMES_PY_BIN="$(resolve_hermes_py)"; then
  echo "[hermes-person] 找不到可用的 Hermes venv python；请用 HERMES_PY=/path/to/python bash app/run.sh 指定" >&2
  exit 1
fi

echo "[hermes-person] python=$HERMES_PY_BIN"
echo "[hermes-person] http://$HOST:$PORT"
export HERMES_PERSON_DIAG="${HERMES_PERSON_DIAG:-1}"   # P4.3：语音/播放诊断日志（INFO）
exec "$HERMES_PY_BIN" -m uvicorn app.server:app --host "$HOST" --port "$PORT"
