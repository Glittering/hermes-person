# 面对面聊天的表情在场节奏（P6.11）

> 目标不是“每句话都配一个表情”，而是让角色在**没说话、等回复、说完话、换话题、被打断**这些非台词时刻也像一个真正坐在对面的人：安静、有分寸、不尴尬。

## 一句话原则

**neutral 是家。** 表情是当下这句话的瞬时天气，不是永久底色；话说完，天气在 1–2 秒内散掉，人回到平静专注的 baseline。
`neutral`（平静，闭嘴轻微笑）＝ 面对面坐在对面、看着你、带一点自然亲和；`smile`（露齿咧嘴笑）＝ 开心/打招呼时才拿出来的“表情事件”，不能当默认脸。

## 全场景对照表

| # | 场景 | 真人会怎么做 | 角色行为（P6.11 落地） | 关键参数/触发 |
|---|---|---|---|---|
| 1 | 刚打开/初识 | 平静地看着你，带一点轻微笑意，不会一见面就咧嘴大笑 | 初始即 `neutral`，只呼吸 + 自然眨眼 | `index.html` 初始 on 帧 neutral；`rig.js` 初始/init/呼吸兜底 neutral |
| 2 | 长时间没事/待机 | 安静陪着，眨眼、呼吸，不自作多情做多余动作 | 只保留静养（P6.10：0 整头 LIFE、眼睑眨眼、呼吸峰峰 2.6px） | P6.10 + 基线 neutral |
| 3 | 你在说话/按住说话 | 注视、微倾身、点头/歪头回应，表情平和专注 | `listening`：`neutral + lean` + 倾听头部反馈；取消旧余温定时器 | `applyListeningPreset()` → `presence.enterListening()` |
| 4 | 刚发完消息、短思考（<2.6s） | 略一沉思，很快就接上话 | 思考脸 + 托腮，保留思考表达到开口前 | `submitChat`/`status:thinking` → `enterThinking()`；`WAIT_RELAX_MS=2600` |
| 5 | 等待很久（>2.6s，模型/TTS 还没开播） | 不会一直皱眉托腮死盯你，会放松成平静等待 | 2.6s 仍无回复音频开播 → 自动回 `neutral`；不打断后续回复 | `presence.wait` 定时器；音频开播 `enterSpeaking()` 取消等待 |
| 6 | 收到 `status:speaking` 但 TTS 还在合成 | 文本已经开始出现但还没开口，不应提前清掉等待保护 | 仅在**音频真正开始播放**时 `enterSpeaking()`；思考等待定时器继续生效 | `ensurePlaybackEngine().onPlayStart` / fallback `audio.onplay` |
| 7 | 说话中 | 脸、手跟着话意走，一句内可以变拍 | 服务端具身导演按文字锚点输出分镜（P6.2/P6.3/P6.8）；按音频时钟执行，中途不回落 | `stageRunner` → `applyRig(cmd)` |
| 8 | 多段/句间停顿 | 话还没说完，表情保持这一段的余势，不会每句之间回 baseline | `status:speaking`/多段播放期间不排余温定时器；段间保持当前表情 | `enterSpeaking` 态；只在 `status:idle` 才排余温 |
| 9 | 说完话的“余温” | 话落了表情还停一下（笑完还带着笑，难过完还沉一会儿），然后自然散去 | `status:idle` 后按当前情绪保留 0.9–2.0s 再回 neutral；收尾 `nod` 820ms 落在余温内 | `SETTLE_MS`: thinking 900 / smile 1400 / surprised,speechless 1500 / sleepy 1600 / happy,shy 1800 / sad,angry 2000 / 未知 1600；neutral 0 |
| 10 | 话题之间切换 | 上一话题的情绪不带进下一件无关的事，新话题重新起头 | 服务端取消跨轮 mood 余韵；每轮按本轮正文语义重新分类，中性正文默认 neutral；新轮 `submitChat` 立即取消旧余温 | `director.py` 去 `MOOD_*`/`_remember_mood`；`applyRig` 统一 `noteEmote` |
| 11 | 新话题以中性闲聊开头 | 平淡地说日常事，不会一直露齿笑 | 无规则命中且模型无显式合法 emote → `neutral`；不再默认 `smile` | `director.py` 4 处兜底 + `stage_rules.py` 2 处兜底改 neutral |
| 12 | 明确情绪/问候/感谢 | 该笑就笑、该惊讶就惊讶、该难过就难过 | 规则或模型显式 emote 仍保留（如 `你好呀！` → `smile + nod`；`别哭，我陪着你。` → `sad + lean`），说完再按余温回落 | 规则命中/显式合法 emote 优先，余温表同上 |
| 13 | 你打断/抢话 | 对方立刻收住情绪，转成听你说 | 连续模式/按住说话进入倾听 → `enterListening()` 取消未播余温和等待，应用 `neutral + lean` | `applyListeningPreset()` / 打断链路 |
| 14 | 你点“停止” | 立刻收住，回到平静看你 | 立即静音并 `applyRig({emote:'neutral'})` + `presence.reset('neutral')` 清所有定时器 | `stopBtn` |
| 15 | 审批等待（工具要授权） | 停下来平静看着你等你决定，不继续演情绪 | 审批请求到达 → `neutral` 专注脸，`presence` 的思考等待定时器因 emote 不是 thinking 自动 no-op | `case 'approval'` request 分支；不改服务端既有 `act:tilt` 协议 |
| 16 | 出错/没合成出来 | 短暂错愕/无奈，然后回到平静 | 服务端 `speechless + sweat`，说完/出错后 1500ms 余温回 neutral | 余温表 speechless 1500 |
| 17 | 断线恢复/刷新 | 回来先看当前状态，不带着断线前的旧表情发呆 | `resume.ok` 按 thinking/speaking/idle 同步 presence；`resume.miss` reset 回 neutral | `resume.ok` / `resume.miss` |
| 18 | 连续语音模式/小窗 | 同一套面对面节奏，不能因为形态不同就尬笑或僵住 | 共用同一 `presence` 实例与同一套 `applyRig` 入口 | 所有 `rig.apply` 统一走 `applyRig` |

