# 性能实测记录（perf.md）

环境：MacBook Air M4 24G / macOS，Hermes v1.1.2 API Server `:8642`，hermes-person 本地服务 `:8790`，
TTS：edge_tts 直连 `zh-CN-XiaoxuanNeural`（D5），STT：faster-whisper base + opencc t2s（D6）。
P0.2 的冷启动/命令式 TTS 基准见 `docs/p0-findings.md`（命令式 28 字中位 1442–1685ms；edge_tts 库直连 TTFA 中位 0.9–1.1s、总 1.2–1.45s）。

## P1.5 按句 TTS（2026-12-31，无头 Chromium 真实 Hermes 验收 `/tmp/p1_5_accept.py`）

场景 1：发「你好呀，请用三句话跟我聊聊天，每句话都简短一点，句末用句号或问号。」
→ Hermes 回 40 字 3 句：「你好呀，主人～今天过得怎么样？我刚才想说，有个小事儿可以跟你聊聊。你想说说看吗？」

| 指标 | 实测 | 口径 / 阈值 |
|---|---|---|
| 提交 → 首个字符出现（气泡开始流式） | 3.20s | 含 Hermes 思考 TTFT（P0.1：1.8–3.5s） |
| 提交 → 首句文本出现（带 `。！？`） | 3.44s | 终止符 delta 到达，服务端立即派发合成 |
| **首句文本出现 → 首声 onplay** | **1.76s** | 阈值 **≤ 2.5s** ✅（onplay→`playing` 再 +0.07s） |
| 句数与播放 | 3 plays / 3 ended，顺序 idx 0→1→2，0 个 audio error | 按 seq 有序、不丢句 |
| 各句播放时长 | 3.52s / 4.09s / 2.07s | 真实 mp3 时长 |
| 句间间隙（上一句 ended → 下一句 play） | 0.0s / 0.0s | 跨句 talk 帧不落回 base emote |
| 播报期间 `talk` 帧覆盖 | 156 / 156 个采样（60ms 轮询，播放跨度内 0 个非 talk） | talk 脸常显 ✅ |
| 播完收尾 | `act:nod`（14.93s，末句结束时刻）+ `status idle`，`head=smile`（base emote 恢复）、stop 按钮变灰、conn 已连接 | 播完回 base emote 并点头 ✅ |
| 点停止 → 音频 pause | **1.1ms**（`stopBtn.click()` → audio `pause` 事件） | 立即静音 ✅；之后 1.5s 内无新增 play，head 回 `neutral`，idle |
| 页面 JS 报错 | 0 | |

场景 2：发长回复（请说五句），第一句刚出声（`playing` 事件后）立即点停止：
1 个 play → 停止后 1.1ms pause；后续无任何 play；`head` 由 `talk` 回 `neutral`，状态 `idle`。

后端微基准（`pytest -m live`，`test_tts.py`）：

| 项 | 实测 |
|---|---|
| `synthesize("你好呀，今天心情怎么样？")` 冷合成（edge_tts，含网络） | 1608ms，产物 17.6KB mp3 |
| 同文本二次调用（缓存命中 `app/cache/tts/<sha1>.mp3`） | 0.4ms，文件 mtime 不变 |
| 降级通道 `_synth_command`（cute 脚本） | 产物 > 1KB 且为合法 MP3 帧头（live 断言通过） |

结论：P1.5 验收门（首声 ≤ 2.5s、talk 常显、播完回 base emote + 点头、停止立即静音）全部达标；
首声延迟主要来自「整句 mp3 落盘后才播」（1.76s ≈ 合成总时长），P2.2/P2.3 流式提前触发 + 音量口型后再压。

## P1.6 舞台标签协议（2026-12-31）

`STAGE_INSTRUCTIONS`：299 字（≤300 上限），白名单取自 `app/catalog.py`（10 emote / 12 act / 9 fx / tilt -16~6），
每次 `create_run` 以 `instructions=` 附加（D3，P0.1 T0.5 已证附加语义）。

**live 测试**（`test_stage_protocol.py::test_live_model_emits_stage_tags`，session `hermes-person-selftest`，提示词「开心地跟我打个招呼，并做一个动作。」）：

| 项 | 实测 |
|---|---|
| 标签命中率 | **1/1（100%，首次即命中，无需重试）** |
| 模型原始输出 | `[act:bounce][emote:happy]主人，早上好呀！今天也元气满满地过吧，别偷懒哦～` |
| 清洗后文本 | `主人，早上好呀！今天也元气满满地过吧，别偷懒哦～`（无 `[...]` 残留） |
| 派发 rig 指令 | `act:bounce` → `emote:happy` → `act:nod`（收尾） |

**浏览器验收**（无头 Chromium + 真实 Hermes + 真实 TTS，WS 消息抓包核对）：

| 场景 | 提示词 | 标签驱动的 rig 指令 | 可见状态 | 文本/朗读残留 | 音频 |
|---|---|---|---|---|---|
| ① 开心打招呼+动作 | 开心地跟我打个招呼，并做一个动作。 | `act:bounce` `emote:happy` | emote 时间线 思考→**开心 happy**(2.47s)→微笑 smile(10.28s)；act 时间线 托腮思考→**蹦跳**(2.47s)→点头(10.28s)；talk 99/166 采样 | 0 处 `[`/`]`（气泡/delta/done/tts.segment 全干净） | 1 play/1 ended，0 error |
| ② 害羞夸一句 | 害羞地夸我一句。 | `act:tilt` `emote:shy` | emote 思考→**害羞 shy**(2.65s)→微笑 smile(9.4s)；播完点头 + idle | 0 处残留 | 1 play/1 ended，0 error |

页面 JS 报错 0；两场景均以 nod + idle 收尾。结论：P1.6 验收门（模型驱动的表情/动作可见、文本与朗读无 `[...]` 残留）达标；
D3 无需回退到「状态机 + 关键词情绪规则」。

## Gate P1 整体验收（2026-12-31）

**清单 1–4 核对**

1. `bash app/run.sh` 一条命令起服务：`/api/health` → `{"ok":true,"hermes_api":{"reachable":true,"model":"hermes-agent"}}` ✅
   测试：非 live `67 passed`（0.42s）；全量含 live `73 passed`（19.92s，其中 live 6 条：Runs 真实对话/停止、edge_tts 合成+缓存、cute 命令降级、标签命中）✅
2. 浏览器 5 场景（无头 Chromium CDP，真实 Hermes + 真实 edge_tts）—— 全部 PASS，JS 报错 0，服务端日志 0 WARNING/ERROR ✅
3. `docs/perf.md` 已记 P1 TTFT / TTS 单句 / 首声延迟（见上 P1.5、P1.6 两节）；`docs/decisions.md` 含 D1–D6 ✅
4. `git log` 每节点红/绿提交齐全：P0.1 `d73f2d3`/`87ab9a1`，P0.2 `9c0b9b2`/`84ba38d`，P1.1 `97e0fa5`/`a00ca9d`，P1.2 `ed59143`/`7af2db0`，
   P1.3 `f9ace14`/`ab44864`，P1.4 `6b39065`/`1e250ba`，P1.5 `df0a913`/`a69666e`(+`5581f9e`)，P1.6 `d913789`/`44a2f79`(+`093f0da`) ✅

**5 个手测场景实测（`/tmp/gate_p1_accept.py`，截图 `/tmp/gate_p1_shots/`）**

| # | 场景 | 实测结果 |
|---|---|---|
| ① | 「你好」→ 思考→说话→点头有声 | 提交→首字符 TTFT 3.68s，提交→首声 5.12s；1 play / 1 ended；talk 采样 57；act 时间线 托腮思考→点头；回 idle，文本干净 ✅ |
| ② | 「现在几点了？请用终端命令查一下…」工具任务 | 工具行显示「工具运行中：terminal · date "+%H:%M"」；WS `tool started/completed terminal`；`rig act:lean`（状态条「动作：凑近」）；1 play / 1 ended；回 idle ✅ |
| ③ | 多句长回复（小猫故事 4 句）+ 停止按钮 | 4 句 → `tts.segment seq 0..3`、4 play / 4 ended 按 idx 0→3；播放跨度内 talk 帧 **250/250** 采样；第二轮播放中途点停止 → pause **0.5ms**，之后 0 次 play，head 离开 talk、回 idle ✅ |
| ④ | 「害羞地夸我一句。」带标签请求 | 标签驱动 rig：`act:tilt` + `emote:shy`；状态条 emote 时间线 思考→**害羞 shy**(3.22s)→微笑 smile(10.45s)；气泡/朗读无 `[` `]` 残留；1 play / 1 ended；回 idle ✅ |
| ⑤ | 连按两次发送（第一轮思考中 0.9s 后发第二轮） | 第二轮发送时第一轮 `stopEnabled=true`（在跑）；最终新增角色气泡 1 条、`assistant.done` 1 次、tts.segment 全属同一 `run_id`、无「春天」串音；2 play / 2 ended；回 idle ✅ |

**结论：Gate P1 PASS。** P1 阶段（独立小网页 + 文字对话 + 事件驱动表演 + 按句 TTS + 舞台标签协议）全部验收通过，可以进入 P2 语音通道。

## P2.1 按住说话 → 本地 STT（2026-12-31）

**自动化测试**：非 live `76 passed`（0.99s）；live `test_live_transcribe_bytes_25char_sample` 1 passed，25 字样本「今天天气不错，我想出去走走，顺便买杯咖啡，你觉得怎么样？」→ 转写相似度 **1.000**，耗时 **2036ms**（进程内首次冷加载 faster-whisper base 模型）。

**浏览器验收（`/tmp/p2_1_accept.py`，截图 `/tmp/p2_1_shots/`）**
- 环境：headless Chromium（headless-shell 1259）+ 真实 Hermes 网关（:8642）+ `bash app/run.sh`（:8790）。
- 输入：TTS 合成的语音样本「今天天气怎么样？」（48k mono s16, 2.16s）。因 Chrome 假文件麦克风在本机 headless 下输出静音（max -91dB 实测），用 WebAudio `BufferSource → MediaStreamDestination` 合成同一段语音的 MediaStream 替换 `getUserMedia` 返回（仅替代麦克风硬件）；`MediaRecorder(audio/webm;codecs=opus)` 编码、64KB 分片、WS 上传、`app.stt`、Hermes 转写、自动发消息、TTS 回复全部走真实代码。

| 指标 | 实测 | 门槛 |
|---|---|---|
| 按下 🎤 → 按钮录音态可见（`.rec` + 红框 + 「听你说…（松开发送）」+ 状态条 speechless/头部 -10°） | 54.0ms | 即时可见 |
| 按住时长 / 上传 | 2.35s → 9 个 voice.chunk（43,072 base64 字符 ≈ 32KB）+ voice.start/end (`audio/webm;codecs=opus`) | — |
| **松手 → 收到 `transcript`** | **376.6ms** | ≤ 2000ms ✅ |
| 转写文本 | 「今天天气怎么样」 sim **1.0** | 相似度 ≥ 0.8 ✅ |
| 用户气泡 = 转写文本 | ✅（随后自动起 run，连接提示「思考中…」） | ✅ |
| 自动跑完一轮回复 | 1 条角色气泡「主人，我这边没法直接看到你所在的天气，先告诉我你在哪个城市吧？」；1 个 `tts.segment`；1 play / 1 ended | ✅ |
| 收尾 | 头部 smile、状态条「微笑 smile · 动作：点头」、回 idle | ✅ |
| 页面 JS 报错 | 0 | 0 ✅ |

**结论：P2.1 PASS**（红测 `312875e` → 实现 `a15891b`）。D4 落定：webm/opus 直传可行，无需 PCM 回退。

## P2.2 流式 TTS 流水线 + 打断（2026-12-31）

**自动化测试**：非 live `85 passed`（3.20s，新增 6 条 IncrementalSplitter 单测 + 3 条 WS 用例）；全量含 live `92 passed`（25.24s）。
- `IncrementalSplitter`：feed 遇终止符立即吐句且分块喂入结果与 `split_sentences` 一致；`tick()` 仅在「最后软停顿符及之前 ≥18 字」且「距上次 delta ≥0.8s」时切；新 delta 重置计时；无软停顿符永不 idle 切；`flush()` 吐残尾。
- WS（`test_streaming_interrupt.py`）：空闲软切让第 1 段 `tts.segment` 在第 2 个 delta（终止符）到达前发出（`IDLE_S` 补丁 0.05s）；4 句慢流第 2 句后 stop → 第 3/4 句无 segment、第 4 句不合成；`run.completed` 后等播完期间 stop → 在途的第 3 句合成被取消（`synth_completed` 不含第三句）、无迟到 segment。

**空闲软切提前量（真实默认 IDLE_S=0.8s，Fake 慢流 + 真实 edge_tts；`/tmp/p2_2_idle_measure*.py`）**
流：delta1 =「今天天气真的非常非常不错而且阳光也很温暖，」（21 字，逗号结尾）@ t=0 → 睡 2.5s → delta2 =「我们出门去公园走走吧。」（终止符）+ run.completed。

| 指标 | 实测 |
|---|---|
| delta1 到达 | 0.000s |
| **seg0（首段 tts.segment）发出** | **2.335s**（0.8s 空闲窗口 + 真实 edge_tts 合成 1535ms） |
| 终止符 delta2 到达 | 2.504s |
| P1 等效首声（等 delta2 后用同一句合成） | 4.039s（2.504 + 1.535） |
| **P2.2 首声提前量** | **1.703s**（fake synth 版：seg0 0.802s vs delta2 1.502s → 提前 0.700s） |

**浏览器验收（`/tmp/p2_2_accept.py`，真实 Hermes + 真实 edge_tts + 无头 Chromium；截图 `/tmp/p2_2_shots/`）**

| 场景 | 实测结果 |
|---|---|
| ① 长回复流式（5 句小故事） | 5 个 `tts.segment` 全部流式下发（每行一句 `\n` 终止）；第 2 段播放中（`head=talk`，回复中…，停止可用） |
| ① 第 2 段播放中点「停止」 | **点停止 → audio `pause` 事件 13.4ms**（门槛 ≤300ms）；随后 2.0s 内 0 次新 play、`audio.paused=true`、`playingNow=0`；状态条「平静 neutral · 头部 -10°」，连接提示「已连接 · Hermes」，停止按钮禁用（回 idle）✅ |
| ① run_id 隔离：注入被停止 run 的迟到 `tts.segment`（真实 mp3 url）+ 陌生 run 的段 | 播放次数 2 → 2，均被前端丢弃未播 ✅ |
| ② 打断后再发「你好」 | 正常起播、播完、回 idle；新气泡「你好呀，主人～我在这儿，想聊点什么吗？」，头部 smile · 状态条「微笑 smile · 动作：点头」✅ |
| 页面 JS 报错 | 0；服务端日志 0 WARNING/ERROR ✅ |

真实模型长回复补充观测：本轮「5 句小故事」模型 TTFT 8.34s，首个 delta 即含完整短句（<18 字 + 同 delta 带 `\n` 终止符）→ 空闲软切未触发，提交→首声 9.73s 由模型 TTFT 主导（与 P1 同量级）；空闲软切只在「≥18 字长句 + 逗号后停顿 ≥0.8s」时提前首段，连续快流不劣化（上表确定性实验为其实测提前量）。

**结论：P2.2 PASS**（红测 `ef3b05c` → 实现 `fb498d2`）。打断后 13.4ms 静音（门槛 300ms），过期 run 的段一律不播。

## P2.3 音量驱动口型 + 动作强化（2026-12-31）

**自动化测试**：
- `node --test app/tests/test_mouth_driver.js`：8/8 pass（`mouthDriver` 平滑 α=0.35、迟滞开 0.06 / 关 0.03、冷却 80ms 不狂闪、快流语音 250 帧切换 2–40 次且间隔 ≥80ms、reset/state）。
- 非 live pytest：`87 passed`（3.22s，新增 `test_mouth_driver.py` node 包装 + `test_catalog_consistency.py` 公开面 5 方法断言 / `mouth.js` 加载顺序 / `--voice` 变量存在）。
- 全量含 live：`94 passed`（22.97s）。

**浏览器验收（`/tmp/p2_3_accept.py`，真实 Hermes + 真实 edge_tts + 无头 Chromium，`--autoplay-policy=no-user-gesture-required`；提示词：8 句温馨小故事、每句 ≤14 字、分 8 行；页面注入 `mouthDriver.create` wrapper 记录 step/切换、MutationObserver 记录 `#headWrap .head.on` 的 expr 变化、包装 `Audio` 记录 play/pause/ended；截图 `/tmp/p2_3_shots/`）**

| 指标 | 实测 |
|---|---|
| 空闲基线（提交前） | 头部 `smile`，`--voice=0`，`#charMotion` scale=1，`breathe:running`；空闲眨眼已出现（t≈3.47s 记录到 `blink`） |
| 提交 → 首次 `play` | 4285.3ms（模型 TTFT 主导，8 句故事） |
| 播放段数 | 8 个 `tts.segment` 播放、8 次 `ended`，播放跨度 16887.3ms |
| Analyser 帧分析 | `mouth_frames_analysed=1014`；`rms_max=0.252`、`rms_mean=0.0405`；`rms>0.06` 的帧 330；开嘴帧 425 |
| 口型切换统计 | 总切换 **36** 次（全在播放窗口内）：开 18 / 关 18；**最小切换间隔 83.3ms**（≥80ms 冷却）；**2.28 次/秒**（不狂闪；约 1.1 次完整开合循环/秒） |
| 头部帧交替 | 播放窗口内 expr 序列：`talk / smile / blink …` 交替；`talk_head_switches=46`；播放中共出现 **4 次眨眼**（说话中眨眼保留） |
| 音量联动 | `--voice` 最大帧间方差 0.168；有 `--voice>0.02` 时 `scale` 实测 1.0004–1.00202（上限 1+0.012×0.168≈1.0020，与理论一致） |
| 收尾 | `final_voiceVar=0`、`final_scale=1`、`final_translate="0px 0%"`、`final_head=smile`、`breathe:running`、连接提示「已连接 · Hermes」、停止按钮禁用（回 idle） |
| 页面 JS 报错 | 0；服务端日志 0 WARNING/ERROR |

**目视确认（`/tmp/p2_3_shots/01_talking.png`）**：播放中角色为张嘴 `talk` 帧、状态条显示底表情「思考 thinking · 头部 -10°」、对话区显示 8 行小故事气泡，右侧停止按钮可用。

**结论：P2.3 PASS**（红测 `e2ba0a9` → 实现 `1f1506b`）。嘴型随真实 TTS 音量开合（18 开 / 18 关，最短间隔 83.3ms、2.28 次/秒），停声后 `--voice/scale/translate` 全部归零、底表情恢复非 talk，说话中眨眼与呼吸动画保留。无新增 D/F 决策。


## P2.4 重连与异常兜底（2026-12-31）

**自动化测试**：
- `node --test app/tests/test_reconnect.js`：**7/7 pass**（退避 500/1000/2000/5000 封顶、reset、自定义 delays；RunSeqTracker：非 run 消息不计数、普通帧逐条 +1、回放帧按 `_seq` 对齐、`tts.segment.seq` 不混作续传序号；resumeMessage 归一）。
- 非 live pytest：**95 passed**（4.99s，新增 `test_resume.py` 7 条 + `test_reconnect.py` 1 条 node 包装；`conftest.py` 每用例结束 `reset_sessions()` 隔离持久会话）。
- 全量含 live：**102 passed**（25.04s）。

**服务端单测（`app/tests/test_resume.py`，TestClient + FakeRuns/FakeTTS）**：
- 断线重连：收到 4 帧（status thinking / rig think / status speaking / delta1）后人工断 WS → 服务端不 stop Hermes run（`stop_calls == []`）、run 继续消费；断线期间 delta2 / assistant.done / tts.segment 进缓冲；新连接 `resume{run_id:"run_res", last_seq:4}` → 回放 seq **5,6,7**（每帧带 `_seq`，seq5 为「第二段。」，无重复「第一段，」）→ `resume.ok{from_seq:5,to_seq:7,last_seq:7,replayed:3,truncated:false,state:"speaking"}` → live `playback.done` → `rig nod` + `status idle`；上游只拉了一次流、TTS 只合成 1 句。
- thinking 阶段断线（run_id 尚为 null）：`resume{run_id:null,last_seq:2}` 用当前缓冲回放 seq 3 起，`resume.ok.run_id=="run_n"`。
- 未知名/无缓冲 `resume` → `resume.miss{run_id}`；缺 `last_seq` 按 0。
- 上游 SSE 断流：首次 yield delta `_seq=10` 后抛 `httpx.ReadError` → 服务端自动以 `stream_events(..., last_seq=10)` 续传（调用序列 `[("run_up",-1),("run_up",10)]`），对回放里重复的 seq=10 去重，最终文本「上半下半。」不重不漏、无 `run.error`；重试耗尽（`UPSTREAM_RETRY_DELAYS=(0.01,)`）则回退 `run.error` 收尾（共 2 次调用）。
- `RunBuffer`：MAX_FRAMES=200，append 250 帧 → 保留 seq 51..250；`since(0)` 200 帧且 `truncated=True`，`since(50)` 不截断，`since(248)` → [249,250]，`since(250)` 空。

**浏览器验收（`/tmp/p2_4_accept.py`，真实 Hermes + 真实 8790 进程 kill -9/重启 + 无头 Chromium，`--autoplay-policy=no-user-gesture-required`；截图 `/tmp/p2_4_shots/`；注入 WebSocket wrapper 记录 open/close/send）**

| 步骤 | 实测结果 |
|---|---|
| ① 首次连接 | `已连接 · Hermes`；`hello.ok` 后 localStorage `hermes-person.session.v1 = hermes-person-web`；首次 hello 为 `{"type":"hello"}` |
| ② 真实对话一轮「记住暗号：蓝色海豚。请只回复：好的，记住了。」 | 角色气泡「好的，记住了。」，播完回 idle，localStorage 历史 2 条（user+char）；打标记 `window.__hpMarker='keep-same-page'` |
| ③ kill -9 8790 后 1.7s 内的状态条文字 | `已连接 · Hermes` → `连接已断开，0.5 秒后重连…` → `连接已断开，1 秒后重连…` → `连接已断开，2 秒后重连…`（退避 0.5→1→2s 实测滚动；期间发送/停止按钮禁用，截图 `02_reconnecting.png`） |
| ③ 重启 8790 后自动重连 | **重启→重连成功 1865.7ms**（无需刷新：`__hpMarker` 仍为 `keep-same-page`）；新连接 open 1 次、发送 `{"type":"hello","session_id":"hermes-person-web"}`；空闲断线不发送 `resume`；无 `resume` 时也回 `已连接 · Hermes` |
| ④ 刷新页面 | 2 条气泡从 localStorage 原样恢复（user 提示词 + char「好的，记住了。」），历史 2 条、session_id 仍在；刷新后的 hello 携带 `session_id:"hermes-person-web"`（截图 `04_after_reload.png`） |
| ⑤ 续聊「我刚才让你记住的暗号是什么？只回答暗号本身。」 | 角色回答 **「蓝色海豚」**（同一 Hermes session 上下文延续，截图 `05_memory_answer.png`） |
| 稳定性 | 页面 JS 报错 0；重启后的服务端日志 0 WARNING/ERROR/Traceback |

**前端实现要点**：重连退避常量在 `reconnect.js`（`DELAYS=[500,1000,2000,5000]`，连上即 `reset()`）；断线时不取消本地正在播放的音频队列（本地文件继续播），仅摘连接；断线时在回复中（`runActive||busy`）记 `pendingResume`，重连收到 `hello.ok` 后发 `resume{run_id:curRunId,last_seq:seqTracker.get()}`（thinking 阶段 `curRunId=null` → 服务端用当前缓冲）；回放帧/后续 live 帧把 `seqTracker` 对齐到服务端序号；`resume.miss`（如服务整进程重启丢内存缓冲）→ 复位按钮/角色回 neutral/归档气泡并提示「连接已恢复，但上一轮回复中断了」。

**已知边界**：服务进程被 kill -9 重启后内存里的 run 缓冲丢失，进行中的 run 只能 `resume.miss` 降级（Hermes 侧 run 仍在网关继续，但本服务无法定位 last_seq）——验收场景（idle 时重启）不受影响；空闲时断线无需 resume，仅重连 + hello；超过 200 帧的长回复若丢失窗口超过上限会以 `truncated=true` 回放剩余部分（当前正常回复远小于 200 帧）。

