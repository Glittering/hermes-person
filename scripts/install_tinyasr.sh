#!/usr/bin/env bash
# P6.15：安装可选 TinyASR 引擎到 app/cache/tinyasr（或 HERMES_PERSON_TINYASR_DIR）
# 需要本机有 git / python3 / curl / gzip / cargo（Rust）。
# 环境变量：TINYASR_REF（默认固定到已验证的 82df8aa）、TINYASR_REPO、HF_ENDPOINT、HF_REPO、TINYASR_MAX_MODEL_VERSION。
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
TARGET="${HERMES_PERSON_TINYASR_DIR:-$ROOT/app/cache/tinyasr}"
REF="${TINYASR_REF:-82df8aa}"
REPO="${TINYASR_REPO:-https://github.com/dkaraush/tinyasr.git}"
HF_ENDPOINT="${HF_ENDPOINT:-https://hf-mirror.com}"
HF_REPO="${HF_REPO:-TelegramMessenger/TinyASR}"
MAX_VER="${TINYASR_MAX_MODEL_VERSION:-10}"

for cmd in git python3 curl gzip; do
  command -v "$cmd" >/dev/null 2>&1 || { echo "缺少命令: $cmd" >&2; exit 1; }
done
if ! command -v cargo >/dev/null 2>&1; then
  echo "缺少 Rust 工具链 cargo。请先安装 Rust（https://rustup.rs，macOS 也可 brew install rust），再重跑本脚本。" >&2
  exit 1
fi
case "$(uname -s)" in
  Darwin) LIB_NAME="libtinyasr.dylib" ;;
  Linux) LIB_NAME="libtinyasr.so" ;;
  *) echo "暂不支持当前平台: $(uname -s)（仅 macOS / Linux）" >&2; exit 1 ;;
esac

TMP="$(mktemp -d "${TMPDIR:-/tmp}/tinyasr-install.XXXXXX")"
cleanup() { rm -rf "$TMP"; }
trap cleanup EXIT
mkdir -p "$TARGET"

echo "==> 1/4 拉取 TinyASR 源码（${REF}）"
git clone --quiet "$REPO" "$TMP/src"
git -C "$TMP/src" checkout --quiet "$REF"
ACTUAL_REF="$(git -C "$TMP/src" rev-parse --short HEAD)"

echo "==> 2/4 构建 ${LIB_NAME}（cargo build --release --features c-api）"
python3 - "$TMP/src/Cargo.toml" <<'PY'
import sys
from pathlib import Path
p = Path(sys.argv[1])
s = p.read_text(encoding="utf-8")
if '"cdylib"' not in s:
    old = 'crate-type = ["rlib", "staticlib"]'
    if old not in s:
        raise SystemExit("Cargo.toml 的 crate-type 与预期不一致，无法加入 cdylib")
    p.write_text(s.replace(old, 'crate-type = ["rlib", "staticlib", "cdylib"]'), encoding="utf-8")
PY
(cd "$TMP/src" && cargo build --release --features c-api)
if [ ! -f "$TMP/src/target/release/$LIB_NAME" ]; then
  echo "构建产物不存在: target/release/$LIB_NAME" >&2
  exit 1
fi

echo "==> 3/4 下载中文模型包 / Silero VAD / tinypar（${HF_ENDPOINT}）"
curl -fsSL --retry 3 --connect-timeout 15 "$HF_ENDPOINT/$HF_REPO/resolve/main/models.json" -o "$TMP/models.json"
python3 - "$TMP/models.json" "$MAX_VER" "$HF_ENDPOINT" "$HF_REPO" "$TMP/plan.tsv" <<'PY'
import json, sys
from pathlib import Path

