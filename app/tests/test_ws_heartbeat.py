"""P4.7：WebSocket 常驻心跳与快速重连接线测试。

服务端：收到 {"type":"ping","id":x} 立刻回 {"type":"pong","id":x}（不进入 run 缓冲/不占 seq）。
前端：建连后启动心跳（默认 15s 探活 / 5s 超时），收到任意服务端消息视为存活；
心跳超时立即强制断开并走即时重连（不再等退避），页面唤醒/网络恢复/切回前台立即探活或重连。
"""
from pathlib import Path

from fastapi.testclient import TestClient

from app.server import app

STATIC = Path(__file__).resolve().parents[1] / "static"
APP_JS = STATIC / "app.js"
RECONNECT_JS = STATIC / "reconnect.js"


def test_ws_ping_returns_pong_immediately():
    with TestClient(app).websocket_connect("/ws") as ws:
        ws.send_json({"type": "ping", "id": 7})
        msg = ws.receive_json()
        assert msg == {"type": "pong", "id": 7}
        ws.send_json({"type": "ping"})
        assert ws.receive_json() == {"type": "pong", "id": None}
        # ping/pong 不破坏正常 hello 协议
        ws.send_json({"type": "hello"})
        assert ws.receive_json()["type"] == "hello.ok"


def test_app_js_persistent_ws_heartbeat_wiring():
    js = APP_JS.read_text(encoding="utf-8")
    rc = RECONNECT_JS.read_text(encoding="utf-8")
    assert "createHeartbeat" in rc
    assert "hpReconnect.createHeartbeat" in js
    assert "hpWsConfig" in js
    assert "heartbeatMs" in js and "pongTimeoutMs" in js
    # 心跳协议消息
    assert "type: 'ping'" in js
    assert "case 'pong':" in js
    # 生命周期接线：open 启动、任意消息 onSeen、close/判死停止
    assert "heartbeat.start()" in js
    assert "heartbeat.onSeen()" in js
    assert "heartbeat.stop()" in js
    assert "heartbeat.probe()" in js
    # 判死 → 强制断开旧 socket + 即时重连（0ms 进入 connect）
    assert "连接无响应" in js
    assert "onSocketClosed({ immediate: true" in js
    # 页面常驻保活：断网恢复/切回前台/后续页面立即探活或重连
    assert "addEventListener('online'" in js
    assert "visibilitychange" in js
    assert "pageshow" in js
