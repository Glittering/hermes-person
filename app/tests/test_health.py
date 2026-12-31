"""P1.1 工程骨架：配置加载 + /api/health。"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.server import app


# ---------- config：用临时 HERMES_HOME 做纯单测，不依赖本机真实配置 ----------

def test_load_settings_from_temp_home(tmp_path, monkeypatch):
    from app.config import load_settings

    (tmp_path / ".env").write_text(
        "# comment\n"
        "API_SERVER_ENABLED=true\n"
        "API_SERVER_PORT=8765\n"
        "API_SERVER_KEY='abc123def456'\n"
        "OTHER=1\n",
        encoding="utf-8",
    )
    (tmp_path / "config.yaml").write_text(
        "tts:\n"
        "  provider: cute\n"
        "  edge:\n"
        "    voice: zh-CN-XiaoxiaoNeural\n"
        "  providers:\n"
        "    cute:\n"
        "      type: command\n"
        "      command: /bin/echo {text_path} {output_path}\n"
        "      timeout: 20\n"
        "stt:\n"
        "  provider: local\n"
        "  language: zh\n",
        encoding="utf-8",
    )
    for var in ("HERMES_API_KEY", "HERMES_API_PORT", "HERMES_API_HOST", "HERMES_HOME"):
        monkeypatch.delenv(var, raising=False)

    s = load_settings(tmp_path)
    assert s.api_port == 8765
    assert s.api_key == "abc123def456"
    assert s.api_url == "http://127.0.0.1:8765"
    assert s.session_id == "hermes-person-web"
    assert s.tts_provider == "cute"
    assert s.tts_command == "/bin/echo {text_path} {output_path}"
    assert s.tts_command_timeout == 20
    assert s.stt_provider == "local"
    assert s.tts_cache_dir == s.cache_dir / "tts"


def test_load_settings_tolerates_missing_files(tmp_path):
    from app.config import load_settings

    s = load_settings(tmp_path)  # 空目录：不抛异常，给默认值
    assert s.api_port == 8642
    assert s.api_key == ""
    assert s.tts_command is None
    assert s.session_id == "hermes-person-web"


# ---------- /api/health（需要本机 Hermes gateway 在线） ----------

@pytest.mark.live
def test_health_ok_and_hermes_reachable():
    client = TestClient(app)
    r = client.get("/api/health")
    assert r.status_code == 200
    body = r.json()
    assert body["ok"] is True
    api = body["hermes_api"]
    assert api["reachable"] is True
    assert api["url"].startswith("http://127.0.0.1:")
    assert api["model"]
    assert "api_key" not in json.dumps(body).lower()