**结论：P2.4 PASS**（红测 `44c9dd7` → 实现 `0d50460`）。无新增 D/F 决策（协议表已同步 docs/开发计划.md §3.2）。


## Gate P2 整体验收（2026-12-31）

**自动化测试（全量）**：
- `pytest app/tests -q -m "not live"`：**99 passed, 7 deselected**（5.64s；比 P2.4 的 95 多 4 条 = `test_stt_warmup.py`）。
- `pytest app/tests -q -m "live"`：**7 passed, 99 deselected**（18.52s）。
- `node --test app/tests/test_reconnect.js`：**7/7 pass**；`node --test app/tests/test_mouth_driver.js`：**8/8 pass**。

**Gate P2 发现并修复的问题（D7）**：
- 全新启动 8790 后第一次按住说话：松手→transcript **2624.2ms**（>2s 门槛）。根因 = 冷进程首次转写加载 faster-whisper 模型；热进程同路径复测 **393.4ms**。
- 修复：`stt.warm_up()`（0.3s 静音 WAV 走全链路）+ FastAPI `lifespan` 后台预热（红测 `b91973b` → 实现 `2622772`）。修复后全新进程第一次按住说话：**462.7ms**（复测 529.8ms），相似度 1.0。

**浏览器端到端验收（`/tmp/gate_p2_accept.py`，真实 8790 进程 + 真实 Hermes + 真实 faster-whisper STT + 真实 edge_tts，headless Chromium CDP；样本 = edge_tts 合成「请用三句话描述春天。」2.88s WAV，经注入的 WebAudio `BufferSource→MediaStreamDestination` 顶替麦克风，MediaRecorder/切片/上传/STT/气泡/TTS/口型全走真实代码；截图 `/tmp/gate_p2_shots/`）**

| 指标 | 实测 |
|---|---|
| 按住→录音态（`rec` 类 + 听你说… + 动作：凑近 / 无语 speechless） | **42.4ms**；1.45s 时 act 动画结束回「头部 -10°」但 emote 仍 speechless（设计如此：lean 动 1s，emote 保持） |
| 录音上传 | 3.25s 按住 → 11 个 `voice.chunk`，base64 共 57,304 字符；`voice.end` 后服务端转写 |
| **STT 延迟（松手→transcript final）** | **462.7ms**（门槛 ≤2000ms）；文本「请用三句话描述春天。」相似度 **1.0** |
| 用户气泡 = 转写文本 | 是（`请用三句话描述春天。`），随后自动起 run（`思考中… 动作：托腮思考 / 思考 thinking`） |
| **首声延迟（transcript→首个 tts.segment）** | **3976.7ms**（Hermes LLM 首句输出主导；P2.3 文字链路 submit→首声 4285.3ms 同量级） |
| **首声延迟（transcript→首个 audio play）** | **3977.7ms**（segment 就绪→开播仅 1.0ms）；松手→首声合计 4440.4ms |
| 逐句 TTS | 3 句 3 段（`春天温柔地来临，花草先睁开了眼。` / `阳光变得暖和，风带着泥土的清香。` / `整片世界都像刚睡醒，慢慢开始起舞。`），plays=3 / ends=3，播放跨度 12,636.3ms |
| 口型（音量驱动） | 采样 758 帧；rms max 0.232 / mean 0.0574；嘴开合切换 30 次（15 开 / 15 关）；最小间隔 82.0ms；2.61 次/秒；播放中 talk 头部切换 38 次；眨眼 3 次；`--voice` 峰值 0.183、scale 峰值 1.0022；结束后 `--voice=0 / scale=1 / translate="0px 0%"`、head=smile |
| 表演/状态 | status 序列 thinking → speaking → idle；rig：`act: think` → `act: nod`；录音时本地 `act: lean` + `emote: speechless` |
| **打断延迟（长回复第 2 段播放中点停止）** | 8 句故事已出 7 个 segment、已播 2 段时点击停止：**点击→pause 事件 0.2ms**（门槛 ≤300ms）；2.2s 后 `paused=true`、停止后新播放 0 次、head=neutral、`--voice=0 / scale=1`、conn=已连接 · Hermes、停止按钮禁用 |
| 稳定性 | 页面 JS 报错 0；服务端日志 WARNING/ERROR/Traceback 0 行 |

**Verdict**：语音全链路 16 项全 true + 打断 6 项全 true → `GATE P2 BROWSER ACCEPT: PASS`（结果 JSON `/tmp/gate_p2_result.json`）。

**结论：Gate P2 PASS**（P2.1–P2.4 全部节点 + 全量测试 + 语音全链路端到端 + D4/D5/D6 复核通过，新增 D7）。


## P3.1 工具细分表演 + 审批展示（2026-12-31）

**自动化测试**：
- 非 live：`pytest app/tests -q -m "not live"` → **118 passed, 8 deselected**（5.92s；新增 `test_p31_approval.py` 13 条 + `test_ws_approval.py` 6 条）。
- live：`pytest app/tests -q -m "live"` → **8 passed**（新增 `test_p31_live.py`：真实 gateway → 写 `tmp_path/AGENTS.md` 触发 `approval.request` → `resolve_approval(deny, prompt_id, execution_generation)` → `tool.completed(error=True)` → `run.completed` → 文件未创建）。
- node：`test_reconnect.js` **7/7 pass**、`test_mouth_driver.js` **8/8 pass**。

**浏览器端到端验收（`/tmp/p31_accept.py`，真实 8790 新代码进程 + 真实 Hermes Gateway + headless Chromium CDP，注入 WebSocket 记录 `__wslog`/`__wssent`、`#statusAct` 日志 `__actLog`、`#headWrap` 表情日志 `__headLog`；截图 `/tmp/p31_shots/`；结果 `/tmp/p31_result.json`）**

| 场景 | 实测结果 |
|---|---|
| 服务健康 | `/api/health` **351.9ms**；`hello.ok.catalog.tool_moves` 10 项 |
| A. 受保护指令文件写入（`round1/AGENTS.md`）→ 拒绝 | 真实 `approval.request`：`request_id=9155161d4250481890e7018aa9e5e3eb`、`execution_generation=1`、`choices=["once","deny"]`；审批条 desc 含 `AGENTS.md` 警告、cmd 为 `write_file (new file) …/AGENTS.md` diff、中文按钮「允许本次」「拒绝」；同帧 `rig {act:"tilt"}`、状态条「动作：歪头」；点拒绝 → `approval.respond{choice:"deny", request_id=prompt_id}` → resolved **11.6ms**；随后 `tool.completed(error=True)`、系统气泡「已拒绝操作」、角色回复写入被拦截、审批条隐藏、文件未创建、run 回 idle、conn「已连接 · Hermes」（截图 `01_approval_request.png`、`02_denied_result.png`） |
| B. 再触发 → 允许本次（全新 Hermes 会话） | 审批条可见；点「允许本次」→ `approval.respond{choice:"once"}` → resolved **8.3ms**；工具行短暂显示「工具完成：write_file · 0.0s」；系统气泡「已允许本次操作」、角色回复「完成」；文件 `round2/AGENTS.md` 已写盘且内容含 `p31 probe`；审批条隐藏、idle（截图 `03_allowed_result.png`） |
| C. `terminal` 工具 → 细分动作 | `tool.started terminal` 同帧 `rig {act:"lean"}`、状态条「动作：凑近」，工具行「工具完成：terminal · 0.0s」（截图 `04_terminal_lean.png`） |
| D. `read_file` 工具 → 细分动作 | `tool.started read_file` 同帧 `rig {act:"peek"}`、状态条「动作：探头」，工具行「工具运行中：read_file · AGENTS.md」（截图 `05_readfile_peek.png`） |
| E. 审批等待中点停止（全新 Hermes 会话） | 审批条可见 → 点「停止」→ 收到 `approval{phase:"closed"}`（`resolved` 次数 0）、审批条隐藏、文件 `round3/AGENTS.md` 未创建、run 回 idle、conn「已连接 · Hermes」（截图 `06_approval_pending_before_stop.png`、`07_after_stop.png`） |
| 稳定性 | 页面 JS 报错 0；拼接三段服务端日志 WARNING/ERROR/Traceback 0 行 |

**Verdict**：`/tmp/p31_result.json` 40 项全 `true` → `P3.1 BROWSER ACCEPT: PASS`。

**验收中发现与处理**：
- 首两次运行失败均非产品缺陷：同一 Hermes session `hermes-person-web` 中场景 A 拒绝后，模型在场景 B 直接拒绝再写「同类文件」（`assistant.done`：「还是不行，系统不允许写入这个文件」/「这个文件是代理的说明文件，写入被系统保护着」），导致无 `approval.request` 超时。处理：验收脚本对 B/E 用 `P31_SESSION` 独立 `session_id` 重启 8790（`/tmp/p31_serve.py` 包装仅替换 `settings.session_id`），A/C/D 共用会话；产品代码与 Hermes 全局配置未改。
- 场景 C/D 采用 `tool.started` 同帧抓 `rig` + `#statusAct` 文本日志，避免工具行 2.5s 自动隐藏造成采样遗漏。
- live 用例 `test_p31_live.py` 原先固定 `session_id="hermes-person-p31-live"`，多次运行后同样被该会话里上次被拒的历史影响而失败（未产生 `approval.request`）；改为每次 `uuid` 独立 session（提交 `9b51916`），复跑 live **8 passed**（28.25s）。

**结论：P3.1 PASS**（红测 `baf4168` → 实现 `bc9f5a9` → live 测试会话隔离修复 `9b51916`；docs 同步提交）。新增 D8。

## P3.2 置顶小窗（Electron 45.8.3，2026-12-31）

**自动化测试**：
- 非 live：`pytest app/tests -q -m "not live"` → **123 passed, 8 deselected**（6.04s；新增 `test_p32_node.py` + `test_p32_ui.py` 4 条）。
- 全量：`pytest app/tests -q` → **131 passed**（45.57s，含 live 8 条）。
- node：`node --test app/tests/test_p32_desktop.js` → **8/8 pass**（URL/mini 强制、窗口选项 420x700 无边框透明置顶、preload 隔离、无开机自启、main/preload/offline 静态契约、package/README、`node --check`）；`test_reconnect.js` **7/7 pass**、`test_mouth_driver.js` **8/8 pass**。

**真实应用端到端验收（`/tmp/p32_accept.py`，真实 Electron 45.8.3 二进制 + 真实 8790 后端 + 真实 Hermes Gateway；macOS Quartz 窗口列表 `/tmp/p32_windows` + OS 级 CGEvent 鼠标 `/tmp/p32_drag` + 原生 `screencapture -l`；截图 `/tmp/p32_shots/`；结果 `/tmp/p32_result.json`；43/43 项全 `true`）**

| 项 | 实测结果 |
|---|---|
| 启动与窗口属性 | 冷启动到窗口可见并加载 `?mini=1`：**828.6ms**；`bounds=420x700`（`contentBounds` 同）；`isAlwaysOnTop=true`、`isResizable/isMaximizable/isFullScreenable=false`、`isMovable/isMinimizable=true`、`openAtLogin=false` |
| 原生置顶 / 尺寸 | Quartz 窗口列表：`layer=3`（floating 置顶）、`alpha=1.0`、`bounds 420x700`、title「白裙少女 · Hermes 陪伴端」；拖拽后仍 `layer=3`、420x700 |
| 原生透明（无边框） | `screencapture -l <wid>` 得 RGBA 840x1400（2x）：四角 alpha **[0,0,0,0]**，中心 `(255,253,250,247)`；无标题栏、圆角透出桌面 |
| mini 前端 | 重载→就绪已连接 **122.4ms**；`html.className="mini is-electron"`；`window.hermesDesktop` 暴露 `{isDesktop,platform:'darwin',minimize,close}`；`html/body` 背景 `rgba(0, 0, 0, 0)`、聊天卡 `rgba(255,253,249,0.97)`；`-webkit-app-region`: topbar=`drag`、stage-col=`drag`、win-controls/winMin=`no-drag`、chat-col=`none`；`#winControls` display=flex（`#winMin` 24x24、`#winClose` 24x24）、旧 `#statusClose` 隐藏；`innerWidth/Height=420/700` 且 `scrollWidth/Height` 无溢出；布局 topbar y=0、stage 在 chat 上方、输入栏/语音/发送/停止按钮全在 420x700 内；连接态「已连接 · Hermes」、语音/发送可用、停止禁用、状态条「微笑」可见；页面 JS 报错 **0** |
| 真实拖拽（OS 鼠标） | 拖 topbar `(685,148)→(775,208)`：窗口 bounds 精确 **+90,+60**；拖立绘舞台 `(825,358)→(885,403)`：精确 **+60,+45**；两次尺寸始终 420x700 |
| 最小化 / 恢复 | 真实点击 `#winMin` 中心：`isMinimized=true, visible=false`（点击→状态 842.9ms，含 100ms 状态轮询）；IPC restore → `isMinimized=false, visible=true, isAlwaysOnTop=true` |
| 真实聊天一轮 | 输入「请只回复：小窗正常」→ 角色气泡「小窗正常」，耗时 **7240.3ms**（发送→回复气泡稳定且停止按钮复位）；气泡含 user+char，连接仍「已连接 · Hermes」，截图 `03_mini_chat.png` |
| 关闭即退出 | 真实点击 `#winClose` 中心 → 进程退出、无残留（点击→退出 **489.4ms**） |
| 离线兜底 | `HERMES_PERSON_URL=http://127.0.0.1:8798/?mini=1` 且 8798 未监听：启动 **1241.7ms** 后显示 `file://…/desktop/offline.html?url=…`，标题「Hermes 陪伴端 · 等待服务」，h1「正在等待陪伴端服务…」、提示 `bash app/run.sh`，背景透明、头部可拖、最小化/关闭可用，Quartz `layer=3`、420x700；渲染层截图 `04_offline.png` 四角 alpha `[0,0,3,3]`（底部为 CSS 投影 3/255≈1.2%）、中心不透明（已目视） |
| 离线自动恢复 | 启动临时 8798 后端（`HERMES_PERSON_STT_WARMUP=0`，健康检查就绪 1925.5ms）→ 窗口 URL 自动变 `http://127.0.0.1:8798/?mini=1`、`html.className="mini is-electron"`、状态「已连接 · Hermes」、语音按钮可用，恢复耗时 **828.7ms**；渲染层截图 `05_recovered.png` 已目视正常（圆角卡片/立绘/输入栏/窗口按钮完整）；随后 quit 指令进程退出 |
| 无系统开机自启 | `getLoginItemSettings().openAtLogin=false`；启动前后 `~/Library/LaunchAgents` 文件列表完全一致（原有 `ai.hermes.gateway.plist` 等 7 项为用户既有配置，未新增/未改动）；`launchctl list` 无 hermes-person 任务 |
| 稳定性 | 主窗口页面 JS 报错 0；验收窗口期 8790 服务端日志 WARNING/ERROR/Traceback **0 行** |

**验收细节说明（测量校准，非放宽产品门槛）**：
- 首次测量 Quartz 窗口 bounds 为 420x702，是窗口显示动画收尾的瞬时值；等约 100–200ms 后复测为 420x700，拖拽后也稳定 420x700。验收脚本改为等窗口尺寸稳定后再断言语义。
- 透明判定以**原生窗口截图** `02_os_window.png` 四角 alpha=0 为准；CDP 渲染层截图（`01/03/04/05`）底部两角带卡片 CSS `box-shadow` 溢出（alpha=3/255），验收脚本对渲染层截图使用低 alpha（≤8/255）判据，并在结果 JSON 保留原始 alpha 值。
- Electron 透明窗口的 `webContents.sendInputEvent` 与 CDP `Input.dispatchMouseEvent` 无法驱动 `-webkit-app-region: drag` 的真实窗口移动，拖拽/最小化/关闭用 macOS CGEvent（`/tmp/p32_drag`）完成真实 OS 级点击与拖动。

**结论：P3.2 PASS**（红测 `b763df6` → 实现 `b536557`；全量 123+8 绿、node 8/8；真实 Electron 验收 43/43 PASS）。新增 D9。

## P3.3 Hermes Dashboard 插件封装（2026-12-31）

**自动化测试**：
- 非 live：`pytest app/tests -q -m "not live"` → **129 passed, 8 deselected**（6.19s；新增 `test_p33_plugin.py` 5 条 + `test_p33_node.py` 1 条）。
- 全量：`pytest app/tests -q` → **137 passed**（29.30s，含 live 8 条）。
- node：`node --test app/tests/test_p33_plugin.js` → **7/7 pass**（URL 覆盖/回退、工具栏 + iframe 属性、SDK 注册、浏览器全局自动注册、缺 SDK 安全降级、CSS 全高契约）。
- 真实 Hermes 插件校验：`hermes plugins validate ~/.hermes/plugins/hermes-person` → **Validation passed**（manifest/字段/loadable/capability probe/tools/hooks/middleware/安全扫描等 15 项全 ✓，loadable `__init__.py`，capability probe `register() ran in isolation`，无工具/钩子注册、无 core override）；`hermes plugins list` 显示 `hermes-person | enabled | 0.1.0 | user`。

**真实插件端到端验收（`/tmp/p33_accept.py`，真实 Hermes 1.1.2 Dashboard 9119（PTY 一次性登录链接）+ 真实 `~/.hermes/plugins/hermes-person` 安装与启用 + 真实 8790 陪伴端 + 真实 Hermes Gateway + headless Chromium 1440×900；结果 `/tmp/p33_result.json`；28/28 项全 `true`；截图 `/tmp/p33_shots/`）**

| 项 | 实测结果 |
|---|---|
| 安装一致性 / 启用 | `~/.hermes/plugins/hermes-person` 6 个文件与仓库 `plugin/` sha256 全部一致；`~/.hermes/config.yaml` 的 `plugins.enabled` 含 `hermes-person`、`plugins.entries.hermes-person.allow_tool_override=false`；`hermes plugins enable` 由官方 CLI 写入，gateway 热重载提示「nothing of this plugin needs a session or restart」 |
| Dashboard API | `GET /api/dashboard/plugins` 返回 `hermes-person`：label「陪伴端」、icon `Heart`、version `0.1.0`、tab `{path:'/hermes-person',position:'end'}`、entry `dist/index.js`、css `dist/style.css`、has_api=false、source=user |
| 资源服务 | `/dashboard-plugins/hermes-person/dist/index.js` 200 `application/javascript`、`style.css` 200 `text/css`，内容与仓库源文件逐字节一致 |
| 登录与侧栏入口 | 裸访问 `/` 需登录（「Open Hermes from your terminal」）；PTY 取得的一次性链接登录成功 **314.2ms**；侧栏 `Plugins` 分组出现「陪伴端」（图标 Heart，`href=/hermes-person`）；侧栏较长时向下滚动即可见（验收用 `scrollIntoView` 后检查 rect 在视口内） |
| 标签页路由与组件 | 点击侧栏「陪伴端」→ URL `/hermes-person?profile=default`，耗时 **15.3ms**；渲染 `[data-hermes-person-plugin]` 根容器（`display:flex; flex-direction:column`，1155×796）、工具栏标题「白裙少女 · Hermes 陪伴端」+ 地址标签 `127.0.0.1:8790` + 按钮「刷新」（button）与「新窗口打开」（a，`href=http://127.0.0.1:8790/`、`target=_blank`、`rel=noopener noreferrer`） |
| iframe 嵌入 | `iframe.hp-plugin-frame`：`src=http://127.0.0.1:8790/`、`title=白裙少女 · Hermes 陪伴端`、`allow="microphone; autoplay; clipboard-read; clipboard-write"`、**无 sandbox**、border `0px`、圆角 16px；1440×900 下 iframe **1155×740**，1280×800 下 **995×640**（bottom 798.25 在视口内），页面无横向/纵向溢出（scroll 1440×900） |
| iframe 内陪伴端 | frameTree 子 frame URL `http://127.0.0.1:8790/`；内部 `html.className=""`（非 mini）、标题正确、`已连接 · Hermes`、语音/发送可用、停止禁用、`window.rig` 存在、`navigator.mediaDevices.getUserMedia` 可用、内部无滚动溢出、JS 报错 0 |
| iframe 内真实聊天 | 在 iframe 内输入「请只回复：嵌入正常」→ 角色气泡「嵌入正常」，耗时 **7133.4ms**（发送→回复稳定且停止按钮复位），连接保持 `已连接 · Hermes`，截图 `03_embedded_chat.png` |
| 工具栏「刷新」 | 点击刷新 → iframe 以新 frame id + 新 execution context 重新加载（旧 window 标记消失），**403.8ms** 重新连上 `已连接 · Hermes`、语音按钮恢复可用；按 P2.4 设计历史消息由 localStorage 恢复（2 条气泡：用户「请只回复：嵌入正常」+ 角色「嵌入正常」） |
| 深链直达 | 同已登录浏览器直接导航 `http://127.0.0.1:9119/hermes-person` → 插件组件渲染、iframe 加载并连接成功 **157.5ms**，截图 `04_deep_link.png` |
| 稳定性 | Dashboard 顶层页面 JS 报错 0；iframe 内 JS 报错 0；8790 服务端日志 WARNING/ERROR/Traceback 0 行；Dashboard 日志 ERROR/Traceback 0 行 |
| 环境提示 | Hermes v1.1.2 在 Dashboard 顶部显示 deprecation 横幅（推荐 `hermes gateway migrate --backends` 迁移到 gateway Webapp）；`hermes dashboard --no-open --skip-build --port 9119` 仍正常提供 9119 并加载本插件；直连 `http://127.0.0.1:8790/` 仍可独立使用 |

**验收口径说明**：
- 真实 Hermes Dashboard 9119 启用 one-use 登录票据（裸 `/` 只显示登录提示；一次性链接仅写到 TTY stdout，管道/日志不输出，验收用 PTY 取 60s/30s 链接）；侧栏较长时插件分组在下方，滚动后可见属 Hermes 既有侧栏布局。
- 「刷新」验收最初误设为气泡清空，实测 iframe 重新加载后历史按 P2.4 从 localStorage 恢复，故改判据为：新 frame/context + 旧 window 标记消失 + 重新连接 + 历史消息恢复，并保留原始 `refresh_debug` 于结果 JSON。
- 截图 `02_plugin_tab.png` 为了同时展示侧栏「陪伴端」做了滚动定位，主内容区顶部存在约 25px 滚动偏移（非布局溢出，`scroll_after_reset=0` 且 iframe 完整在视口内）；`04_deep_link.png` 为无滚动深链视图。

**结论：P3.3 PASS**（红测 `64512c3` → 实现 `b29d18f`；全量 129+8 绿、node 7/7；真实 Hermes Dashboard 插件验收 28/28 PASS）。新增 D10。

## P4.1 首声提速：即时子句软切 + 流式 TTS 边合成边播（2027-01-01）

**问题与根因（修改前真实取证，2027-01-01）**：
- 用户反馈「文字出来好久了，声音才响」。
- 真实 WS 探针（`/tmp/hp_latency_probe.py`，8790 + Hermes）：提示「我今天有点累，陪我聊两句吧。」首个 `assistant.delta` 1.664s → 首个 `tts.segment` **4.356s**（文字→段 2.692s），`assistant.done` 5.041s；提示「用轻松一点的语气夸我一句，再说说你今天过得怎么样。」首个 delta 2.634s → 首段 **4.187s**（文字→段 1.553s），`assistant.done` 5.604s。
- 直接测 `app.tts.synthesize`：单句 1.515–1.763s；edge_tts 流式首块 0.869–1.115s、整段落盘 1.129–1.374s。
- 根因两点：① `_RunTTS` 等**完整句子**（终止符，或 ≥18 字 + 空闲 0.8s 的软切）才派发合成；② `synthesize()` 等 edge_tts **整段 mp3 落盘**才发 `tts.segment`，浏览器此时才 `new Audio(url)`。首声 = 等句号（约 0.1–0.4s）+ 整段合成（约 1.4–2.3s）。

