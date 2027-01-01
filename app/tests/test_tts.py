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
from app.tts import IncrementalSplitter, SentenceStream, cache_key, split_sentences, synthesize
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


# ---------------------------------------------------------------- IncrementalSplitter（P2.2）

def test_splitter_incremental_matches_split_sentences():
    text = "第一句。第二句！第三句？最后没有标点"
    for step in (1, 2, 3, 5, 7):
        clock = [100.0]
        sp = IncrementalSplitter(clock=lambda: clock[0])
        out = []
        for i in range(0, len(text), step):
            out += sp.feed(text[i:i + step])
        out += sp.flush()
        assert out == split_sentences(text), f"step={step} got {out}"
    # 英文带前导空格同样与一次性切分一致
    en = "Hello world! How are you? Fine."
    sp = IncrementalSplitter(clock=lambda: 0.0)
    out = []
    for ch in en:
        out += sp.feed(ch)
    out += sp.flush()
    assert out == split_sentences(en)


def test_splitter_incremental_emits_on_terminator_immediately():
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0])
    assert sp.feed("第一") == []
    assert sp.feed("句。第") == ["第一句。"]      # 终止符一到立即吐句，不等下一个 delta
    assert sp.feed("二句！") == ["第二句！"]
    assert sp.feed("残句") == []
    assert sp.flush() == ["残句"]
    assert sp.flush() == []


def test_splitter_idle_flush_requires_long_prefix_and_quiet_window():
    clock = [10.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=10**9, tail_idle_s=10**9)  # 关闭即时软切/尾句静默，专测 idle 路径
    short = "一二三四五六七八九，"                         # 10 字 < 18
    assert len(short) < 18
    assert sp.feed(short) == []
    clock[0] = 10.9
    assert sp.tick() == []                                 # 未满 18 字，不切
    assert sp.idle_remaining() is None

    long_prefix = "今天天气真的非常非常不错而且阳光也很温暖，"   # 21 字
    assert len(long_prefix) >= 18
    assert sp.feed(long_prefix) == []                      # 缓冲 31 字，但刚 feed 过
    assert sp.tick() == []
    rem = sp.idle_remaining()
    assert rem is not None and 0 < rem <= 0.81
    clock[0] += 0.5
    assert sp.tick() == []                                 # 0.5s 未满 0.8s
    clock[0] += 0.3
    assert sp.tick() == [short + long_prefix]              # 在最后一个逗号处切
    assert sp.idle_remaining() is None
    assert sp.flush() == []


def test_splitter_idle_resets_on_new_delta_and_only_cuts_at_soft_break():
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=10**9, tail_idle_s=10**9)
    assert sp.feed("一" * 10 + "，") == []                  # 11 字 < 18
    clock[0] = 0.5
    assert sp.feed("二" * 8 + "，") == []                  # 缓冲 20 字，最后 delta 在 t=0.5
    clock[0] = 1.0
    assert sp.tick() == []                                 # 距最后 delta 仅 0.5s（计时被重置）
    clock[0] = 1.3
    assert sp.tick() == ["一" * 10 + "，" + "二" * 8 + "，"]

    # 没有软停顿符的缓冲永不 idle 切，等终止符 / flush
    clock[0] = 2.0
    assert sp.feed("三" * 30) == []
    clock[0] = 3.0
    assert sp.tick() == []
    assert sp.idle_remaining() is None
    assert sp.flush() == ["三" * 30]


def test_splitter_idle_then_terminator_keeps_chars_intact():
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=10**9, tail_idle_s=10**9)
    part1 = "这是一个比较长的开头部分还没有结束，"
    assert len(part1) >= 18
    part2 = "后面是第二段内容。"
    assert sp.feed(part1) == []
    clock[0] = 1.0
    assert sp.tick() == [part1]
    assert sp.feed(part2) == [part2]                       # 残尾 + 新内容正常按终止符切
    assert sp.flush() == []


