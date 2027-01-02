# 决策记录（D/F）

> D = 已定；F = 计划变更。每条必须带证据与日期。

## D1（P0.1 定稿，2026-12-31）：会话续聊用 Runs API 的 `session_id`

- 证据：T0.4 PASS —— 同一 `session_id` 两轮，第二轮正确复述「赵士诚」。
- 决定：后端固定使用 `session_id = "hermes-person-web"`（P1.1 放进 `app/config.py` 默认值）。
- 备注：后续若做「新会话」按钮，换一个 id 即可；不使用 `previous_response_id`。

## D2（已定）：运行环境复用 Hermes 安装 venv 的 python，不建独立 venv

- 证据：`~/.hermes/installs/45ad6573e96497bb/environments/1574a177784f4571970b00129ace527c/venv/bin/python` 可 `import fastapi(0.133.1), uvicorn(0.54.0), faster_whisper, speech.transcription.transcriber`。
- 决定：`app/run.sh` 扫描 `~/.hermes/installs/*/environments/*/venv/bin/python` 取第一个满足上述 import 的；`HERMES_PY` 环境变量可覆盖。

## D3（P0.1 定稿，2026-12-31）：舞台标签协议走 `/v1/runs` 的 `instructions` 字段

- 证据：T0.5 PASS —— 带 `instructions` 的回复出现口令 ZEBRA、工具轮仍产生 `tool.started/completed` 且同样带口令；不带的不含。
- 决定：P1.6 每次 `create_run` 传 `instructions = STAGE_INSTRUCTIONS`；不改 `~/.hermes` 全局人格。

## D4（P2.1 定稿，2026-12-31）：浏览器录音格式 `MediaRecorder` webm/opus

- 原计划：`MediaRecorder` webm/opus 优先；Hermes 预处理不认则改 AudioWorklet 采 16k PCM 写 WAV。
- 证据：无头 Chromium（headless-shell 1259，macOS）真实录音 → 64KB 切片 → `voice.start{audio/webm;codecs=opus}` → `app.stt.transcribe_bytes` → Hermes faster-whisper base，转写「今天天气怎么样」相似度 1.0；WebM(opus, 48k mono) 共 9 块 / 43,072 base64 字符（≈32KB）/ 2.35s 录音，松手→transcript **376.6ms**（服务进程热转写）。见 `docs/perf.md` P2.1 节。
- 决定：前端录音走 `pickRecorderMime()` 首选 `audio/webm;codecs=opus`（`audio/webm` → `audio/mp4` 兜底），不做 AudioWorklet PCM 回退。
- 注记：本机 Chrome 假文件麦克风（`--use-file-for-fake-audio-capture`）在 headless-shell 与 Chrome for Testing 下都输出静音（volumedetect max -91dB）；验收用 `Page.addScriptToEvaluateOnNewDocument` 注入 WebAudio `BufferSource→MediaStreamDestination` 合成含语音的流替换 `getUserMedia` 返回值，其余链路走真实代码。

## D5（P0.2 定稿，2026-12-31）：TTS 用 edge_tts 库直连流式，不走命令子进程

- 证据：T0.6 命令式（cute 子进程）28 字中位耗时 1685 / 1503 / 1442ms（三轮），在 1500ms 阈值附近抖动；T0.6b 直连 `edge_tts.Communicate(text, "zh-CN-XiaoxuanNeural").stream()` TTFA 中位 ≈ 0.9–1.1s、总耗时中位 ≈ 1.2–1.45s，同库同音色。
- 决定：P1.5 `app/tts.py` 用 `edge_tts` 库直接收 mp3 chunk 落缓存并通知前端；config 的 `tts.providers.cute.command` 保留为降级备选（edge_tts 不可用时）。

## D6（P0.2 定稿，2026-12-31）：STT 转写后做 opencc `t2s` 繁转简归一

- 证据：T0.7 首次跑 FAIL——faster-whisper base 转写 short_10「你好呀,今天開心嗎?」、long_50「其實…」为繁体（相似度 0.75 / 0.724）；`stt.local.initial_prompt` 提示简体实测无效（输出不变）。用 opencc t2s 归一后相似度 1.0 / 1.0 / 0.966。
- 决定：vendor `opencc-python-reimplemented 0.1.7`（Apache-2.0）到 `app/vendor/opencc`（1.2MB 纯 python）；P2.1 `stt.py` 在 `transcribe_audio` 返回后 `OpenCC('t2s').convert(transcript)`；不改 Hermes 全局配置。

## D7（Gate P2 定稿，2026-12-31）：本地 STT 模型在服务启动时后台预热

- 背景：Gate P2 在**全新启动**的 8790 进程上跑语音全链路，第一次按住说话「松手→transcript」实测 **2624.2ms**，超过 P2.1 验收门槛 2s。
- 根因：Hermes `transcriber.py` 的 faster-whisper 本地模型是懒加载单例（`_get_or_load_local_model`），冷进程首次转写要先加载模型（约 2.2s）；已热进程直连 WS 复测同一样本仅 **393.4ms**（`voice.end`→`transcript`），确认不是 MediaRecorder/上传/转写逻辑慢。Hermes 默认 `unload_after_idle_seconds=0`（不自动卸载），预热一次后本进程常驻。
- 决定：`app/stt.py` 新增 `warm_up()`（0.3s 16k 静音 WAV 走一遍 `transcribe_bytes` 全链路，失败只记 warning 返回 False）；`app/server.py` FastAPI `lifespan` 启动时 `asyncio.create_task(asyncio.to_thread(stt_mod.warm_up))` 后台预热，不阻塞 HTTP/WS 就绪；环境变量 `HERMES_PERSON_STT_WARMUP=0` 可关。
- 证据：红测 `b91973b`（4 failed）→ 实现 `2622772`（4 passed）；全量 99 non-live + 7 live 全绿；Gate P2 复测**全新 8790 进程第一次按住说话：松手→transcript 462.7ms**（另一次 529.8ms），文本相似度 1.0。
- 备注：`app/tests/conftest.py` autouse fixture 默认设 `HERMES_PERSON_STT_WARMUP=0`，避免既有 `with TestClient(app)` 用例在测试里真的加载模型；预热用例自行打开并替身 `stt.warm_up`。

## D8（P3.1 定稿，2026-12-31）：审批响应体兼容 session-authority 与 legacy；受保护 AGENTS.md 作为确定性审批触发器

- 背景/证据：
  - 本机 `approval.context._get_approval_config()` 默认 `mode: "smart"`，`approval/smart.py` 用辅助 LLM 裁决，普通 `rm -rf /tmp/...`、`chmod 777 /tmp/...` 被自动 APPROVE，探针多次无 `approval.request`。
  - 确定性触发（不改 `~/.hermes` 全局配置）：让 Hermes `write_file` 写受保护指令文件名 `AGENTS.md`（`tools/builtin/files/guards.py` `_PROTECTED_INSTRUCTION_BASENAMES` 的 always-ask 门），只写 `/tmp` 临时路径。
  - 真实探针 `run_63aa145931564306b4b3924b0040b4c3`：收到 `approval.request`（字段含 `prompt_id`、`execution_generation`、`choices`、`command`、`description`、`file_diff`，**无** `request_id`）；GET run 为 `waiting_for_approval`；legacy body `{choice}` 得 400 `invalid_params`；按 `{"request_id": prompt_id, "execution_generation": 1, "choice": "deny"}` → 200 `{"run_id", "status":"resolved", "prompt_id"}`；authority 模式下之后不再发 `approval.responded`，而是 `tool.completed(error=True)` → delta → `run.completed`。
  - 源码：`gateway/platforms/api_server_runs.py::_handle_run_approval` 在 `session_authority is not None` 时走 `gateway/platforms/api_server_authority_runs.py::respond_run`，要求 body 键集合严格等于 `{request_id, execution_generation, choice}`；非 authority 走 legacy。
- 决定：
  - `app/hermes_runs.py::resolve_approval(client, run_id, *, choice, request_id=None, execution_generation=None)`：`execution_generation` 为 int（非 bool）时发严格 `{"request_id": request_id or "", "execution_generation": gen, "choice": choice}`；否则发 `{"choice": choice}`（可带 `request_id`）。非 2xx 抛 `RunsAPIError(..., status_code)`。
  - `app/director.py`：`approval.request` 的 WS `request_id` 取事件 `prompt_id || request_id`；同时下发 `rig{act:"tilt"}`。`resolved`/`approval.responded` 去重；`stop`/`error`/终态关闭 pending（`closed`）。
  - `app/server.py`：`approval.respond` 校验 pending / request_id / 允许选项；校验失败或上游异常发 `approval{phase:"error", message}`，**保留 pending 可重试**（如 409）；成功后清 pending 并广播 `resolved`。
- 验收隔离备注：同一 Hermes session 内被拒后，模型会带着“同类文件写入被系统拦下”的历史拒绝重试，导致后续场景不触发 `approval.request`；P3.1 浏览器验收脚本对 A/C/D 与 B、E 分别使用全新 Hermes 会话（`/tmp/p31_serve.py` 仅替换 `settings.session_id`，不改产品代码/`app/run.sh`/全局配置）。产品本身仍使用固定 `hermes-person-web` 会话。

## D9（P3.2 定稿，2026-12-31）：桌面置顶小窗用 Electron 45.8.3，页面级 mini 模式 + 透明无边框原生窗口

- 背景/证据：
  - 本机未安装 Rust/cargo（Tauri 工具链不可用），已有 node v22.23.2、npm 10.9.8（registry `https://registry.npmmirror.com/`）；选 Electron 并固定 **45.8.3**（`desktop/package.json` + `package-lock.json` 入库，`desktop/node_modules/` 写 `.gitignore`）。
  - 安装踩坑：`ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/ npm install` 两次仍走 github 下载卡住（约 1MB/几分钟）；`curl` 直连 npmmirror 约 18MB/s（115MB/6.4s）。可用方式：先 `npm install` 装包，再 `cd desktop && npm_config_electron_mirror=https://npmmirror.com/mirrors/electron/ node node_modules/electron/install.js`（二进制缓存 `~/Library/Caches/electron/.../electron-v45.8.3-darwin-arm64.zip`），`./node_modules/.bin/electron --version` → v45.8.3。
  - 真实验收：Quartz `layer=3`（floating 置顶）、原生 `screencapture -l` RGBA 840x1400 四角 alpha=0、CGEvent 真实拖拽 topbar +90/+60 与立绘区 +60/+45、点击最小化/关闭、真实聊天「小窗正常」、离线页自动恢复；见 `docs/perf.md` P3.2。
- 决定：
  - **Electron 壳**放 `desktop/`：`window_config.js` 纯函数（420x700、`frame:false`、`transparent:true`、`backgroundColor:'#00000000'`、`hasShadow:false`、`alwaysOnTop:true`、`skipTaskbar:true`、`resizable/maximizable/fullscreenable:false`、`movable/minimizable:true`、`show:false`、`webPreferences={contextIsolation:true,nodeIntegration:false,sandbox:true,spellcheck:false,backgroundThrottling:false,preload}`）；`main.js` 负责单实例锁、`ready-to-show`、`setAlwaysOnTop(true,'floating')`、`did-fail-load` → `offline.html`、IPC 最小化/关闭、`window-all-closed` 一律 `app.quit()`（关窗即退出、不留后台）；`preload.js` 通过 `contextBridge` 仅暴露 `{isDesktop,platform,minimize,close}` 并在 DOMContentLoaded 加 `is-electron`。
  - **mini 是页面级模式**：入口 URL 固定 `http://127.0.0.1:8790/?mini=1`（`HERMES_PERSON_URL` 可覆盖，覆盖时保留原 query 并强制追加 `mini=1`，非法值回退默认）；`index.html` head 内联脚本按 query 加 `html.mini`，CSS 在 `html.is-electron.mini` 下切换为 420x700 单列紧凑布局、`html/body` 透明、仅圆角卡片有不透明底色。
  - **拖拽/按钮**：topbar 与 `.stage-col` 设 `-webkit-app-region: drag`（`user-select:none`），`.win-controls` 与 `.winMin/.winClose` 设 `no-drag`；最小化/关闭按钮通过 preload IPC 调用 `BrowserWindow.fromWebContents(event.sender)`；mini 隐藏旧 `#statusClose`。
  - **无系统开机自启**：不写 LaunchAgent；`ensureNoAutoStart(app)` 仅当 `getLoginItemSettings().openAtLogin===true` 时调用 `setLoginItemSettings({openAtLogin:false})`，从不设置 `openAtLogin:true`；验收确认 `openAtLogin=false`、启动前后 LaunchAgents 目录无变化。
  - **离线兜底**：`HERMES_PERSON_URL` 目标加载失败（主 frame 且非 `-3` 取消）→ 加载 `desktop/offline.html?url=<appUrl>`（透明、可拖拽、可关窗），每 1500ms `fetch(<origin>/api/health,{mode:'no-cors',cache:'no-store'})`，成功后 `location.replace(appUrl)` 自动恢复，无需手动刷新。
  - **验收方法**：`webContents.sendInputEvent` 与 CDP `Input.dispatchMouseEvent` 无法拖 `-webkit-app-region: drag` 无边框窗口，真实拖拽/点击须用 OS 级 CGEvent（`/tmp/p32_drag`）；`win.getBackgroundColor()` 不体现 alpha，透明用原生 `screencapture -l` 像素 alpha 证明；Quartz 显示动画瞬时可能读到 420x702，需等稳定后测 420x700。

## D10（P3.3 定稿，2026-12-31）：Dashboard 插件用原生 plugin.yaml + 独立 dashboard manifest，前端 iframe 直连 8790（不挂 plugin_api.py）

- 背景/证据：
  - Hermes 1.1.2 的用户插件目录（`~/.hermes/plugins/<name>/`）需 `plugin.yaml` + `__init__.py:register(ctx)` 才能被 `hermes plugins list/enable/validate` 识别；Dashboard 插件在 `dashboard/manifest.json` 声明 `name/label/icon/tab.path/position/entry/css`（bundled 的 kanban/achievements/hermes-achievements 同格式）。仅放 `dashboard/manifest.json` 的目录不会被 `plugins enable` 识别，且用户插件未进 `plugins.enabled` 时 `/api/dashboard/plugins` 会做 consent 过滤。
  - `hermes plugins validate ~/.hermes/plugins/hermes-person` 实测 15 项全 ✓（含 capability probe `register() ran in isolation`、无 tools/hooks/middleware 声明与注册、security scan safe、no core override）；`hermes plugins list` 显示 enabled 0.1.0 user。
  - 真实 Dashboard 9119 验收 28/28 全 PASS（见 `docs/perf.md` P3.3）：侧栏「陪伴端」→ `/hermes-person` 插件页 → 1155×740 iframe 直连 8790 → iframe 内已连接 → 真实聊天「嵌入正常」→ 刷新重载 → 深链直达；0 JS 报错、0 服务端 ERROR。
- 决定：
  - **插件包源在仓库 `plugin/`**：`plugin.yaml`（name `hermes-person`、version `0.1.0`、kind `standalone`、无 `provides_tools`/`provides_hooks`）+ `__init__.py` 的 `register(ctx)` 为空实现（仅让插件系统识别/启用，不触碰 agent 工具、钩子、人格与全局配置）+ `dashboard/manifest.json`（label「陪伴端」、icon `Heart`、tab `{path:'/hermes-person',position:'end'}`、entry `dist/index.js`、css `dist/style.css`、version 与 plugin.yaml 一致、无 `api`）+ `dashboard/dist/index.js` + `style.css` + `README.md`。
  - **直接 iframe 8790，不写 `plugin_api.py` 反代**：8790 本身已是完整应用（静态资源 + WS + 音频/缓存），反代需处理 WebSocket 升级、Dashboard 登录票据/同源会话与静态路径重写，复杂度和故障面都高；iframe 直连保持 8790 独立进程不变、`has_api:false`，调试与 Electron 小窗同源同体验。插件清单 `IFRAME_ALLOW="microphone; autoplay; clipboard-read; clipboard-write"`，**不加 sandbox**（陪伴端需要 localStorage 续聊、WebSocket、麦克风、TTS 播放）；地址默认 `http://127.0.0.1:8790/`，支持宿主 `window.__HERMES_PERSON_URL__` 覆盖但只接受 `http:`/`https:`，非法值回退默认。
  - **工具栏与样式**：`buildView` 无构建 IIFE + 宿主 `window.__HERMES_PLUGIN_SDK__.React` 的 `createElement`/`useState`/`useCallback`，`window.__HERMES_PLUGINS__.register('hermes-person', Component)`；工具栏显示「白裙少女 · Hermes 陪伴端」+ 端点标签 + 「刷新」（递增 `key` 重挂 iframe）+「新窗口打开」（`target=_blank rel=noopener noreferrer`）；CSS 用 `height:calc(100vh - 104px)` + flex 让 iframe 填满 Dashboard 内容区，颜色用 Hermes 主题变量回退中性色（`02_plugin_tab.png` 实拍嵌入效果与侧栏「陪伴端」）。
  - **安装脚本** `scripts/install_dashboard_plugin.sh`：从仓库 `plugin/` 用 `rsync -a --delete`（排除 `__pycache__`/`*.pyc`）幂等同步到 `<HERMES_HOME>/plugins/hermes-person`，默认调用 `hermes plugins enable hermes-person --no-allow-tool-override`；支持 `--hermes-home PATH`（测试/多 profile）与 `--no-enable`（只复制）。用户在真实 `~/.hermes` 已安装并启用：唯一全局变更是官方 CLI 在 `config.yaml` 写入 `plugins.enabled: hermes-person` 与 `plugins.entries.hermes-person.allow_tool_override: false`（gateway 热重载提示本插件无需重启），其余插件/配置未动；卸载：`hermes plugins disable hermes-person` + 删除 `~/.hermes/plugins/hermes-person`。
  - **登录与弃用提示**：Hermes 1.1.2 的 Dashboard 裸 `/` 要求登录（显示「Open Hermes from your terminal」），一次性 URL 只打印到真实 TTY stdout（管道/日志无链接）；验收脚本用 PTY 启动/附着获取 60s（新起）或 30s（附着）票据链接，再用同一个 Chromium profile 完成登录与深链。Hermes 1.1.2 已把 `hermes dashboard` 标为 deprecated（推荐 gateway Webapp / Hermes Desktop），但 9119 仍正常服务、插件系统相同；本节点按计划在 Dashboard 交付，后续迁移 Webapp 可作为可选加分项。
  - **刷新语义**：点击「刷新」重挂 iframe 得到新 frame id/execution context 并重新建 WS 连接，但聊天记录按 P2.4 由 localStorage 恢复；验收断言据此校验（旧 window 标记消失 + 历史气泡仍在），不要求清空历史。
  - **测试夹具**：`test_p33_plugin.py` 导入 `plugin/__init__.py` 验证 `register()` 时临时置 `sys.dont_write_bytecode=True`，避免在仓库 `plugin/` 生成 `__pycache__` 污染源码树/安装一致性断言。

## F1（P1.1，2026-12-31）：pytest 用 `uv run --with pytest` 叠在 Hermes venv python 上跑

- 证据：8 个 Hermes venv python 全都没有 pytest；`uv run --python "$HERMES_PY" --with pytest` 以 overlay 方式工作（实测 pytest 9.2.0 + fastapi 0.133.1 + httpx 0.28.1 + speech.transcription 同时可 import），不改 Hermes venv。
- 决定：测试统一用
  `HERMES_PY=<hermes venv python> uv run --python "$HERMES_PY" --with pytest -m pytest app/tests -q`
  （需要 `-m "not live"` 时加在 `-m pytest` 前）；D2 的「不建独立 venv」不变。

## 实现约束（来自 P0.1 实测，非决策但必须遵守）

- Runs 事件流首帧没有 `run.started` → 「思考」状态在本地发起 chat 时立即触发。
- `/stop` 后仍有 delta 到达（约 4–5s 窗口）→ stop/新消息时服务端立刻丢弃该 run 后续文本，只等终态收尾。

## D11（P4.1 定稿，2027-01-01）：即时子句软切 + `StreamJob` 流式边合成边播

- 背景/证据：
  - 用户反馈「文字出来好久了，声音才响」。改前真实 WS 探针：首个 delta→首个 `tts.segment` 分别 **2.692s**（1.664→4.356）与 **1.553s**（2.634→4.187）；直接测 `synthesize` 单句 1.5–1.76s，edge_tts 流式首块 0.87–1.12s、整段 1.13–1.37s。
  - 根因：`_RunTTS` 等终止符（或 ≥18 字 + idle 0.8s 才软切），且 `synthesize` 等整段 mp3 落盘才发 `tts.segment`。
  - 无头 Chromium 实测普通 `<audio src="/api/tts/stream?text=...">` 对 `StreamingResponse` 分块 mp3 无需 MSE 即可渐进播放（P2 前探针：首块 0.958s，`canplay`/`playing` 1.229s，结束 1.291s；`MediaSource.isTypeSupported('audio/mpeg')` 也为 true 但选更简单的普通 `<audio>`）。
  - 改后真实浏览器：首个 delta 3632.5ms → 首段 4635.0ms → 首声 `playing` 4889.7ms（文字→首声 **1.257s**），`assistant.done` 6275.4ms（首声早于文本完成 1.386s）；WS 探针文字→首段 1.066–1.425s；live `StreamJob` first_chunk 994ms / total 1297ms；HTTP 冷文本首字节 1139ms / 总 1308ms。
