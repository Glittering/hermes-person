#!/usr/bin/env bash
# P3.3 安装 Hermes Dashboard 插件「hermes-person」：
#   1) 把仓库 plugin/ 幂等同步到 <HERMES_HOME>/plugins/hermes-person
#   2) 默认调用 hermes plugins enable hermes-person（--no-enable 可跳过）
# 用法：bash scripts/install_dashboard_plugin.sh [--hermes-home PATH] [--no-enable]
set -euo pipefail

usage() {
  cat <<'EOF'
用法: bash scripts/install_dashboard_plugin.sh [--hermes-home PATH] [--no-enable]

  --hermes-home PATH   Hermes 目录（默认 ${HERMES_HOME:-$HOME/.hermes}）
  --no-enable          只复制插件文件，不调用 hermes plugins enable
  -h, --help           显示本帮助
EOF
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
SRC="$REPO_ROOT/plugin"
HERMES_HOME_DIR="${HERMES_HOME:-$HOME/.hermes}"
DO_ENABLE=1

while [ "$#" -gt 0 ]; do
  case "$1" in
    --hermes-home)
      [ "$#" -ge 2 ] || { echo "错误: --hermes-home 需要路径参数" >&2; usage >&2; exit 2; }
      HERMES_HOME_DIR="$2"
      shift 2
      ;;
    --no-enable)
      DO_ENABLE=0
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "错误: 未知参数 $1" >&2
      usage >&2
      exit 2
      ;;
  esac
done

for rel in plugin.yaml __init__.py dashboard/manifest.json dashboard/dist/index.js dashboard/dist/style.css; do
  if [ ! -f "$SRC/$rel" ]; then
    echo "错误: 插件源文件缺失: $SRC/$rel" >&2
    exit 1
  fi
done

PARENT="$HERMES_HOME_DIR/plugins"
TARGET="$PARENT/hermes-person"
mkdir -p "$TARGET"

if command -v rsync >/dev/null 2>&1; then
  rsync -a --delete --exclude '__pycache__' --exclude '*.pyc' "$SRC/" "$TARGET/"
else
  # 无 rsync 的兜底：清理目标后整目录复制（仅限本插件自己的目录）
  find "$TARGET" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
  cp -R "$SRC/." "$TARGET/"
fi
echo "已安装 Dashboard 插件 → $TARGET"

if [ "$DO_ENABLE" -eq 0 ]; then
  echo "未启用（--no-enable）：可运行 hermes plugins enable hermes-person 启用"
  exit 0
fi

HERMES_CLI="${HERMES_CLI:-}"
if [ -z "$HERMES_CLI" ]; then
  if [ -x "$HOME/.local/bin/hermes" ]; then
    HERMES_CLI="$HOME/.local/bin/hermes"
  elif command -v hermes >/dev/null 2>&1; then
    HERMES_CLI="$(command -v hermes)"
  else
    echo "错误: 未找到 hermes 命令；请手动执行 hermes plugins enable hermes-person" >&2
    exit 1
  fi
fi

echo "启用插件：hermes plugins enable hermes-person"
HERMES_HOME="$HERMES_HOME_DIR" "$HERMES_CLI" plugins enable hermes-person --no-allow-tool-override
echo "完成：重启 hermes dashboard 后左侧栏会出现「陪伴端」（/hermes-person）"
