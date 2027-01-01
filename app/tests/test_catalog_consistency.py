"""P1.2 立绘模块抽离：catalog.py（白名单唯一来源）与 rig.js / index.html / assets 双向一致。"""
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.catalog import ACTIONS as CAT_ACTIONS
from app.catalog import EMOTIONS as CAT_EMOTIONS
from app.catalog import FX as CAT_FX
from app.catalog import TILT as CAT_TILT
from app.server import app

STATIC = Path(__file__).resolve().parents[1] / "static"
RIG_JS = STATIC / "rig.js"
INDEX_HTML = STATIC / "index.html"
RIG_CSS = STATIC / "rig.css"
ASSETS = STATIC / "assets"


def _js_block_keys(src: str, name: str) -> list[str]:
    """从 `const NAME = { ... }` 的对象字面量里抽出**顶层**键名（按缩进识别，跳过嵌套键）。"""
    m = re.search(rf"const\s+{name}\s*=\s*\{{", src)
    assert m, f"rig.js 里找不到 const {name} = {{"
    i = src.index("{", m.start())
    depth, end = 0, None
    for j in range(i, len(src)):
        if src[j] == "{":
            depth += 1
        elif src[j] == "}":
            depth -= 1
            if depth == 0:
                end = j
                break
    assert end is not None, f"{name} 对象没有闭合"
    lines = src[i + 1:end].splitlines()
    cand = []
    for line in lines:
        mm = re.match(r"^(\s*)([a-z_]+):\s", line)
        if mm:
            cand.append((len(mm.group(1)), mm.group(2)))
    assert cand, f"{name} 里没解析出键"
    top = min(ind for ind, _ in cand)
    return [k for ind, k in cand if ind == top]


def _js_tilt(src: str) -> dict:
    m = re.search(r"const\s+TILT\s*=\s*\{\s*min:\s*(-?[\d.]+)\s*,\s*max:\s*(-?[\d.]+)\s*,\s*def:\s*(-?[\d.]+)\s*\}", src)
    assert m, "rig.js 里找不到 const TILT = { min, max, def }"
    return {"min": float(m.group(1)), "max": float(m.group(2)), "def": float(m.group(3))}


def test_rig_js_constants_match_catalog():
    src = RIG_JS.read_text(encoding="utf-8")
    assert _js_block_keys(src, "EMOTIONS") == list(CAT_EMOTIONS)
    assert _js_block_keys(src, "ACTIONS") == list(CAT_ACTIONS)
    assert _js_block_keys(src, "FX") == list(CAT_FX)
    t = _js_tilt(src)
    assert (t["min"], t["max"], t["def"]) == (float(CAT_TILT["min"]), float(CAT_TILT["max"]), float(CAT_TILT["def"]))


def test_rig_js_public_surface():
    src = RIG_JS.read_text(encoding="utf-8")
    m = re.search(r"^\s*window\.rig\s*=\s*\{([^}]*)\}", src, re.M)
    assert m, "rig.js 必须暴露 window.rig = { ... }"
    names = [n.strip().split(":")[0].strip() for n in m.group(1).split(",") if n.strip()]
    assert names == ["apply", "setTalking", "setCatalog", "setMouthLevel", "setMouthOpen"]


def test_mouth_driver_wired_in_page():
    """P2.3：mouth.js 在 app.js 之前加载；rig.css 暴露 --voice 变量。"""
    html = re.sub(r'\?v=[^"]*', '', INDEX_HTML.read_text(encoding="utf-8"))
    assert (STATIC / "mouth.js").is_file()
    assert html.index('src="mouth.js"') < html.index('src="app.js"')
    css = (STATIC / "rig.css").read_text(encoding="utf-8")
    assert "--voice" in css


