"""语音播放管线（app/static/playback.js）单测入口：跑 node --test app/tests/test_playback.js。"""
import shutil
import subprocess
from pathlib import Path

import pytest

NODE = shutil.which("node")
JS_TEST = Path(__file__).with_name("test_playback.js")


@pytest.mark.skipif(NODE is None, reason="需要 node 运行 playback.js 单测")
def test_playback_js_unit():
    r = subprocess.run([NODE, "--test", str(JS_TEST)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, f"node --test 失败:\nSTDOUT:\n{r.stdout}\nSTDERR:\n{r.stderr}"
