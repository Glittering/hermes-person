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

## P0.2 语音链路基准（待做）