## 为什么这样定参数

1. **为什么中性回复不再默认 smile**：`smile` 素材是露齿笑，属于高强度社交信号；用来当默认底色会让“啥也没发生”也显得用力过猛。`neutral` 素材是闭嘴轻微笑，才是“我在、我听着、我不尴尬”的默认脸。
2. **为什么思考回落是 2.6s**：短于 2s 会把正常的“想一下再答”闪成 neutral，角色显得走神；长于 4s 又会把“思考脸”冻成僵硬表情。实测模型首包常在 3–12s，2.6s 后放松成“平静等你”更接近真人耐心等待。
3. **为什么要等音频真正开播才算 speaking**：服务端 `status:speaking` 只代表文本开始流式，TTS 首段可能还要 1–2s 甚至更久。若此时取消等待定时器，TTS 慢时角色会长时间顶着一张思考脸。把 `enterSpeaking()` 放在 `onPlayStart`/`onplay` 是“所见即所听”。
4. **为什么余温是 0.9–2.0s**：余温要盖住收尾点头 820ms，又不能长到让用户觉得“说完还不放过那个表情”。所以强情绪给 1.8–2.0s，笑给 1.4s，思考给 0.9s；并且任何新输入/倾听/新轮都会立刻取消旧定时器。
5. **为什么不跨轮携带情绪**：情绪属于“刚才那句话”，不是角色永久属性。上一轮难过、下一轮聊天气还挂着难过，会让角色像卡在旧情绪里；每轮重新按内容分类，再用前端短余温做“人味”，比服务端多轮 mood 染色更自然。

## 自动化守护

- 纯逻辑：`app/static/presence.js`（UMD，无 DOM），`app/tests/test_presence.js` 7 条（默认/余温表、余温时长、长等待回神及开播取消、伪 speaking 不取消等待、新轮/倾听取消旧定时器、stop 后 neutral 取消回落、idle 新表情重排 + reset）。
- 静态契约：`app/tests/test_rig_transition_markup.py` 2 条（初始 neutral 与呼吸兜底；`presence.js` 先于 `app.js` 加载、`applyRig`/生命周期 token、审批 neutral）。
- 服务端：`app/tests/test_director.py` 5 条 mood/默认 neutral 新契约；`test_stage_director.py`、`test_ws_flow.py`、`test_ws_voice.py`、`test_resume.py` 对齐 neutral 默认。
- 真实 8790：`/tmp/hp_p611_accept.py` 跑通初始待机、难过回合、中性话题、问候回合，数据见 `/tmp/hp_p611_accept.json`。

## 闲下来没人说话时（P6.12 补充）

上面 18 个场景解决的是「有人在互动」时的在场节奏；但两个人待在一起，也总有一段谁都没说话的空档。真人不会一直盯着对方眨眼干等，而是偶尔自己找点轻事做：想事情、打个盹、伸个懒腰，然后自然回到平静。P6.12 把这个空档补成 19 号场景：

| # | 场景 | 真人会怎样 | 角色做法 | 实现 |
|---|---|---|---|---|
| 19 | 聊完/刚打开后长时间没人说话 | 安静待一会儿，过一阵自己想想事、打个盹、伸个懒腰，听到动静立刻回神 | 连上或回合结束后 9–14s 首次触发，之后间隔 16–32s；活动池 `think`（思考脸+托腮 3.0s）/`doze`（困倦脸+打盹 3.2s）/`stretch`（平静脸+身体轻抬舒展 2.6s），相邻不重复；做完回 `neutral`；任何发消息/倾听/按住说话/连续/审批/断线/停止都立即收回 | `idle.js` + `presence.enterIdleActivity()` + `rig.IDLE_MOTION.stretch` + `app.js` `wakeIdle/armIdle` |

**边界**：用户举例的「刷手机」需要手臂/手掌/手机素材，现有立绘只有肩颈身体+12 张表情头帧，本轮没有新增或改造版权素材；等新增对应美术帧后再单独接一个活动即可，调度器已经支持扩 `ACTIVITIES`。
