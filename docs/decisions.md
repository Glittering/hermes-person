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

## F1（P1.1，2026-12-31）：pytest 用 `uv run --with pytest` 叠在 Hermes venv python 上跑

- 证据：8 个 Hermes venv python 全都没有 pytest；`uv run --python "$HERMES_PY" --with pytest` 以 overlay 方式工作（实测 pytest 9.2.0 + fastapi 0.133.1 + httpx 0.28.1 + speech.transcription 同时可 import），不改 Hermes venv。
- 决定：测试统一用
  `HERMES_PY=<hermes venv python> uv run --python "$HERMES_PY" --with pytest -m pytest app/tests -q`
  （需要 `-m "not live"` 时加在 `-m pytest` 前）；D2 的「不建独立 venv」不变。

## 实现约束（来自 P0.1 实测，非决策但必须遵守）

- Runs 事件流首帧没有 `run.started` → 「思考」状态在本地发起 chat 时立即触发。
- `/stop` 后仍有 delta 到达（约 4–5s 窗口）→ stop/新消息时服务端立刻丢弃该 run 后续文本，只等终态收尾。
