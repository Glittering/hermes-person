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

## D4（待 P2.1 实测）：浏览器录音格式

- 计划：`MediaRecorder` webm/opus 优先；Hermes 预处理不认则改 AudioWorklet 采 16k PCM 写 WAV。

## D5（待 P0.2 实测）：TTS 单句耗时超 1.5s 时的回退

- 计划：改用 `edge_tts` 库直连流式合成，或在逗号处细切。

## 实现约束（来自 P0.1 实测，非决策但必须遵守）

- Runs 事件流首帧没有 `run.started` → 「思考」状态在本地发起 chat 时立即触发。
- `/stop` 后仍有 delta 到达（约 4–5s 窗口）→ stop/新消息时服务端立刻丢弃该 run 后续文本，只等终态收尾。
