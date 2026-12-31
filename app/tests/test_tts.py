"""P1.5 按句 TTS：split_sentences / SentenceStream 纯单测 + synthesize 单测（mock）+ live 真合成。"""
import asyncio
import hashlib
import re
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.tts as tts_mod
from app.config import Settings, get_settings
from app.tts import SentenceStream, cache_key, split_sentences, synthesize
from app.server import app


def _nonspace(s: str) -> str:
    return re.sub(r"\s+", "", s)


def _looks_like_mp3(data: bytes) -> bool:
    if data[:3] == b"ID3":
        return True
    return len(data) > 1 and data[0] == 0xFF and (data[1] & 0xE0) == 0xE0


# ---------------------------------------------------------------- split_sentences（单测）

@pytest.mark.parametrize("text,expected", [
    ("", []),
    ("你好", ["你好"]),
    ("你好。", ["你好。"]),
    ("第一句。第二句！", ["第一句。", "第二句！"]),
    ("你好！！！真的吗？", ["你好！！！", "真的吗？"]),
    ("等等……让我想想。", ["等等……", "让我想想。"]),
    ("第一段\n第二段", ["第一段\n", "第二段"]),
    ("他说：“你好。”然后走了。", ["他说：“你好。”", "然后走了。"]),
    ("Hello world! How are you? Fine.", ["Hello world!", " How are you?", " Fine."]),
    ("有分号；下一句。", ["有分号；", "下一句。"]),
    ("真的吗?!好。", ["真的吗?!", "好。"]),
])
def test_split_sentences_cases(text, expected):
    out = split_sentences(text)
    assert out == expected
    assert _nonspace("".join(out)) == _nonspace(text)


def test_split_sentences_keeps_all_chars_no_terminator_loss():
    for text in ["第一句。第二句！第三句？", "没有标点的句子", "a。b！c\n\nd", "“引号。”再来"]:
        out = split_sentences(text)
        assert _nonspace("".join(out)) == _nonspace(text)


def test_split_long_sentence_at_comma():
    text = "这是一个特别长的句子没有任何句号但是它中间有逗号，我们需要在逗号附近把它切开否则等整段合成出来要花很久很久"
    assert len(text) > 40
    out = split_sentences(text)
    assert len(out) >= 2
    assert out[0].endswith("，")
    assert "".join(out) == text
    assert all(len(p) <= 40 for p in out)


def test_split_long_sentence_without_comma_kept_whole():
    text = "这" * 60
    assert split_sentences(text) == [text]


def test_sentence_stream_matches_split_sentences():
    text = "第一句。第二句！第三句"
    st = SentenceStream()
    out = []
    for ch in text:              # 逐字喂
        out += st.feed(ch)
    out += st.flush()
    assert out == split_sentences(text) == ["第一句。", "第二句！", "第三句"]

    st2 = SentenceStream()
    assert st2.feed("第一句") == []
    assert st2.feed("。") == ["第一句。"]       # 终止符一到就立刻吐句
    assert st2.feed("后面") == []
    assert st2.flush() == ["后面"]


def test_cache_key_is_sha1_hex():
    key = cache_key("你好呀")
    assert key == hashlib.sha1("你好呀".encode("utf-8")).hexdigest()
    assert re.fullmatch(r"[0-9a-f]{40}", key)


# ---------------------------------------------------------------- synthesize（mock 单测）

def _tmp_settings(tmp_path, **kw) -> Settings:
    return Settings(hermes_home=Path("/nonexistent-hermes"), cache_dir=tmp_path, **kw)