- 决定：
  - `IncrementalSplitter` 新增 `soft_min_len=SOFT_MIN_LEN=6`：`feed()` 先按终止符切句，再循环按「开头到 `，,、：:` 的前缀去空白 ≥6 字」即时切子句；不依赖 idle tick。需要旧语义时传极大值（测试 `test_streaming_interrupt.py` 的 idle 用例传 `SOFT_MIN_LEN=10**9`）。
  - `app/tts.py` 新增 `StreamJob` + `start_stream(text)`：按 `(loop_id, cache_key)` 单飞；`_iter_edge_audio` 每块音频到达即 append 到 `job.chunks` 并写临时文件，事件唤醒 `wait_first`/`wait_from`/`wait_done`；整句完成 `os.replace` 落缓存；edge 在**产出任何块之前**失败才降级 `_synth_command`（用独立 cmd 临时文件再分块 append，避免自追加）；已有音频后失败/取消保留已发块但标错结束；取消清理由 `_stream_release` + task done callback 兜底（覆盖刚创建即被取消、runner 未跑到收尾的情况）。
  - `_RunTTS`：`_dispatch` 立即 `start_stream`；job 非空则跟踪 `job.task` 并创建 `_await_first` waiter，`wait_first()` 成功即把 `tts.segment`（url=`stream_url(text)`）放入 `ready[seq]` 并按 seq `_pump`；缓存命中（start_stream 返回 None）直接放 segment；失败/取消 `ready[seq]=None` 跳过；`finish()` gather 全部 job/waiter/pump 任务，`cancel()` 全部取消。
  - `GET /api/tts/stream?text=` **必须注册在 `GET /api/tts/{name}` 之前**（否则 FastAPI 会把 `stream` 当 `name` 命中 `_TTS_NAME_RE` 失败 404，本次红测实际踩到）；空/空白/长度 >500 返回 400；缓存命中 `FileResponse`；否则先 `await job.wait_first()` 再返回 `StreamingResponse`（失败且无首块才能正确返回 502）；生成器按**块下标**（不是字节偏移）调 `wait_from`。
  - 前端保持 `new Audio(seg.url)` + 顺序队列 + AudioContext/analyser 口型图不变；仅在 `stopPlayback()` pause 后 `removeAttribute('src')` + `load()` 中止流式下载（先解绑事件）。
  - 测试夹具：不再 monkeypatch `server.synthesize`，统一 monkeypatch `app.tts._iter_edge_audio` 与 `_synth_command`，让真实 `StreamJob`、临时文件、缓存落盘和 `/api/tts/stream` 路由参与测试；`test_tts_stream.py` 以 `Event` 等待观测首块先于 done、缓存命中、edge 失败降级、全失败清理、路由校验、live 首块早于整段。
- 备注：即时子句切分可能使回答被拆成较多短句（6 字门槛 + 逗号），听感上逗号处停顿更明显；后续如需更自然韵律可在 P4.2 记录并调 `SOFT_MIN_LEN`/标点合并策略，本节点不擅自加平滑。

## D12（P4.1 Safari 兼容修复，2027-01-01）：Safari/Range 请求整句落盘后 `FileResponse`，不再走 chunked 流

- 证据：真实 Safari 27.3.1 探测（`/tmp/safari_probe.log`）——`StreamingResponse` 分块 mp3 无论是否接 AudioContext：`duration=Infinity`、播到末尾 `stalled`、`ended=false`；接 `MediaElementSource→analyser` 时 `maxRms=0.0000`（静音）。同一 mp3 走 `FileResponse`：`duration=3.264`、`ended=true`、经 AudioContext `maxRms≈0.234`（有信号）；未路由直放有 ended 但无 analyser。修复后在 8790 实测新文本：两次 `206 Partial Content`、`duration=6.36`、`ended=true ct=6.36`、`maxRms=0.3219`。
- 决定：`GET /api/tts/stream?text=` 新增 `_needs_full_file(request)`：请求带 `Range` 头，或 UA 含 `Safari` 且不含 `Chrome/Chromium/Edg/OPR` → `await job.wait_done()` 等整句落盘，确认缓存文件非空且 `job.error is None` 后返回 `FileResponse(audio/mpeg, Cache-Control: no-cache)`（框架自动支持 200/206 与有限 Content-Length），失败/空文件 502；缓存命中路径本来就是 `FileResponse`。其他浏览器保持 `wait_first()` + `StreamingResponse` 首块渐进。
- 原因/取舍：只靠前端结束兜底无法解决 AudioContext 路由下静音与 `duration=Infinity`；等待整句牺牲 Safari 的流式首块（edge 尾段约 0.2–0.3s），但保留 P4.1 软切句（首句更早开始合成）的收益，且 Safari 的首个探测请求 `Range: bytes=0-1` 与后续完整请求都统一拿有限长度文件，`ended` 正常触发、队列可推进。

## D13（P4.1.1 定稿，2027-01-01）：前端 WebAudio 整段加载 + 首尾静音裁剪 + 标点停顿 + 预取，打断即丢弃

- 证据：`silencedetect` 实测 edge_tts 每个逗号子句 mp3 自带约 0.19s 头静音 + 0.86–0.88s 尾静音（静音区峰值 <0.001、语音峰值 0.37–0.49）；旧队列在音频已就绪时切换本身仅约 40ms，但每个逗号叠加前后静音与切换约 **1.1s** 死气，7 子句长回复额外约 6s。真实 app.js Chromium 端到端 6 子句实测：裁剪后每段省约 1.0s，段间间隔 221.9/462.3/222.3/460.5/223.5ms，首声早于文本完成 1970ms，0 JS 报错，`status idle` 仅末段后一次；打断后 1.8s 内无新段起播。Safari 探针同样得到 222/222/461ms 与 `clear()` 立即停源/静音。
- 决定：
  - 新增 `app/static/playback.js`（UMD 纯逻辑）：标点停顿 逗号/顿号/冒号 `220ms`、句号/问号/叹号/省略号/分号 `460ms`、默认 `200ms`（判标点前剥尾部收尾引号/括号/空白）；静音裁剪阈值 `0.01`、头缓冲 `20ms`、尾缓冲 `40ms`；播放引擎入队即预取解码（最多 3 并发），当前段播完按定时器衔接下一段。
  - `app.js` 改用 WebAudio `AudioBufferSourceNode`（`AudioBufferSource→analyser→destination` 保持口型驱动）：`fetch(no-store)` 整段取回 + `decodeAudioData` 完整解码后才入播放（满足「加载完等待播放」），`start(when, clip.start, clip.end-clip.start)` 只播裁剪区间；`playbackEngine.clear()` 在停止/打断时递增代际、清定时器、`stop(0)` 当前源、abort 所有预取、丢弃未播队列并忽略迟到回调；旧 `<audio>` 队列保留为降级路径（`hpPlayback` 缺失时）。
  - `assistant.done` 前若本地队列暂空但 `playCount>0`，置 `pendingLocalDrain` 等待 `assistant.done` 再补发 `playback.done`，避免服务端 director 提前收到完成信号；`resume.ok` 也按 `isPlaybackIdle()` 收口。
- 原因/取舍：问题根因是**音频素材自身静音 + 等 `ended` 才加载下一段**，不是 ASR（本地 faster-whisper 松手转写约 376ms），也不是模型生成；在浏览器端裁剪 + 精确定时比服务端拼接/整段合并更早出首声、更低首声延迟，且能按子句粒度即时打断；220/460ms 对应自然口语逗号/句号停顿量级，头 20ms/尾 40ms 缓冲防止切掉字音；用 `0.01` 峰值阈值基于实测静音 <0.001 与语音 >0.37 的安全间隔，不改变静音以外的语音。保留 D11/D12 服务端策略不动，避免 Safari `FileResponse` 回退。

## D14（P4.1.2 定稿，2027-01-01）：混合分句 + 打断短淡出 + 播放参数可配置

- 证据：旧 P4.1 逐逗号切句会把一段 3 句含逗号的回复切成 9 个独立合成片段，每段各自收语调、拼接感明显；真实 Chromium 新分句实测同一风格回复变为 4 段（`你今天很稳，` / 3 个完整句），段间 221.3/460.7/462.6ms，0 JS 报错。打断实测 Chromium 记录 `linearRampToValueAtTime(0.0001, now+0.025)` + `src.stop(now+0.030)`、停止后无新段；Safari 探针 `rampOk=true`、35ms 后 RMS=0。Safari 冷文本 33 字：整段合成 1650ms + 解码 36ms = 1686ms，裁剪省 0.995s，无额外浏览器停顿。
- 决定：
  - `IncrementalSplitter` 采用混合策略：首段仍按 `soft_min_len=6` 逗号子句立即快切（保留 P4.1 首声收益）；首段之后按终止符整句合成（句内逗号保留给 TTS 自然语调）；仅当后续缓冲去空白 ≥ `FOLLOWUP_SOFT_MIN_LEN=16` 字且含软停顿符时在最近软停顿处保底切分，避免长句流式合成拖慢播放；`_emitted` 在 terminate/soft/idle/flush 任意产出后置位。
  - 打断淡出：播放链路改为 `AudioBufferSource → GainNode → analyser → destination`；`stop()` 先 25ms 线性淡出到 0.0001，再 `src.stop(now+fadeS+0.005)`，淡出后延迟清理节点；`fadeOutMs` 可通过 `window.hpPlaybackConfig` 覆盖（0–200ms，0 回退立即停源）。
  - 配置：`window.hpPlaybackConfig = { pauses:{commaMs,periodMs,defaultMs}, trim:{threshold,padStart,padEnd}, fadeOutMs }` 可选覆盖；`pauseAfterMs(text, pauses)` 与 `createPlaybackEngine({pauses, trim})` 逐字段校验回退默认；默认值保持 220/460/200ms、0.01/0.02/0.04、25ms 不变。
- 原因/取舍：首段短切保证首声，后续整句让问句/语气词有完整语调并减少请求与句内人工停顿；16 字保底阈值只在流式长句尚未结束时触发，短句不拆；淡出只作用于打断（自然播完不淡出），避免字中硬切爆音；参数配置默认不改变听感，用于按设备/音色微调。代价：首段后若首段命中缓存立即播完而第二整句 LLM/合成未就绪，可能出现一次约 300–500ms 等待（实测 335ms，含 150ms 配置停顿 + 加载等待；默认配置常态 221ms 衔接），仍远低于旧版每逗号约 1.1s 死静音；WebCodecs 流式解码与 edge_tts 连接预热评估后不做（仅 Chrome 收益约 0.15–0.25s、复杂度高）。

## D15（P4.2 方案 A 定稿，2027-01-01）：连续语音 = WebAudio 能量 VAD 自动断句 + 开口打断（非全双工）

- 背景/证据：用户要「实时语音聊天」，但方案 B 全双工流式 ASR/LLM/TTS 需新外部依赖与协议层；先用现有本地栈做方案 A。真实 Chromium（假麦克风注入真实中文语音 + 真实 STT/TTS）验收：静默 1.5s 0 次 `voice.start`；hello 样本自动提交 WAV（约 2.9s / 272KB），`voice.end`→transcript 860ms；播报中安静回声（gain 0.18，帧 RMS ≈0.033，低于回声门限 0.055、部分高于基础门限 0.025）持续 1.3s 0 次 stop/0 次新 voice.start；大声插话 391.8ms 发出 stop、播放源 `stopWhen-now=0.030s`、实际 34.6ms ended，随后自动转写「我想换个话题」起新回复；手动停止 29ms ended 并回「连续对话中」；关闭开关 `track.stop` 计数 +1；0 JS 报错。
- 决定：
  - 新增 `app/static/voice.js`（UMD 纯逻辑）：`createVad` 默认 threshold 0.025 / startMs 160 / endSilenceMs 700 / minSpeechMs 800 / maxSegmentMs 15000 / lowFactor 0.55 / echoFactor 2.2；静音 ≥700ms 且累计语音 ≥800ms 才提交，否则丢弃；15s 强制提交并复位；`echoFactor` 只抬高起始门限（播报/思考/识别中），开口后按正常门限累计。`createContinuousVoice` 带 300ms pre-roll、WAV 编码、`onInterrupt`（忙时开口先打断）、`onUtterance`、`onStateChange`；`cancel()` 不提交。
  - 采集用 `getUserMedia`（channelCount 1 + echoCancellation/noiseSuppression/autoGainControl）→ AudioContext `MediaStreamSource → ScriptProcessor(2048,1,1) → zero-gain sink → destination`；每帧拷贝为 `Float32Array` 交 VAD；WAV 以 `audio/wav` 走现有 `voice.start/chunk/end`（64KB base64 分片），服务端与 STT 不改；`voice.start` 前若活跃 run 由前端先发 `stop`（服务端 `on_voice_start` 仍有兜底）。
  - 交互：麦克风旁「连续」开关；连续中状态文案「连续对话中 · 请说…」/开口「听你说…」/她回复「回复中…（可直接开口打断）」；开口打断执行 stop + 本地 `stopPlayback`（25ms 淡出）+ 清审批/未完成气泡/转写标志；审批等待时帧不送 VAD；停止按钮丢弃当前半句但保持连续监听；关闭开关、WS 断线、按住说话优先时释放麦克风并取消未提交录音；首次开启提示建议戴耳机；`window.hpVoiceConfig` 可覆盖 `vad`/`prerollMs`。
- 取舍/边界：仍是「说完一段→WAV→STT→LLM→TTS」的半双工轮次，段尾需等 STT（实测 0.8–0.86s）与 Hermes/首声；不是厂商级全双工实时流（方案 B 未做）。外放仍可能被残余回声误触发，已用浏览器 AEC 约束 + 播报期 2.2× 门限缓解，建议戴耳机；门限偏高时播报中轻声插话可能不触发，可用 `hpVoiceConfig` 调低 `threshold/echoFactor`。连续采集仅在 Chromium 实测（Safari 共用 WebAudio/ScriptProcessor 链路，未单独验收；不支持时按钮提示「当前浏览器不支持连续语音」并降级按住说话）。

## D16（P4.3 定稿，2027-01-01）：连续对话可靠性——短句 400ms、回声与忙状态解耦、回声尾 400ms、看门狗/失败恢复、状态可见性与诊断日志

- 背景/证据：用户反馈「没有任何回复，继续优化方案」。现场排查：8790 仍跑旧 server（PID 81018），日志无任何语音/前端诊断行；Hermes 日志显示连续模式在 02:11:16–02:15:27 收到 5 条背景影视对白式转写并均触发回复/TTS——环境背景音是真实误触发源；Safari 当时停在「连续对话中 · 请说…」。代码审计：`minSpeechMs=800` 对约 0.52s 的「你好」这类短句会静默丢弃且无提示；`isAssistantActive()` 把思考/识别期也算忙，无播放时 VAD 起始门限仍 ×2.2，思考期轻声插话难触发；`run.error`/空转写/发送失败没有显式恢复路径；无 STT 超时看门狗；服务端 logger INFO 默认不输出。P4.3 真实 Chromium 验收（`/tmp/p43_accept.py`）：0.52s「你好」自动提交（WAV 118,828B，真实 STT 1139ms）并回复；`--contLvl` 峰值 1.0、标题 `[连续]→[听你说]→[连续]`；0.28s 短句出现「刚才太短了，请再说一次」并回待机；吞 `voice.end` 后 `sttTimeoutMs=1000` 看门狗 1s 触发「识别超时了，请再说一次」并恢复、下一句正常；`gain=0.18` 安静回声 1.25s 0 误打断、`gain=1.0` 大声插话仍 stop + 新回复；0 JS 报错。
- 决定：
  - VAD 默认值：`minSpeechMs` 800→**400**（覆盖「你好」等约 0.5s 短句）；`startMs=160`、`endSilenceMs=700`、`maxSegmentMs=15000`、`threshold=0.025`、`lowFactor=0.55`、`echoFactor=2.2` 不变。discard 回调带 `reason/discarded/durationMs/peakRms`；前端对 `too_short && peakRms>=0.04` 显示 1.6s「刚才太短了，请再说一次」，其余丢弃静默 `restoreConn()`。
  - 回声与忙状态解耦：`createContinuousVoice` 新增 `isEchoActive`（缺省回退 `isAssistantBusy`）与 `echoTailMs=400`；起始门限只由「真实播放/队列/引擎非空闲」（`isPlaybackEchoActive`）抬高，停播后再守 400ms 回声尾；`isAssistantBusy` 只决定开口是否先 `onInterrupt`，思考/识别期按基础门限可轻声插话。
  - 可靠性：`sttTimeoutMs` 默认 20000（可配，>=1000 生效）；提交后武装看门狗，超时清 `voice.transcribing`、恢复 UI、提示「识别超时了，请再说一次」并 `restoreConn()`；`sendJson` try/catch，`voice.start/chunk/end` 任一失败提示「这段语音没发完整，请再说一次」并恢复；`run.error`、空 `transcript`、`submitChat/stopBtn/onSocketClosed` 清理超时与状态。
  - 可见性：连续按钮底部 3px 实时电平条（80ms 更新，`rms/0.15` 钳制）；`document.title` 连续监听前缀 `[连续] `、开口 `[听你说] `、关闭恢复。
  - 诊断：`app/server.py` 的 `_configure_diag_logging()` 仅在 `HERMES_PERSON_DIAG=1/true/yes/on` 时给 `hermes_person.server` 挂 StreamHandler（`[hermes-person] HH:MM:SS LEVEL ...`，`propagate=False`），记录 `ws chat/stop/playback.done`、`ws voice.start`、`voice.end mime/bytes`、`STT ok 耗时/字数`、丢弃过期结果、STT 失败；`app/run.sh` 默认 `HERMES_PERSON_DIAG=1`。
- 原因/取舍：短句提交阈值下调到 400ms 仍高于 160ms 起始确认与 700ms 静音断句，能过滤偶发短噪声同时不丢「你好」；回声只跟真实播放走，解决「思考时用户轻声插话没反应」；看门狗/失败校验保证任何一环异常都不会卡在「识别中…」；诊断日志只加开关默认开、不落库。**开放限制**：当前能量 VAD 无法区分用户与环境背景音（电视/旁人说话仍会被连续提交），本节点不做声纹/唤醒词过滤，建议戴耳机、不用时关「连续」；仍是半双工轮次（方案 B 未做）；Safari 连续采集仅真实使用中触发过，自动化验收只在 Chromium 完成。


## D17（P4.4 定稿，2027-01-01）：语音首声稳定性——edge_tts 首块前进程内快速重试 + 无终止符残尾静默提前切分

- 背景/证据：用户反馈「语音反应又特别慢了，字都出来好一会了才有声音」。现场取证（`/tmp/hermes-person-run.log.pre-p44`、`~/.hermes/logs/agent.log` 14:20–14:26）：14:21:05 轮文字 14:21:09.160 显示，首句「您好！」edge_tts 流式报 `NoAudioReceived` 后降级启动 `tts_cute_voice.sh` CLI 子进程，缓存文件 mtime 14:21:14（1.344s），首声约 14:21:14.2——文字→首声约 **5.1s**；edge_tts 直连压测 24/24 成功（单句首块 0.92–1.10s，8 并发 3 轮无失败）说明失败偶发但 CLI 降级代价极高。另查明 Hermes gateway `voice.auto_tts: true` 每轮重复合成语音 2–3.5s（产物被丢弃）并把 SSE `run.completed` 拖后 2.0–3.2s；我们的 `_RunTTS` 只在 `run.completed` 才 flush 无终止符残尾（「~」等），导致最后一句额外等待 gateway。gateway 未改配置/未重启。
- 决定：
  - `app/tts.py` 新增 `EDGE_FIRST_CHUNK_TIMEOUT_S=3.0`、`EDGE_RETRY_ATTEMPTS=2`、`TAIL_IDLE_S=0.9`。
  - `_iter_edge_audio_retry()`：仅对「首块产出前」的失败（异常或超过 3.0s 超时）在进程内立即重试一次（0.02s 间隔），保持对 `_iter_edge_audio` 的 monkeypatch 入口；已产出任何音频块后失败不重试（避免重复音频），原样抛出；两次都失败才抛出交 `_run_stream_job` 原有 `_synth_command` 降级。
  - `IncrementalSplitter(tail_idle_s=0.9)`：`idle_remaining()` 取软停顿 idle（前缀 ≥ `min_len`）与尾句静默 deadline 的最早值；`tick()` 先按原软停顿规则切（若满足），否则到 `tail_idle_s` 时 `flush()` 整段残余提前合成；`_RunTTS.TAIL_IDLE_S` 透传；`run.completed` 仍 `flush()` 兜底。
- 原因/取舍：edge_tts 偶发 `NoAudioReceived` 更适合「同进程重建一次握手」（约 1.0–1.3s）而不是「起 CLI 子进程再失败/再合成」（2–4s+）；3.0s 首块超时高于实测正常首块 0.92–1.40s 的 2 倍余量，只在真正卡死时兜底，不误杀正常请求；0.9s 残尾静默大于正常 token 间隔，能解开「无终止符尾句等 gateway 自动语音」的吊尾——隔离真机：无软停顿「好啦~」首 delta +3.31s → seq0 +5.22s（早于 `assistant.done` +5.27s 发出），「现在14点30分呢~」seq0 早于 `assistant.done` 1.13s；模拟首块前失败重试时文字→首段 1.28s、日志两次 `第 1/2 次失败…立即重试`。代价：若 LLM 在句中无标点停顿超过 0.9s，残余会先切出一段单独合成（多一次段间衔接，但文本不丢、不重复）；Safari 仍按既有策略等整句落盘（短句多约 0.2–0.3s）。**剩余优化**：gateway `auto_tts` 每轮重复合成 2–3.5s 未动，需改 `~/.hermes/gateway_voice_mode.json` 并重启 gateway，待用户决定。
- 自动化：`test_tts_stream.py` 2 条重试/超时新测 + 更新降级断言；`test_tts.py` 3 条尾句静默切分新测；非 live 162 + live 9 绿、Node 57/57。

## D18（P4.5 定稿，2027-01-01）：Edge TTS 长连接池——预热 2 条连接并在进程内复用，省掉每轮约 0.83s 握手

