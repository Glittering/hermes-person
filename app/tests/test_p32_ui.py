"""P3.2 置顶小窗前端 mini 模式（红测）：
- index.html：?mini=1 立即标记 html.mini；窗口控制按钮 #winMin/#winClose（仅 Electron 显示）；mini 布局与拖拽 CSS
- app.js：window.hermesDesktop 桥接最小化/关闭；非 Electron 安全降级
- server：/?mini=1 返回同一页面
"""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.server import app

STATIC = Path(__file__).resolve().parents[1] / "static"
INDEX = STATIC / "index.html"
APP_JS = STATIC / "app.js"


def test_index_has_early_mini_bootstrap_and_window_controls():
    html = INDEX.read_text(encoding="utf-8")
    # head 中、样式/正文之前根据 ?mini=1 给 html 加 mini 类
    head = html.split("</head>", 1)[0]
    assert re.search(r"URLSearchParams\(location\.search\)\.get\(['\"]mini['\"]\)", head), "缺少 ?mini=1 解析脚本"
    assert "classList.add('mini')" in head
    # 在整份文档中，mini 类脚本必须先于 <body> 出现
    assert html.index("classList.add('mini')") < html.index("<body")
    # 窗口控制按钮存在于顶部状态条内（type=button，避免误触发表单）
    m = re.search(r'<div[^>]*class="[^"]*win-controls[^"]*"[^>]*>(.*?)</div>', html, re.S)
    assert m, "缺少 .win-controls 容器"
    block = m.group(1)
    assert 'id="winMin"' in block and 'type="button"' in block
    assert 'id="winClose"' in block and 'type="button"' in block
    assert 'aria-label="最小化"' in block and 'aria-label="关闭"' in block


def test_index_mini_css_transparent_draggable_compact():
    html = INDEX.read_text(encoding="utf-8")
    style = "\n".join(re.findall(r"<style[^>]*>(.*?)</style>", html, re.S))
    # Electron 透明窗口：mini 模式 html/body 透明；非 Electron 浏览器预览保留暖色底
    assert re.search(r"html\.mini\s+body\s*\{[^}]*background\s*:\s*transparent", style), "mini body 应透明"
    assert re.search(r"html\.mini:not\(\.is-electron\)\s+body\s*\{[^}]*background", style), "非 Electron mini 需有预览底色"
    # 窗口控制按钮默认隐藏，只在 Electron mini 下显示
    assert re.search(r"\.win-controls\s*\{[^}]*display\s*:\s*none", style)
    assert re.search(r"html\.is-electron\.mini\s+\.win-controls\s*\{[^}]*display\s*:\s*flex", style)
    # 拖拽区域 + 交互元素 no-drag
    assert re.search(r"html\.mini\s+\.topbar\s*\{[^}]*-webkit-app-region\s*:\s*drag", style)
    assert re.search(r"html\.mini\s+\.stage-col\s*\{[^}]*-webkit-app-region\s*:\s*drag", style)
    assert re.search(r"\.win-controls[\s\S]{0,120}-webkit-app-region\s*:\s*no-drag", style)
    # 紧凑单列布局、占满窗口高度、不出现整页滚动
    assert re.search(r"html\.mini\s+\.app\s*\{[^}]*flex-direction\s*:\s*column", style)
    assert re.search(r"html\.mini\s+\.app\s*\{[^}]*height\s*:\s*calc\(100vh\s*-\s*40px\)", style)
    assert re.search(r"html\.mini\s+\.chat-input\s+input|html\.mini\s+\.chat-input\s*\{", style)
    # mini 下收起旧的状态条 ×（避免与窗口关闭按钮混淆）
    assert re.search(r"html\.mini\s+\.status-close\s*\{[^}]*display\s*:\s*none", style)


def test_app_js_desktop_bridge_minimize_and_close():
    js = APP_JS.read_text(encoding="utf-8")
    assert "window.hermesDesktop" in js
    assert re.search(r"document\.documentElement\.classList\.add\(\s*['\"]is-electron['\"]\s*\)", js) or "is-electron" in js
    assert re.search(r"winMin", js) and re.search(r"hermesDesktop\.minimize\(\)", js)
    assert re.search(r"winClose", js) and re.search(r"hermesDesktop\.close\(\)", js)
    # 非 Electron 浏览器里桥不存在也不能抛错：调用前有条件判断
    assert re.search(r"if\s*\(\s*window\.hermesDesktop\s*\)\s*winMin", js) or "if (window.hermesDesktop)" in js


def test_server_serves_mini_page_for_query():
    r = TestClient(app).get("/?mini=1")
    assert r.status_code == 200
    assert "classList.add('mini')" in r.text
    assert 'id="winMin"' in r.text