**实现**：
- `IncrementalSplitter(..., soft_min_len=6)`：`feed(delta)` 遇终止符照旧切句，同时若缓冲开头到软停顿符（`，,、：:`）的前缀去空白 ≥6 字就**立即切出子句**（不等 idle/句号）；`SOFT_MIN_LEN` 可在 `_RunTTS` 关闭（设极大值保留旧语义）。
- `StreamJob` + `start_stream(text)`：按 `(loop_id, cache_key)` 单飞注册，`_iter_edge_audio` 每收到一块 mp3 就追加到 `chunks` 并唤醒等待者；整句完成后 `os.replace` 到缓存；edge 在**首块前**失败降级 `_synth_command`；已有部分音频后失败/取消会清 tmp、从注册表摘除并唤醒等待者；取消未启动任务由 task done callback 兜底清理。
- `_RunTTS`：派发时立即 `start_stream` 预取；waiter 等 `job.wait_first()` 一到就发 `tts.segment{url:"/api/tts/stream?text=…"}`；缓存命中直接发 segment；按 seq 保序；`finish()` 等待 waiter 与 job 任务收尾并返回实际 segment 数；`cancel()` 同时取消 job/waiter/idle ticker。
- `GET /api/tts/stream?text=`（注册在 `/api/tts/{name}` **之前**）：空/空白/超过 500 字 400；缓存命中 `FileResponse`；否则 `wait_first()` 后 `StreamingResponse` 按块输出 `audio/mpeg`（`Cache-Control: no-store`），任务失败且无首块 502。保留旧 `/api/tts/{sha1}.mp3`。
- `app/static/app.js`：队列逻辑不变（普通 `<audio>` 对分块 mp3 渐进播放）；`stopPlayback()` pause 后 `removeAttribute('src')` + `load()` 中止未下完的流连接。

**真实延迟复测（8790 新代码 + Hermes + 网络 edge_tts）**：
- WS 探针 A（「外面刚下完雨，我有点犯困，陪我随便聊两句吧。」）：首个 delta 2.883s → 首个 `tts.segment` **4.308s**（文字→段 **1.425s**），`assistant.done` 5.717s；4 个子句在 done 前陆续下发：`雨后的空气总是特别清新，` 4.308s / `像世界被洗过一样。` 4.581s / `那你泡杯热水，` 5.446s / `坐好就好，我这儿不急着问问题。` 5.860s。
- WS 探针 B（「用轻松一点的语气夸我一句，再说说明天周末你打算怎么过。」）：首个 delta 3.173s → 首段 **4.239s**（文字→段 **1.066s**），`assistant.done` 6.075s；5 个子句依次下发（`主人你今天状态真好，` / `说话特别自然，` / `听起来很舒服。` / `至于周末，我大概就等你来聊，` / `再顺便帮你想想要不要出门玩一会儿。`）。
- 真实浏览器端到端（`/tmp/p41_accept.py`，headless Chromium 1280×860 页面 8790 + 真实 Hermes + 真实网络 TTS，注入 `WebSocket`/`Audio` 事件时间线，提示「我泡了杯热茶坐在窗边，你陪我聊两句，顺便夸夸我吧。」；结果 `/tmp/p41_result.json`，截图 `/tmp/p41_shots/01_first_playing.png`）：
  - 首个 `assistant.delta` **3632.5ms** → 首个 `tts.segment` **4635.0ms**（文字→段 1002.5ms）→ 首个 `<audio>` `playing` **4889.7ms**（文字→首声 **1257.2ms**，段→开播 254.7ms）；`assistant.done` 6275.4ms（首声比文本完成早 1385.7ms）。
  - 5 段 `tts.segment` 全部有对应 `/api/tts/stream?...` Audio 记录，全部 `playing` + `ended`，无 `error`；页面最终回到 `status idle`；8790 日志 WARNING/ERROR/Traceback 0 行。
- 流式本身实测：`GET /api/tts/stream?text=窗外的风吹得树叶沙沙响，我把热茶捧在手心里，慢慢听你说。`（冷文本）首字节 **1139ms** / 全量 **1308ms**（首字节早 169ms；httpx 分块 52 块）；live 单测 `test_live_stream_first_chunk_before_complete`：`first_chunk=994ms total=1297ms size=35856B`。
- 说明：短子句的 edge_tts 音频块数少，浏览器 `playing` 时可能已收到整段（`buffered == duration`），所以「流式首块早于整段完成」的直接证据以 live 单测与 HTTP 首字节/总耗时为准；端到端收益体现在 segment 在**首块**就下发、且子句不等句号/整句落盘。

**Safari 无声修复（2027-01-01 当天补丁）**：
- 用户反馈「现在完全没有声音啊」。真实 Safari 27.3.1 复现：对 `/api/tts/stream` 的 chunked `StreamingResponse`（200、无 Content-Length、忽略 Range）Safari 先发 `Range: bytes=0-1`，得到 `duration=Infinity`；接 `AudioContext.createMediaElementSource(audio)→analyser→destination`（真实 `app.js` 路径）时 analyser 全程 RMS=0（静音），播到末尾只 `stalled` 且**不触发 `ended`**，队列卡死。
- 对照探测：同一 mp3 走 `FileResponse`（有限 Content-Length、206 Range 支持）时 `duration=3.264`、`ended` 正常；经 AudioContext 路由 `maxRms≈0.234`（有真实音频信号）。
- 修复：`GET /api/tts/stream` 新增 `_needs_full_file(request)`——UA 含 `Safari` 且不含 `Chrome/Chromium/Edg/OPR`，或带 `Range` 头 → `await job.wait_done()` 等整句落盘后返回 `FileResponse`（`audio/mpeg`，`Cache-Control: no-cache`），由框架回 200/206 有限长度；其他浏览器（Chrome/Electron）保持首块即回 `StreamingResponse`。缓存命中原本就是 `FileResponse`。
- 真实 Safari 实机验收（8790 修复后，新文本，`AudioContext→analyser→destination` 与 `app.js` 相同路由）：两次请求均 `206 Partial Content`，`duration=6.36`（有限），`playing`→`ended ct=6.36`，`ended=true`、`maxRms=0.3219`（有音频信号）；临时探测页已删除。
- 代价：Safari 放弃首块渐进（等整句合成完成，约多 0.2–0.3s edge 尾段；保留软切句让首句更早开始合成的收益）；Chrome/Electron 路径不变。

**自动化测试**：
- 非 live：`pytest app/tests -q -m "not live"` → **141 passed, 9 deselected**（7.81s；Safari 修复后 141 条，含新增 Safari 完整文件用例；`test_tts_stream.py` 7 条 + `test_tts.py` 即时软切 4 条 + `test_streaming_interrupt.py` 子句软切 1 条；既有 fake TTS 测试统一改为 monkeypatch `app.tts._iter_edge_audio` + `_synth_command`，让真实 `StreamJob`/缓存/路由跑通）。
- live：`pytest app/tests -q -m "live"` → **9 passed**（32.11s；含 `test_live_stream_first_chunk_before_complete`）。
- node：`node --test app/tests/test_p32_desktop.js app/tests/test_p33_plugin.js` → **15/15 pass**（8 + 7）。

**结论：P4.1 PASS**（红测 `e14d8a1` → 实现 + 测试夹具修正（随后提交）；全量 140+9 绿、node 15/15；真实浏览器首声文字→播报 1.26s，比改前 1.55–2.69s 明显下降，且首声早于文本完成）。

## P4.1.1 标点处长静音修复：整段加载 + 首尾静音裁剪 + 标点停顿 + 预取 + 打断丢弃（2027-01-01）

**问题与根因（修改前实测）**：
- 用户反馈「说完一句话到标点以后，会卡顿非常久」「感觉算法有问题」，并要求：ASR 若是自研调用则加载完等待播放、逗号/句号按正常停顿拼接两段语音、被打断没播的放弃。
- 先排除 ASR：本项目的 STT 确实是自研直接调用本地 faster-whisper（`app/stt.py`，opencc `t2s`），但松手→转写仅约 376ms，且卡顿发生在**已出文字后的 TTS 子句之间**，不是 ASR 环节。
- 真实会话 DB（`~/.hermes/state.db`）确认用户「你多大了」3 个子句、股市长回复 7 个子句；真实 Safari 时间线探针（`_p42_probe.html`，真 WS + 真 Hermes + 当前队列代码）显示：文字 delta→首段约 0.03s，音频 `ended`→下一段 `playing` 仅约 40ms——**队列自身在音频已就绪时没有长停顿**。
- 用 ffmpeg `silencedetect` 实测 edge_tts 按逗号切出的短 mp3：每段自带约 **0.19s 开头静音 + 约 0.86–0.88s 结尾静音**。样本：`af8053c4`（「我没有真正的年龄，」）dur=2.328，静音 0–0.199 与 1.464–2.328（尾 0.864s）；`0c443cc9` dur=3.240 尾 0.880s；`32753bf7` dur=1.848 尾 0.871s；股市子句 `7c79a523` dur=2.184 尾 0.870s、`0a2a4dd8` dur=2.784 尾 0.866s。静音区 PCM 峰值 <0.001、语音峰值 0.37–0.49，故 0.01 阈值安全。
- 因此每个逗号处实际空白 ≈ 前段 0.87s 尾静音 + 后段 0.19s 头静音 + ~40ms 切换 ≈ **1.1s**；7 子句长回复额外约 6s 死气，正是「到标点后卡顿非常久」的来源。次要问题：旧 `playNext()` 等上一段 `ended` 才 `new Audio(下一段)`，不预取；`assistant.done` 前两段之间队列暂空时 `onQueueDrained()` 会提前发 `playback.done`，服务端 director 误判本轮已播完。

**实现**：
- `app/static/playback.js`（UMD，新增）：`COMMA_PAUSE_MS=220`（`，,、：:`）、`PERIOD_PAUSE_MS=460`（`。！？；…!?;.`）、`DEFAULT_PAUSE_MS=200`，`pauseAfterMs(text)` 先剥尾部收尾引号/括号/空白再判标点；`trimSilenceRange(buffer,{threshold=0.01,padStart=0.02,padEnd=0.04})` 逐样本找首/末个超过阈值的幅度，返回裁剪区间（含 20ms 头、40ms 尾缓冲），全静音返回 null；`createPlaybackEngine({load,play,pauseMs,prefetchLimit=3,trim,setTimer,clearTimer,onPlayStart,onPlayEnd,onSkip,onIdle})`——`enqueue(seg)` 入队即预取解码（最多 3 并发），当前段播完按标点定时后播下一段，加载失败/全静音/`play()` 抛错跳过并 `onSkip`，结束后只 `onIdle` 一次；`clear()` 递增代际 gen、清定时器、调当前 `handle.stop()`、abort 所有未完成 `AbortController`、清空队列，迟到的加载结果/`ended` 回调按 gen 与 playing 身份丢弃。
- `app/static/app.js`：新增 `assistantDone`、`pendingLocalDrain`、`playbackEngine`；`onTtsSegment` 通过校验后 `playCount += 1`，`ensurePlaybackEngine()` 可用则 `eng.enqueue(msg)`，否则保留旧 `<audio>` 降级队列；`unlockAudio()` 同时创建引擎。引擎 `load` = `fetch(url,{signal,cache:'no-store'})` → `res.ok` → `arrayBuffer()` → `decodeAudioData`（Promise/回调双兼容）；`play` = `audioCtx.createBufferSource()` → `src.buffer=clip.buffer` → `src.connect(analyser)`（analyser 仍接 destination 驱动口型）→ `src.start(audioCtx.currentTime+0.01, clip.start, clip.end-clip.start)`，`stop()` 清 `onended`/`stop(0)`/disconnect；`onPlayStart` 调 `rig.setTalking(true)` + `startMouth()`，`onPlayEnd` 调 `stopMouth()`，`onIdle` 调 `onPlaybackIdle()`。
- `onPlaybackIdle()`：`stopMouth()` + `rig.setTalking(false)`；若 `playCount>0 && !assistantDone` 置 `pendingLocalDrain=true` 并返回（不提前发 `playback.done`）；否则 `flushPlaybackDone()` 发 `{type:'playback.done',run_id}`。`stopPlayback()`：`playbackEngine.clear()`（停源/abort/清定时器/丢弃未播）+ 清旧队列 + 复位状态 + `rig.setTalking(false)`。`assistant.done` 置 `assistantDone=true`，若 `pendingLocalDrain && isPlaybackIdle()` 补发 `playback.done`；`resume.ok` 的 `pendingPlaybackDone` 改用 `isPlaybackIdle()` 并在 `state==='idle'` 时置 `assistantDone=true` 补发。
- `app/static/index.html`：`reconnect.js` 之后、内联脚本与 `app.js` 之前加载 `playback.js`。
- 服务端未改：保留 P4.1 Safari/WebKit `FileResponse` 整句落盘策略（D12）与 Chrome/Electron 首块流式策略（D11）。

**自动化测试**：
- 红测独立提交 `dffa151`：`app/tests/test_playback.js`（9 条 Node 单测：标点映射含后置引号、裁剪精确值/底噪/全静音/立体声、预取+标点停顿+onIdle、预取并发上限 3、加载失败/全静音跳过、clear 打断播放/abort/迟到回调忽略/新代可播、仅预取时 clear、play 抛错跳过）、`test_playback_node.py`、`test_playback_wiring.py`（2 条静态接线测试）。实现提交 `481613c`。
- 非 live：`pytest app/tests -q -m "not live"` → **144 passed, 9 deselected**（7.95s）。
- live：`pytest app/tests -q -m "live"` → **9 passed**（40.59s）。
- node：`node --test app/tests/test_playback.js app/tests/test_reconnect.js app/tests/test_mouth_driver.js app/tests/test_p32_desktop.js app/tests/test_p33_plugin.js` → **39/39 pass**（含新增 9 条）。

**真实 Safari 播放探针验收（8790 新代码，真 `playback.js` + 与 `app.js` 相同 fetch/decode/AudioBufferSource→analyser→destination 接线，临时页已删）**：
- 每段 `fetch` 均 `status=200` 单次请求（43/50/55ms），decode 后 `sr=44100`，原始时长 2.328/3.240/1.848s。
- 裁剪区间 `[0.157,1.482]` dur 1.325、`[0.144,2.378]` dur 2.234、`[0.139,0.995]` dur 0.857（每段省约 1.0s 静音）。
- 播放衔接：`ON_END seq0 8.522` → 下段 `PLAY 8.744`（**222ms**，逗号）；`ON_END seq1 10.986` → `PLAY 11.208`（**222ms**）；末段句号 `ON_END seq2 12.075` → `ON_IDLE 12.536`（**461ms**）。
- 口型 analyser `maxRms` 0.177 / 0.209（有真实信号）。Phase2 打断：13.790 `clear()` 同刻 `SRC stop`，1.5s 后 `starts=1`（后续段未播）、`rmsNow=0.0000`、`idle=true`。

**真实 app.js Chromium 端到端验收（`/tmp/p411_accept.py`，页面 8790 + 真实 Hermes + 真实网络 TTS，注入 WebSocket/fetch/AudioBufferSource 时间线；结果 `/tmp/p411_result.json`）**：
- 提示「请用三句简短的话夸夸我，每句话中间带一个逗号。」真实回复 6 个子句：`你今天状态真好，` / `说话特别自然。` / `你办事很踏实，` / `安排事情从不含糊。` / `你待人很温柔，` / `连休息都照顾得很好。`
- 首个 delta 6732.4ms → 首段 7777.9ms（文字→段 1045.5ms）→ 首个 `AudioBufferSource.start` **8057.4ms**（文字→首声 **1325.0ms**，段→首声 279.5ms）；`assistant.done` 10027.4ms（首声早于文本完成 **1970ms**）。
- 6 段 fetch 全部 status=200、共 6 次；buffer 原长 2.304/2.256/2.136/2.520/2.136/2.856s，实际播放 offset 0.147–0.177、dur 1.339/1.271/1.161/1.532/1.167/1.843s（每段省 0.965–1.013s）。
- 相邻段间隔（前段 ended→后段 start）：**221.9 / 462.3 / 222.3 / 460.5 / 223.5ms**（对应逗号 220 / 句号 460 / 逗号 / 句号 / 逗号）；`status idle` 仅在末段 ended 后 462.3ms（18482.7ms）出现一次，无段间提前 idle；0 JS 报错；旧 `window.Audio` 调用 0 次。
- 真实 app.js 打断验收（`/tmp/p411_stop_accept.py`，结果 `/tmp/p411_stop_result.json`，提示「给我讲一个五句话的超短睡前小故事，每句话都短一点。」）：首段 5287ms 起播，5712.7ms 点击停止，当前源被 `stop`，此后 1.8s 内总起播源仍为 **1**（第 2 段已 fetch 200 也不播），`talking=false`、connection 保持「已连接 · Hermes」、`status idle` 5720.8ms、0 JS 报错。

**结论：P4.1.1 PASS**（红测 `dffa151` → 实现 `481613c`；非 live 144 + live 9 绿、node 39/39；每标点死静音从约 1.1s 降到逗号约 222ms / 句号约 461ms，打断立即放弃未播并 abort 预取；Safari 整句落盘与口型链路保持）。新增 D13。

## P4.1.2 音质与体验精修：混合分句 + 打断淡出 + 可配置停顿/裁剪（2027-01-01）

**逐条优化与验证**：

1. **混合分句（语气自然度）**——首段仍快切，后续整句保留语调
   - 实现：`IncrementalSplitter` 记录首段是否已出（`_emitted`）：首段仍按 `soft_min_len=6` 的逗号子句即时软切；首段之后的缓冲不再见逗号就拆，按终止符整句派发（句内逗号交给 edge_tts 自然语调）；仅当后续缓冲去空白 ≥ `FOLLOWUP_SOFT_MIN_LEN=16` 字且含软停顿符时，才在最近软停顿处保底切一刀（长句流式场景不拖慢合成）；`tick()`/`flush()` 同步维护首段标记。`_RunTTS` 透传 `FOLLOWUP_SOFT_MIN_LEN`（类属性可 monkeypatch）。
   - 测试：`test_tts.py` 新增/更新 4 条（首段快切+后续短句整句、终止符首段后不再拆短逗号句、16 字长句缓冲保底切、无软停顿长串等终止符），`test_streaming_interrupt.py` 新增 1 条 WS 用例（首段仍在第二句 delta 前下发；第二句含逗号须等句末 delta 才派发，合成调用 `[prefix, mid+end]`）。红测 6 failed（含接线/node）→ 实现后全绿。
   - 真实 app.js Chromium 端到端（`/tmp/p412_accept.py`，页面 8790 + 真实 Hermes + 真实 TTS，结果 `/tmp/p412_result.json`，截图 `/tmp/p412_shots/01_playing.png`）：
     - 提示「请用三句话夸夸我，每句话都要有一个逗号，说说我今天的状态和给人的感觉。」真实回复：`你今天很稳，说话不着急，听起来很舒服。你想法清楚，表达不啰嗦，给人信任。你很真诚，愿意承认不确定，待人很暖。`
     - 切段结果 **4 段**：`你今天很稳，` / `说话不着急，听起来很舒服。` / `你想法清楚，表达不啰嗦，给人信任。` / `你很真诚，愿意承认不确定，待人很暖。`（同风格 3 句含逗号回复在旧 P4.1 逻辑下会切成 9 段；现在第二句起整句保留句内逗号）。
     - 4 次 fetch 全部 200、4 个 GainNode、0 JS 报错、旧 `window.Audio` 0 次；段间间隔 **221.3 / 460.7 / 462.6ms**（首段逗号 220、后续句号 460），`status idle` 仅末段结束后一次（17888.1ms，末段 ended 17424.9ms + 463ms）。
     - 时间线：首个 delta 4944.5ms → 首段 `tts.segment` 6078.8ms（文字→段 1134.3ms）→ 首声 `AudioBufferSource.start` 6625.2ms（**文字→首声 1680.7ms**，段→首声 546.4ms）→ `assistant.done` 7469.9ms（首声早于文本完成 844.7ms）。注：本次首子句尾块/网络抖动使 `段→首声` 为 546ms（P4.1.1 同法实测 279.5ms），未改变首段在首块即下发的结构；门槛 ≤2.5s 仍满足。
2. **打断爆音消除（25ms 淡出）**
   - 实现：`app.js` 播放源改接 `createGain()` 的 GainNode 再入 analyser（analyser 仍接 destination 驱动口型）；`stop()` 不再立即 `stop(0)/disconnect`，而是 `cancelScheduledValues` → `setValueAtTime(current)` → `linearRampToValueAtTime(0.0001, now+fadeS)`，`src.stop(now + fadeS + 0.005)`，淡出结束后 `setTimeout` 清理；`fadeOutMs` 可配（默认 25ms，钳制 0–200ms，0 退回立即停源）。
   - 真实 Chromium 打断验收（`/tmp/p412_accept.py` 场景 2，结果 `/tmp/p412_result.json`）：播放中点击停止，新起播源仅 1 个（停止后 1.8s 内总数不变），记录到 `setValueAtTime(1, now)` + `linearRampToValueAtTime(0.0001, now+0.025)`，`src.stop(now+0.030)`（`stopWhen - ctxNow = 0.030s`），当前源 `stopped=true`，`talking=false`、保持「已连接 · Hermes」、0 JS 报错。
   - 真实 Safari 27.3.1 探针（`/tmp/p412_safari_probe.log`，真机 AudioContext→GainNode→analyser→destination）：`rampOk=true`、`rampErr=""`、淡出前 `maxRmsBefore=0.1554`、35ms 后 `rmsAfter35ms=0`、115ms 后 `rmsAfter115ms=0`、`stopDelayS=0.03`。
3. **停顿 / 裁剪 / 淡出参数可配置**
   - 实现：`playback.js` 的 `pauseAfterMs(text, pauses?)` 支持 `{commaMs, periodMs, defaultMs}` 覆盖（缺省回退 220/460/200；负数/非数字回退默认）；`createPlaybackEngine` 透传 `opts.pauses` 与 `opts.trim`；`app.js` 读取可选 `window.hpPlaybackConfig = { pauses, trim, fadeOutMs }`。
   - 测试：`test_playback.js` 新增 2 条（`pauseAfterMs` 覆盖与缺省回退；引擎用 `pauses` 150/320 驱动定时器、`trim` 的 padStart/padEnd 0.01/0.02 生效 → clip.start=0.19/end=1.02），`test_playback_wiring.py` 新增 1 条接线测试（`createGain`/`linearRampToValueAtTime`/`FADE_OUT_MS`/`fadeOutMs`/`hpPlaybackConfig`/`pauses:`/`trim:`/`src.stop(now + fadeS`）。
   - 真实 app.js 配置覆盖验收（`/tmp/p412_config_accept.py` → `/tmp/p412_config_result.json`，注入 `window.hpPlaybackConfig = { pauses:{commaMs:150, periodMs:320}, fadeOutMs:40 }`）：句号间隔实测 **322.1 / 322.9ms**（≈320ms）；打断淡出 `when-now = 0.040s`、`src.stop(now+0.045s)`（`stopWhen-ctxNow=0.045`）；0 JS 报错。首段后一次间隔 335.4ms 不是配置失效：首段命中缓存立即起播（3975.2→4979.3ms），第二整句 segment 5053.1ms 才到、clip 5314.7ms 才解码完（150ms 定时器先到后等加载约 185ms）；仍远低于旧版约 1.1s 死静音。
4. **Safari 冷文本首声补测（无代码改动）**
   - 真实 Safari 27.3.1 探针（临时页已删，日志 `/tmp/p412_safari_probe.log`），33 字未缓存文本「窗台上的绿萝今天又悄悄抽出一片嫩绿的新叶子，我拿喷壶给它浇了点水。」直接走 `/api/tts/stream?text=`（`cache:no-store`）：`status=200`、`headersMs=1650`、`arrayMs=0`、`decodeMs=36`、**整段合成+解码 1686ms**；`bufDur=7.248s`，裁剪区间 `[0.136, 6.388]` dur 6.253s（省约 0.995s）；起播后 `playMs=6262`、`maxRms=0.1925`（有真实信号）。
   - 结论：Safari 冷文本首个可播时间 = 整段 edge_tts 合成完成 + 36ms 解码，未观察到除整句落盘策略（D12）之外的额外浏览器静音/卡顿；Safari 与 Chromium 客户端都要等整段下载/流结束才能 `decodeAudioData`，整句合成耗时（随文本长度/网络波动，本样本 1.65s）是主项。
5. **暂不做项（评估后记录）**
   - WebCodecs 边下边解码（仅 Chrome/Electron 可省约 0.15–0.25s，需自行拆 MP3 帧、Safari 不可用）、edge_tts WebSocket 连接预热/复用（收益 0.1–0.3s 但受服务端策略影响、需改库或自实现协议）：复杂度/风险高于收益，本节点不引入；保留后续按需评估。

