# P0 实测记录

> 环境：macOS（Apple Silicon），Hermes Agent v1.1.2（2026.9.24），gateway 由 launchd 托管。
> 探针：`python3 scripts/p0_probe.py`；原始结果：`docs/p0_results.json`。

## P0.1 Runs API（2026-12-31 完成，全 PASS）

### 开启方式（已执行）

- `~/.hermes/.env` 追加三行（备份：`~/.hermes/.env.bak-20261231145113`）：
  - `API_SERVER_ENABLED=true`
  - `API_SERVER_PORT=8642`
  - `API_SERVER_KEY=<openssl rand -hex 24>`（不写入文档）
- `hermes gateway restart` → `127.0.0.1:8642` LISTEN。

### 结果总表（全量一次连跑，exit 0）

| 用例 | 结果 | 耗时 | 关键数字 |
|---|---|---|---|
| T0.1 简单回复 | PASS | 3.34s | TTFT 1.83s（创建→首个 delta；同 prompt 另一次 3.48s，波动区间 1.8–3.5s），总 3.34s；事件 `message.delta → run.completed`，1 个 delta |
| T0.2 工具轮 | PASS | 7.40s | `tool.started(tool=terminal, preview="python3 -c 'import secrets…'")` → `tool.completed(error=false)` → 2×`message.delta` → `run.completed`；文本含随机输出 `p0-xxxxxx` |
| T0.3 运行中打断 | PASS | 29.9s | `/stop` 返回 `status: stopping`；stop→`run.cancelled` 3.98s；stop 后仍收到 24 个 delta；终态 `interrupted=true` + `turn_exit_reason` |
| T0.4 session_id 续聊 | PASS | 7.9s | 第 1 轮「好的。」→ 第 2 轮「赵士诚。」（同一 `session_id: hermes-person-web-p0`） |
| T0.5 instructions | PASS | 18.7s | 无 instructions：「你好，主人。」；有：「你好 ZEBRA」；带 instructions 的工具轮仍出现 `tool.started/completed` 且输出含 `ZEBRA-TOOL` + `ZEBRA` |

### 实测事实（写 P1/P2 代码必须遵守）

1. **SSE 帧格式**：`id: <seq>\ndata: <JSON>\n\n`；**没有 `event:` 行**；事件名在 `data.event`；`seq` 从 0 起。支持 `?last_seq=` / `Last-Event-ID` 续传（源码已确认，本次未实测续传）。
2. **订阅 `/v1/runs/{id}/events` 收不到 `run.started`**（T0.1 即便从 backlog replay 也只有 `message.delta → run.completed`）。→「思考」状态必须在本地发起 `chat` / 创建 run 时立即触发，不能等 `run.started`。
3. `message.delta` 载荷：`{event, delta, run_id, seq, timestamp}`；`run.completed.output` 与 `GET /v1/runs/{id}` 的 `output` 一致。
4. 工具事件：`tool.started {tool, preview, tool_call_id}`；`tool.completed {tool, duration, error, tool_call_id, preview:""}`。
5. **`/stop` 是异步的**：返回 `{status:"stopping"}` 后约 4–5s 才到 `run.cancelled`，期间**仍会继续推送 `message.delta`**（800 字任务本次 stop 后还有 24 个 delta）。→ 从 P1.4 起：用户 stop / 发新消息时，服务端立刻进入「丢弃文本」状态（不再转发给前端/TTS），等终态事件再收尾；前端也须忽略 stop 后的 delta。
6. **`instructions` 是「附加」语义**：源码通过 `agent_kwargs=dict(ephemeral_system_prompt=instructions, ...)` 传给 agent，不改全局人格、不影响工具；可每次 run 传（D3）。
7. **`session_id` 可直接续上下文**（D1）：同一 id 第二轮正确复述第一轮内容；`GET /v1/runs/{id}` 会回显 `session_id`。
8. 探针 T0.2 首版 prompt 用固定 `echo hermes-person-test` 串：全量跑时模型有一次未调工具、直接猜出输出（FAIL）。已改为随机 token（`secrets.token_hex(3)`）强制真实调用；改后连跑 2 次稳定 PASS。

## P0.2 语音链路基准（2026-12-31 完成，T0.6 / T0.6b / T0.7 全 PASS）

