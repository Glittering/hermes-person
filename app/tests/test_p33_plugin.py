"""P3.3 Hermes Dashboard 插件封装（红测）：
- plugin/ 目录 = 可安装到 ~/.hermes/plugins/hermes-person 的原生插件包（plugin.yaml + __init__.py + dashboard/）
- dashboard/manifest.json：name=hermes-person、tab.path=/hermes-person、entry=dist/index.js、css、icon
- dashboard/dist/index.js：SDK 注册 + iframe 嵌入 127.0.0.1:8790，无外部依赖/CDN
- scripts/install_dashboard_plugin.sh：幂等安装到指定 HERMES_HOME（--no-enable 不触碰真实配置）
"""
import importlib.util
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
PLUGIN = ROOT / "plugin"
DASH = PLUGIN / "dashboard"
MANIFEST_YAML = PLUGIN / "plugin.yaml"
INIT_PY = PLUGIN / "__init__.py"
MANIFEST_JSON = DASH / "manifest.json"
BUNDLE_JS = DASH / "dist" / "index.js"
BUNDLE_CSS = DASH / "dist" / "style.css"
README = PLUGIN / "README.md"
INSTALL_SH = ROOT / "scripts" / "install_dashboard_plugin.sh"


def _load_manifest():
    assert MANIFEST_JSON.is_file(), f"缺少 {MANIFEST_JSON}"
    return json.loads(MANIFEST_JSON.read_text(encoding="utf-8"))


def test_plugin_native_manifest_and_noop_register():
    assert MANIFEST_YAML.is_file(), f"缺少 {MANIFEST_YAML}"
    data = yaml.safe_load(MANIFEST_YAML.read_text(encoding="utf-8"))
    assert isinstance(data, dict)
    assert data["name"] == "hermes-person"
    assert str(data.get("version", "")).strip()
    assert str(data.get("description", "")).strip()
    assert str(data.get("label", "")).strip()
    assert data.get("kind", "standalone") == "standalone"
    # 不声明 agent 工具/钩子：Dashboard 插件只嵌入前端页面，不改变 Hermes 内核行为
    assert not data.get("provides_tools")
    assert not data.get("provides_hooks")

    assert INIT_PY.is_file(), f"缺少 {INIT_PY}"
    spec = importlib.util.spec_from_file_location("hp_p33_plugin_init", INIT_PY)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    # 仅验证入口可注册；不往仓库 plugin/ 里写 __pycache__（安装脚本/测试随后断言源码树干净）
    old_bytecode = sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    finally:
        sys.dont_write_bytecode = old_bytecode
    assert callable(getattr(mod, "register", None)), "__init__.py 必须暴露 register(ctx)"
    assert mod.register(object()) is None


def test_dashboard_manifest_matches_hermes_plugin_schema():
    manifest = _load_manifest()
    yaml_data = yaml.safe_load(MANIFEST_YAML.read_text(encoding="utf-8"))
    assert manifest["name"] == "hermes-person"
    assert manifest["label"] and manifest["description"]
    assert manifest["version"] == str(yaml_data["version"])
    assert manifest["icon"] == "Heart"  # Hermes Dashboard ICON_MAP 内置可用图标
    tab = manifest["tab"]
    assert tab["path"] == "/hermes-person"
    assert tab["path"].startswith("/")
    assert tab.get("position") == "end"
    assert not tab.get("override")
    assert not tab.get("hidden")
    assert manifest["entry"] == "dist/index.js"
    assert manifest["css"] == "dist/style.css"
    # 直接 iframe 8790，不挂 plugin_api.py 后端
    assert "api" not in manifest or not manifest.get("api")
    assert BUNDLE_JS.is_file() and BUNDLE_JS.stat().st_size > 500
    assert BUNDLE_CSS.is_file() and BUNDLE_CSS.stat().st_size > 100
    # 资产路径必须在 dashboard/ 内且是允许的浏览器资产后缀
    for key in ("entry", "css"):
        rel = manifest[key]
        assert (DASH / rel).resolve().is_relative_to(DASH.resolve())