def test_splitter_idle_long_prefix_respects_max_len():
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=10**9, tail_idle_s=10**9)
    text = "一二三四五六七八九，" * 5                       # 50 字，每 10 字一个逗号
    assert sp.feed(text) == []
    clock[0] = 1.0
    out = sp.tick()
    assert len(out) >= 2
    assert all(len(p) <= 40 for p in out)
    assert "".join(out) == text
    assert out[-1].endswith("，")
    assert sp.flush() == []


# ---------------------------------------------------------------- P4.1 即时子句软切

def test_splitter_immediate_soft_cut_emits_clause_without_idle():
    """P4.1：≥ soft_min_len 的逗号子句一到就切，不等空闲计时也不等句号。
    P4.1.2：首段之后改为整句合成，短逗号子句不再拆（避免每段独立收语调）。"""
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=6, tail_idle_s=10**9)
    assert sp.feed("主人你今天状态好好，说话声音") == ["主人你今天状态好好，"]
    assert sp.idle_remaining() is None                     # 已切走，不依赖 idle
    assert sp.feed("软软的，很适合") == []                  # 首段之后：第二句未结束先攒着
    assert sp.flush() == ["说话声音软软的，很适合"]


# ---------------------------------------------------------------- P4.1.2 混合分句（首段快切 + 后续整句）

def test_splitter_followup_keeps_sentence_whole_until_terminator():
    sp = IncrementalSplitter(clock=lambda: 0.0, soft_min_len=6)
    assert sp.feed("主人早上好，今天") == ["主人早上好，"]   # 首段 6 字逗号子句立即切
    assert sp.feed("天气真不错，我们出门") == []            # 第二句未到句号：不在逗号拆
    assert sp.feed("走走吧。") == ["今天天气真不错，我们出门走走吧。"]
    assert sp.flush() == []


def test_splitter_followup_after_sentence_terminator_does_not_split_short_comma_sentence():
    sp = IncrementalSplitter(clock=lambda: 0.0, soft_min_len=6)
    assert sp.feed("你好。") == ["你好。"]                   # 首段是整句也算首段已出
    assert sp.feed("今天天气不错，") == []
    assert sp.feed("适合散步。") == ["今天天气不错，适合散步。"]


def test_splitter_followup_splits_long_streamed_sentence_at_soft_break():
    sp = IncrementalSplitter(clock=lambda: 0.0, soft_min_len=6, followup_soft_min_len=16)
    assert sp.feed("开头先说快一点，") == ["开头先说快一点，"]  # 8 字首段
    assert sp.feed("这是一段比较长的后续句子，里面") == []     # 15 字 < 16，先攒着
    assert sp.feed("还有") == ["这是一段比较长的后续句子，"]   # 到 16+ 字才在最近逗号切
    assert sp.feed("别的内容，最后收尾。") == ["里面还有别的内容，最后收尾。"]
    assert sp.flush() == []


def test_splitter_followup_long_run_without_soft_break_waits_for_terminator():
    sp = IncrementalSplitter(clock=lambda: 0.0, soft_min_len=6)
    assert sp.feed("先给一句短的，") == ["先给一句短的，"]
    s = "后面这一长串完全没有逗号也没有任何可以软切的位置一直写下去超过十六个字"
    assert sp.feed(s) == []
    assert sp.flush() == [s]


def test_splitter_soft_cut_skips_short_prefix():
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=6)
    assert sp.feed("好的，") == []                          # 3 字 < 6：先攒着
    assert sp.feed("今天天气真不错，我们") == ["好的，今天天气真不错，"]
    assert sp.flush() == ["我们"]


def test_splitter_soft_cut_can_be_disabled_and_keeps_chars():
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=10**9)
    text = "一二三四五六，七"
    assert sp.feed(text) == []
    assert sp.flush() == [text]
    assert "".join(sp.flush()) == ""


def test_splitter_soft_cut_matches_terminator_priority_and_no_char_loss():
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=6)
    text = "前面六个字，后面还有八个字。尾巴"
    out = []
    for ch in text:
        out += sp.feed(ch)
    out += sp.flush()
    assert out == ["前面六个字，", "后面还有八个字。", "尾巴"]
    assert "".join(out) == text


# ---------------------------------------------------------------- P4.4 尾句静默提前切分