**自动化测试**：
- 红测独立提交 `1963b21`（修正测试夹具后 amend，含 4 条 splitter、1 条 WS、1 条接线、2 条 node）；实现提交 `28b2301`。
- 非 live：`pytest app/tests -q -m "not live"` → **150 passed, 9 deselected**（8.27s）。
- live：`pytest app/tests -q -m "live"` → **9 passed**（30.80s）。
- node：`node --test app/tests/test_playback.js app/tests/test_reconnect.js app/tests/test_mouth_driver.js app/tests/test_p32_desktop.js app/tests/test_p33_plugin.js` → **41/41 pass**（播放引擎 11/11）。

**结论：P4.1.2 PASS**（红测 `1963b21` → 实现 `28b2301`；非 live 150 + live 9 绿、node 41/41；真实 Chromium 混合分句 9 段→4 段、句间 221/461/463ms、打断 30ms 排程淡出；真实 Safari 淡出 35ms 内 RMS 归零、冷文本 33 字 1686ms 可播；临时探针页与 9399 已清理）。新增 D14。

## P4.2 连续语音对话（方案 A）：VAD 自动断句 + 播报中开口打断（2027-01-01）

**范围**：方案 A「免按住连续对话」——麦克风旁新增「连续」开关，长驻麦克风 + WebAudio 能量 VAD 自动断句，WAV 走现有 `voice.start/chunk/end` 协议与本地 faster-whisper；播报/思考/识别中持续监听，用户开口即 `stop` 打断当前 run + 本地淡出静音并收录下一轮。**不含**方案 B 的全双工流式 ASR/LLM/TTS 引擎。

**实现**：
- 新增 `app/static/voice.js`（UMD 纯逻辑，无 DOM 依赖，Node 可 require）：
  - `frameRms`、`encodeWav(chunks, sampleRate)`（mono 16-bit PCM WAV，按 AudioContext 采样率编码）；
  - `createVad(opts)`：默认 `threshold=0.025`、`startMs=160`、`endSilenceMs=700`、`minSpeechMs=800`、`maxSegmentMs=15000`、`lowFactor=0.55`、`echoFactor=2.2`。连续超过起始门限 160ms 确认开口 → 静音累计 ≥700ms 且语音累计 ≥800ms 才 end 提交（不足则 discard 短噪声）；单段总时长 ≥15s 强制 end(maxlen) 并复位；回声模式（播报/思考/识别中）起始门限 ×2.2，开口后按正常门限累计；`reset()` 取消。
  - `createContinuousVoice(opts)`：空闲时维护 300ms pre-roll 帧环；开口时若 `isAssistantBusy()` 为真先回调 `onInterrupt` 再进入 speaking；有效结束编码 WAV 回调 `onUtterance(wav, meta)` 再 `onStateChange('listening')`；`cancel()` 丢弃当前录音且不回调提交。
- `app/static/index.html`：麦克风按钮右侧新增 `<button id="contBtn">连续</button>`，加载 `voice.js`（在 app.js 之前）；开启 `.on` 变绿、开口收录 `.hearing` 变橙。
- `app/static/app.js`：
  - `getUserMedia({audio:{channelCount:1, echoCancellation:true, noiseSuppression:true, autoGainControl:true}})` → 复用 `audioCtx`：`createMediaStreamSource` → `createScriptProcessor(2048,1,1)` → 零增益 `GainNode` → destination（不把麦克风回放出来）；`onaudioprocess` 拷贝当前帧交 `hpVoice.createContinuousVoice.pushFrame`；
  - 开启提示「连续对话已开启……建议戴耳机，外放可能被回声误打断」；`restoreConn`/`status` 支持 `连续对话中 · 请说…`、`听你说…`、`回复中…（可直接开口打断）`；
  - `onInterrupt`：`sendJson({type:'stop'})` + `hideApproval()` + `stopPlayback()`（GainNode 25ms 淡出 + 放弃未播）+ `finishCharBubble()` + 清 `voice.transcribing` + 状态「听你说…」；
  - `onUtterance`：`voice.start{mime:'audio/wav'}` + 64KB base64 分片 `voice.chunk` + `voice.end{mime:'audio/wav'}`，同时继续监听下一轮；
  - 审批等待（`pendingApproval`）时暂停送入 VAD 帧；关闭开关 / WS 断线 / 按住说话优先时 `disableContinuous()` 断开节点并 `track.stop()`；停止按钮丢弃当前半句但连续监听保持开启；`window.hpVoiceConfig` 可覆盖 `vad`/`prerollMs`。
- 服务端无需改动（`audio/wav` 已在 STT 后缀表内，WAV 最大 15s ≈1.4MB < `MAX_VOICE_BYTES=15MB`）；新增 WS 用例覆盖「先 stop 再发 audio/wav 语音起新 run」。

**自动化测试**（红测 `e526eaa` → 实现 `6238d21`）：
- 红测：`test_voice_vad.js`（缺失 voice.js 失败）、`test_voice_wiring.py` 3 条失败；`test_ws_voice.py` 新增用例服务端已支持通过（1 passed）。红测中把两处 maxlen 测试的帧数从会二次重启的 30 帧修正为 12 帧（amend）。
- 新增 `app/tests/test_voice_vad.js` 12 条：frameRms、encodeWav 头/采样、静音不触发、有效语音 700ms 静音断句、短噪声 discard、maxlen 兜底与复位、回声门限（0.03<0.04 播报期不触发；0.06 触发且开口后按正常门限累计）、reset、ContinuousVoice 静音无输出/自动断句组 WAV（含 preroll）、短噪声不提交+插话 interrupt（每次开口仅一次）+cancel 不补交、maxlen 兜底可续听、默认值。
- 新增 `app/tests/test_voice_wiring.py` 3 条：index 加载顺序与开关、采集/VAD/audio/wav/打断/麦克风释放接线、连续状态文案与断线关闭连续模式。
- `test_ws_voice.py` 新增 1 条：`chat → stop → voice.start(audio/wav)/chunk/end → transcript → 新 run`，旧帧无残留、`stop_calls=["run_1"]`、`stt_calls==[(wav,'audio/wav')]`。
- 结果：非 live **154 passed, 9 deselected**（8.17s）；live **9 passed**（36.02s）；Node 合并（voice_vad/playback/reconnect/mouth_driver/p32_desktop/p33_plugin）**53/53**（新增 12 条）。

**真实浏览器端到端验收**（`/tmp/p42_accept2.py` → `/tmp/p42_result.json`，截图 `/tmp/p42_shots/`，mini 截图 `/tmp/p42_mini.png`）：
- 环境：Chromium headless-shell（1280×860）+ 8790 真 app.js + 真实 Hermes Gateway + 真实本地 faster-whisper STT + 真实 edge_tts；无 JS 报错、legacyAudio=0。因 headless Chromium 的 `--use-file-for-fake-audio-capture` 输出静音（延续 P2.1 结论），用页面注入 `getUserMedia` 替代：WebAudio `BufferSource→MediaStreamDestination` 合成真实中文语音流（Tingting 合成样本：hello「你好呀，今天过得怎么样？」3.5s；barge「等一下，我想换个话题。」3.59s），仅替代麦克风硬件，采集/VAD/WAV/WS/STT/TTS 全走真实代码。
- **场景 1（连续开启 → 静默不误触发 → 自动说一轮）**：
  - 初始 `contBtn` 可用；点击后 `class="btn ghost cont-btn on"`、`aria-pressed=true`、`connHint="连续对话中 · 请说…"`，系统提示含「建议戴耳机」；`getUserMedia` 约束含 `channelCount:1, echoCancellation:true, noiseSuppression:true, autoGainControl:true`；采样 ScriptProcessor 2048。
  - 开启后静置 **1.5s**：`voice.start` 计数 **0**，无消息发出，连接保持连续待机。
  - 注入 hello：40 个语音帧 / WAV 约 2.9s，`frames: n=439, maxRms=0.1914, speechFrames=40`，首次有声 916.9ms / 首次高能 2914.4ms；自动提交 `voice.start(audio/wav)` + **5 个 `voice.chunk`**（base64 371,440 字符 ≈ WAV 272KB / 2.90s）+ `voice.end(audio/wav)`（发送时刻 5937.1→5940.0ms，同步批量）。
  - 转写：`voice.end` 后 **860.3ms** 收到 `transcript "你好呀,今天过得怎么样?"`；自动起 run，`assistant.done` 于 16161.9ms「你好呀，主人～我今天一直等着你来聊，挺开心的。你这边过得怎么样？」；**3 个 `tts.segment`**、3 个 TTS `BufferSource`（另有 1 个假麦克风源）全部 `ended`，0 JS 报错；最终 `connHint="连续对话中 · 请说…"`、头像与气泡正常。
  - 点「连续」关闭：`on` 移除、`aria-pressed=false`、`connHint="已连接 · Hermes"`、`trackStops=1`（麦克风轨道已释放）。
- **场景 2（播报中回声门限 + 开口插话）**：
  - 再次开启连续，键入长回复提示「请用五句话说说你今天最想和我分享的一件小事，每句话短一点。」；真实回复 5 句（…；`assistant.done` 于 29784ms）；首个 TTS 源 28434.7ms 开始播放。
  - **安静回声**：播放中注入同一句 barge 语音但 `gain=0.18`（帧 RMS 峰值 ≈0.033 < 回声门限 0.055，部分帧高于基础门限 0.025）；持续 **1.3s** 后 `stop` 发送数 **0**、`voice.start` 仍为 1、旧 TTS 源继续播放、无新消息 → 回声门限有效，不误打断。
  - **大声插话**：随后注入 `gain=1.0` 的 barge 语音（真实 RMS ≈0.16），**391.8ms 后**（30417.8ms）发出 `stop`；旧 TTS 源（28434.7ms 起播）被 `stop()`：`stopWhen - ctxNow = 0.030s`（25ms 淡出 + 5ms 余量），实际 `ended` 30452.4ms（停止调用后 **34.6ms**）；GainNode 记录线性淡出到 0.0001；此时 `connHint="听你说…"`、`contBtn` class 含 `on hearing`、旧 run 被服务端停止，无旧段继续播放。
  - 插话说完自动提交第二段 `audio/wav`：33391.6ms `voice.start`，34191.3ms 收到 `transcript "我想换个话题"`（STT 约 800ms；真实识别省掉了前导「等一下，」，语义保留）；自动起新 run，37891.7ms `assistant.done "好呀，主人想聊什么？"`，新 TTS 源 37213.6→38956.7ms 播完；最终 `connHint="连续对话中 · 请说…"`、`contBtn` 回到 `on` 非 hearing、0 JS 报错。**证明边说边打断 → 自动接下一轮闭环成立**。
- **场景 3（连续模式手动停止）**：
  - 键入「再用三句话简短说说你现在的心情，每句都短一点。」，TTS 源 43642.7ms 起播后点「停止」：43902.2ms 发出 `stop`，该源 43902.4ms `stop` 排程 0.030s、43931.6ms `ended`（约 29ms 后）；GainNode ramp 到 0.0001；`connHint` 回到「连续对话中 · 请说…」，`contBtn` 仍 `on`（连续监听保持）。
  - 最后点关闭：`trackStops=2`（两次开启/关闭各释放一次），`connHint="已连接 · Hermes"`，0 JS 报错。
- 视觉检查：`/tmp/p42_shots/01_cont_on.png`（连续按钮绿色 + 提示）、`04_tts_playing.png`、`05_barge_stop.png`（开口瞬间按钮橙色 hearing +「听你说…」）、`07_manual_stop_idle.png`；mini `?mini=1` 380×760 截图 `/tmp/p42_mini.png` 输入行 5 控件（输入框 + 麦克风 + 连续 + 发送 + 停止）无溢出。

**结论：P4.2（方案 A）PASS**（红测 `e526eaa` → 实现 `6238d21`；非 live 154 + live 9 绿、Node 53/53；真实 Chromium 假麦克风注入 + 真实 STT/TTS：静默 0 误触发、自动 WAV 提交 STT 0.86s、回声门限安静 1.3s 0 误打断、大声开口 392ms 打断并淡出 30ms、自动转写接新回复、手动停止回连续待机、关闭释放麦克风、0 JS 报错）。新增 D15。

## P4.3 连续对话可靠性与真实场景优化（2027-01-01）

**背景/排查**：用户反馈「没有任何回复」。排查发现 8790 当时仍跑旧 server 代码（PID 81018），`/tmp/hermes-person-run.log` 只有静态请求和 `/api/tts/stream` 请求，无任何前端/语音诊断日志；Hermes `gateway.log`/`agent.log` 显示 `hermes-person-web` 会话在 02:11:16–02:15:27 收到多条背景影视对白式转写（如「建入五军都督府成为一名版…」「一压得住吗 孙儿知道皇爷爷所行…」），Hermes 均回复并合成 TTS；Safari 页面处于连续模式开启状态（文案「连续对话中 · 请说…」）。代码审计另发现：`minSpeechMs=800` 会把「你好」等短句静默丢弃且前端无提示；`isAssistantActive()` 把思考/识别期也算忙，导致无播放时 VAD 起始门限仍 ×2.2；`run.error`/空 `transcript` 依赖随后的 `status idle` 恢复；无 STT 超时看门狗；服务端 logger INFO 默认不输出。**环境背景音（电视/旁人说话）会被连续模式当作语音提交，是当前方案 A 的开放限制，本节点未做声纹/唤醒词过滤。**

**实现**：
- `app/static/voice.js`：`VAD_DEFAULTS.minSpeechMs` 800→**400**（覆盖「你好」等约 0.5s 短句）；`DEFAULTS = { vad, prerollMs:300, echoTailMs:400 }`；`createContinuousVoice` 新增 `isEchoActive`（仅控制起始门限是否按回声抬高，缺省回退 `isAssistantBusy`）与 `echoTailMs`（播放停止后 `echoHoldMs` 保持 400ms 再恢复基础门限）；`isAssistantBusy` 仍只决定开口是否触发 `onInterrupt`（思考期轻声插话也能打断）；`utter.peakRms` 记录峰值，`too_short` 丢弃的 `onStateChange('listening')` 带 `reason / discarded:true / durationMs / peakRms`。
- `app/static/app.js`：`isPlaybackEchoActive()` 只认真实播放/队列/引擎非空闲（`playCount/currentAudio/audioQueue/playbackEngine.isIdle()`），与 `isAssistantActive()` 解耦；把 `isEchoActive`、`echoTailMs` 传入引擎；`onContinuousState` 对 `too_short && peakRms>=0.04` 显示 1.6s「刚才太短了，请再说一次」，否则 `restoreConn()`；新增 `sttTimeoutMs()`（读 `window.hpVoiceConfig.sttTimeoutMs`，>=1000 生效，否则默认 20000）、`armSttWatchdog/clearSttWatchdog`：提交后超时清 `voice.transcribing`、设 `setVoiceUI('idle')`、`addSys('识别超时了，请再说一次')`、`restoreConn()`；`sendContinuousUtterance` 校验 `voice.start`/`voice.chunk` 发送/`voice.end` 成功，任一失败提示「这段语音没发完整，请再说一次」并恢复；`sendJson` 加 try/catch；`run.error`/`transcript`（含空文本）/`submitChat`/`stopBtn`/`onSocketClosed` 清理看门狗并恢复状态；`setContLevel(rms)` 每 80ms 将按钮底部 `--contLvl` 设为 `clamp(rms/0.15,0,1)`；`document.title` 连续监听时前缀 `[连续] `、开口时 `[听你说] `、关闭恢复。
- `app/static/index.html`：`.cont-btn` 内新增 `<span class="cont-meter">`，底部 3px 电平条 `transform:scaleX(var(--contLvl,0))`（transition .08s）。
- `app/server.py`：新增 `_configure_diag_logging()`——仅 `HERMES_PERSON_DIAG` 为 `1/true/yes/on` 时给 `hermes_person.server` logger 挂带 `_hp_diag` 标记的 StreamHandler（格式 `[hermes-person] %(asctime)s %(levelname)s %(message)s`，`%H:%M:%S`），`setLevel(INFO)`、`propagate=False`；记录 `ws chat len=%d`、`ws stop`、`ws playback.done run_id=%s`、`ws voice.start mime=%s`、`voice.end mime=%s bytes=%d`（无数据 warning `voice.end 无录音数据`）、`STT ok %.0fms chars=%d`、过期结果 `STT 结果已过期（gen →），丢弃`、`STT 失败 %.0fms`。
- `app/run.sh`：启动前 `export HERMES_PERSON_DIAG="${HERMES_PERSON_DIAG:-1}"`（默认开启诊断日志，可设 0 关闭）。

**自动化测试**（红测 `41debf0` → 实现 `1a9afa8`）：
- `test_voice_vad.js`：默认值断言改为 `minSpeechMs 400`、`echoTailMs 400`，新增 4 条——默认参数约 500ms 短句可提交；discard 回调带 `durationMs/peakRms`；思考期 `isAssistantBusy=true, isEchoActive=false` 时低能量 0.03 可触发 start+interrupt；`echoTailMs=300` 回声尾内 0.03 不触发、尾后恢复。结果 **16/16**。
- `test_voice_wiring.py` 新增 2 条：电平/标题/看门狗接线（`cont-meter`/`--contLvl`、`setContLevel`、`baseTitle`/`[连续]`/`[听你说]`、`sttTimeoutMs`/`armSttWatchdog`/`clearSttWatchdog`、文案「识别超时了，请再说一次」、`run.error`/`transcript` 恢复、`sendContinuousUtterance` 校验）；短句反馈与回声尾/`sendJson` try-catch 接线（`too_short`/「刚才太短了」/`peakRms`、`isPlaybackEchoActive`/`isEchoActive`/`echoTailMs`）。结果 **5 passed**。
- `test_ws_voice.py` 新增 `test_ws_voice_diag_logs_cover_end_stt_playback`：caplog 捕获 `hermes_person.server` INFO，断言 `voice.start mime=audio/wav`、`voice.end mime=audio/wav bytes=5`、`STT ok` 且 `chars=4`、`playback.done`。
- 结果：非 live **157 passed, 9 deselected**（8.25s）；live **9 passed**（37.09s）；Node 6 文件合并 **57/57**（voice_vad 16/16、playback 11/11、reconnect 7/7、mouth_driver 8/8、p32 8/8、p33 7/7）。

**服务重启与真实浏览器端到端验收**（`/tmp/p43_accept.py` → `/tmp/p43_result.json`，截图 `/tmp/p43_shots/`）：
- 旧 8790 进程（PID 81018）`kill` 后未在等待窗口内退出，改用 `kill -9` 后重启（新 PID 93965），`/tmp/hermes-person-run.log` 启动即出现 `[hermes-person] 02:21:01 INFO STT warm-up done in 2452ms`。
- 环境同 P4.2：Chromium headless-shell 1280×860 + 8790 新 server/前端 + 真实 Hermes Gateway + 真实本地 faster-whisper + 真实 edge_tts；假麦克风注入（WebAudio `BufferSource→MediaStreamDestination`）：`hi` 为 `say -v Tingting "你好"` 转 48k mono wav（总 0.726s，有效语音约 0.52s），`tiny` 为前 0.28s 截断样本，`barge` 沿用 P4.2「等一下，我想换个话题。」；仅替代麦克风硬件，采集/VAD/WAV/WS/STT/TTS 全走真实代码。0 JS 报错。
- **S1 短句可提交 + 电平/标题**：连接后标题 `白裙少女 · Hermes 陪伴端`；点「连续」→ `connHint="连续对话中 · 请说…"`、标题 `[连续] 白裙少女 · Hermes 陪伴端`；静置 **1.0s** `voice.start` 计数 **0**。注入 hi：页面 16ms 采样记录标题序列 `[连续] → [听你说] → [连续]`，`--contLvl` 峰值 **1.0**；自动提交 `voice.start(audio/wav)` + 2 个 `voice.chunk`（87,384 + 71,056 base64 字符）+ `voice.end`，服务端 WAV **118,828 字节**；真实转写「**你好**」（服务端日志 `STT ok 1139ms chars=2`）；回复「你好呀，主人～我在这儿，想聊点什么吗？」2 个 `tts.segment`、3 个播放源（含假麦克风源）全部 `ended`、1 次 `playback.done`，最终回「连续对话中 · 请说…」。
- **S2 太短提示**：注入 0.28s `tiny`，`connHint` 显示「**刚才太短了，请再说一次**」约 1.6s 后回到「连续对话中 · 请说…」，期间无 `voice.start/voice.end`、无新消息，标题保持 `[连续]`。
- **S3 识别超时看门狗与恢复**：设 `window.hpVoiceConfig={sttTimeoutMs:1000}` 并让 WS 包装层吞掉一次 `voice.end`（`dropped=1`）→ 约 1s 后系统消息出现「**识别超时了，请再说一次**」，`connHint` 回到「连续对话中 · 请说…」、标题 `[连续]`、`voice.transcribing` 清除，无卡死「识别中…」；恢复配置后再说 hi：服务端日志 `voice.end bytes=118828`、`STT ok 845ms chars=2`，回复「你好，主人～有什么想聊的吗？」1 段播完并 `playback.done`，0 JS 报错。
- **S4 回归（回声门限 + 大声插话）**：键入长回复提示「请用五句话说说你今天最想和我分享的一件小事，每句话短一点。」，播放中注入 `gain=0.18` 安静回声 1.25s → `stop` 0 次、`voice.start` 0 次、TTS 源继续播放；随后 `gain=1.0` 大声插话 → 发出 `stop`（`bargeConn="听你说…"`），自动转写「等一下 我想换个话题」并起新回复「好的，想聊什么？」，旧长回复 + 新回复共 2 个 `assistant.done`、7 个 `tts.segment`、4 个源其中 1 个被 `stopped`，末态回连续待机。
- **关闭开关**：`connHint="已连接 · Hermes"`、标题恢复无前缀、`contBtn` 移除 `on`、`--contLvl="0"`、0 JS 报错。
- **诊断日志实拍**（`/tmp/hermes-person-run.log`，新 server）：`02:22:00 INFO ws voice.start mime=audio/wav`、`voice.end mime=audio/wav bytes=118828`、`02:22:01 INFO STT ok 1139ms chars=2`、`02:22:09 INFO ws playback.done run_id=run_c431…`；插话场景 `02:22:31 INFO ws stop`、`voice.end bytes=286764`、`STT ok 639ms chars=10`、`playback.done run_id=run_9902…`。

**结论：P4.3 PASS**（红测 `41debf0` → 实现 `1a9afa8`；非 live 157 + live 9 绿、Node 57/57；真实 Chromium：约 0.52s「你好」可自动提交并经真实 STT 1.14s 回复、电平峰值 1.0、标题 `[连续]/[听你说]` 切换、0.28s 短句提示、吞 `voice.end` 1s 看门狗提示并恢复、安静回声 0 误打断、大声插话仍打断并接新回复、0 JS 报错；诊断日志实拍落地）。新增 D16。


## P4.4 语音首声提速：edge_tts 首块前快速重试 + 残尾静默提前切分（2027-01-01）

**背景/取证**：用户反馈「语音反应又特别慢了，字都出来好一会了才有声音」。查 `/tmp/hermes-person-run.log`（备份 `/tmp/hermes-person-run.log.pre-p44`）与 `~/.hermes/logs/agent.log`：
- 14:21:05 一轮连续语音：`response ready` 14:21:09.160（模型 TTFB 约 3.7s，整段文本一次性输出）→ 文字立即显示；我们的 `_RunTTS` 对首句「您好！」流式调用 edge_tts 报 `NoAudioReceived` → 降级 `command` 模板（新起 Python 进程跑 `tts_cute_voice.sh` 再调一次 edge_tts CLI）→ 缓存「您好！」mtime 14:21:14（1.344s / 8064B），首次出声约 **14:21:14.2，文字→首声约 5.1s**。第二轮同样回复仅约 0.7s；edge_tts 直连压测（单句首块 0.92–1.10s、4 并发 1.04–2.06s、8 并发×3 轮 24/24 成功）说明 `NoAudioReceived` 是偶发，但一旦命中，现有 CLI 降级代价很高。
- 两个结构性拖尾：① Hermes gateway `~/.hermes/config.yaml` 的 `voice.auto_tts: true` 在每轮 API 回复后仍做一遍重复语音合成（日志 `tools.tts_tool: Generating speech with command TTS provider 'cute'...`，每轮 2–3.5s，产物因 `send_voice fallback: native audio send unavailable` 被丢弃），与我们的 TTS 争用 edge_tts，并把 SSE `run.completed` 拖后约 2.0–3.2s（SSE 直探：`message.delta` +3.78s，`run.completed` +5.84s）；② 我们的 `_RunTTS` 只在 `run.completed` 才 `flush()` 无终止符残尾（如「~」结尾），于是最后一句要等 gateway 自动语音跑完才开始合成。API 发 `/voice off` 不被当命令处理（只得到文字回复），gateway 进程 PID 30274 未重启、本轮未改其配置。

