"""pytest 公共设置：把仓库根加入 sys.path，使 `import app.xxx` 可用。"""
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


@pytest.fixture(autouse=True)
def _reset_ws_sessions():
    """P2.4 起 server 按 session_id 持久化 ChatSession（跨 WS 重连），每个用例结束清空，避免串状态。"""
    yield
    from app import server as server_mod
    server_mod.reset_sessions()


@pytest.fixture(autouse=True)
def _disable_stt_warmup(monkeypatch):
    """STT 启动预热默认在测试里关掉：避免 TestClient(app) 启动 lifespan 时真的加载 faster-whisper 模型。
    需要验证预热的用例自行 monkeypatch.setenv("HERMES_PERSON_STT_WARMUP", "1") 并替身 stt.warm_up。"""
    monkeypatch.setenv("HERMES_PERSON_STT_WARMUP", "0")
    # P4.5：Edge TTS 连接池预热默认也关掉，避免单测真的去连微软语音服务
    monkeypatch.setenv("HERMES_PERSON_TTS_WARMUP", "0")
