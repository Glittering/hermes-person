"""P2.4 重连逻辑（app/static/reconnect.js）单测入口：跑 node --test app/tests/test_reconnect.js。"""
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
JS_TEST = Path(__file__).with_name("test_reconnect.js")


@pytest.mark.skipif(NODE is None, reason="需要 node 运行 reconnect.js 单测")
def test_reconnect_js_unit():
    r = subprocess.run([NODE, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"node --test 失败:\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