**实现**（`app/tts.py`、`app/server.py`）：
- `EDGE_FIRST_CHUNK_TIMEOUT_S = 3.0`、`EDGE_RETRY_ATTEMPTS = 2`；新增 `_iter_edge_audio_retry()` 包装模块级 `_iter_edge_audio`（保持可 monkeypatch）：单次尝试仅在「尚未产出任何音频块」前套 `asyncio.timeout(3.0)`；首块前失败（`NoAudioReceived`/网络错误/首块超时）进程内立即重试一次（间隔 0.02s），两次都失败才抛最后一次异常交给 `_run_stream_job` 原有 command 模板降级；已产出音频块后失败不重试（避免重复音频）；`aclose()` 收尾、`CancelledError` 原样上抛。
- `TAIL_IDLE_S = 0.9`；`IncrementalSplitter` 新增 `tail_idle_s` 参数：`idle_remaining()` 同时考虑软停顿 idle（前缀 ≥ `min_len` 且 `idle_s` 到点）与尾句静默窗口（缓冲非空白且 `last_delta + tail_idle_s` 到点）取最早；`tick()` 到点且软停顿候选满足时仍优先走原软停顿切分（保留整句语调），否则 `flush()` 整段残尾提前合成。`_RunTTS.TAIL_IDLE_S` 透传，`flush()` 仍在 `run.completed` 兜底。

**自动化测试**（红测 `fc4aef2` → 实现 `7618aa6`）：
- `test_tts_stream.py`：改既有降级用例断言 edge 先被调 2 次再降级；新增 `test_start_stream_retries_edge_once_before_command_fallback`（首次 `RuntimeError("NoAudioReceived")` → 第二次成功，command 0 次，缓存字节正确）、`test_start_stream_retries_edge_after_first_chunk_timeout`（`EDGE_FIRST_CHUNK_TIMEOUT_S=0.05`、首次卡 5s → 0.05s 触发重试，总耗时 <1s，command 0 次）。
- `test_tts.py`：5 个既有 idle 测试显式 `tail_idle_s=10**9` 保留原意；新增 3 条——无软停顿残尾「心情自然美美的~」静默 0.9s 切出且 `flush()` 空；新 delta 重置静默计时；软停顿 idle（0.8s）仍先于尾句窗口（0.9s）按软停顿切分。
- 结果：非 live **162 passed, 9 deselected**（7.68s）；live **9 passed**（32.79s）；Node 6 文件 **57/57**（0 fail）。

**隔离实例真机时序实测**（8791 `/tmp/hp_latency_srv.py`，会话 `hp-latency-test-0101`，真实 Hermes Gateway + 真实 edge_tts + 真实 8790 同代码；探针 `/tmp/hp_latency_probe.py`，同轮测 Safari/Chrome UA `/api/tts/stream`）：
- 轮 A「请用一句简短的话回复我，句尾带上波浪号~」：首 delta +2.77s「既然关了语音，那我就用文字和你聊，哈~」→ seq0「既然关了语音，」+4.00s（**文字→首段 1.23s**）→ `assistant.done` +4.69s → seq1「那我就用文字和你聊，哈~」+5.14s；Safari 首段 req +4.00s / hdr +4.25s。
- 轮 B「再简短说一句，也带波浪号~」：首 delta +3.31s「好啦~」→ seq0 +5.22s（**文字→首段 1.91s**，含 0.9s 静默窗口 + 短句合成约 1.0s）→ `assistant.done` +5.27s；seq0 早于 `run.completed` 0.05s 发出，证明无软停顿残尾不再等 gateway（旧逻辑只能等 done 后才开始合成）。
- 轮 C「现在几点了？用一句很短的话回答，句尾带波浪号~」（带工具调用）：首 delta +4.23s「现在14点30分呢~」→ seq0 +6.27s（文字→首段 2.04s）→ `assistant.done` +7.40s，seq0 比 done 早 1.13s（旧路径要等 done 才开始合成，会再晚约 1.0–1.2s）。
- **retry 端到端模拟**（`/tmp/hp_retry_srv.py`：monkeypatch 每个文本首次 `_iter_edge_audio` 立刻抛 `NoAudioReceived`，第二次走真实 edge_tts；日志出现两条 `edge_tts 流式第 1/2 次失败（RuntimeError: NoAudioReceived: No audio was received.），立即重试`）：首 delta +2.98s「你今日状态好好，特别会聊天呢~」→ seq0 +4.26s（**文字→首段 1.28s**，含首次失败重试）、Safari 首音频 +4.55s → `assistant.done` +4.92s → 残尾 seq1「特别会聊天呢~」+5.01s；对照旧 CLI 降级路径（14:21 现场约 4.7s）单次瞬时失败不再拖出秒级空窗。说明：该模拟只替代首次失败注入，其余网关/edge_tts/流式接口/前端拉流全为真实链路。

**服务重启**：旧 8790（PID 93965）`kill` 后未退出、新进程绑定失败（`Errno 48`），`kill -9` 后重启成功（新 PID 43181，`/tmp/hermes-person-run.log`：`Uvicorn running on http://127.0.0.1:8790`、Safari 旧页面自动重连 `WebSocket /ws accepted`、`STT warm-up done in 996ms`）。8791 隔离实例已清理。

**结论：P4.4 PASS**（红测 `fc4aef2` → 实现 `7618aa6`；非 live 162 + live 9 绿、Node 57/57；隔离真机实测文字→首段 1.23–1.28s、残尾在 `run.completed` 前发出、模拟首块前 `NoAudioReceived` 时 1.28s 恢复首声）。**仍未动 gateway 的重复 auto-TTS**（`voice.auto_tts: true` 每轮 2–3.5s 且拖后 `run.completed`）；如后续授权把 `gateway_voice_mode.json` 增加 `api_server:hermes-person-web: off` 并重启 gateway，可再省掉每轮重复合成与 edge_tts 争用。新增 D17。

## P4.5 语音首声再提速：Edge TTS 长连接池预热/复用（2027-01-01）

**背景/取证**：用户问「还能不能再快一些」。P4.4 后隔离真机文字→首段约 1.23–1.28s，其中首块前重试兜底和残尾切分已去掉秒级空窗，但每次流式合成仍要重新建立 Edge WebSocket 连接。读 `edge_tts 7.3.1` 的 `Communicate.__stream`：每次合成新建 `aiohttp.ClientSession` + WebSocket 握手，发送 `speech.config` 与 SSML，收到 `turn.end` 就关闭。探针 `/tmp/edge_ws_reuse.py` 实测：单次握手到连接建立约 **0.830s**；同一 WS 依次发送 5 个 SSML（每轮新 `connect_id`/`date_to_string`）全部成功，热连接每轮首块音频约 **0.20–0.34s**、`turn.end` 约 0.21–0.34s，产出的字节数与 `edge_tts` 库输出一致（如「既然关了语音，」12096B、「那我就用文字和你聊天，哈~」18144B）。`/tmp/edge_ws_idle.py` 验证连接空闲 10s/30s/60s 后仍可用（先音频 0.4–0.5s、`turn.end` 0.4–0.5s）；初版手写 `speech.config` JSON 花括号错误被服务端 close 1007，改成与 `Communicate` 完全一致的 config 字符串后正常。说明收益来自省掉每轮约 0.8s 握手，多轮复用协议可行。

**实现**（`app/tts.py`、`app/server.py`）：
- `app/tts.py`：原 `_iter_edge_audio`（`edge_tts.Communicate`）重命名为 `_iter_edge_library_audio`，`_synth_edge` 保持走库路径（兼容既有测试 monkeypatch 与单句缓存路径）；新增常量 `EDGE_POOL_IDLE_TARGET=2`、`EDGE_POOL_MAX_WARMING=2`、`EDGE_POOL_CONNECT_COOLDOWN_S=2.0`、`EDGE_POOL_STALE_S=45.0`、`EDGE_POOL_CONNECT_TIMEOUT_S=10`、`EDGE_POOL_RECV_TIMEOUT_S=30`、`EDGE_POOL_MAX_TEXT_BYTES=4000`。
- `_edge_proto()`（`lru_cache`）加载 `edge_tts.communicate` 助手与常量/DRM/ssl 上下文；`_edge_config_message()` 生成与 `Communicate` 相同的 `speech.config`；`_EdgeConn` 封装 session+ws，`synthesize(text)` 每轮发 SSML（`mkssml(TTSConfig(voice,...SentenceBoundary), escape(remove_incompatible_characters(text)))`），忽略 `response/turn.start/audio.metadata`，`turn.end` 必须有音频否则抛 `RuntimeError("NoAudioReceived: No audio was received.")`；二进制帧按前 2 字节头长度解析，只产出 `Path=audio` 的非空音频；异常/提前关闭/`GeneratorExit` 时置 `_broken=True`。
- `_connect_edge_conn(voice)` 建 `aiohttp.ClientSession(trust_env=True, timeout=...)` 并 `ws_connect(WSS_URL&ConnectionId&Sec-MS-GEC..., compress=15, headers=DRM.headers_with_muid(WSS_HEADERS), ssl=ssl_ctx)`，连接后发 config；失败关闭 session。`_EdgePool` 维护 idle deque + warming 计数 + 后台任务集：`warm(stale_after_s=None)` 淘汰过期空闲连接并补足；`acquire` 取可用 idle 否则新建；`release` 归还，`discard` 关闭并补；`aclose` 取消后台任务并关闭 idle。
- `_EDGE_POOLS`（按 event loop 的 WeakKeyDictionary）→ voice 映射；`warm_edge_pool(voice=None)` 受 `HERMES_PERSON_TTS_WARMUP`（默认开，`0/false/no/off` 关）控制；`close_edge_pools()` 清当前 loop 全部池。`_iter_edge_audio(text, voice)`：文本 ≤4000 字节优先走池；池在产出首块前失败则 warning 并回退 `_iter_edge_library_audio`，已产出音频后再失败直接抛出（不重复音频）；超长文本走库。
- `app/server.py`：lifespan 启动时异步 `warm_edge_pool()`（不阻塞），finally `await close_edge_pools()`；`ChatSession.submit_chat` 与 `on_voice_start` 开头 `warm_edge_pool(self.settings.tts_voice)`——模型思考/录音识别期间提前握好连接。`app/tests/conftest.py` autouse 设置 `HERMES_PERSON_TTS_WARMUP=0`，避免单测 TestClient lifespan 真连微软。

**自动化测试**（红测 `08b0d3a` → 实现 `bcb6a28`；另补 live 收尾清理）：
- 新增 `app/tests/test_tts_pool.py` 15 条：池 warm/复用并归还、坏连接 acquire 丢弃、成功 release / 中途失败 discard、生成器提前 aclose 丢弃、stale 替换、`_iter_edge_audio` 池优先/池失败回退库/池产出后失败不回退/超长文本走库、`_EdgeConn` 假 WS 协议解析与 XML 转义、`turn.end` 无音频报 `NoAudioReceived` 并置 broken、提前放弃置 broken、lifespan 后台预热不阻塞及禁用跳过、`on_voice_start`/`submit_chat` 触发 warm；单测不联网。
- `app/tests/test_tts_stream.py` 的 live 用例收尾调用 `tts_mod.close_edge_pools()`，避免 `asyncio.run` 关闭 loop 后留下空闲池连接报 `Unclosed client session / Event loop is closed`。
- 结果：`test_tts_pool.py` 15 passed（0.23s）；全量非 live **177 passed, 9 deselected**（7.66s）；live **9 passed**（31.01s）；Node 6 文件 **57/57**（0 fail）。live 单条冷启动 `test_live_stream_first_chunk_before_complete` 实测 first_chunk 1138ms / total 1399ms（单次冷握手，不反映服务端预热池）。

**真机时延验证**：
- 池基准（`/tmp/p45_pool_bench.py`，真实 Edge）：`warm_edge_pool` 调度 2 条，**833ms 就绪**（idle=2）；顺序三句 `first=220ms/total=300ms`、`235/320ms`、`199/275ms`；并发两路 `first=200ms/242ms`、total 281/339ms。重跑前一次实测 `warm ready 821ms`、顺序首块 309/592/396ms。
- 隔离实例（8791 `/tmp/hp_latency_srv.py`，真实 Hermes Gateway + 真实 edge_tts，探针 `/tmp/hp_latency_probe.py` 同轮测 Safari/Chrome UA）：
  - 轮1「用一句很短的话说说现在的心情，句尾带波浪号~」：首 delta +7.42s「心情美美的，刚被夸了一遍~」→ `tts.segment seq0`「心情美美的，」+7.84s（**文字→首段 0.42s**，旧 P4.4 约 1.23s）→ seq1「刚被夸了一遍~」+8.77s → `assistant.done` +9.39s；Safari req +7.84s / hdr +7.94s / first +7.94s / end +7.94s，Chrome req +7.88s / hdr +7.89s / first +7.89s / end +7.93s，bytes 12240；服务端日志无「长连接池失败」warning。
  - 轮2「再说一句很短的，告诉我今晚吃什么好，句尾带波浪号~」：首 delta +2.38s「今晚就来一份热腾腾的炒面加个蛋吧~」（整段无逗号/句号，走 0.9s 尾句静默）→ seq0 +4.05s（**文字→首段 1.67s**）→ done +4.41s；Safari req +4.05s / hdr +4.12s / end +4.12s。说明热池把合成压到约 0.3–0.5s，但无标点整句回复仍由 `TAIL_IDLE_S=0.9s` 主导。
- 生产 8790 已重启为 P4.5（新 PID 47554，旧进程 43181 `kill -9`；日志 `/tmp/hermes-person-run.log`，旧日志备份 `/tmp/hermes-person-run.log.pre-p45`）：启动后 `STT warm-up done in 1031ms`、Safari 旧页面自动 WS 重连；`lsof -p 47554 -a -iTCP` 可见 2 条到 Edge `150.171.27.10:443` 的 ESTABLISHED 预热连接。8791 隔离实例已清理。

**结论：P4.5 PASS**（红测 `08b0d3a` → 实现 `bcb6a28` + 测试收尾清理；非 live 177 + live 9 绿、Node 57/57；热池首块 0.20–0.24s，隔离真机有逗号回复文字→首段 0.42s，生产 8790 已有 2 条预热长连接）。**剩余空间**：① 无标点/单句短回复首声仍等 0.9s 残尾静默（约 1.1–1.7s），可评估把 `~`/`～` 视为句末或缩短尾窗（需先定义不打断正常流式语调的规则）；② Hermes gateway `voice.auto_tts: true` 每轮重复合成 2–3.5s 仍存在，关闭需改 `~/.hermes/gateway_voice_mode.json` 并重启 gateway，待用户决定。新增 D18。

## P4.6 短句首声再提速：语气波浪号即时句末切分（2027-01-01）

**背景/取证**：P4.5 后仍有单句无标点短回复被 `TAIL_IDLE_S=0.9s` 残尾静默窗主导——隔离真机「今晚就来一份热腾腾的炒面加个蛋吧~」文字→首段 1.67s。用户说「继续」；cute 人设大量句尾带 `~`/`～`（「好呀~」「美美的～」），若把句尾语气波浪号视同终止符，可立即切句交给热连接池合成，同时必须避开 `10~20`、`3～5`、`a~b` 这类范围写法。

**实现**（`app/tts.py`）：新增 `TONE_END = "~～"`、`_is_tone_cut(text, i)`（仅当波浪号前一字符不是 ASCII 数字/字母时成立）、`_is_sentence_end_at()`；`_cut_index()` 把语气波浪号与 `SENTENCE_END` 同等处理并连同紧随的终止符/波浪号/收尾引号一起切出。`SentenceStream` 与 `IncrementalSplitter` 共用 `_cut_index`，因此流式首段/尾段立即切出，不再等 0.9s 残尾窗口；无终止符、无波浪号的残尾仍走 P4.4 静默窗兜底。

**自动化测试**（红测 `0f9c089` → 实现 `4e76975`）：
- `test_tts.py` 更新两条 P4.4 尾窗用例改用无波浪号文本（继续覆盖 0.9s 静默兜底）；新增 3 条：句尾 `~` 立即出段且 `idle_remaining()` 为空；中段/整句 `split_sentences("好呀~我马上来。") == ["好呀~", "我马上来。"]`、全角 `～` 同样生效；范围保护 `10~20` / `3～5` / `a~b` 不切。
- 结果：`test_tts.py` 42 passed（2.99s）；全量非 live **182 passed, 9 deselected**（7.71s）；live **9 passed**（34.68s）；Node 6 文件 **62/62**。

**隔离真机实测**（`/tmp/hp_latency_srv.py` 8791 运行 P4.6+P4.7，真实 Hermes Gateway + 真实 edge_tts + 热连接池，探针 `/tmp/hp_latency_probe.py`）：
- 「再说一句很短的，告诉我今晚吃什么好，句尾带波浪号~」：首 delta +3.24s「那就简简单单吃个面馆，热乎乎的还饱呢~」→ seq0「那就简简单单吃个面馆，」+3.61s（**文字→首段 0.37s**）→ seq1「热乎乎的还饱呢~」+3.65s（**文字→尾段 0.41s**，旧版无标点残尾要等 0.9s 静默 + 合成，约 1.67s）→ `assistant.done` +6.82s；Safari req +3.61s / hdr +3.66s，Chrome hdr +3.65s；两段均一次解码 `end` 几乎同刻完成。
- 「请只回复三个字加波浪号：好呀~，不要其他内容」：首 delta +2.27s「好呀~」→ seq0 +2.64s（**文字→首段 0.37s**）→ `assistant.done` +4.33s；Safari hdr +2.70s / first +2.70s，Chrome first +2.69s（文字→首音频约 **0.43s**）。对比旧 0.9s 尾窗（文字→首段约 1.1–1.67s）明显缩短。模型 TTFB（2.27–3.24s）与 gateway `auto_tts` 重复合成（仍未改）仍在 TTS 之外。

**结论：P4.6 PASS**（红测 `0f9c089` → 实现 `4e76975`；非 live 182 + live 9、Node 62/62；隔离真机单句「好呀~」与两段带逗号回复均在文字出现后 0.37–0.41s 出首段/尾段，范围写法不误切）。新增 D19。


## P4.7 WebSocket 常驻心跳 + 判死即时重连（2027-01-01）

**背景/目标**：用户要求「这个项目打开的时候，就一直连着 WebSocket，并且做心跳检测，出了问题自动重连，这样不管是发消息、发语音还是实时聊，都能最快回复」。原有 P2.4 只有 `onclose` 后 0.5/1/2/5s 退避重连 + `hello.ok` 后 `resume` 续传，没有应用层心跳：半开连接（Wi-Fi 切换/休眠/代理静默断流）可能长时间不触发 `onclose`，消息发不出去才知道断；页面唤醒/网络恢复也不会立即探活或跳过退避。

**实现**：
- `app/static/reconnect.js`：`NON_RUN_TYPES` 加入 `'pong'`（心跳回包不占 run 续传 seq）；新增 `HEARTBEAT_DEFAULTS = { intervalMs: 15000, timeoutMs: 5000 }` 与 `createHeartbeat(opts)`（可注入 now/setInterval/setTimeout 便于单测）：`start()` 立即 ping 一次并按 interval 定时 ping；每次 ping 启动 timeout，期间收到任意服务端消息（`onSeen()`，含 pong）清除超时；`timeout` 到且期间无任何消息 → `onDead('pong_timeout')`；`sendPing` 返回 `false`/抛错 → 立即 `onDead('send_failed')`；`probe()` 立即重发 ping 并重置超时；`stop()` 清定时器；`onDead` 只触发一次。
- `app/server.py`：`ChatSession.handle` 增加 `ping` → `{"type": "pong", "id": ...}`，`record=False`（不进 run 缓冲、不占 seq、不写日志）。
- `app/static/app.js`：配置 `window.hpWsConfig = { heartbeatMs, pongTimeoutMs }`（缺省 15000/5000）；`onopen` 发 `hello` 后 `heartbeat.start()`；`onmessage` 先 `heartbeat.onSeen()`，`case 'pong': break`；`onclose` 先 `heartbeat.stop()` 再走既有退避重连（保留 `pendingResume` 续传/`playback.done` 补发）；`onHeartbeatDead` 先把 `ws=null` 并摘掉旧 socket 所有 handler（迟到事件全部失效）、`close()` 旧连接，再调用 `onSocketClosed({ immediate: true, reason: '连接无响应，正在重连…' })` 以 0ms 立即重连（不再等 0.5–5s 退避）；`connect()` 对 OPEN/CONNECTING 去重；新增 `online` / `visibilitychange(visible)` / `pageshow(persisted)` 监听：若 socket OPEN 立即 `heartbeat.probe()`，若断开则清掉待执行退避定时器、`backoff.reset()` 并立刻 `connect()`。页面启动时仍无条件 `connect()`，无需用户任何操作即保持常驻连接。

**自动化测试**（红测 `3e5b8b3` → 实现 `3b66c44`）：
- Node `test_reconnect.js` 7 → **12 条**：seqTracker 忽略 `pong`；heartbeat 默认 15s/5s 与非法回退；立即探活 + 定时探活 + 5s 超时判死只触发一次；收到消息/pong 清超时持续存活；发送失败立即判死；`probe()` 立即重发并重置超时；未启动/重复 start/stop 安全。
- Python 新增 `app/tests/test_ws_heartbeat.py` 2 条：真实 TestClient WS `ping{id:7}` → `pong{id:7}`、无 id `pong{id:null}`、随后 `hello` 正常；`app.js`/`reconnect.js` 心跳与唤醒接线断言。
- 结果：非 live **182 passed, 9 deselected**；live **9 passed**；Node 6 文件 **62/62**（0 fail）。

**真实 Chromium 验收**（`/tmp/hp_ws_heartbeat_test.py`，生产 8790 + 真实页面，注入 `window.hpWsConfig={heartbeatMs:600,pongTimeoutMs:400}` 加速观察）：
- 阶段 1（打开页面无任何交互，静置 1.8s）：`opens=1, closes=0, pings=3, pongs=3, errors=[]`，连接提示从「本地 · Hermes」→「已连接 · Hermes」；证明开页即常驻连接且立即 ping + 周期 ping/pong 正常。
- 阶段 2（CDP `Network.emulateNetworkConditions offline=true` 1.2s）：页面提示序列「已连接 · Hermes」→「连接无响应，正在重连…」→「连接已断开，0.5 秒后重连…」→「连接已断开，1 秒后重连…」；`pings=4, pongs=3, opens=1, closes=2`（心跳判死断开旧连接，离线期间重连按退避失败）。
- 阶段 3（恢复网络）：自动重连成功并恢复心跳，`opens=2, closes=3, pings=6, pongs=5, errors=[]`，最终提示「已连接 · Hermes」，全程 0 JS 报错。服务端日志相应出现新的 `WebSocket /ws accepted`；离线瞬间旧连接服务端收到一次 `WebSocketDisconnected` 记录 WARNING（不影响前端重连）。

**生产部署**：8790 已重启为 P4.6+P4.7（新 PID 51463，旧进程 47554 `kill -9`；旧日志备份 `/tmp/hermes-person-run.log.pre-p47`），`lsof -p 51463 -a -iTCP` 确认 2 条 Edge 预热长连接 ESTABLISHED；Chromium 验收后生产 WS 正常。8791 隔离实例已清理。

**结论：P4.7 PASS**（红测 `3e5b8b3` → 实现 `3b66c44`；非 live 182 + live 9 绿、Node 62/62；真实 Chromium 心跳 3 ping/3 pong、断网 1.2s 自动判死并重连、恢复后 0 JS 报错；生产 8790 在线）。新增 D20。

## P5.1–P5.2 角色表演自然化：情绪底色生命周期 + 服务端语义导演（2027-01-01）

**背景/问题**：用户反馈「agent 跟动作表情没有任何联系」「感觉还是不能像人一样自然」。旧链路三类问题：① 60 条历史 `hermes-person-web` assistant 消息中仅 22 条带合法 emote、28 条有任意合法表演，`[emote:question]` 等非法值被丢弃；② 旧 `rig.js` 在动作结束 4.2s 后自动 `setEmotion('smile')`，`run.completed`/`playback.done` 的 `act:nod` 也把表情切回 smile，做哭表情后会自己变回微笑；③ 真实联调发现免费模型会把安慰正文标成 `[act:lean] [emote:happy]`（如「累了就放下来，主人，我抱你～」），若盲信模型显式 emote 仍会停在开心。