def test_index_html_local_assets_and_heads():
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "media.doubao.com" not in html, "index.html 不能再用豆包远程图"
    assert not re.search(r'(?:src|href)\s*=\s*"https?://', html), "index.html 不应依赖外链资源"
    heads = re.findall(r'<img[^>]*class="[^"]*\bhead\b[^"]*"[^>]*>', html, re.S)
    exprs = []
    for tag in heads:
        m_exp = re.search(r'data-expr="([a-z_]+)"', tag)
        m_src = re.search(r'src="([^"]+)"', tag)
        assert m_exp and m_src, f"head img 缺 data-expr/src: {tag}"
        exprs.append(m_exp.group(1))
        assert m_src.group(1) == f"assets/rig-head-{m_exp.group(1)}.webp"
        assert (STATIC / m_src.group(1)).is_file(), f"缺文件 {m_src.group(1)}"
    assert sorted(exprs) == sorted(CAT_EMOTIONS) and len(exprs) == len(CAT_EMOTIONS) == 12
    assert 'src="assets/rig-body.webp"' in html
    assert (ASSETS / "rig-body.webp").is_file()
    for e in CAT_EMOTIONS:
        assert (ASSETS / f"rig-head-{e}.webp").is_file()
    # 舞台 DOM 骨架
    for frag in ('id="stage"', 'id="charFloat"', 'id="charMotion"', 'id="headTilt"', 'id="headWrap"', 'id="fxLayer"'):
        assert frag in html, f"index.html 缺 {frag}"
    # 聊天骨架 + 语音按钮占位（P2）
    for frag in ('id="messages"', 'id="chatInput"', 'id="sendBtn"', 'id="stopBtn"', 'id="voiceBtn"', 'id="statusPill"'):
        assert frag in html, f"index.html 缺 {frag}"
    assert RIG_CSS.is_file()


def test_index_stage_has_layered_rig():
    """P6.5：舞台 DOM 拆成 body/head(角度+生命感+动作+微动作)/eyes/face 分层，呼吸由 CSS 变量驱动。"""
    html = INDEX_HTML.read_text(encoding="utf-8")
    ids = ['id="headTilt"', 'id="headLife"', 'id="headWrap"', 'id="microWrap"', 'id="faceGaze"']
    pos = [html.index(x) for x in ids]
    assert pos == sorted(pos), f"分层 DOM 嵌套顺序不对: {pos}"
    assert html.index('id="faceGaze"') < html.index('data-expr="smile"')
    css = RIG_CSS.read_text(encoding="utf-8")
    for frag in (".head-life", ".micro-wrap", ".face-gaze", "var(--breath-dur", "var(--breath-y", "animation:breathe var(--breath-dur"):
        assert frag in css, f"rig.css 缺 {frag}"
    rig = RIG_JS.read_text(encoding="utf-8")
    for q in ("#headLife", "#microWrap", "#faceGaze"):
        assert q in rig, f"rig.js 未绑定 {q}"


def test_rig_css_has_actions_and_stage():
    css = RIG_CSS.read_text(encoding="utf-8")
    for frag in ("--tilt", ".char-motion", ".head-tilt", ".head.on", ".fx-layer", ".fx-item"):
        assert frag in css
    # P6.10：身体动作改由 rig.js 的 BODY_MOTION 用 WAAPI 播放（便于在途接替时从当前矩阵起手）
    rig = RIG_JS.read_text(encoding="utf-8")
    assert _js_block_keys(rig, "BODY_MOTION") == ["bounce", "cheer", "surprise", "shy", "lean", "sway", "doze", "peek"]


def test_catalog_api():
    client = TestClient(app)
    r = client.get("/api/catalog")
    assert r.status_code == 200
    body = r.json()
    assert body["emotions"] == list(CAT_EMOTIONS)
    assert body["actions"] == list(CAT_ACTIONS)
    assert body["fx"] == list(CAT_FX)
    assert body["tilt"] == CAT_TILT
    # talk/blink 不开放给模型当表情
    assert "talk" not in body["model"]["emotions"] and "blink" not in body["model"]["emotions"]
    assert "smile" in body["model"]["emotions"]


def test_static_served_by_server():
    client = TestClient(app)
    r = client.get("/")
    assert r.status_code == 200 and "assets/rig-body.webp" in r.text
    assert client.get("/rig.js").status_code == 200
    assert client.get("/rig.css").status_code == 200
    r = client.get("/assets/rig-body.webp")
    assert r.status_code == 200 and r.headers["content-type"].startswith("image/webp")