> 探针：`"$HERMES_PY" scripts/p0_bench_tts_stt.py --json docs/p0_bench_results.json`（原始结果见该 JSON）。
> 样本：short_10「你好呀，今天开心吗？」(10字) / medium_25「今天天气不错，我想出去走走，顺便买杯咖啡，你觉得怎么样？」(28字) / long_50（64字）。

### T0.6 命令式 TTS（`tts.providers.cute.command` = edge-tts 子进程，音色 zh-CN-XiaoxuanNeural）

三次独立运行 × 3 样本 × 3 次的**中位耗时**：

| 运行 | 10 字 | 28 字 | 64 字 | 28 字原始 3 次 |
|---|---|---|---|---|
| A | 1773ms | 1685ms | 1640ms | 2588 / 1685 / 1505 |
| B | 1530ms | 1503ms | 1550ms | 1469 / 1503 / 1644 |
| C（最终） | 1386ms | 1442ms | 1452ms | 1442 / 1429 / 1449 |

- 耗时与句长基本无关（≈ 1.4–1.8s，握手开销为主），在 D5 阈值 1500ms 附近抖动（A/B 触发阈值）。
- 产物均为 mp3（无 ID3 头、frame sync），大小：10字 15KB / 28字 35KB / 64字 75KB。

### T0.6b D5 备选实测：edge_tts 库直连流式（同音色，不进子进程）

| 批次 | TTFA（首音频 chunk） | 总耗时 |
|---|---|---|
| 批 1 | 980 / 998 / 858 ms | 1230 / 1288 / 1159 ms |
| 批 2 | 1525 / 1129 / 894 ms | 1839 / 1450 / 1200 ms |

- **TTFA 中位 ≈ 0.9–1.1s，总耗时中位 ≈ 1.2–1.45s**，比命令式子进程快 0.3–0.6s 且可边收边送（为 P2.2 提前出声留空间）。
- 同一 `edge_tts` 7.3.1 库、同一音色（cute 脚本就是调它），无音质差异。

### T0.7 本地 STT（faster-whisper base，`stt.provider=local`，`source="hermes-person"`）

| 调用 | 耗时 | 转写（t2s 后） | 相似度 |
|---|---|---|---|
| 冷启动 medium_25 | 1251ms（另一轮 1988ms） | 今天天气不错,我想出去走走,顺便买杯咖啡,你觉得怎么样 | 1.0 |
| 热 medium_25 | 465ms | 同上 | 1.0 |
| 热 short_10 | 337ms | 你好呀,今天开心吗? | 1.0 |
| 热 long_50 | 655ms | 其实我一直觉得,一个好的助手…真正有用。 | 0.966 |

- **实测问题：faster-whisper base 中文转写会混出繁体**（short_10 →「你好呀,今天開心嗎?」，long_50 →「其實…」；medium_25 是简体）。用 `stt.local.initial_prompt` 提示简体**无效**（已试，输出不变）。
- **解决（D6）**：项目内 vendor `opencc-python-reimplemented 0.1.7`（Apache-2.0，1.2MB 纯 python）到 `app/vendor/opencc`，转写后 `OpenCC('t2s').convert()` 归一（耗时 <1ms）→ 相似度 1.0 / 1.0 / 0.966。P2.1 的 `stt.py` 按同链路实现。
- 返回结构：`{"success": true, "transcript": "...", "provider": "local"}`（`model` 字段为 None）。
- 冷启动 ~1.2–2.0s（模型已缓存于 `~/.cache/huggingface/hub/models--Systran--faster-whisper-base`），热调用 0.34–0.70s（句长相关）。

### P0.2 结论

1. **D5**：TTS 改走 **edge_tts 库直连流式**（P1.5 的 `tts.py` 用 `Communicate.stream()` 收 mp3 chunk；保留 config 命令模板作降级备选）。
2. **D6**：STT 转写后统一 `opencc t2s` 繁转简（vendored 到 `app/vendor/opencc`），不依赖改 Hermes 全局 `stt.local.initial_prompt`（实测无效）。
3. 语音链路预算：按住说话松手后 STT 热 ≈ 0.35–0.7s；回复首句合成 TTFA ≈ 0.9–1.1s；**首声延迟**预计 = 首句文本到达 + ~1s，P1.5/P2 用 `docs/perf.md` 跟踪。