**实现**：
- `app/static/rig.js`（P5.1）：删除 4.2s `resetTimer` 自动回 smile；`emote` 仅由显式 `{emote}` 更新并保持到下一次显式 emote；`act` 只做动作和动作自带特效、结束只回 `act='待机中'` 不清表情；`emote-only` 指令不取消动作收尾；`on_chat` 发 `{"act":"think","emote":"thinking"}`；清理未使用 `baseEmote` 字段。
- `app/stage_rules.py`（新增，P5.2）：纯规则 `classify_performance(text)`，规则与边界见 D22；离线回放 60 条历史回复（中间规则版本）：有合法表演 28/60 → 60/60（语义命中 50/60、默认微笑 10/60；20 条无标签消息中 13 条命中规则）。
- `app/director.py`（P5.2）：每轮最多一次语义兜底（首句句末 ≥2 字或正文 ≥16 字；流终 force 时无规则且模型无合法 emote 则默认 smile）；**语义方案优先**，用 `_last_emote`/`_last_act` 去重并纠正错误模型标签；别名 `question/think/疑问→thinking` 无 act 时合并 `act:think`；工具失败置 sad 防覆盖；`STAGE_INSTRUCTIONS` 299 字（≤300 契约）。
- 静态资源版本升至 `?v=20270101-3`（`index.html`）。

**自动化测试**（红测 `9e7a967` → 实现转绿并修正语义优先）：
- Python `test_stage_rules.py` 21 条（含 comfort 2 条）；`test_director.py` 31 条（含语义覆盖错误模型 emote、同标签不重复、真实安慰回合回归、别名等）；全量**非 live 215 passed, 9 deselected**（7.67s）；**全量 224 passed**（39.20s，含 live 9）。
- Node 新增 `test_rig_lifecycle.js` 5 条，7 文件合计 **67/67**（0 fail）。

**真实 8790 UI 验收**（`/tmp/hp_p5_accept.py`，headless Chromium 直连真实 Hermes gateway；最新一轮输入「我今天有点委屈，你安慰我一下好吗」）：
- 页面连接正常（`已连接 · Hermes`），0 JS 报错。
- WS 帧时间线：t=158ms `thinking` + `{"act":"think","emote":"thinking"}`；t=3929ms `speaking` + `{"act":"sway"}` + `{"emote":"happy"}` + delta「委屈就说给我听，我先不急着哭。」（模型原始标签为 `[act:sway] [emote:happy]`，与正文不符）；t=3940ms 服务端语义导演补发 `{"emote":"sad","act":"lean","fx":"sweat"}` 纠正；t=7403ms `{"act":"nod"}` + `idle`。
- 页面 DOM 时间线：t=161ms 思考 thinking / 托腮；t=4001ms 难过 sad / 凑近；4001–6963ms 说话期间 head 在 talk↔sad 交替（口型驱动）；t=7440ms 点头收尾仍 sad；t=8402ms（回合结束 1s 后）仍为「难过 sad · 头部 -10°」，未回微笑。结束态截图 `/tmp/hp_p5_accept.png`。
- 对比证据：本轮修正前两次安慰实测（「我有点难过，你抱抱我好吗」「今天工作好累，想要你抱我一下」）模型均输出 `[act:lean] [emote:happy]`，当时显式优先导致页面最终显示开心 happy（现场帧记录 final `开心 happy`，已被新验收覆盖）；修正后同一路径语义 sad+lean 覆盖错误 happy，并保留模型 act lean 不重复发。

**结论：P5.1–P5.2 PASS**（红测 `9e7a967` → 实现转绿并修正为语义优先；全量 224 passed、Node 67/67；真实页面从思考→难过+凑近→说话口型→点头收尾→idle 持续保持难过，0 JS 报错；语义导演修正模型错误 happy 标签）。**剩余**：P5.3 跨轮 mood 延续/衰减、长回复句级微动作、审批/工具叠加强化；P5.4 可选小成本模型语义分类；首轮偶发 ~20s 级模型思考延迟仍未处理。新增 D22。


## P5.3 角色表演自然化：跨轮情绪余韵 + 句级微动作 + 审批反馈（2027-01-01）

**背景/问题**：P5.1–P5.2 解决了单轮内「表情跟正文联动、动作结束不改底色」，但对话仍像逐轮重置：上一轮难过，下一轮中性回复会立刻切回默认 smile；长回复只有开头一个整轮动作，后半段没有微小头部节奏；审批允许/拒绝只有审批条关闭，角色没有即时肢体回应。

**实现**（红测 `76de359` → 实现转绿）：
- `app/stage_rules.py`：新增 `MICRO_ACTIONS=("nod","tilt","sway")` 与 `pick_micro(seq,text,emote)`；首段 seq<=0、长度<2、困倦 sleepy 返回 None；疑问（`?？吗呢怎么为什么什么`）→ tilt；sad → nod；shy → tilt；angry → nod；感叹 → nod；默认按 `(seq-1)%3` 轮换 nod/tilt/sway。
- `app/director.py`：新增 `MOOD_CARRY_TURNS=2`、`MOOD_EMOTES=("sad","happy","shy","angry","surprised","sleepy")` 与 `_mood/_mood_left/_mood_carried`；`on_chat` 只清 `_mood_carried` 不清 mood；`_maybe_fallback(force=True)` 规则无命中时优先沿用未用完的 mood（模型若只贴低置信 `smile/neutral` 且 mood 有效，视为不确定标签改发 mood；模型强 emote 仍可替换）；`_remember_mood` 在正常 `_finish_completed` 收尾后记录/衰减：carried 或非 MOOD_EMOTES 每次消耗 1 点，归零清空，强情绪重设 2 点；stop/error/failed 不写 mood；`micro_for_segment(seq,text)` 供 TTS 段注入微动作；`on_approval_resolved` 对允许追加 `{"act":"nod"}`、拒绝追加 `{"act":"shake"}`（去重、timeout 不加）。
- `app/server.py`：`_RunTTS._segment` 调用 `director.micro_for_segment(seq,text)`，非空时写入 `tts.segment.micro`（seq0 无字段）。
- `app/static/app.js`：`onPlayStart(seg)` 与旧 `<audio>.onplay` 在该段真正开播时 `rig.apply({micro:seg.micro})`。
- `app/static/rig.js`：新增 `MICRO`（nod 320ms / tilt 460ms / sway 520ms，仅 `headWrap` 关键帧），`playMicro` 仅在 `state.act==='待机中'` 时播放，不改 emote/act/状态/特效；`clearAction` 取消 micro；`apply` 支持 `cmd.micro`；`MICRO` 不进模型 catalog；`window.rig` 对外仍是 5 个方法。
- `app/static/index.html`：静态资源版本 `?v=20270101-4`。

**自动化测试**：
- Python：`test_stage_rules.py` + `test_director.py` 定向 72 passed；`test_ws_flow.py`/`test_playback_wiring.py`/`test_p31_approval.py`/`test_ws_approval.py` 等全量**非 live 238 passed, 9 deselected**（7.57s 左右）；**全量 247 passed**（42.18s，含 live 9）。
- Node：`test_rig_lifecycle.js` 7 条（含 micro 状态不变/主动作跳过/未知 micro 忽略），7 文件合计 **69/69**（0 fail）。

**真实 8790 UI 验收**（`/tmp/hp_p53_accept.py`，headless Chromium 直连生产 8790 与真实 Hermes gateway；生产已重启为 P5.3 PID 73698，静态资源 `?v=20270101-4`；全程 0 JS 报错）：
- 回合 A（「我今天有点委屈，你安慰我一下好吗」）：回复「委屈就说给我听，我先不急着哭。」拆 2 段；模型原标签 `sway + happy` 在 t=8062ms 被语义导演纠正为 `{"emote":"sad","act":"lean","fx":"sweat"}`，回合结束保持「难过 sad / 头部 -10°」；第二段在 t=9536ms 真正开播时触发 `micro:nod`（headWrap animate 320ms，前后表情/动作均为「难过 sad / 头部 -10°」不变）。
- 回合 B（「请原样复述，不要多说一个字：今天多云」）：模型仅输出 4 字、无标签；t=14337ms 服务端兜底发 `{"emote":"sad"}` 延续余韵，最终仍「难过 sad」，余韵 2→1。
- 回合 C（「请原样复述，不要多说一个字：明天晴天」）：t=20259ms 发 `{"emote":"sad"}`，最终仍「难过 sad」，余韵 1→0。
- 回合 D（「请原样复述，不要多说一个字：后天有风」）：t=25220ms 发 `{"emote":"smile"}`，余韵用尽衰减回「微笑 smile」，截图 `/tmp/hp_p53_decay.png`。
- 回合 E（要求三句话）：回复「今天多云，风有点大。出门的话得注意保暖。周末要不要出门？」拆 3 段（seq0 无 micro，seq1 `micro:nod`，seq2 `micro:tilt`）；t=32764ms 应用 nod（headWrap 320ms）、t=34846ms 应用 tilt（headWrap 460ms），两次 before/after 均为「思考 thinking / 头部 -10°」，未改变表情与动作状态；最终截图 `/tmp/hp_p53_accept.png`，结果明细 `/tmp/hp_p53_result.json`。
- 审批允许/拒绝的 nod/shake 由单元测试（`test_p31_approval.py`、`test_ws_approval.py`）覆盖，本轮未在真实 Hermes 会话主动触发需授权的工具命令。

**结论：P5.3 PASS**（跨轮 mood 2 轮延续后衰减、多段回复后续段微动作与真实开播对齐、审批 resolved 反馈；全量 247 passed、Node 69/69；真实页面 0 JS 报错）。**剩余**：P5.4 可选小成本模型语义分类；`tear` 特效未做；真实审批按钮点击验收未做；首轮偶发 ~20s 级模型思考延迟仍未处理。新增 D23。


## P6.1 剧本式表演：带锚点协议 + 服务端锚点解析（2027-01-01）

**背景/目标**：用户提出「让 agent 知道可以控制自己的表情/动作，说话时直接带上到哪些字什么表情，像写剧本」。P5 的模型标签是在文本流到达时立即执行，多段 TTS 时会提前于语音播放；服务端语义导演与句级 micro 只能给整轮/固定段级表演。P6 要把模型回复变成带触发锚点的剧本，由服务端解析成时间表，P6.2 再接播放时钟。

**P6.1 实现**（红测 `efbeee5` → 实现转绿）：
- `app/director.py`：`_build_stage_instructions()` 改为 387 字剧本提示（正文=台词、方括号=舞台指示隐藏不朗读；标签紧贴触发词/短句之前、不要全堆在开头；例 `[emote:sad]别难过，[act:lean]我陪着你。`；每句最多 1 个动作、不确定选 smile；白名单仍来自 `app/catalog.py`）。
- `Director.cues`：合法标签按解析顺序记录 `{"kind","value","offset"}`；`offset` 为该标签之后干净正文的字符起点；emote 别名归一（如 `question→thinking`）、tilt clamp、非法 emote/act/fx 丢弃、单轮只记录第一个 act；标签后前导空格会跳过并修正偏移；`on_chat` 重置；`on_stop`/错误/下一轮不串。
- `assistant.done`：仅当本轮 `cues` 非空时附带 `"cues": [...]`（整轮无模型标签时保持既有 done 形状，不破坏老断言/前端协议）；`assistant.delta` 与 `tts.segment.text` 仍是干净正文，标签零残留。P6.1 暂保留旧即时 rig 行为（P6.2 再接播放调度）。

**自动化测试**：
- 定向 `test_stage_protocol.py + test_director.py` **44 passed**；新增/更新：提示词剧本契约（≤600 含脚本要求与示例）、`test_script_cues_anchor_to_clean_text_offsets`、`test_script_cues_skip_space_normalize_alias_and_drop_invalid`、`test_script_cues_only_keep_accepted_tags_and_reset_each_turn`、`test_done_message_carries_script_cue_timeline`、WS 端到端断言 `done.cues`。
- 全量**非 live 242 passed, 9 deselected**（7.70s）；**全量 251 passed**（40.38s，含 live 9）；Node **69/69**。

**真实 8790 UI 验收**（`/tmp/hp_p61_accept.py`，已重启 8790 为 P6.1 PID 76498，`/tmp/hermes-person-run.log`）：
- 回合 A「我今天有点委屈，你安慰我一下好吗」：回复「委屈就说给我听，我先不急着哭。」；`assistant.done.cues = [{"kind":"act","value":"sway","offset":0},{"kind":"emote","value":"happy","offset":0}]`（模型仍把标签堆在开头，未按剧本贴到词前）；语义导演照常在 3001ms 纠正为 `{"emote":"sad","act":"lean","fx":"sweat"}`，最终保持「难过 sad」，0 JS 报错。
- 回合 B 三句回复「今天多云，风有点大。出门得注意保暖。周末要不要出门？」：模型完全没写标签，`done` 无 `cues` 字段；TTS 3 段与 seg1/seg2 的 micro nod/tilt 保持原行为，0 JS 报错。

**模型剧本遵循率探针**（干净会话 `hermes-person-p61-probe`，直接 `create_run(... instructions=STAGE_INSTRUCTIONS)`，不经历史消息）：
- 安慰提示原始输出：`哎呀，委屈的事当然得跟我说哦，先别硬撑着。慢慢讲，什么事让你这么难受？`（无任何标签）
- 三句提示原始输出：`今天多云，风有点大。你想出门出去转转吗？`（无任何标签，且只给两句）
- 结论：P6.1 协议/解析/诊断链路已通，但当前免费模型（`upstage/solar-mini-4-5:free`）在干净会话里没有遵循剧本提示，页面历史还会把它带回「开头堆标签」的旧习惯。后续节点必须把服务端校验/纠正/锚点兜底作为必选项，并评估更强模型或更硬的结构约束；P6.1 不宣称已实现播放端同步。

**结论：P6.1 PASS（协议/解析/诊断层）**；全量 251 passed、Node 69/69；真实页面 0 JS 报错；模型遵循率问题已如实记录，待 P6.2/P6.3 解决播放调度与服务端兜底。新增 D24。


## P6.2 具身导演分镜 + 音频时钟调度（2027-01-01）

**背景/方向转折**：P6.1 实测证明当前免费模型 `upstage/solar-mini-4-5:free` 不会按剧本提示写表情动作标签（干净会话 2/2 完全无标签；页面历史还会把 `[act:sway][emote:happy]` 堆在 offset 0 且语义标错）。用户判断「让模型自己写剧本标签」不合适，并按具身智能机器人「语音/表情/动作协同」的方向提出新思路。最终把分工改为三层：**模型只说干净台词 → 服务端具身导演按语义生成锚点分镜 → 前端跟着 TTS 段音频播放时钟执行**；P6.1 的方括号解析保留为可选兼容层。

**实现**（红测 `5bda2e3` → 实现转绿；补 1 条流式后落定表情切换用例）：
- `app/stage_rules.py`：新增 `_ACT_ANCHOR_PATTERNS`、`anchor_for_action(text, act)`（动作触发词最早匹配位置，未命中回退 0；lean 锚点去掉单字「哭」避免在「别哭，」段提前触发）和 `build_stage_cues(text, plan, emote=None)`（顺序 `emote@0`、`fx@0`、`act@触发位置`）。示例：`别哭，我陪着你。`+sad/lean → `[emote sad 0, act lean 3]`；`我的眼角有点热，主人你别哭呀。`+sad/shake/sweat → `[emote sad 0, fx sweat 0, act shake @别哭]`；`周末要不要出门？`+think → act@「要不要」。
- `app/director.py`：`STAGE_INSTRUCTIONS` 改为约 100 字干净台词提示（不输出任何方括号表演标签）；`_content_rig()` 在 `tts_enabled=True` 时不再把正文 emote/act/fx/tilt 即时下发（`tts_enabled=False` 保留旧行为兼容单测）；新增 `_stage_plan/_stage_emote_sent/_stage_act_emitted`，`_maybe_fallback` 把语义方案记入 `_stage_plan`；`segment_cues(seq,text)` 首段带 emote/fx，主 act 仅在真正说出触发短语的那段发一次，后续段不重复 emote，但若流式早期只到中性前半句、完整回复后方案改变，则在新段首补发一次 emote 切换（`_stage_emote_sent` 去重）；`assistant.done` 对所有非空正文附带服务端全局 `cues`（干净正文全局 offset），不再依赖模型标签；TTS 全失败（`stage_played=False`）时 `on_playback_done` 先补最终 emote 再 nod+idle；`_finish_completed` 在 tts 开启但无任何 TTS 段时合并补 `{emote, act:nod}`。
- `app/server.py`：`_RunTTS._segment(seq,text)` 调 `director.segment_cues(seq,text)` 写入 `tts.segment["cues"]`（段内相对 offset），保留 `micro`；`_run` 在 `delivered==0` 时调 `director.on_playback_done(run_id, stage_played=False)`。
- 前端 `app/static/stage.js`（新增 UMD `window.hpStage`）：`effectiveLen` 忽略空白/中英文标点；`cueDelayMs(text, offset, durationMs)` 有效字比例×音频时长（`"别哭，我陪着你。"` offset 3 / 2400ms → 800ms）；`planSegmentCues` 仅接受 kind `emote|act|fx|tilt|micro`，非法 kind 忽略，按 atMs 稳定排序；`createRunner(apply, opts)` 0ms cue 同步 apply，其余 `setTimeout`，`start()` 先 cancel 旧定时器，generation guard 防止取消/中断后的旧回调误触发。
- `app/static/playback.js`：`onPlayStart(seg, clip)` 多传 clip；`app.js` 新增 `stageRunner/startSegmentStage/stopSegmentStage`，WebAudio 用 `(clip.end-clip.start)*1000`、旧 `<audio>` 用 `audio.duration` 启动段内 cues；`onPlayEnd`/`stopPlayback` 取消未触发 cues；`seg.micro` 仍开播时 `rig.apply({micro})`。
- `app/static/index.html`：app.js 前加载 `stage.js`，全部静态资源版本升到 `?v=20270101-5`。
- 旧测试按行为有意变化更新（非降门槛）：`test_stage_protocol.py` 契约改为干净台词；`test_director.py`/`test_resume.py`/`test_ws_flow.py`/`test_ws_voice.py` 去掉正文即时 smile/rig 断言，改为断言服务端 cues/段 cues/TTS 全失败补 emote+nod；live 用例改为 `test_live_model_follows_clean_speech_contract` 并已通过。

**自动化测试**：
- Python 全量 **264 passed**（43.38s，含 live 9；非 live **255 passed, 9 deselected**，8.53s）。红测 `5bda2e3`，实现后补 `test_segment_cues_emit_emote_change_when_plan_resolves_later`。
- Node **73/73**（新增 `app/tests/test_stage_clock.js` 4/4：有效字比例估时、kind 过滤与稳定排序、0ms 同步 apply、取消/重跑旧回调不触发）。

**真实 8790 验收**（先处理进程占用：旧 P6.1 PID 76498 未退出，新 PID 80717 因 `Errno 48 address already in use` 启动失败，之前验收实际命中旧服务无效；`kill -9 76498` 后重启为 PID 81040，`lsof` 确认新进程监听 8790，再跑 `/tmp/hp_p62_accept.py`）：
- 回合 A「我今天有点委屈，你安慰我一下好吗」：回复干净台词「委屈就说给我听，我先不急着哭。」；`assistant.done.cues = emote:sad@0, fx:sweat@0, act:lean@0`；TTS seq0 4111ms 到达且带同段 cues，4119ms 开播即 apply `{emote:sad}`/`{fx:sweat}`/`{act:lean}`（文字→开播 <10ms）；seq1 `micro:nod` 在 5587ms 开播时应用；7178ms playback 完成后 nod；本轮无任何模型即时内容 rig；0 JS 报错。
- 回合 B 三句回复「今天多云，风有点大。出门得注意保暖。周末要不要出门？」：3 段 TTS cues 分别 `emote:sad@0`（上轮 mood 余韵；流式先到中性前半句时暂按 mood）、无 cue + `micro:nod`、`emote:thinking@0 + act:think@2`（锚在「要不要」）；应用时间线 9907ms sad → 12193ms micro nod → 13946ms micro tilt + emote thinking → 14291ms act think → 15620ms nod；最终「思考 thinking · 动作：点头」，0 JS 报错；截图 `/tmp/hp_p62_accept.png`。说明：流式早期方案未落定时表情先按余韵走，完整回复后在新段首切换；`done.cues` 是整轮最终方案摘要，实际段内执行以 `tts.segment.cues` 为准。
- 验收输出：`/tmp/hp_p62_accept.out`、`/tmp/hp_p62_result.json`、`/tmp/hp_p62_accept.png`（本轮均命中新 PID 81040）。

**结论：P6.2 PASS**（P6.1 模型手写标签已降级为兼容层；具身导演分镜 + TTS 段锚点 + 音频时钟调度真实页面闭环，0 JS 报错；Python 264/Node 73 全绿）。**剩余空间**：P6.3 语义一致性与锚点规则细化/兜底、P6.4 edge-tts WordBoundary 词级时间戳（长段或语速变化时比例估时误差）、多轮长对话观感打磨（连续动作/呼吸/注视等生命感层）。新增 D25。


## P6.3 分镜多拍、语义动作与编排增强（2027-01-01）

**背景/目标**：P6.2 已跑通「干净台词 → 服务端分镜 → TTS 段锚点 → 前端音频时钟」；下一步要解决四个实际观感/语义短板：① 动作库里的 `cheer`/`peek` 从未被语义规则选中；②「别难过/别生气」等否定式安慰会被负面词抢走底色或凭空带 `fx:sweat`；③ 一轮只给一个 emote/act，多句回复无法在第二句切情绪并做对应动作；④ 段内已有锚定 act 时仍叠发 micro（先播 micro 再被主动作打断，抢头部骨骼）。另外，首轮真实验收直接暴露了 P6.2 遗留的并发 TTS 乱序调用 `segment_cues` 的状态竞态。

**实现**（红测 `1872933` → 实现转绿；真实验收发现乱序竞态后补回归测试再修复）：
- `app/stage_rules.py`：
  - 新增 `_CHEER_PATTERNS` / `_PEEK_PATTERNS` 规则：`加油，你一定可以的！` → `happy/cheer`；`我来啦，让我看看～` → `smile/peek`。
  - `_COMFORT_PATTERNS` 补否定式安慰（别难过/不要难过/别伤心/不要伤心/别生气/不要生气/别担心/不要担心/别紧张/不要紧张/别害怕/不要害怕）；`shake` 锚点加负向后视 `(?<!要)不要`、`(?<!能)不能`、`(?<!对)不对`、`(?<!可)不可以`，不再把「要不要」等疑问误判成劝阻锚点；「别难过，我陪着你。」lean 锚点落在 offset 0。
  - 新增 `is_complete_sentence`、`split_sentence_spans`（句末标点切句保留全局 offset，`10~20` 数值范围不切）、`sentence_beat`；`build_stage_cues` 支持多拍：首拍 emote/fx 后，后续完整句若本地 `classify_performance` 命中不同情绪，则句首切新 emote + 该句自己的锚定 act；半句（逗号/顿号/分号结尾）不触发本地切换；每拍最多一个动作。
- `app/director.py`：`segment_cues` 用 `sentence_beat` 同步多拍逻辑：首段基础底色；后续完整句本地换情绪时发新 emote + 本地锚定 act（并阻止本拍再补旧情绪动作）；`micro_for_segment(seq,text,has_act=False)` 在本段有 act cue 时返回 None。
- `app/server.py`：`_RunTTS._segment` 只建基础段；新增 `_attach_stage(seg)` 在 `_pump` 按 `next_send` 严格 seq 顺序发送前才调用 `director.segment_cues` / `micro_for_segment(has_act=...)`，根治并发 TTS（≤2）后一句先出首块导致分镜状态乱序的竞态。
- 测试：新增模型/锚点/多拍/分流用例；更新 `test_ws_flow.py` 第二段 micro 用例为「本地情绪节拍 + 无 micro」；补 `test_ws_stage_cues_are_assigned_in_seq_order_when_tts_finishes_out_of_order`（用 `synth_delays` 让第二句先出首块，修复前失败）。