- 背景/证据：用户问「还能不能再快一些」。`edge_tts 7.3.1` 的 `Communicate.__stream` 每次合成都新建 `aiohttp.ClientSession` + WebSocket 握手（探针实测握手约 0.830s）；同一 Edge WS 多轮复用发送 `speech.config` + 5 个 SSML 全部成功，热连接首块 0.20–0.34s、`turn.end` 0.21–0.34s，音频字节与库输出一致；空闲 10/30/60s 后连接仍可用。P4.4 后隔离真机文字→首段约 1.23s，其中握手占大头。
- 决定：
  - `app/tts.py` 新增 Edge 长连接池（`_EdgeConn` / `_connect_edge_conn` / `_EdgePool` / `_EDGE_POOLS` / `warm_edge_pool` / `close_edge_pools`），常量 `EDGE_POOL_IDLE_TARGET=2`、`EDGE_POOL_MAX_WARMING=2`、`EDGE_POOL_CONNECT_COOLDOWN_S=2.0`、`EDGE_POOL_STALE_S=45.0`、`EDGE_POOL_MAX_TEXT_BYTES=4000`；`warm_edge_pool` 默认开启，可用 `HERMES_PERSON_TTS_WARMUP=0` 关闭；测试 conftest 置 0 防止单测真连。
  - `_iter_edge_audio(text, voice)` 改为「池优先」：≤4000 字节文本走热连接；首块前池失败（连接/协议/`NoAudioReceived`）回退 `_iter_edge_library_audio`（原 `edge_tts.Communicate`），已产出音频后失败不重试/不回退；超长文本直接走库。仍保留模块级 `_iter_edge_audio` monkeypatch 入口供 P4.4 重试包装 `_iter_edge_audio_retry` 调用。
  - `app/server.py` lifespan 启动后后台 `warm_edge_pool()`（不阻塞），退出 `await close_edge_pools()`；`submit_chat` 与 `on_voice_start` 开头再触发 warm，利用模型思考/录音识别窗口提前握手。`app/tests/test_tts_stream.py` 的 live 用例收尾 `close_edge_pools()` 消除 loop 关闭后的 unclosed session 噪声。
- 原因/取舍：用最小协议层（不 fork/vendor edge_tts）维护 2 条常驻 WS 即可省掉每轮握手的约 0.8s，实现约 150 行且不改变音色/SSML/缓存语义；设置 `stale_after_s=45s` 与空闲寿命验证（60s 仍可用）留余量；`turn.end` 无音频按 `NoAudioReceived` 处理以保持 P4.4 的重试语义，连接异常置 broken 不复用；每轮 `speech.config` 与 SSML 完全对齐 `Communicate`，避免协议字段偏差。代价：每个 loop/音色最多常驻 2 条 WS + 2 条预热中的连接；服务退出才统一关闭，长驻进程正常；live 直连脚本若不收尾会有 unclosed warning。**仍存在的瓶颈**：LLM TTFB 2–7s 与 gateway `auto_tts` 重复合成仍占大头；无标点单句回复由 0.9s 尾句静默主导（约 1.1–1.67s），是否把 `~`/`～` 视为句末或缩短尾窗留待后续节点评估。
- 自动化与实测：`test_tts_pool.py` 新增 15 条全绿；非 live 177 + live 9、Node 57/57；池基准两条预热 821–833ms 就绪、热连接首块 199–242ms；隔离真机（8791）有逗号回复文字→首段 **0.42s**（Safari 首音频 +0.52s），无标点整句 1.67s；生产 8790 重启为 P4.5（PID 47554），`lsof` 确认 2 条到 Edge 的 ESTABLISHED 连接。

## D19（P4.6 定稿，2027-01-01）：语气波浪号视同句末即时切句（数字/字母范围例外）

- 背景/证据：P4.5 后无标点单句短回复仍由 0.9s 残尾静默主导（隔离真机「今晚就来一份热腾腾的炒面加个蛋吧~」文字→首段 1.67s）。cute 人设高频句尾 `~`/`～`，用户说「继续」。
- 决定：`app/tts.py` 新增 `TONE_END="~～"`、`_is_tone_cut(text, i)`（前一字符不是 ASCII 数字/字母才成立）、`_is_sentence_end_at()`；`_cut_index()` 把语气波浪号当终止符并连同后续终止符/波浪号/收尾引号切出。`SentenceStream` 与 `IncrementalSplitter` 共用，立即出段；`10~20`、`3～5`、`a~b` 等范围不切；无波浪号残尾仍走 P4.4 0.9s 静默窗。
- 原因/取舍：`~` 在中文里常作句尾语气（「好呀~」），也可能是数值范围；用「前一字符非 ASCII 字母/数字」的低成本规则避免把「10~20」切成「10~」；TTS 对「好呀~」正常发声，播放端按默认 200ms 停顿衔接；若未来出现「主人~」这类称呼后停顿，会多一个 200ms 自然停顿（可接受）。**仍存在**：模型 TTFB 2.27–3.24s 与 gateway `auto_tts` 重复合成 2–3.5s 未动。
- 自动化与实测：`test_tts.py` 42 passed；非 live 182 + live 9、Node 62/62；隔离 8791 实测「好呀~」文字→首段 0.37s（Safari 首音频 0.43s），「…面馆，热乎乎的还饱呢~」两段 0.37s/0.41s 出段。

## D20（P4.7 定稿，2027-01-01）：WebSocket 页面常驻 + 应用层心跳（15s/5s）+ 判死即时重连 + 唤醒探活

- 背景/目标：用户要求页面打开就一直连着 WebSocket，做心跳检测，出问题自动重连，让发消息/语音/实时聊最快恢复可用。原 P2.4 只有 onclose 退避重连 + resume 续传，无心跳：半开连接（Wi-Fi 切换/休眠/代理静默断流）可能长时间不触发 onclose；页面唤醒/网络恢复也不会立即探活或跳过退避。
- 决定：
  - `app/static/reconnect.js`：`NON_RUN_TYPES` 加 `'pong'`；`HEARTBEAT_DEFAULTS={intervalMs:15000,timeoutMs:5000}`；`createHeartbeat()` 可注入时钟/定时器：`start()` 立即 ping + 周期 ping；每次 ping 启动 timeout，期间任意服务端消息 `onSeen()`（含 pong）清超时；超时无消息 `onDead('pong_timeout')`；发送失败/抛错立即 `onDead('send_failed')`；`probe()` 立即重发并重置超时；`stop()` 清理；`onDead` 只触发一次。
  - `app/server.py`：`ChatSession.handle` 处理 `{"type":"ping","id":x}` 立即回 `{"type":"pong","id":x}`，`record=False`（不进 run 缓冲、不占续传 seq、不记日志）。
  - `app/static/app.js`：`window.hpWsConfig` 可覆盖 `heartbeatMs`/`pongTimeoutMs`；`onopen` 发 hello 后 `heartbeat.start()`；`onmessage` 先 `heartbeat.onSeen()`，`case 'pong'` 忽略；`onclose` 停止心跳并保留 0.5/1/2/5s 退避与 `pendingResume`/`playback.done` 续传；心跳判死 `onHeartbeatDead` 先置 `ws=null`、摘旧 socket handler 并 `close()`，再以 `onSocketClosed({immediate:true})` 0ms 立即重连；`connect()` 对 OPEN/CONNECTING 去重；`online`/`visibilitychange`(visible)/`pageshow`(persisted) 时 OPEN→`probe()` 立即探活，断开→清退避定时器、reset backoff 并立即 `connect()`；启动仍无条件 `connect()`。
- 原因/取舍：浏览器 WebSocket API 不暴露协议层 ping/pong，必须应用层 JSON ping/pong；任意服务端消息都可视为存活（避免正常流式输出时与心跳超时误判）；5s 超时短于 15s 间隔，单次丢包即判死并 0ms 重连，正常断线仍保留退避避免服务不可用时的重连风暴；立即重连前先摘旧 socket handler 避免旧 onclose 二次触发；pong 必须排除在 seqTracker 外否则会污染 resume last_seq。边界：心跳仅页面打开期间生效（关闭/刷新自然重连）；服务端日志对客户端异常断开会记录一次 `WebSocketDisconnected` WARNING，不影响重连。
- 自动化与实测：Node `test_reconnect.js` 12 条、Python `test_ws_heartbeat.py` 2 条；非 live 182 + live 9、Node 62/62；真实 Chromium（8790，600ms/400ms 加速）1.8s 内 3 ping/3 pong、CDP 断网 1.2s 判死并退避重试、恢复网络自动重连（opens=2、pings=6/pongs=5、0 JS 报错）；生产 8790 PID 51463 在线并有 2 条 Edge 预热连接。

## D21（P4.7.1 定稿，2027-01-01）：静态资源版本号 + no-cache，修复 Safari 旧 reconnect.js 与新 app.js 混用导致整页连不上 WS

- 背景/证据：用户反馈「web 输入发送没反应，语音和连续按钮都是灰色」。排查 8790 日志：用户页只请求了 `/` 和 `/app.js`、没有请求 `reconnect.js`，也没有任何 `/ws` 建连记录，页面停在初始「本地 · Hermes」且按钮保持 HTML 默认 `disabled`。根因：静态文件原先无 `Cache-Control`，Safari 启发式缓存保留了 P4.7 前的旧 `reconnect.js`（无 `createHeartbeat`），新 `app.js` 顶层调用 `window.hpReconnect.createHeartbeat(...)` 抛错，IIFE 在 `connect()` 前中断。fresh Chromium 无旧缓存所以正常。
- 决定：
  - `app/static/index.html` 的本地 CSS/JS 引用统一加 `?v=20270101-1`（`rig.css`、`rig.js`、`mouth.js`、`reconnect.js`、`playback.js`、`voice.js`、`app.js`），强制绕过已缓存的旧 URL。
  - `app/server.py` 用 `NoCacheStaticFiles` 子类替换 `StaticFiles`，静态响应统一加 `Cache-Control: no-cache, must-revalidate`（保留 ETag 304 校验），以后改前端不会再被 Safari 启发式缓存卡住。
  - 同步既有接线测试对 `?v=` 查询串的容忍（比较前剥掉查询串）；新增 `test_static_cache.py` 2 条（HTML 所有本地 JS/CSS 均带 `?v=`；`/`、`app.js`、`reconnect.js`、`rig.css` 返回 no-cache）。
- 原因/取舍：只加 no-cache 无法解决「旧页面/旧缓存已存在」的本次故障，必须用带版本的脚本 URL 让 Safari 立刻拉新文件；只加版本号不加 no-cache 则以后每次改 JS 都要手动改版本号，会复发。二者组合同时解决存量与长期问题。新增 `NoCacheStaticFiles` 仅影响静态站点挂载，不影响 `/api/*` 与 `/ws`。
- 自动化与实测：红测 `ecc5ed4`；非 live **184 passed** + live 9（节点前 live 基线未变）、Node 62/62。生产 8790 重启为 PID 59952，响应头确认 `cache-control: no-cache, must-revalidate`，首页引用全部带 `?v=20270101-1`；真实 Safari 刷新后依次加载 7 个带版本资源并成功建立 `/ws` 连接，页面恢复「已连接 · Hermes」、麦克风/连续/发送按钮全部可点，历史消息正常显示。

## D22（P5.1–P5.2 定稿，2027-01-01）：情绪底色生命周期 + 服务端语义导演（正文为准、模型标签增强）

- 背景/证据：用户反馈「agent 跟动作表情没有任何联系」「不能像人一样自然」。离线审计 60 条历史 `hermes-person-web` assistant 消息：仅 22 条带合法 emote、28 条有任意合法表演，`[emote:question]` 等非法值被丢弃；旧 `rig.js` 在动作结束 4.2s 后强制 `setEmotion('smile')`，`run.completed`/`playback.done` 的 `act:nod` 也把表情切回 smile，导致「做哭表情后仍微笑」「动作与回复脱节」。P5.1+P5.2 初版约定「模型显式 emote 优先」，但真实 UI 验收（两次安慰回合）模型输出了 `[act:lean] [emote:happy] 累了就放下来，主人，我抱你～` 等错误标签，页面最终停在开心，证明不能盲信模型 emote。
- 决定：
  - **情绪生命周期（P5.1，`app/static/rig.js`）**：删除动作结束 4.2s 自动 `setEmotion('smile')` 定时器；`emote` 只由显式 `{emote}` 指令更新并保持到下一次显式 emote（底色）；`act` 只更新动作与动作自带特效、动作结束只回 `act='待机中'`，不再覆盖表情；`emote-only` 指令不取消正在收尾的动作；`on_chat` 发合并指令 `{"act":"think","emote":"thinking"}` 且思考底色持续到回复表演；`nod` 不强制改表情。
  - **语义导演（P5.2，`app/stage_rules.py` + `app/director.py`）**：`classify_performance(text)` 纯规则分类器，规则按优先级 joke(3.2→happy/sway) > sad(2.0→shake+sweat 若「别/不要/不哭」，否则 lean+sweat) > comfort(2.6→sad/lean 无 fx) > shy(2.0) > angry(2.0→shake+anger) > surprised(1.8) > sleepy(2.0) > speechless(1.5) > happy(1.6，强线索/≥2 命中→bounce，否则 sparkle) > greet(0.8) > thinking(0.8)；边界：`笑` 用 `(?<!玩)笑(?!话)`、`好呀` 用 `(?<!你)好呀`、英文 hi/hello/hey 等算问候、`request was not processed` 算无语；全部 `re.IGNORECASE`。
  - `Director` 每轮最多一次语义兜底：流式在首句句末（`_SENTENCE_END_RE`，正文 ≥2 字）或正文 ≥16 字触发；`force=True` 流终时，若规则无命中且模型没给合法 emote → 默认 `{"emote":"smile"}` 清掉 thinking；若模型给过合法 emote → 保留，不覆写。
  - **优先级修正**：正文命中规则时以语义方案为最终依据；`_last_emote`/`_last_act` 记录已发指令，语义 emote/act 与已有不同才补发（纠正错误模型标签，避免重复发相同动作），相同则跳过；模型标签仅在规则无命中时作为表演来源（以及 fx/tilt 仍可采纳）。`EMOTE_ALIASES={"question":"thinking","think":"thinking","疑问":"thinking"}`，别名无 act 时合并输出 `{"emote":"thinking","act":"think"}`；`tool.completed(error)` 置 `_last_emote="sad"`、`_saw_emote=True` 防中性正文覆盖。`STAGE_INSTRUCTIONS` 299 字（≤300 契约）：像朋友口语聊天、先接情绪、每轮 1 个 emote、最多 1 个 act、不确定选 smile、不解释，保留全部白名单与 `-16~6`。
- 原因/取舍：免费模型（`upstage/solar-mini-4-5:free`）标签命中率低且会把安慰语气错标成 happy，舞台提示无法约束；由服务端对最终正文做确定性语义分类并直接纠正，才能在真实会话稳定得到合适表演，且不增加模型调用成本/延迟。模型标签保留为规则未覆盖时的补充，避免丢掉模型的细腻选择（如中性正文配特定 emote/fx）。规则列表是关键词+少量否定边界，不是深层语义理解；反讽、复合情绪与长句仍有限，留待 P5.3/P5.4。
- 自动化与实测：`test_stage_rules.py` 21 条、`test_director.py` 新增语义覆盖/同标签不重复/真实安慰回合回归/别名等；Node 新增 `test_rig_lifecycle.js` 5 条；全量 **224 passed**（非 live 215 + live 9 39.20s）、Node **67/67**。真实 8790 UI（`/tmp/hp_p5_accept.py`）输入「我今天有点委屈，你安慰我一下好吗」：模型原始标签 `[act:sway][emote:happy]`，Director 在 delta 后 5ms 内补发 `{"emote":"sad","act":"lean","fx":"sweat"}`；页面时间线 158ms thinking → 3929ms speaking → 4001ms 难过+凑近 → 说话期 sad↔talk 口型交替 → 7403ms 点头收尾并 idle → 8402ms 仍保持难过 sad（无 4.2s 回微笑），0 JS 报错，截图 `/tmp/hp_p5_accept.png`。首轮曾复现「模型显式 happy 优先」导致页面停在 happy，已由本轮语义优先修正并加回归测试。


## D23（P5.3 定稿，2027-01-01）：跨轮情绪余韵（2 个中性回合）+ 句级微动作（开播对齐）+ 审批点头/摇头

- 背景/证据：P5.1–P5.2 后表情能在单轮内跟正文联动且不再被动作收尾覆盖，但用户仍反馈「不能像人一样自然」：① 每轮都从 thinking 重新开始，上一轮的余韵无法延续到下一轮中性回复；② 长回复/多段回复只有开头一个整轮动作，后续句没有轻量头部节奏；③ 审批允许/拒绝只有审批条关闭，缺少即时肢体回应。红测先写并提交 `76de359`：`test_stage_rules.py` 新增 `pick_micro` 14 组参数化用例 + 白名单检查；`test_director.py` 新增 mood 延续/覆盖/thinking 与 stop 不影响、`micro_for_segment`、低置信模型 smile 被余韵覆盖；`test_ws_flow.py` 断言两段回复 seg1 带 `micro=="tilt"`；`test_playback_wiring.py` 断言 `onPlayStart(seg)`/`audio.onplay` 应用 `seg.micro`；`test_p31_approval.py`/`test_ws_approval.py` 断言允许→`{"act":"nod"}`、拒绝→`{"act":"shake"}`、timeout 不加、SSE 去重；`test_rig_lifecycle.js` 断言 micro 不改表情/动作、主动作期间跳过、动作结束可播、未知值忽略。
- 决定：
  - **跨轮 mood**（`app/director.py`）：`MOOD_CARRY_TURNS=2`、`MOOD_EMOTES=("sad","happy","shy","angry","surprised","sleepy")`；新增 `_mood/_mood_left/_mood_carried`。`on_chat` 只清 `_mood_carried`，不清 `_mood/_mood_left`；`_maybe_fallback(force=True)` 在语义规则无命中时，如果 mood 未耗尽就沿用 `self._mood` 并标 `_mood_carried=True`；若模型只给了低置信 `smile/neutral` 且 mood 有效，把模型标签视为「不确定默认值」改发 mood（`smile/neutral` 之外的有效强 emote 仍保留并覆盖 mood）；模型无 emote 且无 mood 时仍默认 smile。`_remember_mood` 只在一轮正常 `_finish_completed` 收尾时调用：本轮是 carried 或最终 emote 不在 `MOOD_EMOTES` 则把 `_mood_left` 减 1（到 0 清 `_mood`），否则把本轮强情绪写入 `_mood` 并重置为 2；`on_stop`/`_finish_failed`/`_finish_cancelled`/thinking 阶段不写入也不消耗余韵。
  - **句级微动作**（`app/stage_rules.py`）：`MICRO_ACTIONS=("nod","tilt","sway")`；`pick_micro(seq,text,emote)`：seq<=0 / 文本 <2 字 / emote sleepy → None；疑问（`?？吗呢怎么为什么什么`）→ tilt；sad/angry → nod；shy → tilt；感叹（`!！`）→ nod；其余按 `(seq-1)%3` 轮换 nod/tilt/sway。微动作不是模型标签，不加入 catalog 白名单。
  - **服务端接线**（`app/server.py`）：`_RunTTS._segment(seq,text)` 调用 `director.micro_for_segment(seq,text)`，非空时写入 `tts.segment["micro"]`；seq0 不写字段。
  - **前端播放对齐**（`app/static/app.js` + `rig.js`）：`onPlayStart(seg)`（以及传统 `<audio>` 降级路径 `audio.onplay`）在该段真正开播时先 `rig.apply({micro: seg.micro})`，再 `setTalking(true)/startMouth()`。`rig.js` 新增 `MICRO` 头部关键帧（nod 320ms / tilt 460ms / sway 520ms，仅 `headWrap` WAAPI 短动画，ease-in-out）；`playMicro` 只在 `state.act==='待机中'` 时播放，不改 emote/act/状态/特效；主动作进行中跳过（不与主表演抢头部骨骼）；`clearAction()` 取消 `microAnim`；`apply` 接受 `cmd.micro`；`window.rig` 对外仍是 `["apply","setTalking","setCatalog","setMouthLevel","setMouthOpen"]` 5 个方法（`test_catalog_consistency.py` 严格校验）。
  - **审批反馈**（`app/director.py`）：`on_approval_resolved` 仍先发 `approval resolved`；choice 为 `once/session/always` 时追加 `{"act":"nod"}`，`deny` 追加 `{"act":"shake"}`，其他/超时只关条不追加；同一 request_id 去重，并更新 `_last_act`。
  - 静态资源版本 `?v=20270101-3` → `?v=20270101-4`（7 处）。
- 原因/取舍：mood 用固定 2 个中性回合的短余韵，能制造「上一轮情绪还没散」的连续感又不会长期停在难过；只在规则无命中时兜底，正文语义仍优先级最高；覆盖低置信 `smile/neutral` 是因为舞台提示明确写了「不确定选 smile」，免费模型常把它当默认标签，若不覆盖 mood 在真实场景几乎不可见；模型强情绪标签仍可替换 mood，避免抢走模型对中性文本的细腻判断。微动作绑定 `tts.segment` 真正开播而非收到段就播，保证头部动作和语音节奏同步；只在空闲时播，避免和整轮主表演（抬头/凑近/歪头）冲突，代价是主动作 1–1.5s 内的前段可能跳过，后续段仍会生效。审批反馈是确定性指令，不做额外语义判断。`tear` 特效未做（避免再叠新 fx 与视觉噪声）；`tool.started/completed` 保持 P1 原行为。
- 自动化与实测：红测 `76de359`；实现后修正两处测试断言从精确合并字典改为按 `emote` 字段判断，并补一条「mood 有效时模型低置信 smile 被覆盖」测试；定向 `test_stage_rules.py + test_director.py` 72 passed；**非 live 238 passed, 9 deselected**；**全量 247 passed**（42.18s）；Node **69/69**。真实生产 8790（PID 73698）页面验收 `/tmp/hp_p53_accept.py`：A 安慰回合模型 `sway+happy` 被语义纠正 sad+lean+sweat，seg1 开播 micro nod 320ms 且状态不变；B/C 中性回复保持 sad（余韵 2→1→0）；D 中性回复衰减 smile；E 三段回复 seg1 nod(320ms)/seg2 tilt(460ms) 均在开播时应用，before/after 表情思考、状态待机不变；整轮 0 JS 报错。只读/测试消息已写入真实 `hermes-person-web` 会话。