def test_dashboard_bundle_uses_host_sdk_and_embeds_8790_without_cdn():
    js = BUNDLE_JS.read_text(encoding="utf-8")
    css = BUNDLE_CSS.read_text(encoding="utf-8")

    node = shutil.which("node")
    if node:
        r = subprocess.run([node, "--check", str(BUNDLE_JS)], capture_output=True, text=True, timeout=30)
        assert r.returncode == 0, f"node --check 失败: {r.stderr}"

    assert "hermes-person" in js
    assert "http://127.0.0.1:8790/" in js
    assert "__HERMES_PLUGIN_SDK__" in js
    assert "__HERMES_PLUGINS__" in js
    assert re.search(r"\.register\(\s*(?:PLUGIN_NAME|['\"]hermes-person['\"])", js)
    assert "'iframe'" in js or '"iframe"' in js
    assert "microphone" in js and "autoplay" in js
    # 不使用 sandbox：陪伴端需要 localStorage / WebSocket / 麦克风 / 音频播放
    assert not re.search(r"sandbox\s*:", js)
    # 无构建产物依赖：不 import 宿主内部模块、不加载外链脚本/字体
    assert not re.search(r"^\s*import\s", js, re.M)
    assert not re.search(r"https?://(?!127\.0\.0\.1:8790/)", js.replace("http://www.w3.org/2000/svg", ""))
    assert "unpkg" not in js and "cdn" not in js.lower()

    # 样式：插件根容器占满 Dashboard 内容区，iframe 填满剩余高度且无边框
    assert re.search(r"\.hp-plugin-root\s*\{[^}]*display\s*:\s*flex", css)
    assert re.search(r"\.hp-plugin-root\s*\{[^}]*flex-direction\s*:\s*column", css)
    assert re.search(r"\.hp-plugin-root\s*\{[^}]*height\s*:\s*calc\(100vh\s*-\s*\d+px\)", css)
    assert re.search(r"\.hp-plugin-frame\s*\{[^}]*flex\s*:\s*1", css)
    assert re.search(r"\.hp-plugin-frame\s*\{[^}]*border\s*:\s*(?:0|none)", css)
    assert re.search(r"\.hp-plugin-frame\s*\{[^}]*width\s*:\s*100%", css)


def test_readme_documents_install_enable_and_usage():
    assert README.is_file(), f"缺少 {README}"
    text = README.read_text(encoding="utf-8")
    for needle in (
        "scripts/install_dashboard_plugin.sh",
        "~/.hermes/plugins/hermes-person",
        "hermes plugins enable hermes-person",
        "http://127.0.0.1:8790",
        "/hermes-person",
        "bash app/run.sh",
        "hermes dashboard",
    ):
        assert needle in text, f"README 缺少说明: {needle}"


def test_install_script_is_syntax_valid_and_copies_idempotently(tmp_path):
    assert INSTALL_SH.is_file(), f"缺少 {INSTALL_SH}"
    r = subprocess.run(["bash", "-n", str(INSTALL_SH)], capture_output=True, text=True, timeout=15)
    assert r.returncode == 0, r.stderr

    home = tmp_path / "hermes_home"
    target = home / "plugins" / "hermes-person"
    # 故意放一个旧文件，验证重装会清掉目标内陈旧文件
    target.mkdir(parents=True)
    (target / "stale.txt").write_text("old", encoding="utf-8")

    r = subprocess.run(
        ["bash", str(INSTALL_SH), "--hermes-home", str(home), "--no-enable"],
        capture_output=True, text=True, timeout=30,
    )
    assert r.returncode == 0, f"STDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
    for rel in ("plugin.yaml", "__init__.py", "README.md", "dashboard/manifest.json", "dashboard/dist/index.js", "dashboard/dist/style.css"):
        assert (target / rel).is_file(), f"安装后缺少 {rel}"
    assert not (target / "stale.txt").exists(), "rsync --delete 应清理目标内陈旧文件"
    assert str(target) in r.stdout
    # 源文件保持干净（不因安装被改动）
    assert not list(PLUGIN.rglob("__pycache__"))

    # 再跑一次仍成功（幂等）
    r2 = subprocess.run(
        ["bash", str(INSTALL_SH), "--hermes-home", str(home), "--no-enable"],
        capture_output=True, text=True, timeout=30,
    )
    assert r2.returncode == 0, r2.stderr
    assert (target / "dashboard" / "manifest.json").read_text(encoding="utf-8") == MANIFEST_JSON.read_text(encoding="utf-8")

    # --help / 缺参检查
    help_r = subprocess.run(["bash", str(INSTALL_SH), "--help"], capture_output=True, text=True, timeout=15)
    assert help_r.returncode == 0
    assert "--hermes-home" in help_r.stdout and "--no-enable" in help_r.stdout