**自动化测试**：
- 非 live **268 passed, 9 deselected**（8.74s）；全量 **277 passed**（57.65s，含 live 9）。
- Node **73/73**（P6.3 前端时钟模块未改动，复跑确认无回归）。

**真实 8790 验收**（重启为 PID 85326，`/tmp/hp_p63_accept.py`，headless Chromium + 真实 Gateway）：
- 首次运行复现并发竞态：回复「别难过，我陪着你。周末要不要一起出门？」时 seg0 只有 `act:lean@0`（缺 emote），seg1 只有 `emote:sad@0` + `micro:tilt`（丢了 thinking/think 节拍）；根因是 TTS 并发完成乱序导致 `segment_cues` 调用顺序颠倒。改为 `_pump` 按 seq 顺序 `_attach_stage` 并重启后重跑通过。
- A_multi（修复后）：回复「别难过，我陪着你。周末要不要一起出门？」；`done.cues = sad@0 / lean@0 / thinking@9 / think@11`；两段 TTS：seq0 `emote:sad@0 + act:lean@0`，seq1 `emote:thinking@0 + act:think@2`，两段均无 micro；实际应用 2430ms `sad+lean`（开播同刻）→ 4478ms 切 thinking（seg1 开播）→ 4823ms act think（「要不要」位置）；时间线 难过+凑近 → 思考+托腮；0 JS 报错。
- B_cheer：「加油，你一定可以的！」→ 服务端 `happy@0 + act:cheer@0`；TTS 段 10409ms 到达、10415ms 开播即应用（6ms），页面 10441ms 显示「开心 happy · 动作：加油」。
- C_peek：「我来啦，让我看看～」→ `smile@0 + act:peek@0`；15530ms 到达、15535ms 开播即应用（5ms），页面 15562ms 显示「微笑 smile · 动作：探头」；该轮 gateway `run.completed` 残尾约 20s（音频 15.5s 播完、35s 收尾点头），为已知模型/网关延迟，不影响分镜；0 JS 报错。
- 输出：`/tmp/hp_p63_accept.out`、`/tmp/hp_p63_result.json`、`/tmp/hp_p63_accept.png`。

**结论：P6.3 PASS**（多拍分镜、cheer/peek、否定式安慰边界、micro 让位、并发 TTS 分镜顺序竞态修复；Python 277/Node 73 全绿，真实页面 0 JS 报错）。**剩余**：P6.4 edge-tts WordBoundary 词级对齐（按需，解决长句比例估时误差）、P6.5 持续生命感/分层 rig（呼吸/视线/倾听 + 骨骼分层叠加）；模型残尾 20s 级延迟仍是后续需要处理的独立链路问题。新增 D26。


## P6.4 Edge WordBoundary 词级对齐（2027-01-01）

**背景/目标**：P6.2/P6.3 用有效字比例 × 裁剪后音频时长估算 cue 时刻，语速/停顿不均时误差明显（真实样本「别哭，我陪着你。」trim 后 1369ms，offset 3 比例估 456ms，真实「我」词边界应为 691ms，动作提前约 235ms）。本节点接入 edge-tts `WordBoundary` 真实词时间戳，同时不能牺牲首声延迟，并保留比例估时作为旧缓存/缺数据时的降级。

**实现**（红测 `df57996` → 实现转绿）：
- `app/tts.py`：长连接池 speech.config 改为 `sentenceBoundaryEnabled:false / wordBoundaryEnabled:true`，`TTSConfig(..., "WordBoundary")`；库通道 `Communicate(..., boundary="WordBoundary")`；`_EdgeConn.synthesize` 解析 `audio.metadata` JSON 帧、库通道解析 `WordBoundary` chunk，统一归一化为 `[{text,startMs,endMs}]`（tick/10000 转 ms，HTML unescape）。`contextvars.ContextVar` + `capture_word_boundaries(sink)` 负责采集，保持 `_iter_edge_audio(text,voice)` 旧签名；`_iter_edge_audio_retry` 每次尝试独立缓冲、仅成功尝试提交词表，失败重试不重复。流任务完成后原子写 `<sha1>.words.json`（空词表不写）；新增 `words_for_text` / `GET /api/tts/meta?text=` 返回 `{key,ready,words}`（旧缓存无 sidecar → `ready:false`，400 校验）。
- `app/static/stage.js`：新增 `wordTimeMs(text,offset,words,clipStartMs)`（按有效字累计定位目标词，取 `startMs - clipStartMs`，夹到 `[0,durationMs]`，标点落下一词起点）；`cueDelayMs` 优先词时间，缺失/覆盖不到时回退比例；`planSegmentCues` / `createRunner.start` 透传 `{clipStartMs}`。
- `app/static/app.js` + `playback.js`：`load(e.seg.url, signal, e.seg)` 把段对象传入 `loadAudioClip`；整段音频 fetch 完成后再请求 `/api/tts/meta`（与 `decodeAudioData` 并行，取不到不阻塞），`ready:true` 时将词表挂到 `seg.words`；`onPlayStart` 传 `clip.start * 1000` 给舞台时钟。`index.html` 静态资源升到 `?v=20270101-6`。
- 测试：新增 `app/tests/test_tts_words.py` 6 条（配置标志、`audio.metadata` 解析、库通道 boundary/采集、流任务 sidecar + meta 路由、失败重试词表不重复、旧缓存 not-ready/参数校验）；更新 `test_tts.py` FakeComm 边界参数；`test_stage_clock.js` 新增词时间/裁剪扣除/回退/透传 2 条；`test_playback_wiring.py` 新增接线断言。

**自动化测试**：
- 非 live **275 passed, 9 deselected**（8.04s）；全量 **284 passed**（38.32s，含 live 9）。
- Node **75/75**（舞台时钟 6/6）。
- 真实 Edge 长连接池探针：「别哭，我陪着你。周末要不要一起出门？」首块 1032.2ms、总 1117.9ms，38 块 26784B，10 个词边界（别 100ms → 出门 3162.5–3600ms），mp3 与 `.words.json` 同目录落盘。

**真实 8790 验收**（PID 85326 对 SIGTERM 未退出，`kill -9` 后重启为 PID 88984；`/tmp/hp_p64_accept.py`，headless Chromium + 真实 Gateway）：
- 降级路径验证：首次运行时 P6.3 遗留的旧缓存 mp3 没有 sidecar，A_multi/C_question 的 `seg.words` 为 0，`/api/tts/meta` 200 返回 `ready:false`，页面按比例估时正常播放、0 JS 报错。清理这三条旧测试缓存后重跑，三回合 meta 均 200，`wordsCount` 分别为 6/6/4。
- A_multi：「别难过，我陪着你。周末要不要一起出门？」；seg0 6 词 `sad+lean@0` 开播同刻；seg1 词表 `周末100–512.5 / 要不要525–912.5 / 一起925–1212.5 / 出门1225–1662.5`，clipStart 167.98ms，plan `thinking@0 + think@357ms`；页面 8882ms 切 thinking、9240ms（+358ms）托腮思考，收尾点头；0 JS 报错。
- B_lean：「别哭，我陪着你。」；6 词，clipStart 158.64ms，durationMs 1369ms，plan `sad@0 + lean@691ms`；页面 20032ms 开播、20724ms（+692ms）触发 lean（旧比例估时 456ms）；0 JS 报错。
- C_question：「周末要不要一起出门？」；4 词，clipStart 167.98ms，durationMs 1540ms，plan `thinking@0 + think@357ms`；页面 26110ms 开播、26470ms（+360ms）托腮思考；0 JS 报错。
- 输出：`/tmp/hp_p64_accept.out`、`/tmp/hp_p64_result.json`、`/tmp/hp_p64_accept.png`。

**结论：P6.4 PASS**（词级时间戳双通道采集 + sidecar + `/api/tts/meta` + 前端音频加载并行取词 + 按词起点调度 + 比例估时降级；Python 284/Node 75 全绿，真实页面 0 JS 报错）。**剩余**：P6.5 持续生命感与分层 rig（呼吸/视线/倾听 + 骨骼分层叠加）；旧缓存 mp3 无 sidecar 只能回退比例估时（重新合成即生成）；Edge 词起点较感知起音略早约 70–100ms 属源数据特性，未加魔法补偿。新增 D27。


## P6.5 持续生命感与分层 rig（2027-01-01）

**背景/目标**：P6.4 后角色仍只在台词节拍/随机眨眼时动；待机只有固定 4.8s 的 CSS 呼吸，主动作和句级 micro 共用 `headWrap` 而互斥。本节点把舞台拆成独立图层，让不说话时也有呼吸、视线与倾听微动，并让动作/微动作/待机生命感可以叠加收尾。

**实现**（红测 `43aef30` → 实现转绿）：
- `app/static/index.html` + `rig.css`：舞台分层 `#charFloat`（身体呼吸）→ `#charMotion`（身体动作 + `--voice`）→ `#headTilt` → `#headLife` → `#headWrap` → `#microWrap` → `#faceGaze` → `.head` 表情帧；所有头内层共用 `inset:0` 与颈顶支点 `48.12% 55%`。`.char-breathe` 用 `var(--breath-dur)`，`breathe` 关键帧用 `var(--breath-y)`；静态资源升 `?v=20270101-7`。
- `app/static/rig.js`：`playAction` 只操作 `headWrap`/身体；`playMicro` 改走 `microWrap`，主动作进行中不再跳过（独立图层叠加）；新增 `LIFE`（gazeLeft/gazeRight/gazeUp + listenNod/listenTilt/listenSway）与 `scheduleLife`（2.6–4.6s 轮转，仅不说话、无主动作、非困倦时播放；说话中暂停、停声恢复；不改 emote/act 状态）；新增 `BREATH` 按表情写 `--breath-dur`/`--breath-y`（默认 4.8s/-3px、happy 4.2s、sad 5.8s、thinking 5.4s、sleepy 6.6s/-4.2px）。`window.rig` 仍只暴露 5 个方法。
- 测试：`test_rig_lifecycle.js` 假 DOM 扩成多层并记录 `animate` 目标，更新 micro 分层用例，新增待机生命感/说话暂停恢复/呼吸变量 3 条；`test_catalog_consistency.py` 新增 `test_index_stage_has_layered_rig` 检查 DOM 嵌套顺序、CSS 变量、图层绑定。

**自动化测试**：
- 非 live **276 passed, 9 deselected**（8.12s）；全量 **285 passed**（39.16s，含 live 9）。
- Node **78/78**（`test_rig_lifecycle.js` 10/10）。

**真实 8790 验收**（重启为 PID 90783；`/tmp/hp_p65_accept.py`，headless Chromium + 真实 Gateway + 真实 `Element.prototype.animate` 记录）：
- 分层/呼吸：`charFloat/charMotion/headTilt/headLife/headWrap/microWrap/faceGaze` 7 层链与嵌套正确，`#faceGaze` 内 12 张 `.head`；加载 `rig.js?v=20270101-7`；初始 `--breath-dur=4.8s`、`--breath-y=-3px`、`charFloat.animationDuration=4.8s`；`rig.apply({emote:'sleepy'})` 后 `--breath-dur` 与真实 computed `animationDuration` 同步变 `6.6s`，切回 `smile` 恢复 `4.8s`。
- 待机 11s：`faceGaze` 4.585s 左看（1900ms），`headLife` 8.919s 轻点头（2300ms）；状态时间线始终只有「微笑 smile / 头部 -10°」，待机微动不写状态；0 JS 报错。
- 真实回合「请只回复这一句话，不要加任何字：别哭，我陪着你。」：`sad@0 + lean@3` 正常分镜；`headWrap` 11.277s 托腮思考（1500ms），17.402s 切 sad，18.081s 凑近（1000ms，action 收尾 19.162s）；说话播放窗口内无待机动画；19.162s `talking=false` 后待机动画 20.062s 起恢复（10s 观察窗内 5 次 `headLife`/`faceGaze`），最终状态「难过 sad / 头部 -10°」、呼吸 5.8s；本回合 gateway `run.completed`/status idle 残尾 35.033s 才到（既有独立链路问题），收尾 nod 随之触发，不影响 P6.5 结论；0 JS 报错。
- 输出：`/tmp/hp_p65_accept.out`、`/tmp/hp_p65_result.json`、`/tmp/hp_p65_accept.png`。

**结论：P6.5 PASS**（分层 rig + 待机呼吸/眨眼/视线/倾听微动 + 动作/micro 叠加；Python 285/Node 78 全绿，真实页面 0 JS 报错）。**剩余/边界**：现有素材无独立眼睛/嘴唇图层，eyes/lips 暂由 `faceGaze` 整体视线微移 + talk/底色换帧表达；模型/网关残尾 20s 级延迟仍是独立待处理问题。新增 D28。


## P6.6 多连接会话隔离与回包直达（2027-01-01）

**背景/目标**：P6.5 验收中真实回合 `playback.done` 后约 16s 才收到 `nod`/`idle`；排查确认不是 gateway 慢，而是所有页面共享同一 `ChatSession.ws`，新连接覆盖旧连接，收尾帧被发给其他标签页。本节点按 `(session_id, client_id)` 隔离会话，并让 `hello.ok`/`pong`/`resume.miss`/replay/`resume.ok` 只直达请求方连接。

**实现**（红测 `1edc32c` → 实现转绿）：
- `app/server.py`：`_SESSIONS` 改为 `(session_id, client_id)` 字典；`ws_endpoint` 读取 `client_id` query；`ChatSession._clients` 承载多连接广播（run/status/rig/tts），新增 `_raw_send_to`/`_send_direct`/`_drop_client`，`detach` 最后一个连接断开才放弃语音识别；`on_resume(..., websocket=None)` 只向重连方回放并回 `resume.ok`。
- `app/static/app.js`：`hp_client_id` 存 sessionStorage（优先 `crypto.randomUUID()`），`connect()` 拼 `/ws?client_id=...`；`index.html` 静态资源统一 `?v=20270101-8`。
- 测试：新增 `app/tests/test_ws_multi_client.py` 4 条（双 client_id 隔离与 pong、同 client_id 复制标签页广播与直达 pong、重连 resume 与跨 client_id miss、app.js 接线）。

**自动化测试**：
- 非 live **280 passed, 9 deselected**（11.35s）；全量 **289 passed**（43.55s，含 live 9）。
- Node **78/78**。

**真实 8790 验收**（重启 PID 92376，最终清理小改后 PID 92859；`/tmp/hp_p66_accept.py`，headless Chromium + 真实 Gateway，0 JS 报错）：
- 双标签页：tab1/tab2 各自 `hp_client_id` 不同且均「已连接 · Hermes」、发送按钮可用；tab2 打开后 tab1 不重连（`wsUrls` 仅 1 条）。
- 原始双 WS：probeA/probeB 各自 `hello.ok`；w2 建立后 w1 ping 收 `pong id=11`、w2 ping 收 `pong id=22`。
- 真实回合「请只回复这一句话，不要加任何字：别哭，我陪着你。」：305ms chat → 307ms thinking → 22602ms speaking → 22606ms tts.segment → 22780ms assistant.done → 24456ms 页面发 `playback.done`，**同毫秒 24456ms** 收 `rig act:nod` + `status idle`；15028ms 心跳 pong 正常；applied 记录 `sad`/`lean`/`nod`，结束「难过 sad / 动作：点头」；0 JS 报错。对比 P6.5：收尾延迟约 16s → 0ms。
- 输出：`/tmp/hp_p66_accept.out`、`/tmp/hp_p66_result.json`、`/tmp/hp_p66_accept.png`。

**结论：P6.6 PASS**（多连接会话隔离 + 回包直达；Python 289/Node 78 全绿，真实收尾 0ms 残尾）。**更正**：P6.5 所记「gateway 残尾 20s 级延迟」主要是多连接抢线假象；本回合 gateway 首包等待约 22.3s 属前段生成排队，与收尾链无关。新增 D29。


## P6.7 倾听态具身反馈（2027-01-01）

**背景/目标**：原来用户一开口前端就 `rig.apply({act:'lean', emote:'speechless'})`，`speechless` 素材是侧目「无语」，用户倾诉时显得不耐烦；1.06s lean 后仅靠 2.6–4.6s 的空闲 LIFE 微动，倾听反馈稀疏。本节点新增 `listen` 模式：neutral 专注底色 + lean + 1.2–2.1s 的倾听点头/歪头/轻晃，并在离开倾听或开始说话时清理。

**实现**（红测 `9a1cd04` → 实现转绿）：
- `app/static/rig.js`：新增 `LISTEN`（nod 1300ms / tilt 2200ms / sway 2000ms）与 `LISTEN_CYCLE`；`state.listening`；`canListenLife/playListenEvent/cancelLifeAnims`；`scheduleLife` 倾听态间隔 `1200+rand*900` ms；`apply` 支持 `cmd.listen` 布尔；`setTalking(true)` 自动退出倾听并取消在途动画；公开 `window.rig` 仍 5 方法。
- `app/static/app.js`：`applyListeningPreset()`（`listen:true + act:lean + emote:neutral`）替换 4 处 `speechless` 倾听预设；`clearListeningPreset()` 接入 abortVoice/finishVoiceRecord/onContinuousState 结束/disableContinuous。
- `app/static/index.html`：静态资源统一 `?v=20270101-9`。
- 测试：`test_rig_lifecycle.js` 新增 2 条 + 假 animate 记录 canceled；新增 `app/tests/test_listen_performance.py` 3 条。

**自动化测试**：
- 非 live **283 passed, 9 deselected**（11.28s）；全量 **292 passed**（47.67s，含 live 9）。
- Node **80/80**（`test_rig_lifecycle.js` 12/12）。

**真实 8790 验收**（PID 94233；`/tmp/hp_p67_accept.py`，headless Chromium + 假 getUserMedia/MediaRecorder 走真实 app.js 按住说话流程，真实 WAAPI/rig.apply 记录，0 JS 报错）：
- 脚本全部 `?v=20270101-9`；`pointerdown` 后 68ms 应用 `{listen:true, act:'lean', emote:'neutral'}`，状态「平静 neutral」，录音 UI `.rec`。
- 倾听 5.2s：`headLife` 1841ms 点头 1300ms、3124ms 歪头 2200ms、4979ms 轻晃 2000ms；状态动作在 lean 结束后回「头部 -10°」，底色保持 neutral；2.2s 截图已保存。
- 松手立刻应用 `{listen:false}` 并取消在途动画；假麦克风无真实音频，服务端 `voice.end 无录音数据` 后回 `run.error` 出现在倾听退出之后（非倾听态残留）。
- 输出：`/tmp/hp_p67_accept.out`、`/tmp/hp_p67_result.json`、`/tmp/hp_p67_accept.png`。

**结论：P6.7 PASS**（倾听态 neutral + lean + 加密点头/歪头/轻晃 + 退出/说话自动清理；Python 292/Node 80 全绿，真实页面 0 JS 报错）。新增 D30。


## P6.8 说话分句节拍（2027-01-01）

**背景/目标**：服务端 `micro_for_segment` 对首段（`seq<=0`）及无主动作段不发 micro，首段常只有 `emote`，整段说话仅口型/呼吸偏静态。本节点纯前端 `stage.js` 在「本段有 cues、无 act、无 seg.micro」时按分句标点补一拍 `micro`。

**实现**（红测 `6e170f6` → 实现转绿）：
- `app/static/stage.js`：`CLAUSE_PUNCT`、`clauseBeatOffset(text)`（有效字 <8 不补；跳过连续标点/空白后前后有效字各 ≥3；取最接近中点的分句起点，平手取前）、`pickClauseBeat(text)`（含 ?/？ → tilt，否则 nod）；`planSegmentCues` 记录是否存在 `kind:'act'`，无 act/无 seg.micro/`dur>0` 时用 `cueDelayMs` 算 `beatAt`，仅 `0<beatAt<dur` 加入，`seq=items.length` 排在显式 cues 之后；`!seg.cues.length` 早退。
- `app/static/index.html`：静态资源统一 `?v=20270101-10`。
- 测试：`app/tests/test_stage_clock.js` 新增 2 条（分句节拍词级对齐、疑问句 tilt 与各不补条件）。

**自动化测试**：
- `test_stage_clock.js` 8/8；Node 单测 **82/82**。
- Python 非 live **283 passed, 9 deselected**（11.22s）；全量 **292 passed**（48.57s，含 live 9）。

**真实 8790 验收**（重启 PID 95399；`/tmp/hp_p68_accept.py`，headless Chromium hook WebSocket / `rig.apply` / `rig.setTalking` / `Element.prototype.animate`，0 JS 报错）：
- 资源全部 `?v=20270101-10`；发送「请只回复这一句话，不要加任何字：今天多云，风有点大。」→ 回复「今天多云，风有点大。」；`tts.segment` 首段 `cues=[emote smile@0]`、`micro=null`。
- 清旧缓存重新合成后 `/api/tts/meta` `ready:true`、词表 5 项（风 startMs=1187.5）；页面时间线：3981ms 应用 `emote smile`；**5006ms（开播后 1025ms）应用 `micro nod` 并触发 `microWrap.animate` 320ms**（≈ 1187.5 − 裁剪起点约 160ms）；6268ms 收尾 `act:nod` + `status idle`；0 JS 报错。
- 输出：`/tmp/hp_p68_accept.out`、`/tmp/hp_p68_result.json`、`/tmp/hp_p68_accept.png`。

**结论：P6.8 PASS**（首段无主动作时按分句标点/词级时间补点头或歪头一拍，有 act/已有 micro/过短/无分句不补；Python 292/Node 82 全绿，真实页面 0 JS 报错）。新增 D31。


## P6.9 表情/动作/动画衔接自然化（2027-01-01）

**背景/目标**：真实页面说话中 `sad↔talk` 整脸随口型来回切换、对称 90ms 淡入淡出叠加导致整脸发虚（最低不透明度 0.55、44 帧 <0.97）、眨眼撤底帧、在途 WAAPI 动画被接替时 cancel 跳回原位、重复倾听预设重启 lean。本节点只改前端 rig 表现层与 CSS/DOM。

**实现**（红测 `b124f29` → 实现转绿）：
- `index.html`：`#faceGaze` 内新增 `#talkMouth.lyr.mouth-layer`（`rig-head-talk.webp`）；静态资源 `?v=20270101-11`。
- `rig.css`：口型覆盖层椭圆软蒙版（`11.7% 6.1% at 46.5% 46.55%`，86% 内实心、外羽化到 100%）+ opacity .06s；`.head` 叠层交接（`.on` 180ms 淡入 z-index 2，`.leaving` 保持不透明 z-index 1，`.leaving.out` 延迟 180ms 后 160ms 淡出）；blink 叠层 z-index 3、65ms；`--voice` 身体跟随 `transition:scale/translate .12s ease-out`。
- `rig.js`：`showBase()` 叠层交接 + 380ms 清理；`renderHead()` 仅驱动 `#talkMouth.on`，不再用 talk 整脸替换 emote；`doBlink()` 仅叠 blink；`readTransform()` + `startSmoothAnim()` 读取当前计算矩阵作新动画首帧（覆盖 headWrap/microWrap/headLife/faceGaze）；`state.actId` 同动作在途幂等；body 动作独立 `bodyTimer` 收尾，头动新动作不打断身体动画。
- 测试：`test_rig_lifecycle.js` 新增 5 条（17/17）；新增 `test_rig_transition_markup.py` 2 条。

**自动化测试**：
- Node **87/87**（rig_lifecycle 17/17、stage_clock 8/8）。
- Python 非 live **285 passed, 9 deselected**（11.35s）；全量 **294 passed**（45.38s，含 live 9）。

**真实 8790 验收**（PID 98470；`/tmp/hp_p69_probe.py` 前后对比 + `/tmp/hp_p69_accept.py`，headless Chromium，0 JS 报错）：
- 改动前（`/tmp/hp_p69_before_keep.out`）：说话 112 采样帧、口型 85 次开合（44 开/41 闭），可见表情切换 **28** 次（sad+talk/talk/sad 交替、blink 单帧），整脸最大单层 opacity 最低 **0.55**，低不透明帧 **44**（<0.97）。
- 改动后：可见表情切换 **5** 次（neutral→thinking→sad 叠层交接 + `blink+thinking` 叠加），说话中 `talk` 整脸 on **0** 帧；整脸 max opacity 全程 **1.0**，低不透明帧 **0**；112 帧中 111 帧底帧 sad（首帧为 speaking 刚到时 cue 未应用）；口型 86 次开合走 `#talkMouth`，说话中 mouthOn 切换 10 次。
- 在途 micro nod→tilt 接替前后矩阵折算跳变 **0.041**；重复 lean 预设 `same=true`、startTime 291.457ms 不变、currentTime 250→400ms。
- 视觉：`/tmp/hp_p69_accept.png`、`/tmp/hp_p69_mouth_close2.png`、`/tmp/hp_p69_states_sheet.png`；输出 `/tmp/hp_p69_accept.out`、`/tmp/hp_p69_result.json`。