def test_splitter_tail_flushes_after_quiet_window_without_soft_break():
    """P4.4：没有终止符/软停顿的残尾（如「心情自然美美的」），静默 tail_idle_s 后提前切出合成，
    不再干等 run.completed（Hermes gateway 自动语音会把 run.completed 拖后 2~4s）。"""
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=6, tail_idle_s=0.9)
    assert sp.feed("心情自然美美的") == []
    rem = sp.idle_remaining()
    assert rem is not None and 0 < rem <= 0.91
    clock[0] = 0.5
    assert sp.tick() == []
    clock[0] = 0.9
    assert sp.tick() == ["心情自然美美的"]
    assert sp.flush() == []
    assert sp.idle_remaining() is None


def test_splitter_tail_quiet_window_resets_on_new_delta():
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=6, tail_idle_s=0.9)
    assert sp.feed("第一段") == []
    clock[0] = 0.6
    assert sp.feed("接上") == []                           # 仍在流式输出：计时重置
    clock[0] = 1.0
    assert sp.tick() == []                                 # 距最后 delta 仅 0.4s
    clock[0] = 1.5
    assert sp.tick() == ["第一段接上"]                     # 静默 0.9s → 整段残余切出
    assert sp.flush() == []


def test_splitter_tone_tilde_cuts_tail_immediately_without_tail_wait():
    """P4.6：句尾语气波浪号（「好呀~」「美美的～」）立即当句末切出，不再等 0.9s 残尾静默。"""
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=6, tail_idle_s=0.9)
    assert sp.feed("心情自然美美的~") == ["心情自然美美的~"]
    assert sp.idle_remaining() is None
    assert sp.flush() == []


def test_tilde_tone_marker_cuts_midstream_and_split_sentences():
    assert split_sentences("好呀~我马上来。") == ["好呀~", "我马上来。"]
    assert split_sentences("好呀～") == ["好呀～"]
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=6, tail_idle_s=0.9)
    assert sp.feed("好呀~") == ["好呀~"]
    assert sp.feed("我马上来") == []
    assert sp.flush() == ["我马上来"]


def test_tilde_range_before_ascii_digit_or_letter_is_not_sentence_end():
    """范围写法（10~20、3～5、a~b）不能把波浪号当句末切断。"""
    assert split_sentences("大概10~20分钟。") == ["大概10~20分钟。"]
    assert split_sentences("范围3～5天，就够了。") == ["范围3～5天，就够了。"]
    assert split_sentences("路径a~b。") == ["路径a~b。"]
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=10**9, tail_idle_s=0.9)
    assert sp.feed("大概10~20分钟") == []
    assert sp.flush() == ["大概10~20分钟"]


def test_splitter_soft_idle_still_wins_before_tail_window():
    """残留里有软停顿且前缀 ≥ min_len 时，仍优先按原 idles(0.8s) 在最后一个软停顿处切，不整段提前 flush。"""
    clock = [0.0]
    sp = IncrementalSplitter(clock=lambda: clock[0], soft_min_len=10**9, tail_idle_s=0.9)
    text = "一二三四五六七八九，" * 2                        # 20 字，最后一个逗号在末尾
    assert sp.feed(text) == []
    clock[0] = 0.8
    assert sp.tick() == [text]
    assert sp.flush() == []


# ---------------------------------------------------------------- synthesize（mock 单测）

def _tmp_settings(tmp_path, **kw) -> Settings:
    return Settings(hermes_home=Path("/nonexistent-hermes"), cache_dir=tmp_path, **kw)


def test_synthesize_edge_path_and_cache_hit(tmp_path, monkeypatch):
    import edge_tts

    calls = []

    class FakeComm:
        def __init__(self, text, voice, **kw):
            calls.append((text, voice, kw))

        async def stream(self):
            yield {"type": "audio", "data": b"ID3"}
            yield {"type": "WordBoundary", "offset": 1_000_000, "duration": 1_875_000, "text": "你"}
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
    assert calls == [(text, "zh-CN-XiaoxuanNeural", {"boundary": "WordBoundary"})]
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
