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