**结论：P6.9 PASS**（独立口型覆盖层 + 表情叠层交接 + 眨眼叠加 + 平滑姿态接续 + 动作幂等；Python 294/Node 87 全绿，真实页面 0 JS 报错）。新增 D32。


## P6.10 待机静养与动作衔接（2027-01-01）

**背景/目标**：真实用户反馈待机时「头上上下下、时不时闪现 1 帧笑、动作衔接奇怪」。基线探针确认：`rig-head-blink.webp` 是闭眼大笑整脸，待机 `LIFE` 每 2.6–4.6s 轮转 5 个动作里 3 个是整头动作，`breathe` 幅度 -3px/scale 1.004，`nod` 旧关键帧双峰上下；`setTalking(true)` 在 thinking 时不取消 lifeAnim。

**实现**（红测 `ecd08f9` → 实现转绿）：
- `rig.css`：`.head[data-expr="blink"]` 双椭圆眼睑软蒙版（7.9%×4.9% @41.6% 35.3% + 8.2%×4.9% @58.4% 36.0%，82% 实心）；`breathe` 改为 `translateY(calc(var(--breath-y, -3px) * .5)) scale(1.0022)`；删除旧 `.act-*` 关键帧。
- `rig.js`：删除待机 `LIFE`/`gazeAnim`/`scheduleLife`，`headLife` 只保留倾听循环；`setTalking(true)` 无条件取消头部生活动画；`BLINKABLE` 扩为除 blink 外 11 个表情；`ACTIONS`/`MICRO`/`LISTEN` 幅度与时长收敛（nod 820ms 单次下垂、shake 820ms、think 1400ms、lean 900ms）；新增 8 个 `BODY_MOTION` 走 `charMotion` WAAPI，动作接替 `startSmoothAnim` 读矩阵续接、`bodyTimer` 收尾；头部动作开始时 `settleMicro` 140ms 收拢在途 micro，`headActionActive()` 期间拒绝新 micro。
- `index.html`：静态资源 `?v=20270101-12`。
- 测试：`test_rig_lifecycle.js` 19/19；Node 89/89；Python 非 live 288；全量 297（49.36s，含 live 9）。

**真实 8790 验收**（重启 PID 1752；`/tmp/hp_p610_idle_accept.py`、`/tmp/hp_p610_accept.py`，0 JS 报错）：
- 待机 12.5s：自动眨眼 3 次全叠 neutral（`base=neutral`），smile 帧可见 0 帧（基线每次眨眼整脸闪笑）；`headLife/faceGaze/headWrap/microWrap` 动画 **0** 次（基线 16s 内 4 次眨眼 + 4 次整头 life/gaze）；呼吸 `translateY -1.4~0 / scale 1~1.0022`，`faceGaze` top 峰峰值 **2.62px**。
- 真实安慰回合：60ms `think`（`headWrap` 1400ms）→ 5887ms 说话 → 5914ms `sad` → 6610ms `lean`（`charMotion` WAAPI 900ms）→ 7759ms 停声 → 7762ms `nod`（`headWrap` 820ms，单次下垂关键帧）→ idle；全程无待机/倾听整头动画，0 JS 报错。
- 接替：lean@300ms `scale 1.02871/ty 3.54401` → sway@35ms `1.02867/3.53919`（平移差 0.005px，无回弹）；micro nod@167ms → 头部 nod：microWrap 140ms 收拢到 none，随后 `micro:tilt` 未产生新动画。
- 视觉：`/tmp/hp_p610_accept.png`、`/tmp/hp_p610_face_zoom.png`（7 表情眼睑特写）、`/tmp/hp_p610_blink_sheet.png`。

**结论：P6.10 PASS**（待机静养 0 整头动画、眨眼眼睑蒙版不闪笑、动作单峰舒缓且可平滑接替；Python 297/Node 89 全绿，真实页面 0 JS 报错）。新增 D33。


## P6.11 对话表情基线与余温回落（2027-01-01）

**背景/目标**：用户反馈刚打开咧嘴笑、说完保持最后表情尴尬。把面对面聊天的在场景节奏抽成 `presence.js`：neutral 基线、长思考 2.6s 回神、说完按情绪 0.9–2.0s 余温回 neutral、取消跨轮 mood、新轮/倾听/停止取消旧定时器。

**实现**（红测 `e87ff21` + 对齐 `1119fbb` → 实现转绿）：
- 新增 `app/static/presence.js`（UMD 纯逻辑，7 条 Node 单测）；`rig.js` 初始/init/呼吸兜底 neutral；`index.html` 初始 on 帧/状态文案 neutral、先加载 presence.js、资源 `?v=20270101-13`。
- `app.js`：`presence` 实例 + `applyRig` 统一入口；`submitChat`/`status:thinking`/`resume.ok` 驱动 thinking，音频真正开播 `onPlayStart`/`onplay` 才 `enterSpeaking`，`status:idle` 驱动余温，倾听/审批/stop/resume.miss 各自接管。
- `director.py`：删除 `MOOD_*`/`_mood`/`_remember_mood` 跨轮染色；中性无规则默认 `neutral`（保留规则与显式合法 emote）。`stage_rules.py` 两处兜底改 neutral。
- 测试：Node **96/96**（presence 7/7、rig_lifecycle 19/19）；Python 非 live **290 passed, 9 deselected**（11.40s）；全量 **299 passed**（58.37s，含 live 9）。

**真实 8790 验收**（重启 PID 5388；`/tmp/hp_p611_accept.py`，0 JS 报错）：
- 初始：386ms 连接、emote「平静 neutral」、head=neutral、smileOn=false；待机 3.2s 状态不变，3176ms 一次眨眼叠 neutral，smile opacity 0。
- 安慰回合：click 3411 → 3480 think → 6080 等待回 neutral（+约 2.6s，旧版会冻到 10s 后开播）→ 10063 TTS `sad@0/lean@3` → 10071 开播应用 sad → 10772 lean → 11924 nod+idle → 13931 neutral（idle +2007ms）。
- 中性话题：click 14426 → 17031 等待回 neutral（+2605ms）→ 20456 status:speaking（TTS 未到，无提前清等待）→ 21930 TTS `neutral@0` → 24853 idle；14426 之后 0 次 sad 应用，旧情绪不跨轮。
- 问候：click 26579 → 29181 等待回 neutral → 32403 TTS `smile@0/nod@0` → 32609 smile+nod → 33544 idle → 34951 neutral（idle +1407ms）。
- 视觉：`/tmp/hp_p611_initial.png`、`/tmp/hp_p611_accept.png`；输出 `/tmp/hp_p611_accept.json`、`/tmp/hp_p611_accept.log`。

**结论：P6.11 PASS**（neutral 基线不尬笑、长等待回神、说完余温回落、跨话题不带旧情绪；Python 299/Node 96 全绿，真实页面 0 JS 报错）。新增 D34。

## P6.12 闲时自处小活动（2027-01-01）

**背景/目标**：用户反馈闲下来没事做；在现有仅头帧+肩颈身体素材下，做低频、一次性、可随时打断的闲时小活动（想事情/打盹/伸懒腰），避免回到待机整头乱动。

**实现**（红测 `80db876` → 实现转绿）：
- 新增 `app/static/idle.js`（UMD 纯逻辑，8 条 Node 单测）：首次 9–14s、间隔 16–32s、hold 3.0/3.2/2.6s、相邻不重复、`canRun=false` 4s 重试、`arm()` 幂等、`wake()` 清全部定时器。
- `presence.js` 新增 `enterIdleActivity()`（9 条单测）；`rig.js` 新增 `IDLE_MOTION.stretch`、`fx:null` 静音动作、`playIdleMotion`、`stopIdlePresentation`（20 条单测）；`app.js` 接入调度与互动/语音/连续/断线互斥；`index.html` 加载 `idle.js?v=20270101-14`。
- 测试：Node **107/107**（idle 8/8、presence 9/9、rig_lifecycle 20/20）；Python 非 live **291 passed, 9 deselected**（11.45s）；全量 **300 passed**（47.10s，含 live 9）。

**真实 8790 验收**（重启 PID 8104；`/tmp/hp_p612_accept.py`，仅固定 idle 随机序列、保留默认时间参数，0 JS 报错）：
- 9032ms `think` → 思考脸+托腮、fx 0、无 smile；12042ms 回 neutral。
- 28044ms `doze` → 困倦脸+打盹、fx 0、`charMotion` 动画运行；31252ms 回 neutral。
- 47261ms `stretch` → 表情/动作状态条不变，`charMotion` 动画矩阵 `scale≈1.006 rotate≈-0.3° ty≈-2.5px`（226 次采样）；49862ms 结束动画归 0，回 neutral。
- 65863ms 第 4 次 `think`，66228ms 发消息立即 `idle:stop` 收回并进入真实回合；回合结束 83078ms「平静 neutral」；+3s 无新 idle apply（5→5）。
- 视觉：`/tmp/hp_p612_think.png`、`/tmp/hp_p612_doze.png`、`/tmp/hp_p612_stretch.png`、对比图 `/tmp/hp_p612_compare.png`；输出 `/tmp/hp_p612_accept.json`、`/tmp/hp_p612_accept.log`。

**结论：P6.12 PASS**（闲时自处有呼吸感、不重复、不弹多余特效、任何互动立即收回；Python 300/Node 107 全绿，真实页面 0 JS 报错）。新增 D35。


## P6.13 口语 STT 升级：项目内直连 faster-whisper small（2027-01-01）

**背景/目标**：用户反馈口语语音转文字一堆错别字、甚至语意错误。旧链路走 Hermes 全局 `stt.local.model=base`（且语言为空触发自动检测）；本节点改为项目内直连 `small` + 显式 `zh` + `beam 3` + VAD + `condition_on_previous_text=False` + `local_files_only=True` + OpenCC t2s，缺失回退 `base`，不改 Hermes 配置。

**选型基准**（6 条 16k 单声道 TTS 口语样本 s0–s5，5–7s；n0–n5 为叠加 12dB 白噪版；同用项目 `transcribe_file` + opencc 后处理）：

| 模型 | 干净 CER | 噪声 CER | 平均耗时（干净 / 噪声） |
| --- | --- | --- | --- |
| `base`（旧默认） | 9.32% | 14.18% | 608ms / 520ms |
| `small`（新默认，beam 3） | **2.99%** | **7.09%** | 1534ms / 1441ms |
| `large-v3-turbo`（已放弃） | 4.14%* | — | ~5700ms |

\* turbo 为早期对照（原始 CER），更慢且语义错更糟（「网又断了」→「是不是往右断了」），不采用。`small` 同类错误从「晚饭都没赶上→改善」「瞅瞅→丑丑」「网又断了→网友断了」「你先听我说完→你先替我说完」「一会儿得出去→一会儿图腾得出去」降为少量「拖到→托到」「冻感冒→动感冒」。beam 1 更快但把「微信语音」听成「微信女音」；beam 5 噪声 CER 与 beam 3 持平但更慢；`initial_prompt` 实测会丢首句，不加。

**自动化**：红测 `b49ce45`；`test_stt.py` **9 passed**（7 非 live + 2 live）；live 25 字 `今天天气不错…` 相似度 **1.000**、1749ms（含首次加载）；live 口语长句相似度 **0.961**、1959ms（含首次加载；输出「哎,我跟你说啊,昨晚上我本来想早点睡,结果刷手机刷到凌晨一点多,今儿早上差点没起来。」）。Python 非 live **295 passed, 10 deselected**；live 全套 **10 passed, 295 deselected**；Node **107/107**。合并全量一次 304 passed / 1 failed（已知偶发 `test_live_stop_run` 状态竞争，单跑与 live 全套通过）。

**真实 8790 验收**（PID 12690；日志 `STT 模型已加载: small（cpu_threads=8, compute=int8, language=zh）`、`STT warm-up done in 475ms`）：
- 真实 WS `/ws?client_id=p613-accept`，`voice.start → voice.chunk(base64) → voice.end`：
  - 干净样本 s1（179,022 bytes，约 5.6s）：**1364ms** 返回 transcript「你帮我瞅瞅呗 我这个微信语音怎么半天发不出去啊 是不是网又断了」——逐字正确。
  - 12dB 白噪样本 n1（178,988 bytes）：**1364ms** 返回「你帮我瞅瞅呗 我这个微信语音怎么半天发不出去啊 是不是网就断了」——仅「又→就」1 字差异。
- 页面冒烟（`/tmp/hp_p613_page_check.py`）：`已连接 · Hermes`、`sendBtn.disabled=false`、全部脚本 `?v=20270101-14`、window 异常 0、CDP 异常 0。

**结论：P6.13 PASS**（干净 CER 9.32%→2.99%，噪声 14.18%→7.09%；真实 WS 5.6s 口语 1.36s 返回且语义保留；代价是平均 +0.93s，可用 `HERMES_PERSON_STT_MODEL=base` 或 `HERMES_PERSON_STT_BEAM=1` 自行换速度）。新增 D36。


## P6.14 评估：TinyASR 同题盲测（2027-01-02，不改默认引擎）

**目的**：验证 Telegram TinyASR（v10，Apache-2.0，INT4 Zipformer，中文包 35.5MiB 压缩）能否在中文口语上优于当前 `faster-whisper small`，并比较延迟、内存、接入成本。构建方式：Rust 1.101.0 `cargo build --release --features c-api` + `cdylib`，通过 ctypes 加载；模型来自 `TelegramMessenger/TinyASR`（hf-mirror）：`zh.tzf`（48MB 解压）+ `silero_vad.onnx` 2.1MB + `tinypar.tpar` 0.79MB，参数 `zh-Hans` / beam 4 / 4 threads。

**同题基准（6 条 5–7s TTS 口语样本 s0–s5 + 12dB 白噪 n0–n5，CER 去标点空白）**

| 场景 | TinyASR beam4（CER / 耗时） | TinyASR beam1（CER / 耗时） | faster-whisper small（CER / 耗时） |
| --- | --- | --- | --- |
| 干净 6 条 | **2.39%** / **87.0ms** | 2.39% / 50.5ms | 2.99% / 1504.8ms |
| 12dB 白噪 6 条 | **2.93%** / **76.7ms** | 2.93% / 49.4ms | 7.09% / 1375.6ms |
| 6dB 白噪 6 条 | **6.88%** / 73.4ms | — | 13.05% / 1376.2ms |
| 0dB 白噪 6 条 | **15.46%** / 73.3ms | — | 25.48% / 1285.5ms |
| -24dB 低音量 6 条 | **2.39%** / 78.2ms | — | 3.42% / 1356.3ms |
| 4 音色/东北口音 12 条 | **6.93%** / 78–116ms | — | 7.28% / 1484–1671ms |

（Tiny 耗时为纯 file 推理，不含 WAV 加载/解码；small 耗时为项目 `transcribe_file` 含文件解码的实测。内存 RSS：Tiny 130.2MB vs small 956.8MB；冷加载 Tiny 83–99ms vs small 464ms。端到端含 `decode_audio`：s0.wav 99.0ms / s0.webm(opus) 101.8ms，文本一致。）

**发现**：TinyASR 在中文口语准确率（尤其噪声下）和速度/内存/磁盘全面占优；beam4 与 beam1 在这批样本 CER 相同，beam1 再快约 40%。多音色测试中两边都未攻克「今儿天真够冷」句的「今儿天」；整体 Tiny 略胜但差距不大。局限：没有真实麦克风/用户本人音色样本，AI 合成噪声不能完全替代真实环境噪声；接入需自行构建 Rust 动态库并管理模型缓存。

**结论**：P6.14 评估通过，具备替换/新增引擎价值；但按约定本轮不改产品代码与默认 STT。建议 P6.15 按测试先行增加 `HERMES_PERSON_STT_ENGINE`（默认仍 faster_whisper，`tinyasr` 可选，缺失回退 small/base），并用真实 8790/8791 WS 与用户真实录音复验后再决定是否切默认。详见 D37。


## P6.15 可选 TinyASR 引擎接入与真实 8791 WS 验收（2027-01-02）

**目标**：把 P6.14 评估通过的 TinyASR v10（中文包 `zh.tzf` + `silero_vad.onnx` + `tinypar.tpar`）接成可选本地 STT 引擎，默认仍为 faster-whisper small；支持 `HERMES_PERSON_STT_ENGINE=tinyasr|auto`、缺失/异常自动回退，并用真实 8791 WS 语音链路验收。

**实现**：
- `app/config.py`：`DEFAULT_STT_ENGINE="faster_whisper"`、`STT_ENGINE_CHOICES=("faster_whisper","tinyasr","auto")`、`DEFAULT_TINYASR_BEAM=4`；`HERMES_PERSON_STT_ENGINE` / `HERMES_PERSON_TINYASR_DIR`（默认 `app/cache/tinyasr`）/ `HERMES_PERSON_TINYASR_BEAM`；engine 大小写/连字符归一，非法值回默认；beam 非法/≤0 回 4；线程复用 `HERMES_PERSON_STT_THREADS`（>0 否则 4）。
- `app/tinyasr_stt.py`：ctypes 封装（全部 argtypes/restype 显式声明，含 `tinyasr_free`）；仅接受有 `libtinyasr.dylib`/`.so` + `zh.tzf` + `silero_vad.onnx` 的目录（tinypar 可选）；模型按 `dir:threads` 缓存；`decode_audio` 解码任意音频为 16k 单声道 float32；file API `zh-Hans` / beam 4 / 4 线程；`join_words` 拼接；`transcribe_file` 返回原始文本（交 `app.stt` 做 OpenCC）。
- `app/stt.py`：`faster_whisper` 默认不探测 TinyASR；`tinyasr` 缺失/异常 warning 后回退 faster-whisper small→base；`auto` 可用时优先 TinyASR、不可用时静默回退；空转写不触发回退；结果统一 OpenCC `t2s`；`reset_model_cache` 同时清 tinyasr 缓存。
- `scripts/install_tinyasr.sh`：固定 `TINYASR_REF=82df8aa`，`cargo build --release --features c-api`（Cargo.toml 加 `cdylib`），经 `hf-mirror.com/TelegramMessenger/TinyASR` 按 `models.json` 选 ≤v10 的 `zh-Hans`/`silero-vad`/`tinypar`，安装到 `app/cache/tinyasr`，写 `manifest.json` 并校验 `tinyasr_version()`。实跑：编译 9.16s，安装后 `libtinyasr.dylib` 1.1MB、`zh.tzf` 48MB、`silero_vad.onnx` 2.1MB、`tinypar.tpar` 790KB，API v10，源提交 `82df8aa`。

**自动化**：
- 红测 `c82216a`（`app/tests/test_stt_tinyasr.py` 14 非 live + 1 live）→ 实现转绿；STT 相关非 live **21 passed, 3 deselected**。
- 全量 Python 非 live：**309 passed, 11 deselected**（11.38s）；live：**11 passed, 309 deselected**（43.60s）；Node **107/107**（142.8ms）。
- live TinyASR：mp3 口语样本转写相似度 **1.000**，耗时 **367ms**（含首次加载与 mp3 解码；P6.13 small 同链路约 1749–1959ms 含首次加载）。

**真实 8791 验收**（`HERMES_PERSON_STT_ENGINE=tinyasr`，启动 PID 61704，`/tmp/hermes-person-p615.log`）：
- 预热：`TinyASR 模型已加载: .../app/cache/tinyasr（api=v10, lang=zh-Hans, beam=4, threads=4, para=True）`，`STT warm-up done in 221ms`（P6.13 small 为 475ms）。
- 真实 WS `/ws?client_id=p615-accept`，`voice.start → base64 voice.chunk → voice.end`：

| 样本 | 字节 | `voice.end`→`transcript` | 服务端 `STT ok` | 转写文本 |
| --- | --- | --- | --- | --- |
| s1 干净（约 5.6s） | 179,022 | **78ms** | 77ms | 你帮我瞅瞅呗，我这个微信语音怎么半天发不出去啊？是不是网又断了？ |
| n1 12dB 白噪 | 178,988 | **83ms** | 83ms | 你帮我瞅瞅呗，我这个微信语音怎么半天发不出去啊？是不是网又断了？ |

对比 P6.13 的 8790 small 同两样本 1364ms、n1 有「又→就」1 字差：P6.15 约 **17×** 提速，且干净/噪声均逐字正确。页面加载冒烟（`/tmp/hp_p615_page_check.py`）：`已连接 · Hermes`、`sendBtn.disabled=false`、window 异常 0、CDP 异常 0。

**结论：P6.15 PASS**。默认仍 `faster_whisper small`（行为不变），`tinyasr`/`auto` 可按需启用并自动回退；真实 8791 WS 语音 78–83ms 返回且逐字正确；Python 320（309 非 live + 11 live）/Node 107 全绿，真实页面 0 JS 报错。真实麦克风/用户本人音色样本仍待提供后再决定是否切默认。详见 D38。


## P6.16 网页 STT 引擎下拉框与真实 8791 验收（2027-01-02）

**目标**：在网页输入框上方加「语音识别」下拉框，可不重启地切换当前会话 STT 引擎（`faster_whisper small` / `TinyASR` / `auto`），偏好存浏览器 localStorage，不改 Hermes/全局配置。

**实现**：`app/config.py` 新增 `normalize_stt_engine()`；`app/server.py` 新增 `ChatSession.stt_state()` / `set_stt_engine()`（`replace` 只换当前会话 settings）、`hello.stt_engine` 偏好、`hello.ok.stt`、WS `stt.set` → `stt.state` / `stt.error`；`app/static/index.html` 增加 `.voice-options`（`#sttEngine` 三选项 + `#sttNote`，连接前禁用）+ mini 紧凑样式，静态资源版本 `20270102-15`；`app/static/app.js` 应用 `hello.ok.stt`、`change` 发 `stt.set`、`stt.state` 存 localStorage、断线禁用、重连 hello 带偏好、`stt.error` 回退提示。

**自动化**：新 `app/tests/test_stt_engine_ui.py` 8 条红测（`b02aaff`）→ 转绿；Python 非 live **317 passed / 11 deselected**（11.5s），live **11 passed / 317 deselected**（38.5s），合计 **328**；Node **107/107**（140ms）。

**真实 8791 验收**（PID 66434，启动 env 默认 `faster_whisper`，TinyASR 已装；`/tmp/hermes-person-p616.log`）：
- 启动：`STT 模型已加载: small`，预热 574ms。
- WS `/tmp/hp_p616_ws_accept.py`：
  - `hello.ok.stt = {engine: faster_whisper, choices: [faster_whisper, tinyasr, auto], tinyasr_available: true}`
  - `stt.set tinyasr` → s1 干净 5.6s（179,022 bytes）：`voice.end`→`transcript` **224ms**（TinyASR 首次冷加载，日志 `TinyASR 模型已加载 ... api=v10`、`STT ok 224ms`），逐字正确；
  - `stt.set auto` → n1 12dB 噪声（178,988 bytes）：**85ms**（日志 `STT ok 85ms`），逐字正确；
  - 非法 `stt.set whisper-turbo` → `stt.error`，随后 `hello.ok.stt.engine` 仍为 `auto`；
  - 新连接 `hello{stt_engine:"TinyASR"}` → `hello.ok.stt.engine="tinyasr"`（归一 + 应用）。
- 页面 CDP（`/tmp/hp_p616_page_check.py`，headless Chromium，0 window/CDP 错误；截图 `/tmp/hp_p616_accept.png`）：初始下拉框 `faster_whisper`/提示 `faster-whisper small`/localStorage 空 → 选 `TinyASR` 提示 `TinyASR 已就绪`、localStorage `tinyasr` → 清 `sessionStorage.hp_client_id` 后刷新（全新服务端会话）仍自动恢复 `TinyASR`（日志 `ws stt.set engine=tinyasr`）→ 切 `auto` 提示 `优先 TinyASR`。
- `?mini=1` CDP（`/tmp/hp_p616_mini_check.py`，截图 `/tmp/hp_p616_mini.png`）：同样流程全过，下拉框/提示单行紧凑显示，0 JS 报错。

**结论：P6.16 PASS**。详见 D39。