## D24（P6.1 定稿，2027-01-01）：剧本式表演协议——内联标签锚定干净正文偏移，先做解析与诊断（播放调度留 P6.2）

- 背景/证据：用户提出让 Agent 在说话时直接带「到哪些字/短语什么表情动作」的剧本式控制，比整轮一套表演更自然。现状问题：标签在文本流到达时立即变成 rig 指令，多段 TTS 时第二句的动作可能早于第一句播完；服务端语义导演/P5.3 micro 只能整轮或固定段级。分析后拆为 P6.1 协议与锚点解析、P6.2 TTS 段映射与音频时钟调度、P6.3 校验与兜底、P6.4 词时间戳。红测 `efbeee5` 先写：`test_stage_protocol.py` 提示词契约改为剧本格式（≤600 字，含「剧本/舞台指示/紧贴/之前/不要全堆在开头/示例/每句最多」并可保留全部白名单），WS 端到端断言 `assistant.done.cues`；`test_director.py` 新增锚点偏移、前导空格跳过与别名归一、非法/重复 act 过滤与轮次重置、`done` 携带 cues。
- 决定：
  - `STAGE_INSTRUCTIONS`（`app/director.py`）：387 字剧本提示，正文=台词、方括号=舞台指示（隐藏不朗读）；标签紧贴触发它的词或短句之前、不要全堆在开头；示例 `[emote:sad]别难过，[act:lean]我陪着你。`；每句最多 1 个动作、表情只在情绪转折时换、不确定选 smile、不解释；白名单与 tilt `-16~6` 仍全部来自 catalog。
  - `Director.cues`：新增 `_record_cue(kind,value)`，仅在标签通过现有校验后记录 `{"kind": kind, "value": value, "offset": len(self._clean_text)}`。offset 表示该标签所作用的干净正文起点（标签紧跟的下一段文字的第一个字符）；`_emit_text` 遇到标签后前导空格时把处于边界的 cue offset 前移到实际文字；emote 别名归一 value（`question/think/疑问→thinking`），tilt 用 clamp 后的 float，act 单轮首个只记一个，非法标签不记；`on_chat` 重置 `cues=[]`。
  - `_done_msg()`：若本轮 `cues` 非空则附带 `cues: [dict(...)]`；无标签回合不增加字段，保持既有 `assistant.done` 精确形状与前端兼容。旧即时 rig 行为本节点不改（P6.2 才切到播放时钟），TTS/delta 文本继续无标签残留。
- 原因/取舍：把标签位置定义为「干净正文偏移」而不是时间戳，因为文本先于音频到达、TTS 段间还有停顿/裁剪；字符偏移是流式解析时可确定、且后续可映射到 TTS 段/音频时间的稳定锚点。只在 done 附带、不新建独立协议帧，先把解析结果用于诊断与测试；不改变现有前端播放路径，降低回归面。提示词从 299 字放宽到 600 字上限，增量输入 token 很小，但真实探针证明免费模型仍不遵循（干净会话 2/2 无标签；页面会话仍把标签堆在 offset 0），因此后续必须做服务端校验/纠错/兜底，不能把提示词当唯一手段。
- 自动化与实测：红测 `efbeee5`；实现后修正两条红测自身的断言笔误（多空格的期望文本、去掉未设 run_id 的旧帧）；定向 44 passed；非 live **242 passed, 9 deselected**；全量 **251 passed**（40.38s）；Node **69/69**。真实 8790（PID 76498）`/tmp/hp_p61_accept.py`：回合 A 的 `done.cues` 记录 `sway/happy` 均 offset 0（模型旧习惯），语义导演仍纠正 sad+lean+sweat；回合 B 模型无标签，done 无 cues，3 段 TTS/微动作不受影响；0 JS 报错。干净会话直接探测 `create_run` 两次均无标签，作为 P6.2/P6.3 必须加服务端兜底与模型评估的证据。

## D25（P6.2 定稿，2027-01-01）：具身导演分镜 + TTS 段锚点 + 前端音频时钟调度（P6.1 模型手写标签降级为兼容层）

- 背景/证据：用户先指出「让模型在正文里手写表情动作标签」实际不行（免费模型 `upstage/solar-mini-4-5:free` 干净会话 2/2 不写标签，旧页面历史还会把 `[act:sway][emote:happy]` 堆在 offset 0 且语义标错），随后要求「按具身智能机器人表情/动作/语音协作的方向搞一搞」。合适的分工不是让模型当编剧，而是：**模型只说干净台词，服务端当舞台导演生成分镜，前端跟着音频播放时钟执行**。同时真实多段 TTS 的体感问题是：段 2 的动作不能在第一段音频还没播完就提前做，句级 micro 也应落在真正开播时刻。
- 决定：
  - **干净台词契约**（`app/director.py`）：`STAGE_INSTRUCTIONS` 改为约 100 字提示——只输出要说出口的台词，不输出任何表情/动作/特效/角度/方括号标签，表演由服务端统一安排；P6.1 的方括号解析/`cues` 解析保留为可选兼容层（旧模型若仍写标签会被剥离且不进入正文），不再作为主方案。`_content_rig()` 在 `tts_enabled=True` 时抑制正文即时 emote/act/fx/tilt 指令（思考/工具/审批/收尾等非内容指令保留）；`tts_enabled=False` 仍保留旧即时行为，兼容既有 Director 单测。
  - **服务端具身导演分镜**（`app/stage_rules.py`）：新增 `anchor_for_action(text, act)` 动作触发词锚点表（如 lean→「别哭/难过/委屈/抱抱」、shake→「别哭/不要/不许」、think→「要不要/为什么/怎么/吗」、nod→「好的/当然/没问题」等，未命中回退 offset 0）与 `build_stage_cues(text, plan, emote=None)`：顺序为 `emote@0`、`fx@0`、`act@触发短语最早匹配位置`；`别哭，我陪着你。` + sad/lean → emote sad@0 + act lean@3。`Director._maybe_fallback` 无论是否产生即时指令都把整轮方案记入 `_stage_plan`；`segment_cues(seq,text)` 为每段 TTS 生成段内相对 offset：首段带 emote（及 fx），主 act 仅挂在真正说出触发短语的那一段且整轮只挂一次；后续段默认不重复 emote，但若流式早期只看到中性前半句、方案后来才落定，会在新段首补发一次 emote 切换（`_stage_emote_sent` 去重），保证表情与分镜一致。
  - **TTS 段接线**（`app/server.py`）：`_RunTTS._segment(seq,text)` 调 `director.segment_cues(seq,text)`，非空写入 `tts.segment["cues"]`（段内相对字符 offset），保留既有 `micro`；TTS 全失败（`delivered==0`）时调用 `director.on_playback_done(run_id, stage_played=False)`，补最终底色与 nod+idle，避免无音频时停在 thinking。
  - **整轮分镜诊断**（`app/director.py`）：`assistant.done` 对所有非空正文附带服务端全局 `cues`（干净正文全局 offset），供诊断/前端兼容；TTS 全失败且 `tts_enabled` 无段时 `_finish_completed` 合并补 `{emote, act:nod}` 后回到 idle；正常有音频时仍等前端 `playback.done` 再 nod+idle。
  - **前端音频时钟**（`app/static/stage.js` 新增，UMD `window.hpStage`）：`cueDelayMs(text, offset, durationMs)` 按「有效字符比例 × 音频时长」估时（忽略空白/中英文标点），例如 9 字句第 3 字对应 2400ms = 800ms；`planSegmentCues(seg, durationMs)` 只接受 `emote|act|fx|tilt|micro` 合法 kind，未知 kind 忽略，按 atMs 稳定排序；`createRunner(apply, opts)` 0ms cue 同步执行、其余 `setTimeout`，`start()` 先取消旧定时器，`cancel()`/generation guard 保证打断、切段、停止后迟到的旧回调不会补做动作。
  - **播放接线**（`app/static/playback.js` + `app/static/app.js` + `app/static/index.html`）：`onPlayStart(seg, clip)` 把当前 clip 交给 `app.js`；WebAudio 引擎用 `(clip.end - clip.start) * 1000` 启动该段 cues，旧 `<audio>` 降级路径用 `audio.duration`；`onPlayEnd`/`stopPlayback` 取消未触发定时器；段级 `seg.micro` 仍在开播时 `rig.apply({micro})`；`index.html` 在 app.js 前加载 `stage.js`，全部本地静态资源版本升到 `?v=20270101-5`。
- 原因/取舍：具身智能机器人的自然协作不是让语言模型兼任低层表演编排，而是「语言层只负责说什么 / 导演层把语义映射为带锚点的分镜 / 执行层跟真实音频时钟走」三层解耦。字符比例估时零额外成本、无额外 TTS 协议依赖，对中文短句/子句足够稳；缺点是每段内锚点时间受语速影响（长段同字速近似成立），若后续不够准再接 edge-tts WordBoundary 词级时间戳（P6.4）。段内只挂一次主 act、micro 只在主动作空闲时可播，避免头部/身体骨骼抢动作；流式方案晚落定时在后续段首补发 emote，是折中「首声不等全文」与「最终分镜一致」的结果。P6.1 的模型手写标签解析不再承诺效果，只作为兼容与诊断，不删除旧代码。
- 自动化：红测 `5bda2e3`（新增 `test_stage_director.py`、`test_stage_clock.js`，更新 `test_playback_wiring.py`、`test_ws_flow.py`）；实现后补 1 条「流式前半句中性、后半句方案落定补发 emote 切换」用例 `test_segment_cues_emit_emote_change_when_plan_resolves_later`。最终非 live **255 passed, 9 deselected**（8.53s）；全量 **264 passed**（43.38s，含 live 9）；Node **73/73**（含新 `test_stage_clock.js` 4/4）。旧即时 rig 断言按行为有意变化更新：tts 开启时正文到达不再发内容 rig，`done.cues` 改为服务端分镜，TTS 全失败补 emote+nod。
- 真实 8790 验收：首次发现 8790 仍被旧 P6.1 进程 PID 76498 占用（新 PID 80717 因 Errno 48 绑定失败，脚本打到旧服务结果无效）；`kill -9 76498` 后重启为 PID 81040（`lsof` 确认新进程监听 8790），重跑 `/tmp/hp_p62_accept.py`（headless Chromium，真实 Gateway，0 JS 报错）：
  - 回合 A「我今天有点委屈，你安慰我一下好吗」→ 回复干净台词 `委屈就说给我听，我先不急着哭。`；服务端分镜 `emote:sad@0 / fx:sweat@0 / act:lean@0`（全局 done.cues 同）；TTS seq0 4111ms 到达，cues 同段，4119ms 开播即应用 sad+fxsweat+lean；seq1 5587ms 开播触发 `micro:nod`；7178ms 播放完成触发收尾 nod；全程无模型即时内容 rig。
  - 回合 B 三句回复「今天多云，风有点大。出门得注意保暖。周末要不要出门？」→ 3 段 TTS 均带段内 cues：seq0 `emote:sad@0`（上轮 sad 余韵，流式前半段中性时先按 mood 走）、seq1 无 cue 仅 `micro:nod`、seq2 方案落定后 `emote:thinking@0` + `act:think@2`（锚在「要不要」）；实际应用时刻 9907ms sad → 12193ms micro nod → 13946ms micro tilt + emote thinking → 14291ms act think → 15620ms nod；页面最终「思考 thinking · 动作：点头」，0 JS 报错，截图 `/tmp/hp_p62_accept.png`。真实响应 8.4s（本轮 gateway run.completed 及时；前一次验收曾出现 28.6s 的模型残尾延迟，与 P6.2 无关）。
- 结论：**P6.2 PASS**。模型只说干净台词、服务端具身导演生成分镜、TTS 段带锚点、前端跟音频时钟执行闭环已在真实页面跑通；总测试 264/73 全绿。待办：P6.3 语义一致性与更多锚点规则/兜底、P6.4 可选词边界时间戳、以及真实多轮后观察长段估时精度与动作收尾观感。

## D26（P6.3 定稿，2027-01-01）：分镜多拍 + 语义/锚点补齐 + 微动作让位 + TTS 段元数据严格按 seq 顺序生成

- 背景/问题：P6.2 后真实表演仍偏「整轮一套」：① `cheer/peek` 动作在 rig 动作库和服务端锚点表里都有，但语义规则从未产出它们；② “别难过/别生气”这类否定式安慰会被“难过/生气”负面词命中，导致底色错误或凭空多出 `fx:sweat`；③ 单轮只发一个 emote + 一个 act，多句回复里安慰后转疑问（“别难过，我陪着你。周末要不要一起出门？”）第二句无法切到思考表情和托腮动作；④ 同一段已有锚定 act 时仍会下发 `micro`（P6.2 验收 Turn B 的 seg2 先播 micro tilt，约 345ms 后被 act think 打断，视觉上抢骨骼）；⑤ 首次 P6.3 真实验收暴露 P6.2 遗留并发 bug：TTS 并发合成（≤2）时后一句先完成首块，`_await_first` 乱序调用 `director.segment_cues`，把“首段 emote/已发 act”状态顺序打乱（seg0 只剩 lean、seg1 拿了 sad、后续 think 节拍全丢）。
- 决定：
  - **语义规则补齐**（`app/stage_rules.py`）：新增 `_CHEER_PATTERNS`（加油/别放弃/坚持/相信你/最棒/你行的/你能行/你可以的/你一定可以）→ `{"emote":"happy","act":"cheer"}`（权重 2.2）；`_PEEK_PATTERNS`（我来啦/上线啦/我来看看/让我看看/探头/出现一下）→ `{"emote":"smile","act":"peek"}`（权重 2.0）；`_COMFORT_PATTERNS` 补否定式安慰「别难过/不要难过/别伤心/不要伤心/别生气/不要生气/别担心/不要担心/别紧张/不要紧张/别害怕/不要害怕」，避免被负面词抢走情绪，也避免 `_plan_sad` 误带 `fx:sweat`（「别难过」现在走 comfort sad/lean 无 fx，且 lean 锚点落在「别难过」offset 0）。
  - **锚点边界**（`app/stage_rules.py`）：`shake` 锚点改用负向后视 `(?<!要)不要`、`(?<!能)不能`、`(?<!对)不对`、`(?<!可)不可以` 等，避免把疑问「要不要/能不能/可不可以/对不对」误当劝阻；`peek` 锚点接入 `_PEEK_PATTERNS`。
  - **多拍分镜**（`app/stage_rules.py`）：新增 `is_complete_sentence`、`split_sentence_spans`（按句末标点切句保留全局 offset，数字/字母范围 `10~20` 不误切）、`sentence_beat`；`build_stage_cues` 在首拍 emote/fx 之后扫描后续完整句：若该句本地 `classify_performance` 命中不同情绪，在句首补一条 emote 切换并把该句自己的 act 锚到触发短语（每拍最多一个动作）；半句（逗号/顿号/分号结尾）不触发本地切换，避免「好呀，」把安慰底色抢成开心；同一拍内不重复发 emote/act；全局 `done.cues` 与分段 `segment_cues` 共用同一套规则。
  - **分段接线**（`app/director.py`）：`segment_cues` 改用 `sentence_beat`，首次仍按基础方案切底色；后续完整句本地情绪变化时发新 emote + 本地锚定 act（`_stage_act_emitted` 置 True 防重复补旧情绪动作）；未变化时若本段出现主 act 锚点且尚未发过则发一次；`micro_for_segment(seq,text,has_act=False)` 在 `has_act=True` 时直接返回 None。
  - **TTS 顺序修复**（`app/server.py`）：`_segment` 只建基础段（seq/text/url/run_id）；新增 `_attach_stage(seg)` 在 `_pump` 真正按 `next_send` 顺序发送前调用 `director.segment_cues` 与 `micro_for_segment(has_act=...)`，彻底避免并发 TTS 乱序完成污染有状态的导演分镜；新增回归测试 `test_ws_stage_cues_are_assigned_in_seq_order_when_tts_finishes_out_of_order`（用 `synth_delays` 让第二句先出首块，修复前确实失败）。
- 原因/取舍：让表演从“整轮一个底色”进到“按句/按词转折”，但只在完整句且本地规则明确换情绪时切拍，且半句不切，避免 TTS 逗号软切导致表情抖动；动作仍优先锚定触发短语，找不到锚点的动画回退该拍起点；`micro` 让位于同段主动作，避免两个头部骨骼动画互相打断。`cheer/peek` 用规则而不是靠模型标签，成本零增加、可离线回退。TTS 分镜元数据在 `_pump` 顺序生成而不是在并发完成回调里生成，是修复状态机竞态的根本做法，音频首块到达仍然可以乱序预取，不影响首声延迟。**代价/边界**：多句多拍最多每句一次 emote/act，不做逗号级多拍（留给后续更细的节奏或 P6.4 词边界）；否定式规则只覆盖常见安慰短语，不处理复杂反讽/双重否定；`build_stage_cues` 的 `done.cues` 与流式分段在实际极长句/缓存合并段上可能有细微时间差异，以 `tts.segment.cues` 为播放执行准绳。
- 自动化：红测 `1872933`（新增规则/锚点/多拍/分流断言，更新 `test_ws_tts_second_segment_emotion_beat_suppresses_micro`）；真实验收发现乱序竞态后补 `test_ws_stage_cues_are_assigned_in_seq_order_when_tts_finishes_out_of_order`（先失败后修复）；`test_director.py` 中「别难过」lean 锚点按 P6.3 规则从 offset 1 更新为 offset 0。最终非 live **268 passed, 9 deselected**（8.74s）；全量 **277 passed**（57.65s，含 live 9）；Node **73/73**（前端时钟模块未改）。
- 真实 8790 验收（重启为 PID 85326，`/tmp/hp_p63_accept.py`，headless Chromium + 真实 Gateway，全程 0 JS 报错）：
  - A_multi 提示两句话 → 回复「别难过，我陪着你。周末要不要一起出门？」；`done.cues = sad@0, lean@0, thinking@9, think@11`；两段 TTS：seq0 `emote:sad@0 + act:lean@0`，seq1 `emote:thinking@0 + act:think@2`（无 micro）；页面应用时序 2430ms `sad+lean`（开播同刻）→ 4478ms 切 `thinking`（第二段开播）→ 4823ms `act:think`（「要不要」位置）；时间线 难过+凑近 → 思考 → 托腮思考 → 收尾点头；首轮验收曾复现乱序 bug（seg0 只有 lean、seg1 拿 sad），修复后重跑为本结果。
  - B_cheer 强制原话「加油，你一定可以的！」→ 服务端 `happy@0 + act:cheer@0`，音频 10409ms 到达、10415ms 开播即应用（开播→执行 6ms），页面 10441ms 显示「开心 happy · 动作：加油」。
  - C_peek 强制原话「我来啦，让我看看～」→ `smile@0 + act:peek@0`，15530ms 到达、15535ms 开播即应用（5ms），页面 15562ms 显示「微笑 smile · 动作：探头」；本轮模型残尾延迟约 20s（音频 15.5s 播完、gateway `run.completed` 约 35s 才到，已知既有问题，不影响分镜），最终收尾点头、0 JS 报错。
  - 验收输出：`/tmp/hp_p63_accept.out`、`/tmp/hp_p63_result.json`、`/tmp/hp_p63_accept.png`。
- 结论：**P6.3 PASS**。多拍分镜、cheer/peek 动作接入、否定式安慰边界、微动作让位、并发 TTS 分镜顺序竞态修复均通过自动化与真实验收；Python 277/Node 73 全绿。下一步按计划做 P6.4 词级对齐（可选，按需）或 P6.5 持续生命感/分层 rig，用户确认再继续。

## D27（P6.4 定稿，2027-01-01）：Edge WordBoundary 词级对齐 + sidecar 元数据通道 + 前端按词起点调度（缺省回退比例估时）

