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
