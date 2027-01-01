"""静态资源缓存回归测试：防止 Safari 混用旧 reconnect.js 与新 app.js 导致页面连不上 WS。"""
import re

from fastapi.testclient import TestClient

from app.server import app


def test_html_asset_urls_are_versioned():
    """index.html 的 CSS/JS 资源必须带版本查询串，避免浏览器命中旧缓存。"""
    r = TestClient(app).get("/")
    assert r.status_code == 200
    html = r.text
    refs = re.findall(r'(?:src|href)="([^"]+\.(?:js|css)(?:\?[^"]*)?)"', html)
    assert refs, "index.html 里没有找到本地 JS/CSS 引用"
    missing = [ref for ref in refs if "?v=" not in ref]
    assert not missing, f"缺少缓存版本号: {missing}"


def test_static_assets_require_revalidation():
    """HTML/JS/CSS 必须返回 no-cache 类缓存头，保证改动后浏览器会重新校验。"""
    client = TestClient(app)
    for path in ("/", "/app.js", "/reconnect.js", "/rig.css"):
        r = client.get(path)
        assert r.status_code == 200, path
        cc = r.headers.get("cache-control", "")
        assert "no-cache" in cc or "no-store" in cc, (path, cc)