- 背景/问题：P6.2/P6.3 用「有效字数比例 × 裁剪后音频时长」估算 cue 时间。实际裁剪后时长很短（只保留语音段）且语速/停顿不均，比例估时误差明显：真实样本「别哭，我陪着你。」trim 后 1369ms，offset 3（「我」）比例估时 2/6×1369≈456ms，而 Edge WordBoundary 显示「我」在原始音频 850ms、扣裁剪起点 158.6ms 后应为 691ms（提前约 235ms 触发，动作抢在词前）。同时首声延迟要求限制：`tts.segment` 在首块音频到达即发送，不能等整句合成完再带词时间，否则牺牲首声。
- 决定：
  - **在 Edge 侧开启 WordBoundary 并统一采集**（`app/tts.py`）：长连接池 `speech.config` 改为 `sentenceBoundaryEnabled:false, wordBoundaryEnabled:true`，`TTSConfig(..., "WordBoundary")`；库回退通道 `edge_tts.Communicate(text, voice, boundary="WordBoundary")`。`_EdgeConn.synthesize` 解析 `Path:audio.metadata` 文本帧里的 JSON `Metadata[]`（`Type=="WordBoundary"`，`Data.Offset/Duration` 为 100ns tick，1ms=10000 tick，文本 html.unescape），库通道读取 `WordBoundary` chunk，统一归一化为 `[{text, startMs, endMs}]`。
  - **无侵入采集**：用 `contextvars.ContextVar` + `capture_word_boundaries(sink)` 把当前合成任务的收集列表传到底层，保持 `_iter_edge_audio(text, voice)` 旧签名不变（现有测试/上层 monkeypatch 不受影响）。`_iter_edge_audio_retry` 每次尝试用独立 attempt 缓冲，只有产出过音频且成功的尝试才把词边界提交到外层 sink，避免失败重试混入重复/废弃词；command 兜底无词边界。
  - **sidecar 与 `/api/tts/meta`**：整句流式合成成功落盘 mp3 后原子写入 `<sha1>.words.json`（空词表不写，避免影响旧目录/测试）；新增 `GET /api/tts/meta?text=` 返回 `{key, ready, words}`（非空且 ≤500 字校验 400；有 sidecar → `ready:true`；旧缓存无 sidecar/合成中 → `ready:false` + 已收词/空）。不延迟 `tts.segment` 首块发送，也不额外发起 TTS 合成。
  - **前端获取与调度**（`app/static/app.js` + `playback.js` + `stage.js`）：`playback.js` 预取调用 `load(e.seg.url, signal, e.seg)` 把段对象传给 `loadAudioClip`；`app.js` 在整段音频 fetch 完成后（此时 sidecar 已落盘）发起 `/api/tts/meta`，与 `decodeAudioData` 并行，取到 `ready:true` 且非空则挂到 `seg.words`，失败/无 sidecar 不阻塞播放。`stage.js` 新增 `wordTimeMs(text, offset, words, clipStartMs)`：按有效字数累计定位 offset 所在词（标点处落到下一词起点），取该词 `startMs - clipStartMs` 并夹到 `[0, durationMs]`；`cueDelayMs(text, offset, durationMs, words?, clipStartMs?)` 优先词时间，词表为空/覆盖不到目标字时回退 P6.2 有效字比例。`planSegmentCues(seg, durationMs, opts?)` / `createRunner.start(seg, durationMs, opts?)` 透传 `{clipStartMs}`；`app.js` 播放时传 `clip.start * 1000`（WebAudio 裁剪起点）。静态资源版本升到 `?v=20270101-6`。
- 原因/取舍：词时间戳来自真实 TTS 合成而非估算，能对齐停顿与不规则语速；由于 transcript 常被裁剪开头静音，必须扣除 `clipStartMs` 才能映射到裁剪后的播放时间轴（首词可能为负，夹到 0）。不把 words 塞进 `tts.segment` 是为了不牺牲首声（首块即发），改用音频 fetch 完成后的本地 `/api/tts/meta` 并行请求（Chromium 实测 ~1–4ms）+ 解码并行，几乎零额外等待；旧版本已缓存的 mp3 没有 sidecar 时自动回退比例估时（不会出错，但无词级精度，属于预期降级），重新合成后即生成 sidecar。Edge WordBoundary 的 `startMs` 比感知到的音频起音略早（实测约 70–100ms，来自合成时间轴/编码延迟），但比比例估时误差小得多；不引入拍脑袋的固定补偿常数，避免过拟合。若词表与正文覆盖明显不一致则自然回退比例估时。
- 自动化：红测 `df57996`（新增 `app/tests/test_tts_words.py` 6 条：配置标志、长连接 audio.metadata 解析、库通道 boundary 参数与采集、流任务 sidecar + `/api/tts/meta`、重试丢弃失败尝试词边界、旧缓存 not-ready 与参数校验；更新 `test_tts.py` FakeComm 接受 `boundary`；`test_stage_clock.js` 新增 2 条词时间/透传测试；`test_playback_wiring.py` 新增接线检查）。最终非 live **275 passed, 9 deselected**（8.04s）；全量 **284 passed**（38.32s，含 live 9）；Node **75/75**（舞台时钟 6/6）。另用真实 Edge 长连接池独立探针验证：长文本首块 1032ms、总 1118ms，词表 10 项（100→3600ms）与 mp3 同目录 sidecar 正常。
- 真实 8790 验收（旧 PID 85326 对 SIGTERM 未退出，`kill -9` 后重启为 PID 88984；`/tmp/hp_p64_accept.py`，headless Chromium + 真实 Gateway，新旧缓存对照）：
  - 首次跑因 P6.3 验收留下的旧 mp3 缓存没有 sidecar，A_multi/C_question 的 `seg.words` 为 0，舞台按比例估时正常回退（验证降级路径不报错）；清掉本轮 3 条测试文本的旧缓存 mp3 后重跑，三回合 `/api/tts/meta` 均 200 且 `wordsCount` 为 6/6/4，均走词级时间。
  - A_multi：回复「别难过，我陪着你。周末要不要一起出门？」；seg0 words 6 个、`sad+lean@0` 开播同刻；seg1 words `周末100–512.5 / 要不要525–912.5 / 一起925–1212.5 / 出门1225–1662.5`，clipStart 167.98ms，`thinking@0 + think@357ms`；页面 8882ms 切 thinking，9240ms（+358ms）触发托腮思考，收尾点头；0 JS 报错。
  - B_lean：回复「别哭，我陪着你。」；words 6 个，clipStart 158.64ms，durationMs 1369ms，`sad@0 + lean@691ms`（850−158.64）；页面 20032ms 开播 sad，20724ms（+692ms）应用 lean（旧比例估时约 456ms，提前 235ms 的误差被修正）；0 JS 报错。
  - C_question：回复「周末要不要一起出门？」；words 4 个，clipStart 167.98ms，durationMs 1540ms，`thinking@0 + think@357ms`；页面 26110ms 开播，26470ms（+360ms）触发托腮思考；0 JS 报错。
  - 验收输出：`/tmp/hp_p64_accept.out`、`/tmp/hp_p64_result.json`、`/tmp/hp_p64_accept.png`。
- 结论：**P6.4 PASS**。Edge WordBoundary 词级时间戳已在长连接池与库回退双路径采集并缓存 sidecar，前端并行取 meta 并在舞台时钟按词起点执行，缺省/旧缓存保留比例估时降级；Python 284/Node 75 全绿，真实页面 0 JS 报错。下一步按计划进入 P6.5 持续生命感与分层 rig（呼吸/视线/倾听 + 骨骼分层叠加）。

## D28（P6.5 定稿，2027-01-01）：分层 rig + 待机持续生命感（呼吸/视线/倾听微动）

- 背景/问题：P6.3/P6.4 已让分镜按词级音频时钟逐拍触发，但角色「不说话时」只有固定 4.8s 的 CSS 呼吸和 2.4–5.0s 随机眨眼；`rig.js` 只有一个 `headWrap` 骨骼层，主动作和句级 micro 共用它（micro 在 `state.act !== '待机中'` 时直接跳过），无法叠加；现有素材只有整身图 + 12 张头部表情帧，没有独立眼/脸/嘴图层。目标是让待机时也持续有「活着」的微动，并把动作/微动作/待机生命感拆到独立图层，同时保持 `window.rig` 对外 5 方法不变、服务端协议不变。
- 决定：
  - **分层 DOM**（`app/static/index.html` + `rig.css`）：`#charFloat`（身体呼吸 CSS 动画）→ `#charMotion`（身体动作 + `--voice` 音量跟随）→ `#headTilt`（头角度）→ `#headLife`（待机生命感）→ `#headWrap`（主动作）→ `#microWrap`（句级 micro）→ `#faceGaze`（视线）→ `.head` 表情帧（face/lips 由 talk↔底色换帧 + `--voice` 表达）。新增的 `headLife`/`microWrap`/`faceGaze` 都是 `position:absolute; inset:0; transform-origin:48.12% 55%`，与 `headTilt` 共用颈顶支点，不改动图片坐标；素材没有独立眼睛/嘴唇图，因此 eyes/lips 暂以 `faceGaze` 整体视线微移 + 换帧实现，未来有拆件素材可直接替换 `faceGaze` 内部而不改调度器。
  - **独立 micro 层**（`rig.js`）：`playAction` 只动 `headWrap`/身体；`playMicro` 改在 `microWrap` 上播放，取消「主动作期间跳过」限制（`clearAction` 不再取消 micro），动作与句级 micro 可同时存在、各自收尾。P5.3 旧断言「主动作期间跳过」按分层设计有意改为「叠加播放」，Node 用例同步更新。
  - **待机生命感调度**（`rig.js`）：新增 `LIFE` 六种低幅度动画——`gazeLeft/gazeRight/gazeUp` 在 `faceGaze` 上（±0.55% 平移 + ±0.45° 转动，1.9–2.3s），`listenNod/listenTilt/listenSway` 在 `headLife` 上（≤1.4°，2.3–3.0s）；`scheduleLife` 每 2.6–4.6s 触发一次，按 `gazeLeft → listenNod → gazeRight → listenTilt → listenSway` 轮转；`thinking` 底色时交替 `gazeUp` 与 `listenTilt`。仅在 `!state.talking && state.act==='待机中' && state.emote!=='sleepy'` 时播放：说话中暂停、停声后自动恢复，困倦只保留慢呼吸；待机微动不写 status，不改 emote/act，不打断主动作或 micro（独立图层）。
  - **表情化呼吸**（`rig.js` + `rig.css`）：`BREATH` 表在 `setEmotion` 时写根变量 `--breath-dur`/`--breath-y`（默认 4.8s/-3px、happy 4.2s/-3.4px、sad 5.8s/-2.1px、thinking 5.4s/-2.3px、sleepy 6.6s/-4.2px），`.char-breathe` 动画改为 `breathe var(--breath-dur, 4.8s)`，关键帧读取 `var(--breath-y,-3px)`；呼吸节奏随底色变化且不占 JS 定时器。静态资源版本升到 `?v=20270101-7`。
- 原因/取舍：待机微动与句级 micro、主动作必须分图层才能同时收尾；共用 `headWrap` 时只能互斥或互相 `cancel()`。把「持续生命感」放在独立 `headLife`/`faceGaze` 并限制幅度小于句级 micro，避免一直乱动抢台词语气；说话中暂停是防止口型/动作期间叠加头部晃动。没有独立脸部/眼睛/嘴唇素材，不造假图层，先以 `faceGaze` + 帧切换把分层骨架跑通；后续若补充拆件素材，只需替换最内层 image 结构。`window.rig` 不新增方法（`test_catalog_consistency.py::test_rig_js_public_surface` 守护），前端接线零改动。
- 自动化：红测 `43aef30`（`test_rig_lifecycle.js` 扩展假 DOM 为多层并记录 `animate` 目标，更新 micro 分层用例，新增待机生命感/说话暂停恢复/呼吸变量 3 条；`test_catalog_consistency.py` 新增 `test_index_stage_has_layered_rig` 守护 DOM 嵌套顺序、CSS 变量与 `rig.js` 图层绑定）。实现后定向测试转绿，非 live **276 passed, 9 deselected**（8.12s）；全量 **285 passed**（39.16s，含 live 9）；Node **78/78**（`test_rig_lifecycle.js` 10/10）。
- 真实 8790 验收（重启为 PID 90783；`/tmp/hp_p65_accept.py`，headless Chromium + 真实 Gateway + 真实 `Element.prototype.animate` 记录，0 JS 报错）：
  - 分层结构：7 个 id 全在且嵌套正确，`#faceGaze` 内 12 个 `.head` 帧；加载 `rig.js?v=20270101-7`；初始 `--breath-dur=4.8s`、`--breath-y=-3px`、`charFloat.animationName=breathe`、`animationDuration=4.8s`；调用 `rig.apply({emote:'sleepy'})` 后 `--breath-dur` 与真实 computed `animationDuration` 同步变为 `6.6s`，切回 `smile` 恢复 `4.8s`。
  - 待机 11s：`faceGaze` 于 4.585s 播放左看（1900ms），`headLife` 于 8.919s 播放轻点头（2300ms）；状态时间线只有一条「微笑 smile / 头部 -10°」，证明待机生命感不改写状态；0 JS 报错。
  - 真实回合「请只回复这一句话，不要加任何字：别哭，我陪着你。」：服务端 `sad@0 + lean@3` 正常分镜；`headWrap` 在 11.277s 播放托腮思考（1500ms），17.402s 切 sad，18.081s 播放凑近（1000ms，fade 19.162s 结束）；说话播放窗口内没有待机动画；19.162s 后 `talking=false`，20.062s/23.155s/27.170s/30.963s 待机 `headLife`/`faceGaze` 自动恢复（共 5 次），最终状态「难过 sad / 头部 -10°」、呼吸变量 5.8s；本回合 gateway `run.completed`/status idle 残尾到 35.033s 才回来（既有独立链路问题，收尾 nod 在 35.033s 触发），不影响待机生命感与分层验收。
  - 验收输出：`/tmp/hp_p65_accept.out`、`/tmp/hp_p65_result.json`、`/tmp/hp_p65_accept.png`。
- 结论：**P6.5 PASS**。舞台已升级为分层叠加（身体呼吸/动作、头部角度/待机生命感/主动作/句级 micro、faceGaze 视线、face+lips 换帧），待机持续呼吸/眨眼/视线/倾听微动在真实页面跑通，动作期间 micro 可叠加；Python 285/Node 78 全绿，真实页面 0 JS 报错。

## D29（P6.6 定稿，2027-01-01）：多连接会话隔离 + 回包直达（根治多标签页/窗口抢线导致的“收尾残尾”）

- 背景/问题：P6.5 验收记录里 `playback.done` 19:43:09 已到服务端、页面却约 16s 后才收到收尾 `nod`/`idle`，当时误记为 gateway `run.completed` 残尾。P6.6 排查发现：`_SESSIONS` 只按 `settings.session_id` 共享一个 `ChatSession`，而 `ChatSession` 只有单个 `self.ws`，`attach()` 直接覆盖；用户同时开着 Safari / 其他标签页 / Dashboard iframe / Electron 小窗时，后连页面会抢走前面连接的 `hello.ok` / `pong` / `playback.done` 触发帧。
- 根因证据：P6.5 验收服务端日志显示 `ws chat` 19:43:01、`ws playback.done` 19:43:09（与音频播完时刻一致），同期有多个额外 `WebSocket /ws [accepted]`（63893/63897/63898），最终收尾帧被发往其他连接；对生产 8790 做双 WS 探针时，第 2 个连接建立后第 1 个连接发送 hello/ping 收不到回包；`lsof` 可见 `com.apple`（用户浏览器）一直连着 8790。
- 决定：
  - **会话 key 按标签页隔离**（`app/server.py`）：`_SESSIONS: dict[tuple[str, str], ChatSession]`，key 为 `(settings.session_id, client_id)`；`client_id` 取自 WS query `?client_id=`，strip 后截断 64 字符，默认空串（旧客户端/历史测试仍共享 `("hermes-person-web", "")` 会话，resume 行为不变）。`_acquire_session(settings, client_id="")` 取/建会话；`ws_endpoint` 读取 `client_id` 并调用 `session.handle(msg, websocket)`。
  - **同一会话多连接广播业务帧、回包直达请求方**（`ChatSession`）：
    - `self._clients: list[WebSocket]` 替换单 `ws`（保留只读 `ws` property 兼容判空）；`attach()` 去重后 append；`detach()` / `_drop_client()` 只摘对应连接，最后一个连接断开时才清 `_voice` 并 `_cancel_voice_task()`；TTS/run/缓冲在断线后继续供重连 resume。
    - 新增 `_raw_send_to(websocket, msg)`（失败只摘该连接）与 `_send_direct(websocket, msg)`（持 `_send_lock` 只发请求连接）；`_raw_send(msg)` 改为遍历 `_clients` 快照广播。`send()`/`send_many()` 仍然入 RunBuffer 并广播，所以同 `client_id` 复制标签页能收到相同 run 帧/收尾帧。
    - `handle(msg, websocket=None)`：`hello.ok`、`pong` 走 `_send_direct`；`resume` 透传 `websocket`。`on_resume(run_id, last_seq, websocket=None)` 持 `_send_lock` 将 `resume.miss`、逐帧 replay、`resume.ok` 全部只发给重连请求方（`target = websocket or self.ws`），不再广播给同会话其他连接。
  - **前端每标签页稳定 client_id**（`app/static/app.js`）：`CLIENT_KEY='hp_client_id'`，`sessionStorage` 保存（刷新保留同一会话可 resume，新标签页得到不同值），优先 `crypto.randomUUID()`，失败回退时间戳+随机串，sessionStorage 不可用回退内存值；`connect()` 拼接 `/ws?client_id=<encodeURIComponent>`。静态资源版本统一升 `?v=20270101-8`（顺手补齐之前漏升的 `rig.css?v=…-4`）。
  - 不引入基于猜测的 gateway 状态轮询 `GET /v1/runs/{id}`；先验证真实收尾是否即时，若仍存在独立 gateway 延迟再另行取证处理。
- 原因/取舍：不能简单把所有连接广播共享单 session——会导致多个标签页同时播同一段音频、互相串上下文。按 client_id 分会话后各自独立；同 client_id 复制标签页保留广播以保证状态同步，但 hello/pong/resume 必须直达请求方，否则仍会出现抢线与重连循环。旧 `/ws` 无 query 保持默认空 client_id 共享会话，保证旧测试与旧客户端兼容。
- 自动化：红测 `1edc32c` 新增 `app/tests/test_ws_multi_client.py` 4 条（双 client_id 会话隔离与各自 pong、同 client_id 复制标签页广播 run/收尾且 pong 直达、client_id 重连 resume 与跨 client_id resume.miss、app.js client_id 接线），红测 4 failed。实现后第 3 条因重连早于第二段 delta 入缓冲出现测试时序竞态，补 `time.sleep(0.6)` 等断线期间第二段+run.completed 入缓冲后 4 passed；非 live **280 passed, 9 deselected**（11.35s）；全量 **289 passed**（43.55s，含 live 9）；Node **78/78**。
- 真实 8790 验收（验收时重启 PID 92376；补 `_drop_client` 清理小改后最终重启 PID 92859；`/tmp/hp_p66_accept.py`，headless Chromium + 真实 Gateway，0 JS 报错）：
  - 双标签页：tab1 `hp_client_id=66528ba5-66b1-4aa4-96ed-594bff54ba06`、tab2 `90b9ee20-39bb-4305-bd61-7c052fbde5fa`，两者均「已连接 · Hermes」、发送按钮可用；tab2 打开后 tab1 仍保持连接且 `wsUrls` 仅 1 条（未触发重连）。
  - 原始双 WS 探针（client_id=probeA/probeB）：w1/w2 各自收到 `hello.ok`；w2 建立后 w1 ping → `pong id=11`、w2 ping → `pong id=22`，不再抢线。
  - 真实回合「请只回复这一句话，不要加任何字：别哭，我陪着你。」：chat 305ms → thinking 307ms → speaking 22602ms → tts.segment 22606ms → assistant.done 22780ms → 页面 `playback.done` 24456ms，**同毫秒 24456ms** 收到 `rig act:nod` + `status idle`（收尾残尾 0ms，旧验收约 16s）；期间 15028ms 心跳 pong 正常；applied 含 `sad`/`lean`/`nod`，结束截图「难过 sad / 动作：点头」。该回合模型首包排队约 22.3s 属前段生成等待，与 P6.6 收尾链无关。
  - 最终进程 PID 92859 复测双 WS 冒烟：A/B 各自 hello.ok、ping 各自 pong；输出 `/tmp/hp_p66_accept.out`、`/tmp/hp_p66_result.json`、`/tmp/hp_p66_accept.png`。
- 结论：**P6.6 PASS**。多标签页/多窗口共用会话抢线已根治，收尾回包直达且 0ms 残尾；Python 289/Node 78 全绿，真实页面 0 JS 报错。**更正 D28 备注**：P6.5 验收中「gateway 残尾 20s 级延迟」至少主要是多连接抢线造成的假象，不能再据此断言 gateway 存在独立残尾；后续若再观察到收尾延迟，先看是否多连接/旧缓存/日志时间线再决定是否引入 gateway 状态查询。

## D30（P6.7 定稿，2027-01-01）：倾听态具身反馈（neutral + lean + 加密点头/歪头，替代无语侧目）

- 背景/问题：语音链路里用户一开口（按住说话录音、连续模式检测到 speech、连续模式下打断）前端统一 `rig.apply({act:'lean', emote:'speechless'})`。查看素材对照图后确认 `rig-head-speechless.webp` 是侧目「无语」表情，用户倾诉时角色却侧目显得不耐烦；且 lean 动作 1.06s 结束后只靠空闲 `LIFE` 以 2.6–4.6s 节奏触发，倾听反馈稀疏，和「真的人物对话」的专注倾听感不符。
- 决定：
  - **新增倾听态命令**（`app/static/rig.js`，不增公开方法）：`apply({listen:true|false})` 只维护内部 `state.listening`，不改 emote/act 状态；`window.rig` 对外仍是 5 个方法（`test_rig_js_public_surface` 守护）。
  - **倾听节奏与动画**：新增 `LISTEN` 三式（`nod` 1300ms、`tilt` 2200ms、`sway` 2000ms），轮转顺序 `nod → tilt → sway → nod → tilt`，均走 `headLife` 独立图层；倾听态下 `scheduleLife` 间隔改为 `1200 + rand*900` ms，只播放 `LISTEN` 轮转，`canListenLife` 要求 `state.listening && !state.talking && state.emote !== 'sleepy'`。退出倾听时 `cancelLifeAnims()` 取消在途的 `headLife`/`faceGaze` 动画并重置待机节奏；`setTalking(true)` 若仍在倾听态会自动退出并取消在途动画，保证「她开始说话」时不会残留倾听点头。
  - **前端接线**（`app/static/app.js`）：新增 `applyListeningPreset()` = `rig.apply({ listen: true, act: 'lean', emote: 'neutral' })` 与 `clearListeningPreset()` = `rig.apply({ listen: false })`；按住说话开始（录音真正启动后）、连续模式 `onContinuousState('speaking')`、连续打断 `onContinuousInterrupt()`、以及 `status` 里 `cont.speaking` 分支全部改用倾听预设，替换掉全部 4 处 `emote:'speechless'`。退出路径 `abortVoice`（含断线）、`finishVoiceRecord`（松手/提交）、`onContinuousState` 非 speaking、`disableContinuous` 全部调用 `clearListeningPreset()`。静态资源升 `?v=20270101-9`。