models_path, max_ver, endpoint, repo, out_path = sys.argv[1:6]
entries = json.loads(Path(models_path).read_text(encoding="utf-8"))
lib_ver = int(max_ver)
best = {}
for e in entries:
    if int(e.get("version", 0)) > lib_ver:
        continue
    langs = [str(x).lower() for x in e.get("languages", [])]
    for code in langs:
        if code not in best or int(e.get("version", 0)) > int(best[code].get("version", 0)):
            best[code] = e

def pick(code):
    e = best.get(code.lower())
    if not e:
        raise SystemExit(f"models.json 中没有可用版本 <= {lib_ver} 的 {code}")
    url = str(e["model"])
    prefix = "https://huggingface.co/"
    if url.startswith(prefix):
        url = endpoint.rstrip("/") + "/" + url[len(prefix):]
    return e.get("version"), url, ",".join(e.get("languages", []))

plan = [
    ("zh.tzf", pick("zh-Hans")),
    ("silero_vad.onnx", pick("silero-vad")),
    ("tinypar.tpar", pick("tinypar")),
]
lines = []
for filename, (ver, url, langs) in plan:
    lines.append("\t".join([filename, str(ver), url, langs]))
Path(out_path).write_text("\n".join(lines) + "\n", encoding="utf-8")
PY

while IFS=$'\t' read -r FILENAME VER URL LANGS; do
  [ -n "$FILENAME" ] || continue
  echo "    - $FILENAME (v$VER; $LANGS)"
  if ! curl -fsSL --retry 3 --connect-timeout 15 "$URL" -o "$TMP/$FILENAME.gz"; then
    if [ "$FILENAME" = "tinypar.tpar" ]; then
      echo "      tinypar 下载失败，跳过（分段可选）" >&2
      continue
    fi
    echo "模型下载失败: $URL" >&2
    exit 1
  fi
  gzip -dc "$TMP/$FILENAME.gz" > "$TMP/$FILENAME"
  [ -s "$TMP/$FILENAME" ] || { echo "解压结果为空: $FILENAME" >&2; exit 1; }
done < "$TMP/plan.tsv"

echo "==> 4/4 安装到 $TARGET"
install -m 755 "$TMP/src/target/release/$LIB_NAME" "$TARGET/$LIB_NAME"
for f in zh.tzf silero_vad.onnx tinypar.tpar; do
  if [ -s "$TMP/$f" ]; then mv -f "$TMP/$f" "$TARGET/$f"; fi
done
cp "$TMP/plan.tsv" "$TARGET/models.plan.tsv"
python3 - "$TARGET" "$ACTUAL_REF" <<'PY'
import datetime, json, sys
from pathlib import Path
target = Path(sys.argv[1])
rows = []
for line in (target / "models.plan.tsv").read_text(encoding="utf-8").splitlines():
    name, ver, url, langs = (line.split("\t") + ["", "", "", ""])[:4]
    rows.append({"file": name, "version": int(ver), "url": url, "languages": langs})
manifest = {
    "engine": "tinyasr",
    "source_commit": sys.argv[2],
    "installed_at": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
    "models": rows,
}
(target / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
PY

API_VERSION="$(python3 - "$TARGET/$LIB_NAME" <<'PY'
import ctypes, sys
lib = ctypes.CDLL(sys.argv[1])
lib.tinyasr_version.restype = ctypes.c_uint32
print(int(lib.tinyasr_version()))
PY
)"
echo "安装完成: ${TARGET}（TinyASR API v${API_VERSION}，源提交 ${ACTUAL_REF}）"
ls -lh "$TARGET/$LIB_NAME" "$TARGET/zh.tzf" "$TARGET/silero_vad.onnx" 2>/dev/null || true
echo
echo "启用方式（默认仍为 faster_whisper small）："
echo "  HERMES_PERSON_STT_ENGINE=tinyasr bash app/run.sh   # 指定 TinyASR，缺失自动回退 faster-whisper"
echo "  HERMES_PERSON_STT_ENGINE=auto bash app/run.sh      # 有 TinyASR 就优先用，没有就用 faster-whisper"
