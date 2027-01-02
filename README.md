# Hermes Person

### 让 Hermes 从聊天框里走出来——会说话、有表情、会看你眼色的 2D 陪伴端

![Hermes Agent 陪伴端](https://img.shields.io/badge/Hermes%20Agent-companion-2f6f5e?style=flat-square)
![形态](https://img.shields.io/badge/%E5%BD%A2%E6%80%81-Web%20%C2%B7%20Electron%20%E5%B0%8F%E7%AA%97%20%C2%B7%20Dashboard%20%E6%8F%92%E4%BB%B6-c47a4a?style=flat-square)
![语音](https://img.shields.io/badge/%E8%AF%AD%E9%9F%B3-%E6%8C%89%E4%BD%8F%E8%AF%B4%E8%AF%9D%20%C2%B7%20%E8%BF%9E%E7%BB%AD%E5%AF%B9%E8%AF%9D%20%C2%B7%20%E6%B5%81%E5%BC%8F%20TTS-8b5cf6?style=flat-square)
![测试](https://img.shields.io/badge/tests-328%20passed-brightgreen?style=flat-square)
![License](https://img.shields.io/badge/license-Apache--2.0-blue?style=flat-square)

> 你跟她说话，她不会只回你一行冷冰冰的字：
> 先托腮想一想，再开口逐句说给你听，嘴型跟着声音开合；开心会蹦一下，被夸会害羞，要动你的文件时会歪着头等你点「允许」；想插话时直接开口，她会停下来听你说。

**Hermes Person 不重造 Agent，只给 Hermes 一张「看得见的脸」。** 对话、工具、技能、记忆、会话、审批全部走 Hermes Gateway 的原生能力；它只负责把 Hermes 的事件流翻译成 2D 表情、动作和声音，并提供三种随手可用的形态：

| 形态 | 怎么打开 | 适合什么时候 |
| --- | --- | --- |
| **独立网页** | `http://127.0.0.1:8790` | 第一次体验、全屏聊天 |
| **Electron 置顶小窗** | `cd desktop && npm start` | 陪在屏幕角落，随时说两句 |
| **Hermes Dashboard 插件** | 侧栏「陪伴端」 | 本来就用 Dashboard 管 Hermes |

![Hermes Person 界面](docs/assets/hero.png)

**给谁用**：想让 Hermes 从终端里「活过来」的人；喜欢 2D 立绘陪伴感、又不想牺牲 Agent 真实能力的人；想给工具调用过程配一个看得见的交互界面的人。

---

## 🚀 30 秒开始

**前提**：本机已安装并运行 [Hermes Agent](https://github.com/NousResearch/hermes-agent)，Gateway / API Server 在线（默认 `127.0.0.1:8642`，`~/.hermes/.env` 里有 `API_SERVER_KEY`）。

**方式 A：把这句话丢给你的 Hermes Agent**

> 帮我把 https://github.com/Glittering/hermes-person 跑起来：先读 README，在仓库根目录运行 `bash app/run.sh`，确认 `http://127.0.0.1:8790/api/health` 返回 `ok: true`，然后打开 `http://127.0.0.1:8790` 告诉我。

**方式 B：自己敲三行**

```bash
git clone https://github.com/Glittering/hermes-person.git
cd hermes-person
bash app/run.sh          # 自动复用 ~/.hermes 安装环境里的 venv Python
```

打开 <http://127.0.0.1:8790>。第一次按住说话或点「连续」开启连续对话时，浏览器会询问一次麦克风权限。

> 找不到 Hermes 的 Python？用 `HERMES_PY=/path/to/python bash app/run.sh` 指定一个装有 `fastapi`、`uvicorn`、`yaml`、`edge_tts`、`faster_whisper` 和 `huggingface_hub` 的环境（复用 Hermes 的 venv 最省事）。
>
> **STT 模型**：默认用本机缓存的 `faster-whisper small`（约 473MB，口语识别比 `base` 准很多）。没缓存会自动回退 `base` 并在启动日志警告准确率下降；可提前用国内镜像下载（`HERMES_PY` 换成你的 Hermes venv Python）：
>
> ```bash
> HF_ENDPOINT=https://hf-mirror.com HF_HUB_DISABLE_XET=1 "$HERMES_PY" -c "from huggingface_hub import snapshot_download; snapshot_download('Systran/faster-whisper-small', allow_patterns=['config.json','model.bin','tokenizer.json','vocabulary.txt'])"
> ```
>
> **可选 TinyASR 本地引擎（P6.15，默认未启用）**：中文包约 48MB、纯推理 77–87ms（5–7s 口语样本）、12dB 噪声下更准，但需要本机有 Rust 工具链构建一次动态库。安装脚本会把 `libtinyasr.dylib/.so`、`zh.tzf`、`silero_vad.onnx`、`tinypar.tpar` 装到 `app/cache/tinyasr`（已 gitignore，不改全局配置）：
>
> ```bash
> bash scripts/install_tinyasr.sh                     # 需要 cargo（Rust），模型默认走 hf-mirror
> HERMES_PERSON_STT_ENGINE=tinyasr bash app/run.sh    # 指定 TinyASR；缺失或加载失败自动回退 faster-whisper small→base
> HERMES_PERSON_STT_ENGINE=auto bash app/run.sh       # 有 TinyASR 就优先用，没有则静默用 faster-whisper
> ```
>
> 也可以直接在网页输入框上方的「语音识别」下拉框切换 `faster-whisper small` / `TinyASR` / `自动（优先 TinyASR）`：只改当前浏览器会话的引擎（WebSocket `stt.set` → `stt.state`），偏好记在 localStorage，刷新或重连自动恢复；不改 Hermes，也不用重启服务，非法值服务端拒绝并保持原引擎。

---

## ✨ 先玩这 4 个，就懂它和普通聊天框的区别

### 1）让她一边说、一边演

- **对她说**：「害羞地夸我一句。」
- **你会看到**：托腮思考 → 歪头 + 害羞表情 → 气泡逐字出现并朗读，嘴型跟着声音开合 → 播完点头、回微笑。气泡和朗读里不会漏出 `[emote:shy][act:tilt]` 这类控制标签。
- **这说明**：模型只负责说干净台词，服务端具身导演按语义生成带词句锚点的分镜，前端跟真实音频播放时钟执行；不是随机切图，也不依赖模型自己写舞台标签。

### 2）看她把 Hermes 的工具执行「演」出来

- **对她说**：「用终端命令查一下现在几点。」
- **你会看到**：工具行显示 `terminal · date ...`，角色凑近（`lean`）；结果回来后继续播报并点头。
- **这说明**：Hermes 的工具事件被实时翻译成细分动作——`terminal → 凑近`、`read_file / web_search → 探头`、`image_gen → 星芒`……

### 3）审批不再藏在黑盒里

- **对她说**：「在桌面建一个 `AGENTS.md`，写入一行 hello。」（受保护文件，会触发 Hermes 审批）
- **你会看到**：角色歪头，聊天窗弹出审批条，**允许本次 / 拒绝** 两个按钮。允许后继续执行；拒绝后她会告诉你被拦截；等待时点「停止」会关闭审批并回到待机。
- **这说明**：没有绕过 Hermes 的权限体系，只是把原生 `approval.request` 变成了看得见、点得到的交互。

> 小提示：同一个 Hermes 会话里拒绝过某次写入后，再催她重试，模型可能直接放弃；想重新测试审批，刷新页面/新开一轮对话或换个会话即可。

### 4）点「连续」，直接开口聊，还能插话

- **操作**：点输入框旁麦克风右边的 **连续**（变绿即开启），不用按住，直接说；说完停一下她会自动识别并回复。她说话时直接开口就能打断，她会停下来听你这段，说完自动接上。再点一次「连续」关闭。
- **你会看到**：右上角提示变成「连续对话中 · 请说…」→ 你一开口变「听你说…」，按钮变橙色、底部实时电平条跟着声音跳动；浏览器标签标题前会出现 `[连续]` / `[听你说]`；她回复时提示「回复中…（可直接开口打断）」。短于约 0.4 秒的「嗯」「你好」会提示「刚才太短了，请再说一次」；提交后若转写超过 20 秒还没回来会提示「识别超时了，请再说一次」并自动回到待机，不会卡在「识别中…」。
- **小提示**：建议戴耳机——外放时她的声音可能被麦克风录回去误触发打断（已做浏览器回声消除约束 + 仅播放期提高门限 + 播完 400ms 回声尾保护，但不同设备外放效果不一）。**环境背景音（电视、影视对白、旁人说话）也会被当成你说的自动提交**，不用时请点一下「连续」关掉；排查问题时可看运行日志里的 `[hermes-person]` 行（`voice.start` / `voice.end bytes` / `STT ok 耗时` / `playback.done`）。

![连续对话：播报中开口打断后自动接下一轮](docs/assets/continuous.png)

---

## 🎭 她会什么

| 能力 | 细节 |
| --- | --- |
| **2D 分层立绘** | 13 张 webp 素材：身体 + 12 个头部表情帧（含 `talk` 说话帧与 `blink` 眨眼）；12 个动作、9 种特效、头部倾角 `-16° ~ 6°`；纯前端 `rig.js`/`rig.css`，无第三方动画库 |
| **事件驱动表演** | 思考时托腮、工具调用时凑近/探头、说完点头；失败时无语 + 汗滴；全部映射自 Hermes 事件流，状态机统一管理 |
| **模型标签协议** | 模型可输出 `[emote:happy][act:bounce][fx:sparkle]` 主动表演；白名单校验 + 流式剥离，不污染气泡和 TTS |
| **流式文字对话** | 走 Hermes Gateway Runs API（`/v1/runs` + SSE）；支持停止、连续发消息、会话续聊；聊天记录存 `localStorage`，刷新后还在 |
| **按住说话** | 浏览器录音（`webm/opus` 分片上传）→ 项目内直连本地 STT（默认 `faster-whisper small`，可选 `TinyASR`）+ OpenCC 繁转简 → 自动作为消息发给 Hermes；真实口语语音（约 5.6s / 179KB）松手到收到转写实测 **1.36s**（small）/ **0.08s**（TinyASR P6.15 8791 WS），口语 CER 从 `base` 的 **9.3% → 3.0%**（TinyASR 同题 2.4%、12dB 噪声 2.9%） |
| **连续对话（P4.3）** | 麦克风右边的「连续」开关：长驻麦克风 + WebAudio 能量 VAD 自动断句（开口 160ms 确认、静音 700ms 且累计语音 ≥400ms 自动提交，覆盖「你好」等短句、单段 ≤15s 兜底），录成 WAV 走现有本地 STT → Hermes → 流式 TTS 闭环；播报期才抬高起始门限 ×2.2 防回声（停播后再守 400ms 回声尾），思考/识别期恢复正常门限可轻声插话；开口即发 `stop` 打断并进入下一轮；按钮底部实时电平条、标签标题 `[连续]`/`[听你说]`、太短/识别超时明确提示并自动恢复；关闭/断线自动释放麦克风 |
| **流式语音播报** | 首段按 ≥6 字逗号子句即时切出抢首声；后续按整句合成保留自然语调（长句 ≥16 字才保底在逗号切）；WebAudio 整段解码后裁掉首尾静音（每段省约 1.0s），按逗号 220ms / 句号 460ms 自然停顿；嘴型由真实音频驱动，打断先 25ms 淡出再放弃未播；**文字→首声实测 1.26–1.68s**（门槛 ≤2.5s），首声可在文本生成完成前开始；edge_tts 首块前偶发失败/3s 超时先在进程内快速重试一次，无终止符残尾静默 0.9s 提前合成；**P4.5 起维护 Edge TTS 长连接池**（启动/聊天/录音时后台预握手，合成直接复用热连接，省掉每次约 0.8s 握手，热连接首块 0.20–0.30s，隔离真机文字→首段 **0.42s**）；**P4.6 起语气波浪号 `~`/`～` 视同句末即时切句**（数字/字母范围 `10~20`、`a~b` 不误切），「好呀~」这类短回复文字→首段 **0.37–0.43s** |
| **工具细分表演** | `terminal → lean`、`read_file / search_files / web_search → peek`、`write_file / patch → nod`、`browser → thinking`、`image_gen → sparkle`；未命中的工具默认 `lean` |
| **审批展示** | `approval.request` 弹审批条 + 歪头；`approval.respond` 支持 Hermes session-authority 严格响应体与 legacy 两种格式；允许 / 拒绝 / 停止后状态正确回落 |
| **断线兜底（P4.7）** | 页面打开即常驻 WebSocket（`connect()` 无需交互）：建连后立即启动心跳，每 **15s** 发 `ping`，**5s** 内无任何回包/消息即判死，强制断开旧连接并 **0ms 即时重连**；普通断线保留 0.5/1/2/5s 退避；`online` / 切回前台 / bfcache `pageshow` 时立即探活或立即重连（不等退避）；重连 `hello.ok` 后自动 `resume` 续传上一轮回复与 `playback.done`；刷新后自动续聊；Electron 打开时若 8790 未启动，会显示透明离线页并每 1.5s 探测 `/api/health`，服务起来自动进入 |
| **不污染全局** | 插件只注册一个 Dashboard 标签页，不改 Hermes 人格、不挂工具/钩子、不注册开机自启 |

---

## 🖥 三种形态，怎么顺手怎么来

### 1）独立网页

```bash
bash app/run.sh
# 打开 http://127.0.0.1:8790
```

最完整、最适合第一次体验：左边立绘，右边聊天窗，底部输入框 + 按住说话 + 连续对话开关 + 停止按钮。

![独立网页](docs/assets/web.png)

### 2）Electron 置顶小窗

```bash
bash app/run.sh                 # 先起 8790 后端
cd desktop
npm install
npm start
```

- 420 × 700 无边框、透明圆角、始终置顶（floating 层级）、可拖拽（顶部栏和立绘区域）
- 可最小化；点右上角 × 即退出应用；不注册开机自启
- `HERMES_PERSON_URL=http://127.0.0.1:9000/ npm start` 可切后端地址（会自动追加 `?mini=1`）
- 国内下载 Electron 慢：`ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/ npm install`

<p align="left">
  <img src="docs/assets/mini-window.png" alt="Electron 置顶小窗" width="320" />
</p>

### 3）Hermes Dashboard 插件

```bash
bash scripts/install_dashboard_plugin.sh   # 复制到 ~/.hermes/plugins/hermes-person 并启用
hermes dashboard --no-open --skip-build    # 启动 Dashboard（默认 9119）
```

打开 Dashboard 终端里给出的一次性登录链接，左侧栏 **Plugins → 陪伴端**，或直接访问 `http://127.0.0.1:9119/hermes-person`。插件用原生 Dashboard manifest 注册标签页，iframe 直连本机 8790；工具栏支持「刷新」与「新窗口打开」。

![Hermes Dashboard 插件](docs/assets/dashboard.png)

> Hermes v1.1.2 顶部会提示 Dashboard 已弃用、推荐 Gateway Webapp；当前 Dashboard 与插件仍正常工作，Webapp 版适配尚未做（见「已知边界」）。
>
> 卸载：`hermes plugins disable hermes-person`，再删除 `~/.hermes/plugins/hermes-person`。

---

## 🆚 和普通聊天套壳有什么不同

| | 普通聊天页面 | Hermes Person |
| --- | --- | --- |
| **对话内核** | 自己接 API，工具/记忆/技能另配 | 直接走 Hermes Gateway Runs API，和 CLI 同一个 Agent 内核：工具、技能、记忆、cron、会话原样可用 |
| **语音** | 打字，或外挂一个 TTS | 按住说话 + 连续对话（VAD 自动断句/开口打断）+ 按句流式 TTS + 音量口型 |
| **工具调用** | 一行状态，或者看不到 | 工具事件 → 细分表情动作 + 工具行 + 完成/报错反馈 |
| **审批** | 后台黑盒 / 命令行 | 歪头等待 + 审批条（允许本次 / 拒绝 / 停止关闭） |
| **角色表演** | 固定头像或没有 | 2D 分层立绘 + 情绪底色保持 + 服务端具身导演分镜（模型只说干净台词，服务端按语义生成锚点分镜，前端跟音频时钟执行）+ Edge WordBoundary 词级对齐（缺省回退有效字比例估时）+ 跨轮情绪余韵 + 句级微动作 + 审批点头/摇头 |
| **桌面存在感** | 浏览器标签页 | 透明置顶小窗 + Dashboard 原生标签页 |

---

## 📊 实测与工程质量

所有数字均来自本机实测（MacBook Air M4 24G / macOS / Hermes v1.1.2），原始记录在 [`docs/perf.md`](docs/perf.md)：

| 指标 | 实测 |
| --- | --- |
| 首句文本出现 → 首声播放 | **1.26–1.68s**（P4.1–P4.1.2 真实浏览器实测；随首子句合成/网络波动，验收门槛 ≤ 2.5s） |
| 子句间停顿（逗号 / 句号） | 约 **222ms / 461ms**（P4.1.1/P4.1.2 实测；裁掉每段约 1.0s 首尾静音，旧版每标点约 1.1s 死静音） |
| 3 句含逗号回复的分段 | **4 段**（首段快切 + 3 个完整句，句内逗号保留自然语调；旧逐逗号切法 9 段） |
| 打断淡出 | **25ms** GainNode 线性淡出（Safari 实测 35ms 内 RMS 归零，Chromium 0 JS 报错） |
| 连续对话自动断句 | 开启后 1.5s 静默 **0 次误触发**；真实中文语音自动提交 WAV（约 2.9s / 272KB）→ 本地 STT **0.86s** 返回转写，全程无需按键；真实回复与 TTS 播报 3 段全部播完，0 JS 报错 |
| 播报中开口打断 | 假麦克风注入：安静回声 1.3s（RMS 低于回声门限）**0 误打断**；大声开口 **392ms** 发出 `stop`，播放源 30ms 淡出（停止调用到 ended 约 35ms），随后自动转写「我想换个话题」并开启新回复 |
| 连续模式手动停止 | 播报中点停止：30ms 淡出停源，状态回到「连续对话中 · 请说…」，连续监听保持开启；关闭开关释放麦克风轨道（track.stop 计数 +1） |
| 语音首声稳定性（P4.4） | 现场「文字出来约 5.1s 后才出声」根因是首句 edge_tts `NoAudioReceived` 后降级 CLI；隔离真机模拟首块前失败并重试：日志 `第 1/2 次失败…立即重试`，文字→首段 **1.28s**；无终止符残尾「好啦~」seq0 在 `assistant.done` 前 0.05s 发出，不再等 gateway 自动语音拖后的 `run.completed` |
| 语音首声再提速（P4.5） | Edge TTS 长连接池：2 条预热连接 **0.83s** 就绪；热连接流式首块 **0.20–0.24s**（冷握手约 0.83s）；隔离真机有逗号回复文字→首段 **0.42s**（原 P4.4 约 1.23s），Safari 首音频 +0.52s；无标点整句仍受 0.9s 残尾静默窗主导（约 1.67s）；空闲 10/30/60s 后连接仍可复用 |
| 短句首声（P4.6） | 语气波浪号 `~`/`～` 句末即时切句：隔离真机「好呀~」首 delta +2.27s → `tts.segment` +2.64s（**文字→首段 0.37s**，旧 1.67s 残尾静默）；「…面馆，热乎乎的还饱呢~」两段 0.37s/0.41s 出段；`10~20`、`3～5`、`a~b` 范围不误切 |
| 静态资源防缓存（P4.7.1） | 真实 Safari 复现旧 `reconnect.js` + 新 `app.js` 混用导致按钮全灰、无 `/ws`；加 `?v=` 与 `Cache-Control: no-cache, must-revalidate` 后刷新，7 个带版本资源全部加载、`/ws` 建立、恢复「已连接 · Hermes」 |
| 表情/动作跟内容联动（P5.1–P5.2） | 真实页面实测安慰回合：模型原标签 `[act:sway][emote:happy]` 与正文不符，服务端语义导演按「委屈…哭」纠偏为 `emote:sad + act:lean + fx:sweat`；页面时间线 思考 → 难过+凑近（说话时 sad↔talk 口型）→ 停顿后点头收尾 → idle 后持续保持难过（8.4s 仍 sad，无 4.2s 自动回微笑）；离线回放 60 条历史回复，有合法表演 28/60 → 60/60（50 条语义命中 + 10 条默认微笑） |
| 自然表演续作（P5.3） | 真实页面：安慰回合（sad）后连续 2 个中性回复仍保持难过余韵（模型未给 emote 时由 mood 兜底），第 3 个中性回复衰减回微笑；多段回复「今天多云，风有点大。出门的话得注意保暖。周末要不要出门？」在后续两段真正开播时分别触发 `micro:nod`（320ms）/`micro:tilt`（460ms）头部微动作，表情与状态全程不变；0 JS 报错 |
| 具身导演 + 音频时钟（P6.2） | 真实页面实测：模型只输出干净台词（无方括号标签）；安慰回合服务端分镜 `sad@0 / fx:sweat@0 / act:lean@0`，TTS 首段 4111ms 到达、4119ms 开播即应用（文字→开播 <10ms）；两段回复 micro nod 在第二段 5587ms 开播时触发；三句回复 3 段 TTS 中 seg2 在「要不要」处 14291ms 触发 `act:think`，段首 13946ms 切 `emote:thinking`；停止/打断会取消未触发的分镜定时器；0 JS 报错 |
| 分镜多拍与动作编排（P6.3） | 真实页面实测：回复「别难过，我陪着你。周末要不要一起出门？」服务端生成 4 拍分镜 `sad@0 / lean@0 / thinking@9 / think@11`；TTS 两段分别携带 `sad+lean@0` 与 `thinking@0 + think@2`，第二段不再叠发 micro；页面时间线 2441ms 难过+凑近 → 4481ms 思考 → 4841ms 托腮思考，0 JS 报错。`加油，你一定可以的！` 触发 `happy+cheer`、`我来啦，让我看看～` 触发 `smile+peek`，均在音频开播 5ms 内执行；否定式安慰「别难过/别生气」不再被负面词抢走底色 |
| 持续生命感与分层 rig（P6.5，待机整头微动已于 P6.10 收敛为静养） | 真实页面待机 11s：自动在 `faceGaze`/`headLife` 图层触发 2 次视线与倾听微动（4.59s 左看、8.92s 轻点头），状态条全程保持「微笑 smile / 头部 -10°」不被微动改写；真实回合中动作（凑近）走 `headWrap`，说话结束后 10s 内又恢复 3 次待机微动，最终 `sad` 呼吸自动切到 5.8s；`sleepy` 呼吸 6.6s、默认 4.8s；0 JS 报错 |
| 词级对齐（P6.4） | 真实页面实测（清掉 P6.3 旧测试缓存后）：三回合 `/api/tts/meta` 均 200，`seg.words` 词数分别为 6/6/4；「周末要不要一起出门？」`act:think` 锚在「要不要」，按 edge WordBoundary 计算 `525ms - 167.98ms = 357ms`，页面实测 357–360ms 后触发托腮；「别哭，我陪着你。」lean 锚在 offset 3（「我」），词时间 850ms 扣裁剪起点 158.6ms → 691ms，实测 692ms 应用（旧比例估时约 456ms，提前 235ms 的误差被消除）；旧缓存无 sidecar 时 `/api/tts/meta` 返回 `ready:false` 自动回退比例估时；0 JS 报错 |
| 多连接会话隔离与即时收尾（P6.6） | 真实 8790：两个标签页各带 sessionStorage client_id 同时在线互不抢线（tab2 加入后 tab1 不重连）；原始双 WS（不同 client_id）各自收到 hello.ok / pong；真实回合 `playback.done` 发出与页面收到 `act:nod` + `status idle` 同为 24456ms（收尾残尾 旧约 16s → **0ms**）；0 JS 报错 |
| 倾听态具身反馈（P6.7） | 真实页面按住说话（mock 麦克风走真实 app 流程）：录音开始 68ms 应用 `listen:true + act:lean + emote:neutral`，状态由「无语 speechless」改为「平静 neutral」；5.2s 内 `headLife` 依次播放 1300ms 点头（1.84s）、2200ms 歪头（3.12s）、2000ms 轻晃（4.98s），动作结束状态自动回「头部 -10°」且不改底色；松手立即清倾听态并取消在途动画；0 JS 报错 |
| 说话分句节拍（P6.8） | 真实 8790 回合「今天多云，风有点大。」（清旧缓存后重新合成）：首段 `cues=[emote smile@0]`、服务端无 `micro`；页面 3981ms 开播应用 smile，**5006ms（开播后 1025ms）** 在「风」字词时间（1187.5ms，扣约 160ms 裁剪起点 ≈ 1027ms）触发 `rig.apply({micro:'nod'})` 并播放 `microWrap` 320ms，6268ms 收尾 `act:nod` + `status idle`；0 JS 报错 |
| 表情/动作/动画衔接顺滑（P6.9） | 真实 8790 安慰回合前后对比：`talk` 整脸帧说话中 on 帧数 **0**（旧版 sad↔talk 交替 + 眨眼整脸切换共 28 次可见切换 → 5 次，仅 neutral→thinking→sad 叠层交接与眨眼叠加）；整脸最大不透明度全程 **1**、低透明帧 0（旧版最低 0.55、44 帧发虚）；口型 86 次开合只驱动 `#talkMouth` 嘴部软蒙版覆盖层（底帧保持 sad）；在途 micro 接替姿态跳变 **0.041px**；重复下发 lean 倾听预设不重启（同一 CSSAnimation，currentTime 250→400ms、startTime 不变）；0 JS 报错 |
| 待机静养与动作舒缓（P6.10） | 真实 8790 待机 12.5s：`faceGaze`/`headLife` 整头待机动画 **0** 次（旧版每 2.6–4.6s 一次头动）；3 次自动眨眼全部叠在 neutral 底帧、smile 帧可见 **0** 帧（旧 blink 整脸会闪笑）；呼吸峰峰值 **2.62px**（幅度减半）；安慰回合 `think` 1400ms → `lean` WAAPI 900ms → `nod` 820ms 单次下垂，lean→sway 中途接替矩阵平移差 **0.005px**、无回弹，在途 micro 140ms 收拢并抑制头部动作期间新 micro；0 JS 报错 |
| 对话表情基线与余温回落（P6.11） | 真实 8790 三轮验收：开页与待机 3.2s 仅 `neutral` + 眼睑眨眼，露齿 `smile` 可见 **0** 帧；安慰回合等待 2.6s 自动从思考脸回 `neutral`（旧版顶思考脸冻 6s+），音频开播才演 `sad+lean`，idle 后保留余温 **2007ms** 回 `neutral`（收尾 nod 820ms 在余温内）；下一轮中性话题全程不携带旧 `sad`，TTS 分镜 `emote neutral`；问候回合 `smile+nod` → idle 后 **1407ms** 回 `neutral`；0 JS 报错（详见 [`docs/dialogue-presence.md`](docs/dialogue-presence.md)） |
| 闲时自处小活动（P6.12） | 真实 8790（默认节奏，仅固定调度随机序列）：连上后 **9.0s** 首次 `think`（思考脸+托腮，问号特效 0）→ **12.0s** 回 `neutral` → **28.0s** `doze`（困倦脸+打盹，Zzz 特效 0，身体动画运行）→ **31.2s** `neutral` → **47.2s** `stretch`（平静脸+身体轻抬舒展 2.6s，`charMotion` 动画 226 次采样）→ **49.8s** 回 `neutral`；**65.9s** 再次 `think`，**66.2s** 发消息立即 `idle:stop` 收回并进入真实回合，回合后余温回落 neutral；0 JS 报错（详见 [`docs/dialogue-presence.md`](docs/dialogue-presence.md)） |
| 口语 STT 升级（P6.13） | 6 条 TTS 口语样本（含 12dB 白噪版）：同链路换用 `base` 干净 CER **9.32%** / 噪声 **14.18%**，新默认 `small`（项目内直连 + opencc）干净 **2.99%** / 噪声 **7.09%**；`small` 平均耗时 1.53s（5–7s 音频均值 6.1s，base 0.61s，+0.93s）；真实 8790 WS `voice.end`→`transcript` **1.36s**（干净样本逐字正确，噪声样本仅「又→就」1 字）；live 25 字相似度 **1.000**、口语长句相似度 **0.961**；0 JS 报错 |
| 可选 TinyASR 引擎（P6.15） | 默认仍 `faster-whisper small`；新增 `HERMES_PERSON_STT_ENGINE=tinyasr\|auto` 与 `scripts/install_tinyasr.sh`（Rust 构建 v10 动态库 + 中文包约 51MB 到 `app/cache/tinyasr`）；缺失/加载异常自动回退 `small→base`。live 真语音相似度 **1.000** / **367ms**（含首次加载与 mp3 解码）；真实 8791 WS `voice.end`→`transcript` 干净 s1 **78ms**、12dB 噪声 n1 **83ms**，两条均逐字正确；页面加载 0 JS 报错 |
| 网页 STT 引擎下拉框（P6.16） | 真实 8791：初始 `faster-whisper small` → 选 `TinyASR` 提示「TinyASR 已就绪」并写入 localStorage → 清 sessionStorage client_id 模拟新会话刷新仍恢复 `TinyASR` → 切 `auto` 提示「优先 TinyASR」；真实 WS 切换后语音：s1 指定 `tinyasr` 首次 **224ms**（含冷加载）、n1 `auto` **85ms**，两条均逐字正确；非法引擎回 `stt.error` 且保持原引擎；异步切换只改当前会话、不污染全局/其他 client；普通与 `?mini=1` 页面 0 JS 报错 |
| WS 常驻心跳（P4.7） | 真实 Chromium（生产 8790，`hpWsConfig={heartbeatMs:600,pongTimeoutMs:400}`）：开页自动连接后 1.8s 内 **3 ping / 3 pong**、0 关闭、0 JS 报错；CDP 断网 1.2s 期间提示「连接无响应，正在重连…」并退避重试，恢复网络后自动重连成功（opens=2、pings=6/pongs=5、连接恢复「已连接 · Hermes」、0 JS 报错） |
| 连续对话实用化（P4.3） | 约 0.52s 的「你好」自动提交 WAV（118KB）→ 本地 STT 1.14s 转写「你好」→ 回复并播完 2 段；实时电平峰值 1.0，标题 `[连续]` → `[听你说]` → `[连续]` 切换正确；0.28s 短促发音触发「刚才太短了，请再说一次」并回待机；吞掉 `voice.end` 后 1s 看门狗触发「识别超时了，请再说一次」并恢复，下一句仍可正常对话；安静回声 0 误打断、大声插话仍能打断并开启新回复；0 JS 报错 |
| 按住说话松手 → 收到转写 | 真实口语语音（约 5.6s）**1.36s**（P6.13 `small`；5–7s 样本旧 `base` 平均 0.61s）；25 字 live 样本 **1.75s**（含首次加载，相似度 1.000；验收门槛 ≤ 2.0s） |
| 播报中点击停止 → 音频暂停 | **1.1ms**（Gate P2 实测 0.2ms） |
| 语义导演覆盖（离线回放 60 条） | 有合法表演 **28/60 → 60/60**；其中语义规则命中 50/60、默认微笑 10/60；20 条无标签消息中 13 条命中规则 |
| 真实浏览器人工验收 | P3.1 工具/审批 **40/40**；Gate P2 语音 **40/40** |
| 真实 Electron 验收 | **43/43**（冷启动、透明角 alpha=0、置顶、OS 拖拽、最小化、真实聊天、离线恢复、退出） |
| 真实 Hermes Dashboard 验收 | **28/28**（侧栏标签、iframe 尺寸、真实聊天、刷新恢复、深链、0 JS 报错） |
| 自动化测试 | 全量 **328 passed**（非 live 317 + live 11）；Node 单测 **107/107**（含连续语音 VAD 16/16、播放引擎 11/11、重连/心跳 12/12、情绪/微动作/待机静养/动作衔接 20/20、对话在场节奏 9/9、闲时自处调度 8/8、舞台时钟 8/8） |

工程上每个节点都按 **红测先行 → 实现转绿 → 真实环境验收 → 文档同步** 推进，关键取舍记在 [`docs/decisions.md`](docs/decisions.md)（D1–D39），对话在场节奏场景分析与闲时自处见 [`docs/dialogue-presence.md`](docs/dialogue-presence.md)。

---

## 🛠 运行与配置

### 前置条件

- 本机已安装 Hermes Agent，并运行 Gateway / API Server：
  - 默认地址 `http://127.0.0.1:8642`
  - `~/.hermes/.env` 中配置 `API_SERVER_KEY`
- Python 环境：`bash app/run.sh` 会自动搜索 `~/.hermes/installs/*/environments/*/venv/bin/python`；需要 `fastapi`、`uvicorn`；语音链路还需要 `yaml`、`edge_tts`、`faster_whisper`、`huggingface_hub`
- 语音：TTS 默认使用 `edge_tts` 的 `zh-CN-XiaoxuanNeural`（需要联网）；STT 项目内直连 `faster-whisper small`（模型 `Systran/faster-whisper-small`，约 473MB，需本机已缓存；缺失时自动回退 `base`），启动时后台预热。可选 TinyASR 引擎（P6.15，默认未启用）：需本机有 Rust 工具链，运行 `bash scripts/install_tinyasr.sh` 安装约 51MB artifacts 到 `app/cache/tinyasr`，再用 `HERMES_PERSON_STT_ENGINE=tinyasr` 或 `auto` 启用
- Electron 小窗需要 Node.js / npm（实测 Node v22.23.2、Electron 45.8.3）
- 浏览器：支持 WebSocket、MediaRecorder、AudioContext（连续对话还需 `getUserMedia` + `ScriptProcessor`）；Chrome / Chromium 系实测通过，连续对话目前仅在 Chromium 验收

### 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `HERMES_PY` | 自动发现 | 指定运行后端的 Python 环境 |
| `HERMES_HOME` | `~/.hermes` | Hermes 配置目录 |
| `HERMES_PERSON_HOST` | `127.0.0.1` | 陪伴端监听地址 |
| `HERMES_PERSON_PORT` | `8790` | 陪伴端端口 |
| `HERMES_PERSON_STT_WARMUP` | `1` | 设为 `0` 关闭启动时 STT 预热 |
| `HERMES_PERSON_STT_ENGINE` | `faster_whisper` | STT 引擎：`faster_whisper`（默认）/ `tinyasr` / `auto`（有 TinyASR 就优先用，否则静默回退 faster-whisper）；`tinyasr` 缺失或加载失败会告警并回退 `small→base`；非法值回默认。网页下拉框选择只覆盖当前浏览器会话，不改此环境变量/全局配置 |
| `HERMES_PERSON_STT_MODEL` | `small` | faster-whisper 模型；设为 `base` 回退旧模型（快约 0.9s/句，但口语错别字明显更多） |
| `HERMES_PERSON_STT_BEAM` | `3` | faster-whisper beam size；`1` 最快但准确率略降，`5` 更慢 |
| `HERMES_PERSON_STT_THREADS` | `0` | CPU 线程数；faster-whisper `0` = 自动取 `min(8, CPU 核数)`；TinyASR `0` = 用默认 4 线程 |
| `HERMES_PERSON_TINYASR_DIR` | `app/cache/tinyasr` | TinyASR 动态库与中文模型目录（gitignored，由 `scripts/install_tinyasr.sh` 安装） |
| `HERMES_PERSON_TINYASR_BEAM` | `4` | TinyASR beam size（≥1；非法/≤0 回 4） |
| `HERMES_PERSON_TTS_WARMUP` | `1` | 设为 `0` 关闭 Edge TTS 长连接池预热（合成仍可走冷连接/库回退） |
| `HERMES_PERSON_DIAG` | `1`（`run.sh` 默认开启） | 设为 `0` 关闭 `[hermes-person]` 语音/播放诊断日志（`voice.start`、`voice.end bytes`、`STT ok 耗时`、`playback.done`、`ws stop`） |
| `HERMES_TTS_VOICE` | `zh-CN-XiaoxuanNeural` | TTS 音色 |
| `HERMES_PERSON_URL` | `http://127.0.0.1:8790/` | Electron 壳加载地址（自动追加 `mini=1`） |
| `HERMES_API_HOST` / `HERMES_API_PORT` / `HERMES_API_KEY` | `127.0.0.1` / `8642` / 读 `API_SERVER_KEY` | 覆盖 Hermes Gateway 连接（也兼容 `API_SERVER_HOST` / `API_SERVER_PORT` / `API_SERVER_KEY`） |

### 可选：WebSocket 心跳微调

页面打开即常驻 WebSocket；在页面脚本加载前设置 `window.hpWsConfig` 可覆盖心跳参数（默认 15s 探活 / 5s 超时）：

```js
window.hpWsConfig = {
  heartbeatMs: 15000,     // 每隔多久发一次 ping（毫秒）
  pongTimeoutMs: 5000     // ping 后多久没收到任何服务端消息/pong 判死并即时重连
};
```

### 可选：语音播放微调

在页面脚本加载前设置 `window.hpPlaybackConfig` 可覆盖默认播放参数（不设则全部用默认值）：

```js
window.hpPlaybackConfig = {
  pauses: { commaMs: 220, periodMs: 460, defaultMs: 200 },   // 逗号/句号/无标点停顿
  trim: { threshold: 0.01, padStart: 0.02, padEnd: 0.04 },   // 静音裁剪阈值与头尾缓冲（秒）
  fadeOutMs: 25                                               // 打断淡出（0–200ms，0=立即停源）
};
```

### 可选：连续对话 VAD 微调

在页面脚本加载前设置 `window.hpVoiceConfig` 可覆盖连续对话默认参数（不设则全部用默认值）：

```js
window.hpVoiceConfig = {
  prerollMs: 300,            // 开口前保留的预录音（毫秒），避免吃掉第一个字
  echoTailMs: 400,           // 播报停止后的回声尾保护（毫秒，期间仍按回声门限）
  sttTimeoutMs: 20000,       // 提交后等转写的最长时限（>=1000ms 生效），超时提示并回待机
  vad: {
    threshold: 0.025,        // 基础语音 RMS 门限
    startMs: 160,            // 连续开口多久确认开始
    endSilenceMs: 700,       // 静音多久自动断句提交
    minSpeechMs: 400,        // 单段累计语音至少多久才提交（覆盖「你好」等短句，短噪声丢弃并提示）
    maxSegmentMs: 15000,     // 单段最长兜底
    lowFactor: 0.55,         // 说话段内“有声”判定比例
    echoFactor: 2.2          // 仅播放期起始门限倍数（防回声误打断；思考/识别期不抬高）
  }
};
```

### 健康检查

```bash
curl -s http://127.0.0.1:8790/api/health
# {"ok":true,"hermes_api":{"url":"http://127.0.0.1:8642","reachable":true,"model":"hermes-agent"},"session_id":"hermes-person-web",...}
```

### 项目结构

```text
hermes-person/
├── app/                      # FastAPI 后端 + 静态前端 + 测试
│   ├── server.py             # 静态页、WS /ws、/api/health、/api/tts/stream、/api/tts/meta、/api/tts/<sha1>.mp3
│   ├── director.py           # 事件/文本 → 表演指令 + 标签剥离 + 状态机
│   ├── hermes_runs.py        # Runs API 客户端（创建、SSE 解析、stop）
│   ├── catalog.py            # 表情/动作/特效/工具映射白名单（唯一来源）
│   ├── tts.py / stt.py / tinyasr_stt.py  # edge_tts 按句合成缓存（WordBoundary 词时间 sidecar）/ faster-whisper small（回退 base）/ 可选 TinyASR ctypes 封装（P6.15）
│   └── static/               # rig.js/rig.css、app.js、playback.js、voice.js（连续语音 VAD）、assets/rig-*.webp
├── desktop/                  # Electron 45.8.3 置顶小窗（main.js / preload.js / offline.html）
├── plugin/                   # Hermes Dashboard 原生插件（零构建 IIFE + manifest）
├── scripts/                  # 插件幂等安装脚本、TinyASR 构建安装脚本 + P0 探针/基准
└── docs/                     # 开发计划、性能实测、决策记录、截图
```

### 架构

```text
浏览器 / Electron 小窗 / Dashboard iframe
        │  WebSocket /ws（JSON 协议）
        ▼
app/server.py  FastAPI :8790
  ├─ director.py       事件 → 干净台词、具身导演分镜（锚点 cues）、状态机
  ├─ stage_rules.py    语义分类 / 句级微动作 / 动作触发词锚点
  ├─ hermes_runs.py    Runs API 客户端
  ├─ tts.py            edge_tts 按句合成 + WordBoundary 词时间 sidecar + 本地缓存
  └─ stt.py            faster-whisper small（回退 base）或可选 tinyasr_stt.py（TinyASR，回退 small/base） → OpenCC t2s
        │  HTTP + SSE（Bearer API_SERVER_KEY）
        ▼
Hermes Gateway · API Server :8642
        ▼
Hermes Agent 内核（工具 / 技能 / 记忆 / cron / 审批）
```

---

## 🧪 测试

**非 live（不需要启动 Hermes / 不联网）**

```bash
HERMES_PY="/path/to/hermes/venv/bin/python"
HERMES_PY="$HERMES_PY" uv run --python "$HERMES_PY" --with pytest -m pytest app/tests -q -m "not live"
# 317 passed, 11 deselected（含 test_stt_tinyasr.py 14 条、test_stt_engine_ui.py 8 条非 live）
# 可选 TinyASR live（需先跑 scripts/install_tinyasr.sh）：
# HERMES_PY="$HERMES_PY" uv run --python "$HERMES_PY" --with pytest -m pytest app/tests/test_stt_tinyasr.py -m live -q
```

**全量（需要真实 Hermes Gateway 和网络 TTS）**

```bash
HERMES_PY="$HERMES_PY" uv run --python "$HERMES_PY" --with pytest -m pytest app/tests -q
# 328 passed
```

**Node 单测**

```bash
node --test app/tests/test_playback.js      # 播放引擎/静音裁剪/标点停顿/配置覆盖 11/11
node --test app/tests/test_voice_vad.js     # 连续语音 VAD/自动断句/WAV/回声门限/短句与回声尾 16/16
node --test app/tests/test_reconnect.js     # 自动重连/心跳/续聊 12/12
node --test app/tests/test_mouth_driver.js  # 音量口型驱动 8/8
node --test app/tests/test_p32_desktop.js   # Electron 小窗契约 8/8
node --test app/tests/test_p33_plugin.js    # Dashboard 插件契约 7/7
node --test app/tests/test_rig_lifecycle.js # 情绪底色/动作收尾/微动作/待机静养/呼吸/倾听态/动作衔接/闲时身体动作 20/20
node --test app/tests/test_presence.js       # 对话表情基线/思考等待回神/说完余温回落/闲时活动态/定时器取消 9/9
node --test app/tests/test_idle.js           # 闲时自处调度：首次延迟/活动池/间隔/不重复/可打断/不泄漏 8/8
node --test app/tests/test_stage_clock.js   # 舞台分镜按音频时钟/词边界调度与分句节拍 8/8
```

---

## 🧭 已知边界

- **连续对话不是全双工实时语音流**：P4.3 已把「连续」开关打磨到日常可用（VAD 自动断句、400ms 短句可提交、播报中开口打断、思考/识别期可轻声插话、太短/超时提示并自动恢复、实时电平与标题状态、回声尾 400ms），但底层仍是「说完一段 → WAV 上传 → 本地 faster-whisper small（或可选 TinyASR）→ Hermes → 流式 TTS」，不是边说边流式识别/边生成的全双工实时引擎（方案 B 仍待评估）。**电视/影视对白/旁人说话等环境背景音会被 VAD 当成用户语音自动提交**（本轮真实排查就遇到连续提交 5 轮背景影视对白），当前未做声纹或唤醒词过滤，建议戴耳机、不用时关「连续」；Safari 曾真实触发连续采集与回复链路，但自动化验收仅在 Chromium 完成，Safari 连续采集未单独验收。
- **依赖本机 Hermes**：这是一个本地前端，不是云端托管服务；需要本机 Gateway 与 8790 后端在线。Electron 只是轻壳，服务没起时会先显示离线页并自动探测恢复。
- **Dashboard 形态**：Hermes v1.1.2 推荐迁移到 Gateway Webapp，Dashboard 顶部有弃用横幅；当前 Dashboard 插件仍正常可用，Webapp 版适配尚未做。
- **Electron 分发**：当前是开发态 `npm start`，未做安装包打包、签名与公证；不注册系统开机自启。
- **语音依赖**：TTS 走 `edge_tts` 需要联网；离线时文字聊天与表情动作仍可用，语音合成会失败。STT 复用 Hermes venv 里的 `faster-whisper` 包但不走 Hermes 转写配置，默认 `small`（`Systran/faster-whisper-small` 模型需在本机缓存，约 473MB；未缓存自动回退 `base`，启动日志会提示）。`small` 比 `base` 平均慢约 0.9s/句（5–7s 口语样本实测 1.53s vs 0.61s），口语 CER 从 9.3% 降到 3.0%；如嫌慢可设 `HERMES_PERSON_STT_MODEL=base` 或 `HERMES_PERSON_STT_BEAM=1`。P6.15 起可选 TinyASR（`HERMES_PERSON_STT_ENGINE=tinyasr|auto`）：需本机 Rust 构建一次、artifacts 在 `app/cache/tinyasr` 约 51MB（含模型），缺失/异常自动回退 faster-whisper；本轮只用 TTS 多音色/合成噪声与真实 WS 样本验证，尚未用真实麦克风/用户本人音色验收，因此默认仍保持 `faster_whisper small`，是否切换由用户真实录音后再定。P6.16 起网页输入框上方有「语音识别」下拉框（默认选 faster-whisper small），可按浏览器会话切到 TinyASR 或自动，偏好存 localStorage；切换不写回 `HERMES_PERSON_STT_ENGINE`、不改 Hermes，也不持久化到服务端配置文件。
- **表演规则边界**：情绪与微动作由服务端纯规则 + 模型标签增强决定（P5.1–P5.3），不是深层语义模型；P6.11 起取消跨轮 mood 染色，改为本轮短余温回落 neutral；P6.12 闲时活动只用现有立绘表情/动作（想事情、打盹、伸懒腰），因立绘没有手臂/手掌/手机素材，暂未实现「刷手机」；长回复微动作仅在主动作结束时生效（主动作进行中跳过），反讽/复合情绪与更细的节奏留待后续。
- **立绘素材**：仓库自带一套白裙少女 2D 分层素材（`app/static/assets/`）；替换角色需要按现有 `rig-body.webp` + `rig-head-<表情>.webp` 命名与对位关系替换，并同步调整 `rig.js` / `rig.css`。

## 🗺 后续可以做什么

- Hermes Gateway Webapp 版插件适配（替代已弃用的 Dashboard 形态）
- 全双工实时语音流（接入实时语音引擎，支持边说边打断）
- Electron 安装包打包、签名与公证
- 角色/素材扩展：多套立绘、动作编排器
- 表演继续演化（P5.4）：可选低成本小模型/规则混合语义分类，处理反讽、混合情绪与长句
- 剧本式表演（P6）：模型按字/短语锚点写表情动作剧本，服务端校验兜底，播放端按语音时间轴执行

---

## 📄 License

- 本项目代码以 **[Apache License 2.0](LICENSE)** 开源：可自由使用、修改、分发与商用，保留版权与 NOTICE 声明即可。第三方组件说明见 [`NOTICE`](NOTICE)。
- 主要第三方组件：OpenCC-Python（Apache-2.0，vendored 在 `app/vendor/opencc/`）、Hermes Agent（MIT，作为外部本地服务使用）、Electron（MIT，npm 依赖）、faster-whisper（MIT）、TinyASR（Apache-2.0，可选本地引擎，由 `scripts/install_tinyasr.sh` 按需构建/下载，未随仓库分发）、FastAPI（MIT）、uvicorn（BSD-3-Clause）、edge-tts（LGPL-3.0，外部 Python 依赖，未随仓库分发）。
- **立绘素材例外**：`app/static/assets/` 下的 2D 白裙少女素材（`rig-body.webp`、`rig-head-*.webp`）版权保留，**不随 Apache-2.0 授予商用或再分发权**，仅随本项目用于默认角色展示与演示；详见 [`app/static/assets/README.md`](app/static/assets/README.md)。替换成你自己的角色素材后，即可用于其他项目。

## 📚 文档与致谢

- [开发计划](docs/开发计划.md) · [性能实测](docs/perf.md) · [设计决策 D1–D22](docs/decisions.md) · [P0 探针发现](docs/p0-findings.md)
- [Electron 小窗说明](desktop/README.md) · [Dashboard 插件说明](plugin/README.md)
- 后端内核：[Hermes Agent](https://github.com/NousResearch/hermes-agent)；TTS：[edge-tts](https://github.com/rany2/edge-tts)；繁转简：内置 vendored [opencc-python-reimplemented](https://github.com/poikilos/opencc-python-reimplemented)（Apache-2.0）

> **她不只是把回答打出来——她在听你说，也在回应你。**