- 原因/取舍：不复用 `speechless` 作为「倾听态」信号（它是模型语义导演真实会用的「无语」表情）；用显式 `listen` 布尔让倾听生命感与情绪底色解耦：`neutral` 由 app 设为默认倾听底色，若导演/模型后续在说话中切表情不受影响。`LISTEN` 放 `headLife` 独立图层而不是 `headWrap`/`microWrap`，可与 lean 身体动作叠加且不打乱说话分镜；退出/说话自动取消在途动画避免点头拖进回复开头。保留 `listen` 布尔值校验，非布尔值忽略。
- 自动化：红测 `9a1cd04`（`test_rig_lifecycle.js` 假 animate 记录 canceled，新增倾听节奏/退出取消与说话自动结束 2 条；新增 `test_listen_performance.py` 3 条守护倾听预设、退出路径与公开接口不变），红测 Node 2 failed / Python 3 failed。实现后定向转绿；非 live **283 passed, 9 deselected**（11.28s）；全量 **292 passed**（47.67s，含 live 9）；Node **80/80**（`test_rig_lifecycle.js` 12/12）。
- 真实 8790 验收（重启 PID 94233；`/tmp/hp_p67_accept.py`，headless Chromium + 注入假麦克风/MediaRecorder 走真实 app.js 按住说话流程，真实 WAAPI/rig.apply 记录，0 JS 报错）：
  - 加载资源全部 `?v=20270101-9`；页面「已连接 · Hermes」。
  - `pointerdown` 后 68ms 应用 `{listen:true, act:'lean', emote:'neutral'}`，`connHint`「听你说…（松开发送）」、录音按钮 `.rec`；状态显示「平静 neutral」，无 speechless。
  - 5.2s 倾听期间 `headLife` 依次在 1841ms（1300ms 点头）、3124ms（2200ms 歪头）、4979ms（2000ms 轻晃）触发，前两次被后一次按设计取消，第三次在松手时被取消；2.2s 截图状态「平静 neutral · 头部 -10°」；0 JS 报错。
  - 松手 `pointerup` 后立刻应用 `{listen:false}` 并取消在途倾听动画（cancel mark true）。验收用假麦克风没有真实音频，服务端记录 `voice.end 无录音数据` 后回 `run.error`（emote speechless + fx sweat），该帧发生在倾听态已退出之后，不是倾听态残留；真实语音会走 STT→transcript→thinking。
  - 输出：`/tmp/hp_p67_accept.out`、`/tmp/hp_p67_result.json`、`/tmp/hp_p67_accept.png`。
- 结论：**P6.7 PASS**。用户开口时角色不再侧目「无语」，而是专注 neutral + 凑近 + 每 1.2–2.1s 一次的点头/歪头/轻晃；松手/断句/关闭/断线/她开口均会干净退出倾听态。Python 292/Node 80 全绿，真实页面 0 JS 报错。


## D31（P6.8 定稿，2027-01-01）：首段分句节拍由前端舞台时钟补齐（不动服务端分镜）

- 背景/问题：服务端 `Director.micro_for_segment` 对 `seq <= 0` 返回 None，且本段已有 `act` 时不补 micro；真实回合里首段常只带 `emote`（如「今天多云，风有点大。」首段只有 `emote smile@0`、无 `act`、`micro=None`），整段说话期间除口型/呼吸外没有头部节拍，偏静态。服务端分镜的精确断言（P6.2–P6.5）和多段回复后续段的 `micro` 已稳定，不宜改服务端规则破坏既有契约。
- 决定（纯前端 `app/static/stage.js`）：
  - `planSegmentCues(seg, durationMs, opts)` 仅在 `seg` 有非空 `cues`、没有 `kind:'act'` 的显式 cue、没有 `seg.micro`、`durationMs > 0` 时，考虑在分句标点（`， , 、 ； ; ： :`）后的下一个分句起点自动补一个轻量节拍：普通句补 `{micro:'nod'}`，含 `?`/`？` 的句子补 `{micro:'tilt'}`。
  - 选边界规则：文本有效字（去标点空白）总数 `< 8` 不补；跳过连续标点/空白后，分句点前后有效字各 `< 3` 不补；在候选分句点中取最接近句子中点的那个（平手取前）。时间调用已有 `cueDelayMs(text, offset, dur, seg.words, clipStartMs)`（优先 Edge WordBoundary 词时间，缺省有效字比例），仅当 `0 < beatAt < dur` 才加入；`atMs` 相同时排在显式 cue 之后（`seq = items.length`）。`!seg.cues.length` 时早退，旧 segment 无 cues 行为不变。
  - `app/static/index.html` 静态资源统一升 `?v=20270101-10`。服务端协议、Director、TTS 均不改。
- 原因/取舍：节拍必须跟真实音频时钟与词边界走，放前端才能不依赖服务端重复下发；只在「本段没有任何主动作」时补一拍，避免和导演/模型的 `act` 抢注意力；用 `micro` 而非 `act`，走独立 `microWrap` 图层，不盖住表情底色和头角度。
- 自动化：红测 `6e170f6` 在 `app/tests/test_stage_clock.js` 新增 2 条（词级对齐 `今天多云，风有点大。` 期望 `smile@0 → micro nod@741ms`；无 words 时中点 1000ms；疑问句 `tilt@1800ms`；有 `act`/已有 `micro`/过短/无分句不补），初跑 6 pass / 2 failed。实现后 `test_stage_clock.js` 8/8；全部 Node **82/82**；Python 非 live **283 passed, 9 deselected**（11.22s）；全量 **292 passed**（48.57s，含 live 9）。
- 真实 8790 验收（重启 PID 95399；`/tmp/hp_p68_accept.py`，headless Chromium 注入 WebSocket/`rig.apply`/`rig.setTalking`/`Element.prototype.animate` 记录，0 JS 报错）：
  - 页面资源全部 `?v=20270101-10`，「已连接 · Hermes」。
  - 真实回合「请只回复这一句话，不要加任何字：今天多云，风有点大。」→ 模型严格回复「今天多云，风有点大。」；`tts.segment` `seq=0` `text=今天多云，风有点大。` `cues=[{kind:'emote',value:'smile',offset:0}]` `micro=null`，正好触发 P6.8。
  - 清掉该文本旧缓存重新合成后 `/api/tts/meta` 返回 `ready:true`，词表 5 项（今天 100–487.5、多云 500–1000、风 1187.5–1375、有点 1387.5–1712.5、大 1712.5–1937.5ms）。页面 applied：`{emote:'smile'}`@3981ms → `{micro:'nod'}`@5006ms（开播后 1025ms，≈ 风 startMs 1187.5 − 裁剪起点约 160ms）→ 收尾 `{act:'nod'}`@6268ms，同时 `microWrap.animate` 320ms@5006ms；截图 `/tmp/hp_p68_accept.png`（状态「微笑 smile」、回复气泡、实时麦克风图标）。
  - 输出：`/tmp/hp_p68_accept.out`、`/tmp/hp_p68_result.json`、`/tmp/hp_p68_accept.png`。
- 结论：**P6.8 PASS**。首段没有主动作/微动作时也能在分句标点处跟词级时间自然点头/歪头一拍，不再整段静态；有主动作/已有 micro/过短/无分句保持不补。Python 292/Node 82 全绿，真实页面 0 JS 报错。


## D32（P6.9 定稿，2027-01-01）：表情/动作/动画衔接自然化（口型覆盖层 + 叠层表情交接 + 当前姿态接续）

- 背景/问题（真实页面探针量化，`/tmp/hp_p69_probe.py` 改动前 `/tmp/hp_p69_before_keep.out`）：安慰回合「别哭，我陪着你。」说话阶段共 112 个采样帧、口型开合 85 次（44 开/41 闭），出现 28 次可见表情切换；`sad` 与 `talk` 整脸帧随每个音节来回替换（`sad+talk→talk→sad+talk…`），眨眼也把底帧摘掉单独显示 `blink`；两张 `.head` 各用 90ms linear 交叉淡入，叠加后最大单层不透明度最低 0.55，44 帧低于 0.97（整脸发虚/闪烁）。根因：
  1. `renderHead()` 在说话时直接把整张脸帧切到通用 `talk` 帧、闭嘴切回 emote，80ms 口型冷却 vs 90ms 淡入淡出持续重叠；且 `talk` 帧是通用张嘴（近微笑/平静），在 sad/happy/thinking 上每音节换脸显得表情乱闪。
  2. 表情/眨眼都直接 toggle `.head.on`；旧帧被移除时与新增帧同时 0→1 / 1→0 透明过渡，两张半透明叠加后整体 alpha 只有 0.75 左右，产生亮度掉帧；眨眼同样触发整脸过渡。
  3. WAAPI 动画（micro/动作/待机/倾听）被新动画接替时先 `cancelAnim` 再 `animate`，cancel 瞬间 transform 跳回 none 再重新起手；同一动作（连续模式反复下发 `act:lean` 倾听预设）每次都重启。
  4. 纯身体动作与头部动作共用 `actionTimer`，新动作会清掉旧动作收尾计时；`--voice` 身体跟随在停声时瞬间回 0。
- 决定：
  - **口型覆盖层（不再整脸 talk 换脸）**：`index.html` 在 `#faceGaze` 内新增 `<img class="lyr mouth-layer" id="talkMouth" src="assets/rig-head-talk.webp">`；`rig.css` 用 `radial-gradient(ellipse 11.7% 6.1% at 46.5% 46.55%, #000 86%, transparent 100%)` 软蒙版（含 `-webkit-mask-image`）只取嘴部区域（坐标按 957×1276 原图标定，覆盖 smile/happy 最宽嘴角），`opacity .06s linear` 开合。`renderHead()` 不再因 `state.talking/mouthOpen` 切换 `.head` 帧，只把 `e.mouth` toggle `.on`；底帧说话全程保持当前 emote。
  - **表情叠层交接**：`.head` 默认 `opacity:0;z-index:1;transition:none`；`.head.on` 顶层 `z-index:2` 以 `.18s cubic-bezier(.22,.61,.36,1)` 淡入；旧帧 `showBase()` 里从 `.on` 转为 `.leaving` + `.out`，CSS `opacity:1` 保持 `.18s` 延迟后再用 `.16s ease-out` 淡出（`transition:opacity .16s ease-out .18s`），底部始终有一张不透明帧，新帧完全盖上后旧帧才淡出；380ms 后清理 leaving 类。`setEmotion` 同 emote 不重复 applyBreath；重复 emote 不触发过渡。
  - **眨眼叠加**：`doBlink()` 不再撤掉底帧，只给 blink 帧加 `.on`（`[data-expr="blink"]` `z-index:3`、65ms 淡入淡出）叠在底帧之上，120ms 后移除；非 BLINKABLE 表情切换时清掉 blink。
  - **在途动画平滑接续**：新增 `readTransform(el)`（`getComputedStyle(el).transform`）与 `startSmoothAnim(el, prev, frames, opts)`：读取当前计算姿态，必要时 cancel 旧动画，把新动画首帧（offset 0）的 transform 替换为当前矩阵，其余关键帧不变；`playAction`（headWrap）、`playMicro`、`playLifeEvent`（faceGaze/headLife）、`playListenEvent` 全部改走该 helper。微动作/动作/倾听/待机被接替时不再跳回 none。
  - **动作幂等与身体动画独立收尾**：`state.actId` + 在途 `actionTimer` 存在时，同 id 动作直接 return（连续模式多次 `applyListeningPreset()` 不再重启 lean）；body 动作使用独立 `bodyTimer`/`activeBody`，头部-only 新动作不打断仍在播放的身体 CSS 动画，计时结束自行移除对应 `act-*` 类；旧 `actionTimer` 只负责状态条收尾。`--voice` 身体跟加 `transition:scale .12s ease-out,translate .12s ease-out` 平滑起停。
  - `index.html` 资源版本统一升 `?v=20270101-11`。
- 原因/取舍：没有独立眼/嘴图层，整张 `talk` 帧在 sad/happy 等表情上必然表情不一致；用蒙版只叠嘴部是现有素材下最接近 2D 嘴型动画的方案，代价是蒙版区域使用 talk 帧的嘴与部分脸颊，需按原始 957×1276 坐标标定并覆盖最宽嘴角（最初 8.4% 椭圆会漏出 smile/happy 嘴角残影，后用 11.7%×6.1% 椭圆覆盖全部 10 个非撞脸表情）。叠层交接而不是 CSS 对称 crossfade 是为避免 alpha 合成掉帧；旧帧延迟淡出确保任何时刻至少一张脸完全不透明。平滑接续读取 computed matrix 比调 `commitStyles` 简单且兼容 fake DOM 测试（测试提供 getComputedStyle mock）。
- 自动化：红测 `b124f29` 在 `app/tests/test_rig_lifecycle.js` 新增 5 条（口型覆盖层底帧不变/眨眼叠加不撤底帧/表情 leaving 叠层交接/重复动作不重启/在途动画首帧接住当前姿态），初跑 12 pass / 5 failed；新增 `app/tests/test_rig_transition_markup.py` 2 条静态守护（口型蒙版与 leaving/姿态接续标记），初跑 2 failed。实现后 Node **87/87**（`test_rig_lifecycle.js` 17/17）；Python 非 live **285 passed, 9 deselected**（11.35s）；全量 **294 passed**（45.38s，含 live 9）。
- 真实 8790 验收（PID 98470；`/tmp/hp_p69_probe.py` 前后对比 + `/tmp/hp_p69_accept.py`，headless Chromium 注入 rAF 采样/WS hook，0 JS 报错）：
  - 页面资源全部 `?v=20270101-11`，`#talkMouth` 存在，computed mask 为 `radial-gradient(11.7% 6.1% at 46.5% 46.55%, rgb(0,0,0) 0%, rgb(0,0,0) 86%, transparent 100%)`。
  - 改动前 vs 后（安慰回合「请只回复这一句话，不要加任何字：别哭，我陪着你。」）：可见表情切换 28 → 5（改为 neutral→thinking→sad 的叠层交接 + 眨眼叠加 `blink+thinking` 两次），`sad+talk`/`talk` 不再出现；说话中 `talk` 整脸 `.on` 帧数 **0**；整脸 `max opacity` 全程 **1.0**（旧最低 0.55），低不透明帧（<0.97）**44 → 0**；112 个说话采样帧中 111 帧底帧为 sad（首帧为 speaking 状态刚到、sad cue 尚未应用），口型 86 次开合，`mouthOn` 在说话中切换 10 次；0 JS 报错。
  - 在途 micro `nod` 140ms 时切 `tilt`：接替前矩阵 `matrix(0.999895,-0.0145119,0.0145119,0.999895,0,5.46209)`，24ms 后 `matrix(0.9999,-0.0141956,0.0141956,0.9999,0,5.43146)`，位移/角度折算跳变 **0.041**（旧实现 cancel 回 none 再起会明显跳变）。
  - 重复 `apply({listen:true,act:'lean',emote:'neutral'})`：同一 `CSSAnimation` 对象 `same=true`、`startTime=291.457ms` 不变，`currentTime` 250→400ms 持续前进（未重启）。
  - 视觉核对：`/tmp/hp_p69_accept.png`（真实回合中途：难过 sad、张嘴，无 smile 嘴角残留）；`/tmp/hp_p69_mouth_close2.png`（sad/smile/neutral/thinking/happy/shy 闭嘴-张嘴特写对照）；`/tmp/hp_p69_states_sheet.png`（各状态整身）；`/tmp/hp_p69_accept.out`、`/tmp/hp_p69_result.json`。
- 结论：**P6.9 PASS**。说话口型不再导致整脸闪烁/表情不一致，表情切换全程不透明无发虚，眨眼不闪底帧，在途动画平滑接续、重复动作不重启；Python 294/Node 87 全绿，真实页面 0 JS 报错。


## D33（P6.10 定稿，2027-01-01）：待机静养与动作衔接自然化（眨眼眼睑蒙版 + 去掉待机整头动画 + 身体动作 WAAPI 接替）

- 背景/问题（真实 8790 探针 `/tmp/hp_p610_idle_probe.py`、`/tmp/hp_p610_turn_probe.py`，基线 `/tmp/hp_p610_idle_before.json`、`/tmp/hp_p610_turn_before.json`）：用户反馈“啥也没干头上上下下、时不时闪 1 帧笑、动作之间衔接奇怪”。
  1. 自动眨眼使用的 `rig-head-blink.webp` 实际是**闭眼大笑整脸**（露齿笑嘴），旧实现把整张 blink 叠在 neutral/thinking 上，每次眨眼都闪一下笑脸。
  2. 待机 `LIFE` 每 2.6–4.6s 从 `[gazeLeft, listenNod, gazeRight, listenTilt, listenSway]` 轮转，5 个里 3 个是头部动作；而现有素材是单张头图，`faceGaze` 平移/旋转实际带动整头；叠加 `breathe` 的 -3px + scale(1.004)，待机整头上下约 5px。
  3. `nod` 旧关键帧是双峰上下（`translateY(2.4%)` 两次），`shake` 5 次快摆；身体动作靠增删 `.act-*` CSS 类，动作切换直接 cancel 回 none 产生跳变；`microWrap` 可在头部主动作进行中叠加；`setTalking(true)` 只在 `listening` 时取消 lifeAnim，思考期 `listenTilt` 拖进开口。
- 决定：
  - **眨眼只取眼睑蒙版**：保留 12 张 `.head`（catalog 契约），`rig.css` 给 `.head[data-expr="blink"]` 加双椭圆软蒙版（`radial-gradient(ellipse 7.9% 4.9% at 41.6% 35.3%, #000 0%, #000 82%, transparent 100%)` 与 `8.2% 4.9% at 58.4% 36.0%`，含 `-webkit-mask-image`），只叠闭眼眼睑；`BLINKABLE` 扩为除 blink 外全部 11 个表情（含 talk）。离线 PIL 与真实 7 表情截图确认不泄露笑嘴。
  - **待机静养**：删除整头 `LIFE`/`pickLifeKey`/`playLifeEvent`/`canIdleLife`/`gazeAnim`/`scheduleLife`；`headLife` 只保留倾听反馈（`scheduleListen/stopListenLoop`，条件 `listening && !talking && emote!=='sleepy' && !headActionActive()`）；`init()` 不再启动待机循环；`apply` 监听切换时取消并启动/停止倾听循环；`setTalking(true)` 无条件取消在途倾听/待机头部动画并停倾听循环；`apply({listen:true, act:'lean'})` 的 lean 为纯身体动作不阻塞倾听。
  - **呼吸收敛**：`@keyframes breathe` 改为 `translateY(calc(var(--breath-y, -3px) * .5)) scale(1.0022)`（原 -3px/1.004，整头上下约减半）。
  - **动作舒缓与衔接**：`rig.js` 调整 `ACTIONS` 时长/幅度（`nod` 820ms 单次下垂 1.4%/-1.6deg 后 0.2% 缓冲；`shake` 820ms 三次 ±3.4deg；`think` 1400ms；`lean` 900ms；等），`MICRO`/`LISTEN` 幅度同步收敛；新增 `BODY_MOTION`（`bounce, cheer, surprise, shy, lean, sway, doze, peek`）全部改走 `charMotion` 的 WAAPI 动画，移除 `rig.css` 旧 `.act-*` 关键帧；`playAction` 同 id 在途幂等，头部新动作先 `settleMicro()` 用 140ms 平滑收拢在途 micro，身体动作由 `startSmoothAnim` 从当前计算矩阵接替并由 `bodyTimer` 独立收尾；`playMicro` 在 `headActionActive()` 时直接拒绝新 micro；`clearAction` 只递增 seq/清 actionTimer；头部主动作进行中不再叠加 micro。
  - `index.html` 静态资源统一升 `?v=20270101-12`。