def test_synthesize_edge_path_and_cache_hit(tmp_path, monkeypatch):
    import edge_tts

    calls = []

    class FakeComm:
        def __init__(self, text, voice):
            calls.append((text, voice))

        async def stream(self):
            yield {"type": "audio", "data": b"ID3"}
            yield {"type": "SentenceBoundary"}
            yield {"type": "audio", "data": b"rest-bytes"}

    monkeypatch.setattr(edge_tts, "Communicate", FakeComm)
    s = _tmp_settings(tmp_path, tts_voice="zh-CN-XiaoxuanNeural")
    text = "你好呀，今天开心吗？"

    async def go():
        return await synthesize(text, settings=s)

    key, path = asyncio.run(go())
    assert key == cache_key(text)
    assert path == tmp_path / "tts" / f"{key}.mp3"
    assert path.read_bytes() == b"ID3rest-bytes"
    assert calls == [(text, "zh-CN-XiaoxuanNeural")]
    mtime = path.stat().st_mtime_ns

    key2, path2 = asyncio.run(go())
    assert (key2, path2) == (key, path)
    assert len(calls) == 1                      # 缓存命中不再合成
    assert path.stat().st_mtime_ns == mtime
    # 缓存目录里没有残留临时文件
    assert sorted(p.name for p in (tmp_path / "tts").iterdir()) == [f"{key}.mp3"]


def test_synthesize_falls_back_to_command_when_edge_fails(tmp_path, monkeypatch):
    async def boom(text, voice, out_path):
        raise RuntimeError("edge network down")

    monkeypatch.setattr(tts_mod, "_synth_edge", boom)
    s = _tmp_settings(tmp_path, tts_command="cp {text_path} {output_path}", tts_command_timeout=10)
    key, path = asyncio.run(synthesize("你好", settings=s))
    assert path.is_file()
    assert path.read_bytes() == "你好".encode("utf-8")   # cp 把临时 txt 原样拷成了输出
    assert list((tmp_path / "tts").glob("*.tmp*")) == []


def test_synthesize_raises_when_all_channels_fail(tmp_path, monkeypatch):
    async def boom(text, voice, out_path):
        raise RuntimeError("edge down")

    monkeypatch.setattr(tts_mod, "_synth_edge", boom)
    s = _tmp_settings(tmp_path, tts_command=None)
    with pytest.raises(RuntimeError):
        asyncio.run(synthesize("你好", settings=s))
    assert list((tmp_path / "tts").iterdir()) == []      # 不留残骸


# ---------------------------------------------------------------- /api/tts 路由

def test_api_tts_route(tmp_path):
    client = TestClient(app)
    assert client.get("/api/tts/" + "0" * 40 + ".mp3").status_code == 404
    assert client.get("/api/tts/not-a-hash.mp3").status_code == 404
    assert client.get("/api/tts/..%2F..%2Fetc%2Fpasswd").status_code == 404

    cache_dir = get_settings().tts_cache_dir
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = cache_key("p1.5-route-test")
    p = cache_dir / f"{key}.mp3"
    try:
        p.write_bytes(b"ID3route-test-bytes")
        r = client.get(f"/api/tts/{key}.mp3")
        assert r.status_code == 200
        assert r.headers["content-type"] == "audio/mpeg"
        assert r.content == b"ID3route-test-bytes"
    finally:
        p.unlink(missing_ok=True)


# ---------------------------------------------------------------- live（真实合成）

@pytest.mark.live
def test_live_synthesize_edge_tts(tmp_path):
    s = Settings(hermes_home=get_settings().hermes_home, cache_dir=tmp_path,
                 tts_voice=get_settings().tts_voice, tts_command=get_settings().tts_command)
    text = "你好呀，今天心情怎么样？"
    t0 = time.perf_counter()
    key, path = asyncio.run(synthesize(text, settings=s))
    t_first = time.perf_counter() - t0
    data = path.read_bytes()
    assert path.name == f"{key}.mp3" and len(data) > 1000 and _looks_like_mp3(data)

    mtime = path.stat().st_mtime_ns
    t0 = time.perf_counter()
    key2, path2 = asyncio.run(synthesize(text, settings=s))
    t_hit = time.perf_counter() - t0
    assert (key2, path2) == (key, path) and path.stat().st_mtime_ns == mtime
    print(f"\n[live] synthesize edge_tts: {t_first*1000:.0f}ms size={len(data)}B; cache hit {t_hit*1000:.1f}ms")


@pytest.mark.live
def test_live_command_fallback(tmp_path):
    s = get_settings()
    assert s.tts_command, "config.yaml 里没有 tts.providers.<provider>.command 模板"
    out = tmp_path / "cmd.mp3"
    asyncio.run(tts_mod._synth_command("你好呀，今天开心吗？", s, out))
    data = out.read_bytes()
    assert len(data) > 1000 and _looks_like_mp3(data)
