"""P3.2 置顶小窗纯逻辑单测入口：跑 node --test app/tests/test_p32_desktop.js。"""
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
JS_TEST = Path(__file__).with_name("test_p32_desktop.js")


@pytest.mark.skipif(NODE is None, reason="需要 node 运行 desktop 单测")
def test_p32_desktop_js_unit():
    r = subprocess.run([NODE, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"node --test 失败:\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