- 原因/取舍：素材没有独立眼睛图层，直接换 blink 整脸必然带出笑嘴；用眼睑双椭圆蒙版是现有单图素材下唯一不泄露嘴型/腮红的办法。待机单图下任何视线/点头都是整头动，用户要的是安静陪伴感，因此完全取消待机整头 LIFE，把 `headLife` 只留给“倾听中”这一有交互语义的场景。身体动作迁到 WAAPI 而不是 CSS 类，是为了能在动作接替时读 computed matrix 从当前姿态续接；纯身体动作不影响头部倾听循环，保持 P6.7 倾听时 lean 可用。
- 自动化：红测 `ecd08f9` 在 `app/tests/test_rig_lifecycle.js` 新增/改写用例（待机 0 次生命感动画、blink 只叠底帧不切 smile 整脸、nod 单次下垂、身体动作 WAAPI 与接替、头部动作收拢在途 micro 并抑制新 micro 等），初跑 14 pass / 5 failed；`app/tests/test_rig_transition_markup.py` 追加 3 条（眼睑双椭圆蒙版、LIFE 移除+LISTEN 保留+呼吸 calc、BODY_MOTION 与无 act-* 类操作），`app/tests/test_catalog_consistency.py` 改为断言 BODY_MOTION 键序。实现后 `test_rig_lifecycle.js` **19/19**、Node 全部 **89/89**；Python 非 live **288 passed, 9 deselected**（11.31s）；全量 **297 passed**（49.36s，含 live 9）。
- 真实 8790 验收（重启 PID 1752；`/tmp/hp_p610_idle_accept.py`、`/tmp/hp_p610_accept.py`，headless Chromium，0 JS 报错）：
  - 资源全部 `?v=20270101-12`；blink 帧 computed mask 为两条径向渐变眼睑蒙版；自动眨眼采样 12.5s：3 次 blink 均 `base=neutral`，smile 帧可见 0 帧；`headLife/faceGaze/headWrap/microWrap` 待机动画 **0** 次；`charFloat` translateY -1.4~0、scale 1~1.0022，`faceGaze` top 峰峰值 **2.62px**；0 JS 报错。
  - 真实安慰回合「请只回复这一句话，不要加任何字：别哭，我陪着你。」：60ms `thinking/{act:think,emote:thinking}` → 5887ms speaking → 5914ms sad → 6610ms `lean` WAAPI 900ms → 7759ms 停声 → 7762ms `nod` 820ms（`none → translateY(1.4%) rotate(-1.6deg) → translateY(0.2%) rotate(-0.25deg) → none` 单次下垂）；全程除 think 外无待机/倾听整头动画，无 120ms 头部抖动；0 JS 报错。
  - 动作接替诊断（真实页）：lean 300ms 时矩阵 `matrix(1.02871, 0, 0, 1.02871, 0, 3.54401)`，切 sway 35ms 后 `matrix(1.02867, -9.77e-05, 9.77e-05, 1.02867, 0, 3.53919)`（平移差 0.005px、无回弹）；micro nod 在途 167ms 时切头部 `nod`：microWrap 收拢动画 140ms 从当前矩阵到 none，头部动作期间新 `micro:'tilt'` 不再创建新动画；0 JS 报错。
  - 视觉：`/tmp/hp_p610_accept.png`（真实回合后 sad + 闭眼眼睑）；`/tmp/hp_p610_face_zoom.png`（7 个表情 + 眼睑蒙版特写拼图）；`/tmp/hp_p610_blink_sheet.png`；输出 `/tmp/hp_p610_idle_result.json`、`/tmp/hp_p610_turn_after.json`。
- 结论：**P6.10 PASS**。待机不再整头上下、眨眼不再闪笑、动作舒缓且可在中途平滑接替；Python 297/Node 89 全绿，真实页面 0 JS 报错。


## D34（P6.11 定稿，2027-01-01）：对话在场节奏自然化（neutral 基线 + 长等待回神 + 说完余温回落 + 取消跨轮 mood）

- 背景/问题（用户反馈）：
  1. **刚打开就一直咧嘴笑很尴尬**：`rig.js` 初始 `state.emote='smile'`、`init()` `setEmotion('smile')`、呼吸兜底 `BREATH.smile`，`index.html` 初始 on 帧与状态文案也是 smile；`smile` 素材是露齿笑，高强度社交信号被当成默认底色。
  2. **说完话一直保持最后一个表情很尴尬**：P5.1 rig 契约“emote 保持到下一次显式 emote”，服务端 `Director.on_playback_done` 只发 `act:nod + status idle` 没有回落；P5.3 的跨轮 mood 余韵（`MOOD_CARRY_TURNS=2`）还会把 sad/happy 带进下一轮中性回复；未命中规则的中性正文默认 `emote:"smile"`（director 4 处 + stage_rules 2 处兜底），导致日常闲聊反复咧嘴笑。
  3. 等待回复时 `on_chat` 立刻 `act:think, emote:thinking`，模型/TTS 首包可能 3–12s，思考脸长时间冻住；审批等待也没有切回 neutral。
- 决定（按“两个人面对面聊天”的场景拆解，完整场景表见 `docs/dialogue-presence.md`）：
  - **基线 neutral 化**：`rig.js` 初始 state/init/呼吸兜底、`index.html` 初始 on 帧与状态文案、服务端中性无规则正文默认 emote 全部改 `neutral`（规则明确命中的 smile/happy/sad 等与模型显式合法 emote 保留）。
  - **取消跨轮 mood**：删除 `MOOD_CARRY_TURNS`/`MOOD_EMOTES`/`_mood`/`_mood_left`/`_mood_carried`/`_remember_mood` 及相关分支；每轮按本轮内容重新分类，情绪只属于当前话语，轮后由前端短余温回落。
  - **新增纯逻辑 `app/static/presence.js`（UMD，`window.hpPresence` + CommonJS）**：`DEFAULT_EMOTE='neutral'`、`WAIT_RELAX_MS=2600`、`SETTLE_MS={neutral:0,thinking:900,smile:1400,surprised:1500,speechless:1500,sleepy:1600,happy:1800,shy:1800,sad:2000,angry:2000}`、未知非空 1600、空/neutral 0；`createPresence({apply,setTimer,clearTimer,waitMs,initialEmote})` 提供 `enterThinking()`（2.6s 后若仍 thinking 则 apply neutral）、`enterSpeaking()`（清 wait/settle）、`enterListening()`、`enterIdle()`（按当前 emote 余温后回落，回调校验 state/emote 未变）、`noteEmote()`（更新当前 emote；idle 时重排余温；speaking/listening 清 wait；thinking 保留 wait 但 emote 变了会 no-op）、`reset()`、`getState()/getEmote()`；已 neutral 不重复下发，旧定时器不得覆盖新状态。
  - **app.js 接线**：`presence` 实例 initialEmote neutral；所有 `rig.apply` 收敛到 `applyRig(cmd)` 统一先 `presence.noteEmote(cmd.emote)` 再驱动 rig；`submitChat`/`status:thinking`/`resume.ok:thinking` → `enterThinking()`；**只有音频真正开播**（`ensurePlaybackEngine().onPlayStart` 与 fallback `audio.onplay`）才 `enterSpeaking()`，避免 `status:speaking` 文本先到、TTS 未开播时过早取消等待保护；`status:idle`/`resume.ok:idle`/录音结束 → `enterIdle()`；`applyListeningPreset()` → `enterListening()`；审批 request → `applyRig({emote:'neutral'})` 专注等待（不改服务端既有 `act:tilt` 协议）；stop 按钮 → `applyRig({emote:'neutral'})` + `presence.reset('neutral')`；`resume.miss` reset；静态资源统一 `?v=20270101-13`。
- 原因/取舍：表情是“当下这句话的瞬时天气”，neutral 才是“我在听/我在等你”的家；余温要盖住收尾 nod 820ms 又不能让用户觉得表情不散，因此按情绪给 0.9–2.0s，强情绪 2.0s、笑 1.4s、思考 0.9s。思考等待 2.6s 是“短思考不闪回、长等待不冻脸”的折中。若在 `status:speaking` 就 enterSpeaking，TTS 首段延迟 1–2s 时仍会冻着思考脸，所以用真实开播作为发言起点。跨轮情绪会让新话题被旧情绪染色，故服务端不做多轮 mood，改由前端短余温制造人味。
- 自动化：红测 `e87ff21`（`app/tests/test_presence.js` 7 条；`test_rig_lifecycle.js` 初始 neutral/呼吸/眨眼/叠层断言；`test_rig_transition_markup.py` 2 条 P6.11 契约；`test_director.py` 5 条 mood 新契约；`test_stage_director.py`/`test_ws_flow.py` neutral 断言）+ 对齐 `1119fbb`（`test_ws_voice.py`/`test_resume.py`/`test_playback_wiring.py`）。实现后 Node 全部 **96/96**（presence 7/7、rig_lifecycle 19/19）；Python 非 live **290 passed, 9 deselected**（11.40s）；全量 **299 passed**（58.37s，含 live 9）。
- 真实 8790 验收（重启 PID 5388；`/tmp/hp_p611_accept.py`，headless Chromium，0 JS 报错）：
  - 开页：资源全部 `?v=20270101-13`，`presence.js` 在 `app.js` 前加载；初始 `head=neutral`、`smileOn=false`；待机 3.2s 状态条保持「平静 neutral」，一次眼睑眨眼叠在 neutral（3176ms），smile 可见 0 帧。
  - 安慰回合「别哭，我陪着你。」：click 3411ms → 3480ms `thinking` → **6080ms 等待回神 neutral（约 2.6s）** → TTS 首段 10063ms 带 `sad@0 / lean@3`、10071ms 开播才应用 sad（证明等待保护未被提前取消）→ 10772ms lean → 11924ms `nod` + `status idle` → **13931ms 回 neutral（idle 后 +2007ms，余温内完成 820ms 收尾 nod）**。
  - 中性话题「今天周五，多云转晴。」：click 14426ms → 17031ms 等待回 neutral（+2605ms）→ status:speaking 20456ms（TTS 未到，保持 neutral）→ TTS 段 21930ms `cues=[emote:neutral@0]` → idle 24853ms；**全程 14426ms 之后无任何 sad 应用**，上一轮情绪不跨话题；assistant.done 文本精确为「今天周五，多云转晴。」、cues neutral。
  - 问候「你好呀！」：click 26579ms → 29181ms 等待回 neutral → TTS 段 32403ms `smile@0 / nod@0` → 32609ms 应用 smile+nod → idle 33544ms → **34951ms 回 neutral（idle 后 +1407ms）**；显式规则情绪仍保留，余温按 smile 表回落。
  - 视觉：`/tmp/hp_p611_initial.png`（打开 3.2s 后待机 neutral）、`/tmp/hp_p611_accept.png`（三轮结束余温回落后的 neutral）；输出 `/tmp/hp_p611_accept.json`、`/tmp/hp_p611_accept.log`。
- 结论：**P6.11 PASS**。基线不再咧嘴笑、长等待不再冻思考脸、说完有短暂余温后自然回落 neutral、话题间不携带旧情绪；Python 299/Node 96 全绿，真实页面 0 JS 报错。

## D35（P6.12 定稿，2027-01-01）：闲时自处小活动（无人说话时角色自己找点轻量事做）

- 背景/问题（用户反馈）：P6.11 解决了「刚打开尬笑、说完挂表情」，但闲下来时角色只是 `neutral` 眨眼干等，用户提出「人闲下来会刷手机、思考或做点别的，现在闲下来没什么做的」。
- 素材约束：现有 `app/static/assets` 只有 `rig-body.webp`（肩颈以上，无手臂/手）和 12 张 `rig-head-*.webp`（neutral/thinking/sleepy/smile 等，无手机/道具帧），本项目素材版权说明也不得单独再分发/衍生；因此本轮不新增美术资产，「刷手机」需单开新素材/新立绘节点，本轮先用现有素材做 3 个轻量活动。
- 决定：
  - 新增 UMD 纯逻辑 `app/static/idle.js`（`window.hpIdle` + CommonJS）：`GRACE_MIN_MS=9000 / GRACE_JITTER_MS=5000`（连上后首次 9–14s 才开始，避免刚开页就自娱自乐）、`GAP_MIN_MS=16000 / GAP_MAX_MS=32000`（活动之间 16–32s，有呼吸感而不抢戏）、`RETRY_MS=4000`；`ACTIVITIES=[{id:'think',holdMs:3000},{id:'doze',holdMs:3200},{id:'stretch',holdMs:2600}]`；`createIdle({onStart,onEnd,setTimer,clearTimer,random,activities,...,canRun})` 返回幂等 `arm()`、`wake()`（清全部定时器并返回被取消活动 id）、`isArmed()`、`getActive()`；选择时排除 `lastId` 避免相邻重复；`canRun=false` 时 4s 后重试，不丢调度。
  - `presence.js`：新增 `enterIdleActivity()`（清 wait/settle，state=`idleActivity`）；`noteEmote` 在活动态不再排余温定时器；任何 `enterThinking/enterSpeaking/enterListening/reset` 都能覆盖活动态。
  - `rig.js`：新增 `IDLE_MOTION={stretch:{dur:2600, frames: translateY(-5px) scale(1.012) rotate(-.6deg) 中段保持后回 none}}`；`playAction(id, silentFx)` 在 `cmd.fx===null` 时跳过 `spawnFx(A.fx)`（仅显式 null 静音，省略 fx 仍默认；想事情不弹 ❓、打盹不弹 💤）；`playIdleMotion(id)` 走 `charMotion` WAAPI，talking/listening/actionTimer/activeBody 时拒绝，`activeBody='idle:stretch'`，`bodyTimer` 收尾，不改表情/动作状态条；`stopIdlePresentation()` 在 `cmd.idle==='stop'` 时取消活动头动/身体动画并回 `act=待机中`；`apply` 识别 `cmd.idle==='stop'`/`IDLE_MOTION[cmd.idle]`。
  - `app.js`：`IDLE_ACTIVITY_COMMANDS={think:{idle:'think',emote:'thinking',act:'think',fx:null}, doze:{idle:'doze',emote:'sleepy',act:'doze',fx:null}, stretch:{idle:'stretch'}}`；`startIdleActivity` 只在 presence state=`idle` 时进入活动并 `applyRig(cmd)`；`endIdleActivity` 回 `{emote:'neutral'}` 并 `presence.enterIdle()`；`wakeIdle()` 调 `idle.wake()`，若取消的是活动则 `applyRig({idle:'stop',emote:'neutral'})` + `presence.enterIdle()`；`armIdle()` 只在 presence state=`idle` 时 `idle.arm()`。
  - `canRun` 条件：presence `idle` 且 emote `neutral`、服务端 `curState==='idle'`、`!runActive`、`!pendingApproval`、非连续对话、非按住说话/准备/识别中（`!cont.enabled && !cont.pending && !voice.recording && !voice.pending && !voice.transcribing`）、页面非 hidden。
  - 接线点：`submitChat`、`applyListeningPreset`、`beginVoice`、`enableContinuous`、审批 request、`hello.ok` 重连、`resume.ok`、`resume.miss`、`status` 非 idle、`stop` 按钮、`onSocketClosed` 都先 `wakeIdle()`；`hello.ok`/`resume.ok`/`resume.miss`/`status:idle`/`stop`/`abortVoice`/`finishVoiceRecord`/`disableContinuous` 在适合时 `armIdle()`；socket 断线也收回活动，重连后重新等 9–14s 再开始。
  - `index.html`：`presence.js` 后新增 `idle.js`，所有静态资源统一 `?v=20270101-14`，加载顺序 rig→mouth→reconnect→playback→stage→presence→idle→voice→app。
- 原因/取舍：不做随机每几秒小动作（会回到用户否决的「头上上下下」），而是低频、一次性、有明确起止的「小活动」，做完必回 neutral。首次 9–14s 给刚打开/刚说完留安静陪伴时间；16–32s 间隔避免连续表演感。所有活动只借用现有语义素材：think=思考脸+托腮、doze=困倦脸+打盹、stretch=平静脸+身体轻抬。想事情/打盹显式 `fx:null` 是因为 ❓/💤 在安静独处时太卡通、抢注意；伸懒腰只动身体不改表情，避免又变成「换表情闪笑」。
- 自动化：红测 `80db876`（`test_idle.js` 8 条、`test_presence.js` +2 至 9 条、`test_rig_lifecycle.js` +1 至 20 条、`test_rig_transition_markup.py` +1 至 16 条静态守护）；实现后 Node 全部 **107/107**；Python 非 live **291 passed, 9 deselected**（11.45s）；全量 **300 passed**（47.10s，含 live 9）。
- 真实 8790 验收（重启 PID 8104；`/tmp/hp_p612_accept.py`，headless Chromium，0 JS 报错，仅固定 idle 调度随机序列、保留默认 9–14s/16–32s 节奏）：
  - 资源全部 `?v=20270101-14`，`idle.js` 在 `app.js` 前加载；初始 `neutral`、`smileOn=false`；8.5s 前无任何 idle apply；首活动 9032ms 启动（在 9–14s 内）。
  - `think` 9032ms `{idle:'think',emote:'thinking',act:'think',fx:null}` → 状态「思考 thinking / 动作：托腮思考」、fx 0、smileOn=false；12042ms `{emote:'neutral'}` 回「平静 neutral」。
  - `doze` 28044ms `{idle:'doze',emote:'sleepy',act:'doze',fx:null}` → 状态「困倦 sleepy / 动作：打盹」、fx 0、`charMotion` 1 个动画（打盹动作，matrix 运行）；31252ms 回 neutral。
  - `stretch` 47261ms `{idle:'stretch'}` → 表情/动作状态条保持「平静 neutral / 头部 -10°」不变，`charMotion` 动画运行、矩阵 `scale≈1.006 / rotate≈-0.3° / ty≈-2.5px`（226 次采样均非 none）；49862ms 仅下发 `{emote:'neutral'}` 收尾，动画归 0。
  - 打断：65863ms 第 4 次活动 `think` 启动，66228ms（点击发送后 0ms）立即 `{idle:'stop',emote:'neutral'}` 收回，66231ms 进入真实回合 `{act:'think',emote:'thinking'}`；回合结束 80353/80842 收尾 nod，最终 83078ms「平静 neutral」；回合后 +3s 无新 idle apply（5→5），调度未泄漏。
  - 视觉：`/tmp/hp_p612_think.png`、`/tmp/hp_p612_doze.png`、`/tmp/hp_p612_stretch.png`；对比图 `/tmp/hp_p612_compare.png`；输出 `/tmp/hp_p612_accept.json`、`/tmp/hp_p612_accept.log`。
- 遗留/边界：「刷手机」未做——现有素材没有手臂/手/手机，需新增美术资产或新立绘帧后单开节点；本轮不修改版权素材，不伪造手机动作。
- 结论：**P6.12 PASS**。闲下来不再只是干等：9–14s 后开始想事情/打盹/伸懒腰，间隔 16–32s、相邻不重复、做完回 neutral，任何互动立刻收回；Python 300/Node 107 全绿，真实页面 0 JS 报错。

## D36（P6.13 定稿，2027-01-01）：口语 STT 升级为项目内直连 faster-whisper small（不改 Hermes 全局配置、离线优先、缺失回退 base）

- 背景/问题（用户反馈）：口语语音转文字「每次一堆错别字，甚至语意都是错的」。旧实现 `app/stt.py` 调 Hermes 的 `speech.transcription.transcriber.transcribe_audio(path, source="hermes-person")`，实际走 `~/.hermes/config.yaml` 的 `stt.local.model=base`，且 `local.language` 为空触发自动语种检测，另有 confidence gate 可能丢首段；旧模型实测把「晚饭都没赶上」听成「晚饭都没改善」、「瞅瞅」→「丑丑」、「网又断了」→「网友断了」、「你先听我说完」→「你先替我说完」、「一会儿得出去」→「一会儿图能得出去」，语义直接反转或丢失。
- 选型基准（6 条男声 TTS 口语样本 s0–s5，16k 单声道 5–7s；另生成 12dB 白噪版 n0–n5；CER 按去标点/空白后的字错误率）：
  - `base`（Hermes 默认，同等 opencc 后处理）：干净 CER **9.32%**、噪声 **14.18%**，平均 **608ms / 520ms**。
  - `small`（`Systran/faster-whisper-small`，项目内直连 + 显式 zh + opencc）：干净 CER **2.99%**、噪声 **7.09%**，平均 **1534ms / 1441ms**（约 +0.93s）。典型错字只剩「拖到→托到」「冻感冒→动感冒」「事儿→事」等；噪声样本从「网友断了/微信云音/往右断了」恢复到「微信语音…网又断了/网就断了」。
  - `large-v3-turbo`（1.5GB）虽然个别样本 CER 4.14%，但每条 ~5.7s 且出现更糟语义错（「网又断了」→「是不是往右断了」），慢 4 倍且不更准，**放弃**。
  - `small` + `beam_size=3` 为折中；`beam_size=1` 快约 0.3s/句但实测把「微信语音」听成「微信女音」；`beam_size=5` 噪声 CER 与 beam 3 持平但更慢。`initial_prompt` 实测会让首句整段丢失，**不加**。`cpu_threads` 用 `min(8, os.cpu_count())` 实测比 4 略快。
  - 关键坑：`WhisperModel(..., local_files_only=False)` 在直连 huggingface.co 超时的机器上会卡 **75s**；必须 `local_files_only=True`，缺失缓存立刻失败走回退，绝不在语音链路里联网下载。国内预下载用 `HF_ENDPOINT=https://hf-mirror.com HF_HUB_DISABLE_XET=1`（README 已给命令）。
- 决定：
  - **不改 `~/.hermes/config.yaml`**，也不改 Hermes 其他通道的 STT 行为；项目自己 import Hermes venv 已装的 `faster_whisper` 包，按项目配置直连模型。
  - `app/config.py`：新增 `DEFAULT_STT_MODEL="small"`、`DEFAULT_STT_BEAM_SIZE=3`，`Settings` 增加 `stt_model / stt_beam_size / stt_cpu_threads`；环境变量 `HERMES_PERSON_STT_MODEL`（默认 `small`）、`HERMES_PERSON_STT_BEAM`（默认 3，最小 1）、`HERMES_PERSON_STT_THREADS`（默认 0=自动 `min(8, cpu_count)`，负数/非法回默认）。
  - `app/stt.py`：
    - 删除 Hermes `transcribe_audio` 调用；`_create_whisper_model(name, cpu_threads)` 用 `WhisperModel(name, device="cpu", compute_type="int8", cpu_threads=..., local_files_only=True)`；模型缓存按 `requested:threads` 记录，`small` 缺失/加载失败警告一次并回退 `base`（回退成功后把 base 记在请求键下，后续不重试缺失的 small；两者都失败则每次仍报 STTError）；两者都失败抛 `STTError("STT 模型不可用: ...")`。
    - `transcribe_file`：`language="zh"`（不用 auto）、`beam_size=settings.stt_beam_size`、`vad_filter=True`、`vad_parameters={"min_silence_duration_ms":500}`、`condition_on_previous_text=False`、`no_speech_threshold=0.6`、`log_prob_threshold=-1.0`、不加 `initial_prompt`；先 `list(segments)` 触发惰性解码；`_join_segments` 用 AND 门过滤 `no_speech_prob>0.6 && avg_logprob<-1.0` 的静音幻听段；最后 `opencc t2s` 归一；异常统一包 `STTError("STT 识别失败: ...")`，空转写返回 `""`；临时文件/清理逻辑不变。
    - `warm_up` 仍用 0.3s 静音 WAV 走完整 `transcribe_bytes` 预热，失败只 warning 不阻塞服务。
  - `app/server.py`：诊断日志 handler 从 `hermes_person.server` 改挂到包日志器 `hermes_person`，让 `hermes_person.stt` 等子模块的 INFO/WARNING（模型已加载/回退 base）真正输出；日志前缀与格式不变。
  - README 增加 HF 镜像预下载命令、三个环境变量与「small 未缓存回退 base」边界；提醒 small 比 base 慢约 0.9s/句，嫌慢可设 `HERMES_PERSON_STT_MODEL=base` 或 `HERMES_PERSON_STT_BEAM=1`。
- 原因/取舍：准确率优先于那 ~0.9s——用户反馈的核心是「语意都错」，base 的错字会直接让 Agent 答错；small 在 5–7s 口语样本上 1.4–1.5s，仍能维持连续对话的自然节奏。离线优先保证不会因网络把整个语音链路卡死；回退 base 保证没下过 small 的机器仍可用。不触碰 Hermes 全局配置，避免影响 Hermes 终端/其他通道的 STT。`turbo` 又慢又可能更错，直接排除。
- 自动化：红测 `b49ce45`（重写 `app/tests/test_stt.py`，7 条非 live 契约 + 2 条 live）；实现转绿（仅对齐测试夹具：临时文件用 `tmp_path`、两次 fake 之间清模型缓存），`test_stt.py` **9 passed**（25 字 live 相似度 **1.000** / 1749ms 含首次加载；口语长句「哎，我跟你说啊，昨儿晚上…」相似度 **0.961** / 1959ms 含首次加载）。Python 非 live **295 passed, 10 deselected**；live 套件 **10 passed, 295 deselected**；Node **107/107**。合并全量跑一次 304 passed / 1 failed（已知偶发 `test_live_stop_run` 收到 `run.cancelled` 而非 `run.completed`；单跑通过，live 全套 10/10 通过）。
- 真实 8790 验收（重启 PID 12690；启动日志 `STT 模型已加载: small（cpu_threads=8, compute=int8, language=zh）`、`STT warm-up done in 475ms`；`/tmp/hp_p613_ws_accept.py` 走真实 `/ws` `voice.start → base64 voice.chunk → voice.end`，0 JS 报错 `/tmp/hp_p613_page_check.py`）：
  - 干净样本 s1（179,022 bytes，约 5.6s）：`voice.end`→`transcript` **1364ms**，文本「你帮我瞅瞅呗 我这个微信语音怎么半天发不出去啊 是不是网又断了」逐字正确。
  - 12dB 噪声样本 n1（178,988 bytes）：**1364ms**，文本仅「又→就」1 字差异：「…是不是网就断了」。
  - 页面加载冒烟：`已连接 · Hermes`、`sendBtn.disabled=false`、全部静态资源 `?v=20270101-14`、window/error/CDP 异常均 0。
  - 产物：`/tmp/hp_p613_bench_base.json`、`/tmp/hp_p613_bench_small.json`、`/tmp/hp_p613_bench.py`、`/tmp/hp_p613_ws_accept.py`、`/tmp/hp_p613_ws_accept.json`、`/tmp/hp_p613_page_check.py`、`/tmp/hp_p613_page_check.json`。
- 边界：默认 small 模型需预先缓存（约 473MB）；未缓存会回退 base 并警告，准确率回到旧水平。仍不是流式语音识别（整段说完再转写，small 较 base 增加约 0.9s）；唤醒词/声纹过滤、`刷手机` 等美术素材不在本节点范围。
- 结论：**P6.13 PASS**。口语识别从「一堆错别字、语义错」提升到高相似度（干净 CER 3.0%、噪声 7.1%），真实 8790 WS 5.6s 口语 1.36s 返回且语义正确；Python 非 live 295 + live 10、Node 107 全绿，真实页面 0 JS 报错。

## D37（P6.14 评估，2027-01-02）：TinyASR 同题盲测通过，暂不直接替换默认引擎，进入 P6.15 可选引擎接入 + 真实麦克风验收

- 背景：用户提出「为什么不用 TinyASR，它很火且非常小」。P6.13 当时选型只对比了已装 faster-whisper 体系的 base/small/turbo，未把刚开源（2026-12 下旬）的 TinyASR 纳入基准；本节点做同题离线评估，不改产品代码、不改默认 STT（仍为 faster-whisper small）。
- 环境与构建：TinyASR v10（`dkaraush/tinyasr`，commit `82df8aa`，2027-01-01，Apache-2.0；模型卡 Apache-2.0），Rust toolchain 1.101.0 在 `/tmp` 构建 `--release --features c-api` 并加 `cdylib` 供 ctypes 加载（`/tmp/hp_tinyasr/target/release/libtinyasr.dylib`，1.1MB）；中文包 `zh-Hans/zh-Hant` 来自 `TelegramMessenger/TinyASR`（经 hf-mirror 下载：`zh.tzf.gz` 36MB → 解压 48MB；`silero_vad.onnx` 2.1MB；`tinypar.tpar` 0.79MB；`zh.tzf` 压缩后官方标注 35.5MiB）。不写用户目录、不改项目/全局 Hermes 配置。
- 同题基准（同一批 6 条 TTS 口语样本 s0–s5 5–7s + 12dB 白噪版 n0–n5；CER 去标点空白；TinyASR `zh-Hans`, file API, beam 4/1, tinypar 开启, 4 threads；small 用当前项目 `transcribe_file` 15s 实测）：
  - 干净样本：TinyASR beam4 **CER 2.39%**、平均 **87.0ms**（beam1 同为 2.39%、50.5ms）；faster-whisper small **2.99%**、**1504.8ms**。
  - 12dB 噪声：TinyASR beam4 **2.93%**、**76.7ms**（beam1 2.93%、49.4ms）；small **7.09%**、**1375.6ms**。
  - TinyASR 错例只剩 s0「得→的、拖→偷」、s4「儿→∅、冻→动」、s5 噪声「回→回来」；small 噪声错例包括「网就断了」「取吧」「别急…」「老长啊」「别有动感冒了」等。
  - 额外噪声档（6 条干净样本生成）：6dB 白噪 Tiny 6.88% vs small 13.05%；0dB 白噪 Tiny 15.46% vs small 25.48%；-24dB 低音量 Tiny 2.39% vs small 3.42%；耗时 Tiny 73–78ms vs small 1285–1376ms。
  - 多音色/口音（Xiaoxiao、Xiaoyi、Yunjian、东北 liaoning-Xiaobei 各 3 句）：总体 CER Tiny 6.93% vs small 7.28%（基本打平，3/4 音色 Tiny 略好，Xiaoyi 音色 small 略好 4.78% vs 5.42%；「今儿天」句两边都错）；Tiny 78–116ms vs small 1484–1671ms。
  - 内存（psutil RSS，单独进程）：TinyASR 基线 22.5MB → 加载后 98.0MB → 转写后 130.2MB；small 基线 22.4MB → 加载后 842.0MB → 转写后 956.8MB。冷加载 Tiny 83–99ms vs small 464ms（本次机器负载下）。
  - 端到端验证：用 Hermes venv 已装的 `faster_whisper.audio.decode_audio` + ctypes 加载 TinyASR，s0.wav 解码 6.1ms + 推理 → **99.0ms**；同一句压成 webm/opus 后解码 10.7ms + 推理 → **101.8ms**，文本一致。说明现有 `faster_whisper` 的 PyAV 解码能力可直接复用，不需要新增解码依赖。
  - 流式 session 探针（100ms 块推送）：5.6s 音频总计 708ms（约 8× 实时），首个 partial 在音频 0.1s 时产出（调用 0.08ms），finish 68.8ms；短句 commit 在 finish 才出现。当前项目是整段说完再识别，file API 的 50–90ms 已足够；流式留待未来真·实时对话。
- 判断：TinyASR 在中文口语准确率（噪声下更明显）、速度（约 15–20×）、磁盘（~51MB vs 473MB）和内存（~130MB vs ~957MB）全面优于 small，冷加载也更快；P6.13 的「不换」理由已被实测推翻。唯一未覆盖的是真实麦克风录音和用户本人音色（本轮只有 TTS 多音色+合成噪声；Apple 官方指标仍称其 FLEURS/CommonVoice 中文略低于 Apple Speech），因此**不直接切换默认**，先做可选引擎接入和真实麦克风验收，保留 faster-whisper small/base 兜底。
- 下一步（P6.15 建议，待用户确认）：`HERMES_PERSON_STT_ENGINE=auto|tinyasr|faster_whisper`（默认先保留 faster_whisper；可选 tinyasr），封装 `app/tinyasr_stt.py`（ctypes 全部 argtypes 显式声明，避免 free 指针截断崩溃；Audio 解码复用 `decode_audio`；file API 拼接 join 词；zh-Hans；beam 4；4 threads；tinypar 可选；本地 artifacts 目录可配置，缺失/加载失败 warning 回退 faster-whisper small→base）；补红测、构建/下载脚本、README、真实 8790/8791 WS 语音验收与用户真实麦克风样本。
- 产物：`/tmp/hp_tinyasr/`（源码构建）、`/tmp/hp_tinyasr_models/`（模型）、`/tmp/hp_p614_bench.py` / `.json`、`/tmp/hp_p614_noise.py` / `.json`、`/tmp/hp_p614_noise/`、`/tmp/hp_p614_voices.py` / `.json`、`/tmp/hp_p614_voices/`、`/tmp/hp_p614_mem.py`、`/tmp/hp_tinyasr_probe.py`。


## D38（P6.15 定稿，2027-01-02）：TinyASR 可选本地 STT 引擎接入（默认仍 faster-whisper small，`tinyasr`/`auto` 开关 + 自动回退）

- 背景：P6.14 同题盲测显示 TinyASR 在中文口语准确率（尤其噪声）、速度、内存、磁盘上全面占优，但缺真实麦克风/用户本人音色样本，因此本节点按约定不直接切换默认引擎，先做成可选引擎并完成真实 8791 WS/页面验收。
- 决定：
  - **默认保持 `faster_whisper` small**，不改 Hermes 全局配置。`app/config.py` 新增 `DEFAULT_STT_ENGINE="faster_whisper"`、`STT_ENGINE_CHOICES=("faster_whisper","tinyasr","auto")`、`DEFAULT_TINYASR_BEAM=4`，`Settings` 增加 `stt_engine / stt_tinyasr_dir / stt_tinyasr_beam`；`HERMES_PERSON_STT_ENGINE` 小写并把 `-` 转 `_`，非法值回默认；`HERMES_PERSON_TINYASR_DIR` 默认 `APP_DIR / "cache" / "tinyasr"`（gitignored）；`HERMES_PERSON_TINYASR_BEAM` 非法/≤0 回 4；TinyASR 线程数复用 `HERMES_PERSON_STT_THREADS`（>0 时用配置值，否则 4）。
  - **`app/tinyasr_stt.py`**：ctypes 封装 TinyASR v10 动态库（macOS `libtinyasr.dylib` / Linux `libtinyasr.so`，暂不支持 Windows）。所有用到的 C API 显式声明 argtypes/restype（含 `tinyasr_free`，避免 64 位指针截断崩溃）；`is_available` 要求动态库 + `zh.tzf` + `silero_vad.onnx` 齐全，`tinypar.tpar` 可选；模型按 `dir:threads` 缓存，`reset_cache()` 释放模型；音频解码复用 `faster_whisper.audio.decode_audio`（PyAV → 16k 单声道 float32），中文 `zh-Hans`、file API、beam 4、默认 4 线程；`join_words` 按词对象 `join` 规则拼接；错误包成 `TinyASRError`。
  - **`app/stt.py`**：`transcribe_file` 按设置分发。`faster_whisper`（默认）绝不探测 TinyASR；`tinyasr` 缺失或抛异常时 warning 一次并回退 faster-whisper（small→base）；`auto` 在 TinyASR 可用时优先用，不可用时静默回退 faster-whisper；TinyASR 返回空串时直接返回不触发 whisper 回退；TinyASR 结果统一走 OpenCC `t2s`；`reset_model_cache` 同时清 tinyasr 缓存；`warm_up` 仍用静音 WAV 走完整链路。
  - **`scripts/install_tinyasr.sh`**：固定拉取已验证的 TinyASR 源提交 `82df8aa`（可 `TINYASR_REF` 覆盖），要求本机有 `cargo`（Rust）；为 `Cargo.toml` 增加 `cdylib` 后 `cargo build --release --features c-api`；从 `hf-mirror.com/TelegramMessenger/TinyASR` 按 `models.json` 解析 ≤v10 的 `zh-Hans`、`silero-vad`、`tinypar`（解压后安装），原子替换到 `app/cache/tinyasr`，写 `manifest.json` 并用 ctypes 校验 `tinyasr_version()`。可 `TINYASR_REPO` / `HF_ENDPOINT` / `HF_REPO` / `TINYASR_MAX_MODEL_VERSION` 覆盖。
  - README 同步安装/启用三行命令、环境变量表、架构/项目结构、测试计数和已知边界；明确 TinyASR 未用真实麦克风/用户本人音色验收，默认仍保留 faster-whisper small。
- 原因/取舍：TinyASR 约 51MB（中文包解压 48MB + 动态库 1.1MB + VAD 2.1MB + tinypar 0.8MB）和 130MB RSS，比 small 的 473MB 缓存 / 957MB RSS 轻得多；在现有 Voice 链路是「整段说完再识别」，file API 足够且达到 77–87ms 级，不引入流式 session 复杂度。缺失/异常回退确保没装 TinyASR 或模型损坏的机器语音仍可用，且默认路径行为不变。安装脚本固定已验证源提交并校验 API 版本，避免上游漂移导致模型不兼容；不随仓库分发模型/二进制。
- 自动化：红测独立提交 `c82216a`（`app/tests/test_stt_tinyasr.py` 14 条非 live + 1 条 live：配置默认/覆盖/非法值、平台库名、可用性必需文件、`join_words`、解码与 PCM 边界、默认引擎不探测 TinyASR、tinyasr 正常与 OpenCC、缺失/异常回退 warning、auto 优先与静默回退、空转写不回退、清缓存、真实 TTS 音频 live）。实现转绿后：`test_stt_tinyasr.py` + `test_stt.py` 非 live 21 passed（3 deselected）；全量 Python 非 live **309 passed, 11 deselected**；live **11 passed, 309 deselected**；Node **107/107**。
  - live TinyASR（mp3 口语样本「你帮我瞅瞅呗，我这个微信语音怎么半天发不出去啊，是不是网又断了？」）：文本相似度 **1.000**，耗时 **367ms**（含首次加载与 mp3 解码）。
- 真实 8791 验收（启动 PID 61704，`HERMES_PERSON_STT_ENGINE=tinyasr`，日志 `TinyASR 模型已加载: .../app/cache/tinyasr（api=v10, lang=zh-Hans, beam=4, threads=4, para=True）`、`STT warm-up done in 221ms`；模板 `/tmp/hp_p615_ws_accept.py` / `/tmp/hp_p615_page_check.py`）：
  - WS `/ws?client_id=p615-accept`，`voice.start → voice.chunk(base64) → voice.end`：干净 s1（179,022 bytes）`voice.end`→`transcript` **78ms**（服务端日志 `STT ok 77ms`），文本逐字正确；12dB 噪声 n1（178,988 bytes）**83ms**（日志 `STT ok 83ms`），文本同样逐字正确（连噪声样本也无「又→就」错字）。对比 P6.13 8790 small 的 1364ms，约 **17×** 提速。
  - 页面加载冒烟：`已连接 · Hermes`、`sendBtn.disabled=false`、脚本版本不变、window/error/CDP 异常均 0。
  - 产物：`/tmp/hermes-person-p615.log`、`/tmp/hp_8791.pid`、`/tmp/hp_p615_ws_accept.py`、`/tmp/hp_p615_ws_accept.json`、`/tmp/hp_p615_page_check.py`、`/tmp/hp_p615_page_check.json`。
- 边界：默认引擎未切换；真实麦克风/用户本人音色尚未验收；TinyASR 仅支持 macOS/Linux，首次安装需 Rust 工具链；模型与动态库不入库（`app/cache/` gitignored）；继续沿用「说完一段再识别」而非边说边流式识别。
- 结论：**P6.15 PASS**。默认 faster-whisper small 行为不变，`HERMES_PERSON_STT_ENGINE=tinyasr|auto` 可启用 TinyASR（缺失/异常自动回退），真实 8791 WS 5.6s 口语 78–83ms 返回且干净/噪声均逐字正确；Python 非 live 309 + live 11、Node 107 全绿，真实页面 0 JS 报错。


## D39（P6.16 定稿，2027-01-02）：网页「语音识别」STT 引擎下拉框（只改当前会话 + 浏览器偏好，不触 Hermes/全局）

- 背景：用户确认 ASR/TTS 全部在 hermes-person 项目内、不改 Hermes 后，要求在网页上增加下拉框切换 STT 引擎（默认 faster-whisper small / TinyASR / auto）。
- 决定：
  - **配置归一单一实现**：`app/config.py` 新增 `normalize_stt_engine(value)`（strip/lower/`-`→`_`，不在 `STT_ENGINE_CHOICES` 返回 None），`load_settings` 与 `server` 共用，避免两处规则漂移。
  - **只改当前 `ChatSession`**：`server.ChatSession` 新增 `stt_state()`（`engine/choices/tinyasr_available`，可用性实时调用 `tinyasr_stt.is_available(settings)`，只检查文件存在，廉价）与 `set_stt_engine(engine)`（`dataclasses.replace(self.settings, stt_engine=normalized)` 替换会话引用，绝不就地改 `get_settings()` 共享单例）。两处均只影响该 `client_id` 会话。
  - **WS 协议**：`hello` 新增可选 `stt_engine`（合法偏好直接应用到该会话，非法忽略），`hello.ok` 新增 `stt` 描述；新增 `stt.set{engine}` → 合法回直达 `stt.state{engine, choices, tinyasr_available}`，非法回直达 `stt.error{message}` 且原引擎不变。所有消息不进入 RunBuffer/seq，避免污染断线续传。
  - **前端**：`index.html` 在输入框上方增加 `.voice-options`（`<label for="sttEngine">语音识别</label>` + `<select id="sttEngine" disabled>` + `#sttNote`），选项顺序/值 `faster_whisper` / `tinyasr` / `auto`；初始禁用，`hello.ok.stt` 到达后按服务端状态启用并显示提示（faster-whisper small / TinyASR 已就绪 / TinyASR 未安装，将回退 / 优先 TinyASR / 用 faster-whisper）。`app.js`：`change` 发 `stt.set`，收到 `stt.state` 应用并保存 localStorage `hermes-person.stt_engine.v1`；`stt.error` 回退并 `addSys` 提示；`onSocketClosed` 禁用；`connect()` 的 `hello` 携带已保存偏好，新会话/刷新后服务端直接应用，若偏好非法服务端忽略并回写实际引擎；TinyASR 未安装时不隐藏/不禁选，文案标注「未安装」并提示会回退（与后端回退策略一致）。`?mini=1` 增加紧凑样式。
  - **缓存版本**：静态资源版本统一从 `20270101-14` 升到 `20270102-15`，同步更新 `test_rig_transition_markup.py` 断言。
- 取舍：选择「按浏览器会话 + localStorage」而不是服务端全局配置，避免多个标签页/客户端互相切换、避免写配置文件；也不改 `HERMES_PERSON_STT_ENGINE` 环境变量。服务端不持久化对话式偏好，浏览器每次 `hello` 重放；无 JS 依赖，保持单文件原生实现。
- 自动化：红测独立提交 `b02aaff`（新 `app/tests/test_stt_engine_ui.py` 8 条 + 版本断言更新，首跑 10 failed）；实现转绿：新文件 + 相关 16 passed；全量 Python 非 live **317 passed, 11 deselected**，live **11 passed, 317 deselected**（合计 328），Node **107/107**。
- 真实 8791 验收（PID 66434，env 默认 `faster_whisper`，TinyASR 已安装；日志 `/tmp/hermes-person-p616.log`）：
  - WS `/tmp/hp_p616_ws_accept.py`：初始 `hello.stt={engine:faster_whisper, choices:[faster_whisper,tinyasr,auto], tinyasr_available:true}`；`stt.set tinyasr` 后 s1 干净 5.6s `voice.end`→`transcript` **224ms**（TinyASR 冷加载，逐字正确）；`stt.set auto` 后 n1 12dB 噪声 **85ms**（逐字正确）；非法 `whisper-turbo` → `stt.error` 且 hello 仍为 `auto`；新连接 `hello.stt_engine=TinyASR` 归一应用为 `tinyasr`。
  - CDP 页面 `/tmp/hp_p616_page_check.py`（`/tmp/hp_p616_accept.png`）与 mini `/tmp/hp_p616_mini_check.py`（`/tmp/hp_p616_mini.png`）：初始下拉框 `faster_whisper`/提示 `faster-whisper small`/localStorage 空；选 TinyASR → `TinyASR 已就绪`、localStorage `tinyasr`；清 sessionStorage `hp_client_id` + reload 模拟全新会话 → hello 带偏好自动恢复 `TinyASR`（服务端日志 `ws stt.set engine=tinyasr`）；切 `auto` → `优先 TinyASR`；两页面 window errors 0 / CDP errors 0。
- 边界：偏好仅存当前浏览器 localStorage（换浏览器/清站点数据回环境变量默认）；不改 Hermes、不写服务端配置文件、不重启服务；TinyASR 未安装机器仍可见选项但会回退 faster-whisper；默认仍 faster-whisper small，真实麦克风/用户本人音色验收前不切默认。
- 结论：**P6.16 PASS**。
