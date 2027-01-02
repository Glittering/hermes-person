/* hermes-person 前端：WS 客户端 + 聊天窗 + 按句 TTS 播放 + 按住说话 + 音量口型 + 断线重连续传 + 审批条（P1.4–P3.1）
 * 协议见 docs/开发计划.md §3.2：
 *   client → server: hello{session_id?} / chat{text} / stop / playback.done{run_id} /
 *                    resume{run_id,last_seq} / voice.start{mime} / voice.chunk{data(base64)} / voice.end{mime} /
 *                    approval.respond{request_id,choice}
 *   server → client: hello.ok{catalog,session_id} / status{state,run_id} / assistant.delta{delta} /
 *                    assistant.done{text} / rig{cmd} / tts.segment{seq,text,url,run_id} /
 *                    transcript{text,final} / tool{phase,tool,preview?,error?,duration?} / run.error{message} /
 *                    approval{phase:request|resolved|closed|error,request_id,command?,description?,choices?,choice?,message?} /
 *                    resume.ok{run_id,from_seq,to_seq,last_seq,replayed,truncated,state} / resume.miss{run_id}
 *   P2.4：WS 断线自动重连（退避 0.5/1/2/5s 封顶）；断线前在回复中 → 重连 hello.ok 后发 resume{run_id,last_seq}，
 *   服务端从每 run 最近 200 帧出站缓冲回放丢失帧（回放帧带 _seq）；localStorage 持久化 session_id 与最近消息。
 *   P4.7：页面打开即常驻 WS（重连后自动续传）；建连后立即启动心跳（默认每 15s ping / 5s 无回包判死），
 *   判死后强制断旧连接并即时重连；online / visibilitychange / pageshow 唤醒时立即探活或重连。
 */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const messagesEl = $('messages');
  const emptyHint = $('emptyHint');
  const form = $('chatForm');
  const input = $('chatInput');
  const sendBtn = $('sendBtn');
  const stopBtn = $('stopBtn');
  const voiceBtn = $('voiceBtn');
  const contBtn = $('contBtn');
  const sttSelect = $('sttEngine');
  const sttNote = $('sttNote');
  const connHint = $('connHint');
  const toolLine = $('toolLine');
  const toolText = $('toolText');
  const approvalBar = $('approvalBar');
  const approvalDesc = $('approvalDesc');
  const approvalCmd = $('approvalCmd');
  const approvalBtns = $('approvalBtns');
  const approvalErr = $('approvalErr');
  const baseTitle = document.title;     // P4.3：连续监听时在标题前加状态前缀，关闭后恢复

  const HISTORY_KEY = 'hermes-person.history.v1';
  const HISTORY_MAX = 50;
  const SESSION_KEY = 'hermes-person.session.v1';
  const STT_ENGINE_KEY = 'hermes-person.stt_engine.v1';   // P6.16：只存本机浏览器偏好，不改 Hermes
  const STT_ENGINES = ['faster_whisper', 'tinyasr', 'auto'];
  const CLIENT_KEY = 'hp_client_id';  // P6.6：每个标签页稳定的 WS 会话 key（sessionStorage：刷新保留、新标签页独立）
  let tabClientId = '';
  function wsClientId() {
    if (tabClientId) return tabClientId;
    try {
      const saved = sessionStorage.getItem(CLIENT_KEY);
      if (saved) { tabClientId = saved; return tabClientId; }
      tabClientId = (window.crypto && typeof crypto.randomUUID === 'function')
        ? crypto.randomUUID()
        : ('c-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10));
      sessionStorage.setItem(CLIENT_KEY, tabClientId);
    } catch (e) {
      tabClientId = 'c-' + Date.now().toString(36) + '-' + Math.random().toString(36).slice(2, 10);
    }
    return tabClientId;
  }
  // reconnect.js（退避 / 续传序号 / resume 消息构造）
  const backoff = window.hpReconnect.createBackoff();       // 0.5 → 1 → 2 → 5s（封顶）
  const seqTracker = window.hpReconnect.createSeqTracker(); // 当前 run 已处理消息序号（= 服务端 RunBuffer seq）
  const wsCfg = (typeof window !== 'undefined' && window.hpWsConfig) || {};
  const heartbeat = window.hpReconnect.createHeartbeat({    // P4.7：常驻 WS 心跳（hpWsConfig 可调）
    intervalMs: wsCfg.heartbeatMs,
    timeoutMs: wsCfg.pongTimeoutMs,
    sendPing: function (id) { return sendJson({ type: 'ping', id: id, ts: Date.now() }); },
    onDead: function (reason) { onHeartbeatDead(reason); }
  });
  let savedSessionId = '';
  let savedSttEngine = '';

  let ws = null;
  let busy = false;
  let curCharBubble = null;   // 正在流式写入的角色气泡
  let curCharRow = null;
  let toolHideTimer = null;
  let reconnectTimer = null;
  let pendingResume = false;       // 断线时还在回复中：重连 hello.ok 后发 resume{run_id,last_seq}
  let pendingPlaybackDone = null;  // 断线期间队列播完：重连 resume 完成后补发 playback.done
  let runActive = false;           // 发出 chat/transcript 之后、收到 status idle 之前为 true
  let curState = 'idle';           // 服务端 status.state 镜像（thinking/speaking/idle）
  let pendingApproval = null;      // P3.1：当前待确认的审批 {request_id, choices}
  let assistantDone = false;       // 本轮 assistant.done 已到（P4.1.1：队列空闲才发 playback.done，避免标点间提前收口）
  let pendingLocalDrain = false;   // 音频先播完但 assistant.done 未到：等 done 再发 playback.done
  const sttState = { engine: 'faster_whisper', choices: STT_ENGINES.slice(), tinyasr_available: false, ready: false };

  /* P6.11：对话在场节奏（基线 neutral / 长思考回神 / 说完余温回落）。纯逻辑在 presence.js，Node 单测覆盖 */
  const presence = (window.hpPresence && typeof window.hpPresence.createPresence === 'function')
    ? window.hpPresence.createPresence({
        apply: function (cmd) { if (window.rig) rig.apply(cmd); },
        initialEmote: 'neutral'
      })
    : null;

  // 所有 rig.apply 统一入口：先把 emote 变化告诉 presence，再驱动表演层
  function applyRig(cmd) {
    if (presence && cmd && typeof cmd.emote === 'string') presence.noteEmote(cmd.emote);
    if (window.rig) return rig.apply(cmd);
    return false;
  }

  /* P6.12：闲时自处小活动（想事情 / 打盹 / 伸懒腰）。纯逻辑在 idle.js；任何互动都先 wake 再进对话 */
  const IDLE_ACTIVITY_COMMANDS = {
    think: { idle: 'think', emote: 'thinking', act: 'think', fx: null },
    doze: { idle: 'doze', emote: 'sleepy', act: 'doze', fx: null },
    stretch: { idle: 'stretch' }
  };

  function startIdleActivity(act) {
    if (!presence || presence.getState() !== 'idle') return;
    const cmd = IDLE_ACTIVITY_COMMANDS[act && act.id];
    if (!cmd) return;
    presence.enterIdleActivity();
    applyRig(cmd);
  }

  function endIdleActivity() {
    if (!presence || presence.getState() !== 'idleActivity') return;
    applyRig({ emote: 'neutral' });
    presence.enterIdle();
  }

  const idle = (window.hpIdle && typeof window.hpIdle.createIdle === 'function')
    ? window.hpIdle.createIdle({
        onStart: startIdleActivity,
        onEnd: endIdleActivity,
        canRun: function () {
          return !!(presence && presence.getState() === 'idle' && presence.getEmote() === 'neutral'
            && curState === 'idle' && !runActive && !pendingApproval
            && !cont.enabled && !cont.pending
            && !voice.recording && !voice.pending && !voice.transcribing
            && (!document || document.visibilityState !== 'hidden'));
        }
      })
    : null;

  // 用户有动作（发消息/倾听/审批/停止/断线）：立即取消闲时活动，若正在做小活动则收回 neutral
  function wakeIdle() {
    if (!idle) return;
    const was = idle.wake();
    if (was && presence && presence.getState() === 'idleActivity') {
      applyRig({ idle: 'stop', emote: 'neutral' });
      presence.enterIdle();
    }
  }

  // 回到真正空闲（已连接、无回复/审批、presence idle + neutral）后开始/恢复闲时计时；arm 幂等
  function armIdle() {
    if (idle && presence && presence.getState() === 'idle') idle.arm();
  }

  /* ---------------- 气泡 ---------------- */
  function removeEmpty() {
    if (emptyHint && emptyHint.parentNode) emptyHint.remove();
  }

  function scrollBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function addBubble(who, text) {
    removeEmpty();
    const row = document.createElement('div');
    row.className = 'msg ' + who;
    const b = document.createElement('div');
    b.className = 'bubble';
    b.textContent = text || '';
    row.appendChild(b);
    messagesEl.appendChild(row);
    scrollBottom();
    return { row: row, bubble: b };
  }

  function addSys(text) {
    return addBubble('sys', text);
  }

  /* ---------------- 历史记录（localStorage 最近 50 条） ---------------- */
  function loadHistory() {
    let saved = [];
    try { saved = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch (e) { saved = []; }
    if (!Array.isArray(saved)) return;
    saved.slice(-HISTORY_MAX).forEach(function (m) {
      if (m && (m.who === 'user' || m.who === 'char') && typeof m.text === 'string' && m.text) {
        addBubble(m.who, m.text);
      }
    });
  }

  function saveHistory(who, text) {
    if (!text) return;
    let list = [];
    try { list = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch (e) { list = []; }
    if (!Array.isArray(list)) list = [];
    list.push({ who: who, text: text, ts: Date.now() });
    while (list.length > HISTORY_MAX) list.shift();
    try { localStorage.setItem(HISTORY_KEY, JSON.stringify(list)); } catch (e) { /* 忽略配额/隐私模式 */ }
  }

  /* ---------------- 状态 / 按钮 ---------------- */
  function setBusy(v) {
    busy = !!v;
    stopBtn.disabled = !busy;
  }

  function setConn(text) {
    connHint.textContent = text;
  }

  function finishCharBubble() {
    if (curCharBubble && curCharRow) {
      saveHistory('char', curCharBubble.textContent);
    }
    curCharBubble = null;
    curCharRow = null;
  }

  /* ---------------- 工具行 ---------------- */
  function hideTool() {
    toolLine.hidden = true;
    toolLine.classList.remove('err');
  }

  function showTool(msg) {
    clearTimeout(toolHideTimer);
    toolLine.hidden = false;
    toolLine.classList.toggle('err', !!msg.error);
    if (msg.phase === 'started') {
      const prev = msg.preview ? (' · ' + String(msg.preview).slice(0, 60)) : '';
      toolText.textContent = '工具运行中：' + (msg.tool || '') + prev;
    } else if (msg.error) {
      toolText.textContent = '工具出错：' + (msg.tool || '');
      toolHideTimer = setTimeout(hideTool, 5000);
    } else {
      const d = (typeof msg.duration === 'number') ? (' · ' + msg.duration.toFixed(1) + 's') : '';
      toolText.textContent = '工具完成：' + (msg.tool || '') + d;
      toolHideTimer = setTimeout(hideTool, 2500);
    }
  }

  /* ---------------- 审批条（P3.1） ---------------- */
  const APPROVAL_LABELS = { once: '允许本次', session: '本会话允许', always: '始终允许', deny: '拒绝' };
  const APPROVAL_DONE_TEXT = {
    once: '已允许本次操作', session: '已允许（本会话内有效）', always: '已允许（始终有效）', deny: '已拒绝操作'
  };

  function hideApproval() {
    pendingApproval = null;
    approvalBar.hidden = true;
    approvalBtns.textContent = '';
    approvalErr.hidden = true;
    approvalErr.textContent = '';
  }

  function enableApprovalBtns() {
    const btns = approvalBtns.querySelectorAll('button');
    for (let i = 0; i < btns.length; i++) btns[i].disabled = false;
  }

  function speakingConnLabel() {
    return cont.enabled ? '回复中…（可直接开口打断）' : '回复中…';
  }

  function restoreConn() {
    if (voice.recording) { setConn('听你说…（松开发送）'); return; }
    if (cont.enabled && cont.speaking) { setConn('听你说…'); return; }
    if (voice.transcribing) { setConn('识别中…'); return; }
    if (pendingApproval) { setConn('等待你确认…'); return; }
    if (cont.enabled) { setConn('连续对话中 · 请说…'); return; }
    if (curState === 'thinking') setConn('思考中…');
    else if (curState === 'speaking') setConn(speakingConnLabel());
    else setConn('已连接 · Hermes');
  }

  function showApproval(msg) {
    cancelContinuousSpeech();
    const choices = (Array.isArray(msg.choices) && msg.choices.length) ? msg.choices.slice() : ['once', 'deny'];
    pendingApproval = { request_id: msg.request_id || '', choices: choices };
    approvalDesc.textContent = msg.description || '需要你确认一个操作';
    approvalCmd.textContent = msg.command || '';
    approvalErr.hidden = true;
    approvalErr.textContent = '';
    approvalBtns.textContent = '';
    choices.forEach(function (choice) {
      const b = document.createElement('button');
      b.type = 'button';
      b.textContent = APPROVAL_LABELS[choice] || choice;
      if (choice === 'once') b.className = 'primary';
      else if (choice === 'deny') b.className = 'danger';
      b.dataset.choice = choice;
      b.addEventListener('click', function () { respondApproval(choice); });
      approvalBtns.appendChild(b);
    });
    approvalBar.hidden = false;
  }

  function respondApproval(choice) {
    if (!pendingApproval) return;
    const btns = approvalBtns.querySelectorAll('button');
    for (let i = 0; i < btns.length; i++) btns[i].disabled = true;
    approvalErr.hidden = true;
    if (!sendJson({ type: 'approval.respond', request_id: pendingApproval.request_id, choice: choice })) {
      addSys('还没连上服务，审批没发出去');
      enableApprovalBtns();
      return;
    }
    setConn('正在提交审批…');
  }

  /* ---------------- 按句 TTS 播放队列（P1.5 + P2.2） ----------------
   * tts.segment 按 seq 入队 → new Audio(url) 顺序播放（P4.1 起 url 指向 /api/tts/stream，
   * 浏览器对分块 mp3 渐进播放，首声不等整句合成落盘）；
   * onplay → rig.setTalking(true)（talk 嘴型帧，跨句保持），onended → 下一句；
   * 队列空 → setTalking(false) + 发 playback.done{run_id} 让服务端收尾（nod + idle）。
   * P2.2 只播当前 run 的段：curRunId 来自 status；被本地 stop/新消息/按住说话打断的 run 记入
   * bannedRunId，它迟到的 tts.segment 一律丢弃；stopPlayback 同步 pause() 立即静音。 */
  let audioQueue = [];           // 旧 <audio> 降级队列（无 AudioContext 时使用）
  let currentAudio = null;
  let playbackEngine = null;    // P4.1.1：WebAudio 解码/裁剪静音/预取/标点停顿调度引擎
  let playRunId = null;         // 当前播放/排队归属的 run
  let curRunId = null;          // 服务端 status 告知的当前 run
  let bannedRunId = null;       // 被用户打断的 run：迟到段一律不播
  let playCount = 0;            // 本轮已入队的 TTS 段数（含失败跳过，用于是否发 playback.done）
  let stageRunner = null;       // P6.2：当前 TTS 段的具身舞台时钟（按音频时长执行 cues）

  function onTtsSegment(msg) {
    if (!msg || !msg.url) return;
    const rid = msg.run_id || null;
    if (rid && (rid === bannedRunId || (curRunId && rid !== curRunId) || (playRunId && rid !== playRunId))) {
      return;                     // 过期 / 非当前 run 的段：丢弃，不播
    }
    if (!playRunId) playRunId = rid;
    playCount += 1;
    const eng = ensurePlaybackEngine();
    if (eng) {
      eng.enqueue(msg);           // 入队即预取解码，按标点停顿顺序播放
      return;
    }
    audioQueue.push(msg);
    if (!currentAudio) playNext();
  }

  /* ---------------- 音量驱动口型（P2.3） ----------------
   * 每个 TTS 音频在 AudioContext 已解锁时接 MediaElementSource → Analyser(fftSize=512) → destination；
   * rAF 读时域 RMS → mouthDriver（α=0.35 平滑；>0.06 张嘴 / <0.03 闭嘴；每帧最多切一次；80ms 冷却）
   * → rig.setMouthLevel(level)（--voice 身体跟随）+ rig.setMouthOpen(open)（talk 帧 / base emote 帧）。
   * 未解锁 / 不支持 Web Audio 时不接图：保持 P2.2 行为（播放期间固定 talk 帧）。 */
  let audioCtx = null;
  let analyser = null;
  let analyserBuf = null;
  let mouth = null;
  let mouthRaf = 0;

  function ensureAudioGraph() {
    if (audioCtx) return audioCtx;
    const AC = window.AudioContext || window.webkitAudioContext;
    if (!AC) return null;
    try {
      audioCtx = new AC();
      analyser = audioCtx.createAnalyser();
      analyser.fftSize = 512;
      analyser.smoothingTimeConstant = 0;         // 平滑在 mouthDriver 里做
      analyserBuf = new Uint8Array(analyser.fftSize);
      analyser.connect(audioCtx.destination);
      mouth = (window.mouthDriver && window.mouthDriver.create) ? window.mouthDriver.create() : null;
    } catch (e) {
      audioCtx = null; analyser = null; analyserBuf = null; mouth = null;
      return null;
    }
    return audioCtx;
  }

  function unlockAudio() {
    const ctx = ensureAudioGraph();
    if (ctx && ctx.state === 'suspended') {
      try {
        const p = ctx.resume();
        if (p && p.catch) p.catch(function () {});
      } catch (e) { /* 忽略 */ }
    }
    ensurePlaybackEngine();
  }

  /* P4.1.1 语音流畅播放：
   * 旧实现给每段都 new Audio()，但 edge_tts 每个短句 mp3 自带 ~0.19s 开头 + ~0.87s 结尾静音，
   * 按逗号切句后每个标点处会有 ~1.1s 空白；且下一段要等上一段 ended 才开始加载。
   * 现在：入队即 fetch 整段 → decodeAudioData 解码 → playback.js 裁掉首尾静音 → 当前段播完按
   * 标点停顿（逗号/顿号/冒号 220ms，句号/问号/叹号等 460ms）再播下一段；AudioBufferSourceNode
   * 仍接 analyser 驱动口型。stopPlayback 调 engine.clear() 立即停源 + abort 未完成加载并丢弃未播段。 */
  /* P4.1.2：可选配置 window.hpPlaybackConfig = { pauses:{commaMs, periodMs, defaultMs}, trim:{threshold, padStart, padEnd}, fadeOutMs } */
  const FADE_OUT_MS = 25;

  function playbackConfig() {
    const c = (typeof window !== 'undefined' && window.hpPlaybackConfig) || null;
    return (c && typeof c === 'object') ? c : {};
  }

  function interruptFadeMs() {
    const ms = Number(playbackConfig().fadeOutMs);
    return Math.max(0, Math.min(200, isFinite(ms) ? ms : FADE_OUT_MS));
  }

  /* P6.2：具身舞台时钟。服务端给每段 TTS 附带段内 cues（emote/act/fx/tilt + 字符偏移），
   * 真正开播时拿到裁剪后的 clip 时长，交给 stage.js 按有效字比例换算成毫秒并在对应时刻 rig.apply；
   * 下一段开播 / 段结束 / stop / 打断时取消未触发定时器，避免旧段的动作追着新台词跑。 */
  function stopSegmentStage() {
    if (stageRunner) { stageRunner.cancel(); stageRunner = null; }
  }

  function startSegmentStage(seg, durationMs, clipStartMs) {
    stopSegmentStage();
    if (!seg || !window.hpStage || typeof window.hpStage.createRunner !== 'function') return;
    stageRunner = window.hpStage.createRunner(function (cmd) {
      applyRig(cmd);
    });
    stageRunner.start(seg, Number(durationMs) || 0, { clipStartMs: Number(clipStartMs) || 0 });
  }

  function ensurePlaybackEngine() {
    if (playbackEngine) return playbackEngine;
    if (!audioCtx || !analyser || !window.hpPlayback) return null;
    const pcfg = playbackConfig();
    playbackEngine = window.hpPlayback.createPlaybackEngine({
      load: loadAudioClip,
      play: playAudioClip,
      prefetchLimit: 3,
      pauses: pcfg.pauses,
      trim: pcfg.trim,
      onPlayStart: function (seg, clip) {
        // P5.3：该段真正开播时触发句级轻量微动作（首段无 micro；主动作期间 rig 会跳过）
        if (presence) presence.enterSpeaking();
        if (window.rig && seg && seg.micro) applyRig({ micro: seg.micro });
        // P6.2：按裁剪后的音频时长启动段内表演分镜（offset 0 的表情/特效立即生效）
        // P6.4：把裁剪起点交给舞台时钟，用它把 seg.words 的原始 mp3 词时间戳换算到裁剪后时间轴
        const durMs = (clip && isFinite(clip.start) && isFinite(clip.end))
          ? Math.max(0, (clip.end - clip.start) * 1000) : 0;
        const clipStartMs = (clip && isFinite(clip.start)) ? clip.start * 1000 : 0;
        startSegmentStage(seg, durMs, clipStartMs);
        if (window.rig) rig.setTalking(true);
        startMouth();
      },
      onPlayEnd: function () {
        stopSegmentStage();
        stopMouth();
      },
      onSkip: function (seg, err) {
        if (window.console && console.warn) console.warn('TTS 片段跳过', seg && seg.seq, err);
      },
      onIdle: function () { onPlaybackIdle(); }
    });
    return playbackEngine;
  }

  function loadWordTimings(seg, signal) {
    if (!seg || !seg.text || typeof fetch !== 'function') return Promise.resolve(null);
    const metaUrl = '/api/tts/meta?text=' + encodeURIComponent(seg.text);
    return fetch(metaUrl, { signal: signal, cache: 'no-store' })
      .then(function (res) { return res.ok ? res.json() : null; })
      .then(function (data) {
        if (!data || !data.ready || !Array.isArray(data.words) || !data.words.length) return null;
        return data.words;
      })
      .catch(function () { return null; });
  }

  function loadAudioClip(url, signal, seg) {
    return fetch(url, { signal: signal, cache: 'no-store' })
      .then(function (res) {
        if (!res.ok) throw new Error('TTS HTTP ' + res.status);
        return res.arrayBuffer();
      })
      .then(function (ab) {
        // P6.4：整段音频到齐后再取词边界 sidecar（此时服务端已落盘），与解码并行；
        // 取不到/旧缓存无 sidecar 时不阻塞播放，舞台时钟自动回退有效字比例估时。
        const wordsP = loadWordTimings(seg, signal);
        return Promise.all([decodeAudioBuffer(ab), wordsP]).then(function (out) {
          if (seg && out[1] && out[1].length) seg.words = out[1];
          return out[0];
        });
      });
  }

  function decodeAudioBuffer(ab) {
    return new Promise(function (resolve, reject) {
      let settled = false;
      function ok(buf) { if (!settled) { settled = true; resolve(buf); } }
      function bad(err) { if (!settled) { settled = true; reject(err || new Error('decode failed')); } }
      try {
        const p = audioCtx.decodeAudioData(ab, ok, bad);
        if (p && typeof p.then === 'function') p.then(ok, bad);
      } catch (e) { bad(e); }
    });
  }

  function playAudioClip(clip, onEnded) {
    if (audioCtx && audioCtx.state === 'suspended') {
      try {
        const p = audioCtx.resume();
        if (p && p.catch) p.catch(function () {});
      } catch (e) { /* 忽略 */ }
    }
    const src = audioCtx.createBufferSource();
    src.buffer = clip.buffer;
    const gain = audioCtx.createGain();
    gain.gain.value = 1;
    src.connect(gain);
    gain.connect(analyser);
    let stopped = false;
    let cleanupTimer = null;
    function cleanup() {
      if (cleanupTimer !== null) { clearTimeout(cleanupTimer); cleanupTimer = null; }
      try { src.disconnect(); } catch (e) { /* 忽略 */ }
      try { gain.disconnect(); } catch (e) { /* 忽略 */ }
    }
    src.onended = function () {
      if (stopped) return;
      stopped = true;
      cleanup();
      onEnded();
    };
    const dur = Math.max(0.001, clip.end - clip.start);
    src.start(audioCtx.currentTime + 0.01, clip.start, dur);
    return {
      stop: function () {
        if (stopped) return;
        stopped = true;
        try { src.onended = null; } catch (e) { /* 忽略 */ }
        const fadeMs = interruptFadeMs();
        if (!(fadeMs > 0)) {
          try { src.stop(0); } catch (e) { /* 忽略 */ }
          cleanup();
          return;
        }
        const fadeS = fadeMs / 1000;
        const now = audioCtx.currentTime;
        // P4.1.2：打断先做短淡出再停源，避免字中间硬切爆音
        try {
          gain.gain.cancelScheduledValues(now);
          gain.gain.setValueAtTime(gain.gain.value, now);
          gain.gain.linearRampToValueAtTime(0.0001, now + fadeS);
        } catch (e) { /* 忽略：淡出失败仍继续停源 */ }
        try { src.stop(now + fadeS + 0.005); } catch (e) {
          try { src.stop(0); } catch (e2) { /* 忽略 */ }
        }
        cleanupTimer = setTimeout(cleanup, Math.ceil((fadeS + 0.05) * 1000));
      }
    };
  }

  function mouthLoop() {
    mouthRaf = requestAnimationFrame(mouthLoop);
    if (!analyser || !analyserBuf || !mouth) return;
    analyser.getByteTimeDomainData(analyserBuf);
    let sum = 0;
    for (let i = 0; i < analyserBuf.length; i++) {
      const x = (analyserBuf[i] - 128) / 128;
      sum += x * x;
    }
    const rms = Math.sqrt(sum / analyserBuf.length);
    const res = mouth.step(rms, performance.now());
    if (window.rig) {
      if (typeof rig.setMouthLevel === 'function') rig.setMouthLevel(res.level);
      if (typeof rig.setMouthOpen === 'function') rig.setMouthOpen(res.talking);
    }
  }

  function startMouth() {
    if (!mouth || mouthRaf) return;
    mouth.reset();
    mouthRaf = requestAnimationFrame(mouthLoop);
  }

  function stopMouth() {
    if (mouthRaf) { cancelAnimationFrame(mouthRaf); mouthRaf = 0; }
    if (mouth) mouth.reset();
    if (window.rig) {
      if (typeof rig.setMouthOpen === 'function') rig.setMouthOpen(false);
      if (typeof rig.setMouthLevel === 'function') rig.setMouthLevel(0);
    }
  }

  function playNext() {
    if (!audioQueue.length) { onQueueDrained(); return; }
    const seg = audioQueue.shift();
    if (!playRunId) playRunId = seg.run_id || null;
    const audio = new Audio(seg.url);
    currentAudio = audio;
    let routed = false;
    if (audioCtx && audioCtx.state === 'running' && analyser) {
      try {
        const src = audioCtx.createMediaElementSource(audio);
        src.connect(analyser);
        routed = true;
      } catch (e) { routed = false; }
    }
    if (routed) startMouth(); else stopMouth();
    audio.onplay = function () {
      if (presence) presence.enterSpeaking();
      if (window.rig && seg.micro) applyRig({ micro: seg.micro });
      const durMs = (isFinite(audio.duration) && audio.duration > 0) ? audio.duration * 1000 : 0;
      startSegmentStage(seg, durMs);
      if (window.rig) rig.setTalking(true);
    };
    audio.onended = function () { stopSegmentStage(); currentAudio = null; playNext(); };
    audio.onerror = function () { stopSegmentStage(); currentAudio = null; playNext(); };
    const p = audio.play();
    if (p && typeof p.catch === 'function') {
      p.catch(function () {
        if (currentAudio === audio) { currentAudio = null; playNext(); }
      });
    }
  }

  function onQueueDrained() {
    onPlaybackIdle();
  }

  function isPlaybackIdle() {
    if (playbackEngine) return playbackEngine.isIdle() && !currentAudio && !audioQueue.length;
    return !currentAudio && !audioQueue.length;
  }

  function flushPlaybackDone() {
    pendingLocalDrain = false;
    if (playCount <= 0) return;
    const rid = playRunId;
    playCount = 0;
    playRunId = null;
    // 断线期间播完：记下来，重连 resume 完成后补发（否则服务端一直等 playback.done）
    if (!sendJson({ type: 'playback.done', run_id: rid })) pendingPlaybackDone = rid;
  }

  function onPlaybackIdle() {
    stopMouth();
    if (window.rig) rig.setTalking(false);
    if (playCount > 0 && !assistantDone) {
      pendingLocalDrain = true;   // 下一段随时会来：不能提前让服务端收尾成 idle
      return;
    }
    flushPlaybackDone();
  }

  function stopPlayback(ban) {
    if (ban !== false) {
      const abandoned = playRunId || curRunId;
      if (abandoned) bannedRunId = abandoned;      // 它迟到的 tts.segment 之后一律不播
    }
    stopSegmentStage();
    stopMouth();
    // P4.1.1：打断即放弃未播——停当前源、abort 未完成加载、清定时器、丢弃迟到回调
    if (playbackEngine) playbackEngine.clear();
    audioQueue = [];
    if (currentAudio) {
      const a = currentAudio;
      currentAudio = null;
      a.onplay = null; a.onended = null; a.onerror = null;
      try { a.pause(); } catch (e) { /* 忽略 */ }
      // 清 src 并 load 以中止还没下完的 /api/tts/stream 连接
      try { a.removeAttribute('src'); a.load(); } catch (e) { /* 忽略 */ }
    }
    playRunId = null;
    playCount = 0;
    assistantDone = false;
    pendingLocalDrain = false;
    pendingPlaybackDone = null;
    if (window.rig) rig.setTalking(false);
  }

  /* ---------------- 按住说话（P2.1） ----------------
   * pointerdown → getUserMedia + MediaRecorder（webm/opus 优先，退 mp4）→ voice.start{mime}
   * ondataavailable → 分块（≤64KB）base64 → voice.chunk{data}（按 Promise 链保证顺序）
   * 松手 → mr.stop() → 链上发完 → voice.end{mime}；服务端回 transcript 后自动起 run。 */
  const VOICE_CHUNK = 64 * 1024;
  const voice = { recording: false, pending: false, pressed: false, stream: null, mr: null,
                  mime: '', chain: Promise.resolve(), bytes: 0, transcribing: false };

  function pickRecorderMime() {
    if (typeof MediaRecorder === 'undefined' || !MediaRecorder.isTypeSupported) return '';
    const cands = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4'];
    for (let i = 0; i < cands.length; i++) {
      if (MediaRecorder.isTypeSupported(cands[i])) return cands[i];
    }
    return '';
  }

  function setVoiceUI(state) {
    voiceBtn.classList.toggle('rec', state === 'recording');
    voiceBtn.classList.toggle('transcribing', state === 'transcribing');
    voiceBtn.textContent = state === 'recording' ? '🎙️' : (state === 'transcribing' ? '…' : '🎤');
  }

  function b64Bytes(u8) {
    let bin = '';
    for (let i = 0; i < u8.length; i += 0x8000) {
      bin += String.fromCharCode.apply(null, u8.subarray(i, Math.min(i + 0x8000, u8.length)));
    }
    return btoa(bin);
  }

  function sendVoiceBytes(u8) {
    for (let off = 0; off < u8.length; off += VOICE_CHUNK) {
      const slice = u8.subarray(off, Math.min(off + VOICE_CHUNK, u8.length));
      if (!sendJson({ type: 'voice.chunk', data: b64Bytes(slice) })) return false;
    }
    return true;
  }

  function abortVoice() {
    voice.pressed = false;
    voice.pending = false;
    if (voice.mr) {
      try {
        voice.mr.ondataavailable = null; voice.mr.onstop = null;
        if (voice.mr.state !== 'inactive') voice.mr.stop();
      } catch (e) { /* 忽略 */ }
    }
    if (voice.stream) voice.stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
    voice.recording = false; voice.mr = null; voice.stream = null; voice.transcribing = false;
    clearSttWatchdog();
    setVoiceUI('idle');
    clearListeningPreset();
    if (presence) presence.enterIdle();
    armIdle();
  }

  /* P6.7 倾听态：用户开口时用 neutral 专注表情 + 凑近 + 加密点头/歪头，不再切无语侧目 */
  function applyListeningPreset() {
    wakeIdle();
    if (presence) presence.enterListening();
    applyRig({ listen: true, act: 'lean', emote: 'neutral' });
  }

  function clearListeningPreset() {
    applyRig({ listen: false });
  }

  function beginVoice() {
    if (cont.enabled || cont.pending) disableContinuous();   // 按住说话优先：先退出连续监听
    if (voice.recording || voice.pending) return;
    if (!ws || ws.readyState !== WebSocket.OPEN) { addSys('还没连上服务，请稍候再试…'); return; }
    wakeIdle();
    unlockAudio();                // 按住说话也是用户手势：顺便解锁 AudioContext
    voice.pressed = true;
    voice.pending = true;
    voice.transcribing = false;
    clearSttWatchdog();
    if (busy) sendJson({ type: 'stop' });   // 按住说话即打断当前回复
    hideApproval();
    stopPlayback();
    finishCharBubble();
    setConn('准备麦克风…');
    setVoiceUI('transcribing');
    navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true } })
      .then(function (stream) {
        if (!voice.pressed) {                 // 等授权时已松手
          stream.getTracks().forEach(function (t) { t.stop(); });
          voice.pending = false;
          setVoiceUI('idle');
          restoreConn();
          return;
        }
        let mr = null;
        const mime = pickRecorderMime();
        try { mr = mime ? new MediaRecorder(stream, { mimeType: mime }) : new MediaRecorder(stream); }
        catch (e) { mr = new MediaRecorder(stream); }
        voice.stream = stream;
        voice.mr = mr;
        voice.mime = mr.mimeType || mime || 'audio/webm';
        voice.chain = Promise.resolve();
        voice.bytes = 0;
        voice.pending = false;
        voice.recording = true;
        mr.ondataavailable = function (ev) {
          if (!ev.data || !ev.data.size) return;
          voice.chain = voice.chain.then(function () {
            return ev.data.arrayBuffer().then(function (buf) {
              voice.bytes += buf.byteLength;
              sendVoiceBytes(new Uint8Array(buf));
            });
          }).catch(function () {});
        };
        mr.onstop = function () { finishVoiceRecord(); };
        mr.start(250);
        sendJson({ type: 'voice.start', mime: voice.mime });
        setVoiceUI('recording');
        setConn('听你说…（松开发送）');
        applyListeningPreset();
      })
      .catch(function (err) {
        voice.pending = false;
        voice.pressed = false;
        addSys('无法使用麦克风：' + (err && err.name ? err.name : String(err)));
        setVoiceUI('idle');
        restoreConn();
      });
  }

  function endVoice() {
    voice.pressed = false;
    if (voice.pending) return;               // 还没拿到麦克风：beginVoice 的 then 会看到 pressed=false 自行收尾
    if (!voice.recording || !voice.mr) return;
    try { if (voice.mr.state !== 'inactive') voice.mr.stop(); } catch (e) {}
  }

  function finishVoiceRecord() {
    const stream = voice.stream;
    voice.recording = false;
    clearListeningPreset();
    if (presence) presence.enterIdle();
    armIdle();
    voice.mr = null;
    voice.stream = null;
    if (stream) stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
    const mime = voice.mime || 'audio/webm';
    voice.chain.catch(function () {}).then(function () {
      sendJson({ type: 'voice.end', mime: mime });
      voice.transcribing = true;
      setVoiceUI('transcribing');
      setConn('识别中…');
      armSttWatchdog();
    });
  }

  /* ---------------- 连续对话（P4.2） ----------------
   * 开关 contBtn：长按语音按钮旁的「连续」；开启后长按麦克风常驻（getUserMedia + WebAudio ScriptProcessor
   * 采 PCM 帧）→ hpVoice.createContinuousVoice 能量 VAD 自动断句：连续开口 160ms 确认开始，静音 700ms
   * 且累计语音 ≥800ms 自动编码 audio/wav 走现有 voice.start/chunk/end 协议（单段 ≤15s 兜底）。
   * 播报/思考/识别中持续监听：VAD 起始门限 ×2.2 防回声误触发；真正开口（onInterrupt）立即发 stop +
   * 本地 stopPlayback() 淡出静音 + 进入本段收录，说完自动提交，实现自然插话。关闭开关/断线/按住说话
   * 优先时 disableContinuous() 停轨释放麦克风并取消未提交录音。 */
  function voiceConfig() {
    const c = (typeof window !== 'undefined' && window.hpVoiceConfig) || null;
    return (c && typeof c === 'object') ? c : {};
  }

  const cont = {
    enabled: false, pending: false, token: 0,
    stream: null, source: null, processor: null, sink: null,
    voice: null, speaking: false, sampleRate: 0, hintShown: false,
    lastLvlAt: 0, noteTimer: null, sttTimer: null,
  };
  const STT_TIMEOUT_DEFAULT = 20000;          // P4.3：提交后等转写的上限，超时给提示并恢复状态

  function clearSttWatchdog() {
    if (cont.sttTimer) { clearTimeout(cont.sttTimer); cont.sttTimer = null; }
  }

  function sttTimeoutMs() {
    const v = Number(voiceConfig().sttTimeoutMs);
    return (isFinite(v) && v >= 1000) ? v : STT_TIMEOUT_DEFAULT;
  }

  function armSttWatchdog() {
    clearSttWatchdog();
    cont.sttTimer = setTimeout(function () {
      cont.sttTimer = null;
      if (!voice.transcribing) return;
      voice.transcribing = false;
      setVoiceUI('idle');
      addSys('识别超时了，请再说一次');
      restoreConn();
    }, sttTimeoutMs());
  }

  function clearContNote() {
    if (cont.noteTimer) { clearTimeout(cont.noteTimer); cont.noteTimer = null; }
  }

  function showContNote(text, ms) {
    clearContNote();
    setConn(text);
    cont.noteTimer = setTimeout(function () {
      cont.noteTimer = null;
      if (cont.enabled && !cont.speaking && !voice.transcribing) restoreConn();
    }, ms || 1500);
  }

  function setContLevel(rms) {
    if (!contBtn) return;
    const now = (window.performance && window.performance.now) ? window.performance.now() : Date.now();
    if (now - cont.lastLvlAt < 80) return;
    cont.lastLvlAt = now;
    const lvl = Math.max(0, Math.min(1, (Number(rms) || 0) / 0.15));
    contBtn.style.setProperty('--contLvl', lvl.toFixed(2));
  }

  function setContUI() {
    const on = !!cont.enabled;
    if (contBtn) {
      contBtn.classList.toggle('on', on);
      contBtn.classList.toggle('hearing', !!(on && cont.speaking));
      contBtn.setAttribute('aria-pressed', on ? 'true' : 'false');
      contBtn.title = on ? '关闭连续对话' : '连续对话（免按住，自动断句；她说话时开口即可打断）';
    }
    document.title = on ? ((cont.speaking ? '[听你说] ' : '[连续] ') + baseTitle) : baseTitle;
  }

  function isAssistantActive() {
    return !!(busy || runActive || curState !== 'idle' || voice.transcribing ||
              playCount > 0 || currentAudio || audioQueue.length ||
              (playbackEngine && !playbackEngine.isIdle()));
  }

  // 只有真的在播放（或队列里马上要播）才有扬声器回声；思考/识别阶段不抬 VAD 门限。
  function isPlaybackEchoActive() {
    return !!(playCount > 0 || currentAudio || audioQueue.length ||
              (playbackEngine && !playbackEngine.isIdle()));
  }

  function cancelContinuousSpeech() {
    clearContNote();
    if (cont.voice) {
      try { cont.voice.cancel(); } catch (e) { /* 忽略 */ }
    }
    if (cont.speaking) {
      cont.speaking = false;
      setContUI();
    }
  }

  function onContinuousInterrupt() {
    // 播报/思考/识别中用户开口：立即打断服务端 run + 本地淡出静音 + 清掉未播队列
    clearContNote();
    clearSttWatchdog();
    sendJson({ type: 'stop' });
    hideApproval();
    stopPlayback();
    finishCharBubble();
    voice.transcribing = false;
    setVoiceUI('idle');
    setConn('听你说…');
    applyListeningPreset();
  }

  function onContinuousState(state, info) {
    if (!cont.enabled) return;
    if (state === 'speaking') {
      clearContNote();
      cont.speaking = true;
      setContUI();
      setConn('听你说…');
      applyListeningPreset();
    } else {
      cont.speaking = false;
      setContUI();
      clearListeningPreset();
      if (presence) presence.enterIdle();
      if (info && info.discarded && info.reason === 'too_short' && (info.peakRms || 0) >= 0.04) {
        // 有明显人声却不足 400ms：明确告诉用户没发出去，而不是静默回到待机
        showContNote('刚才太短了，请再说一次', 1600);
      } else {
        restoreConn();
      }
    }
  }

  function sendContinuousUtterance(wavBytes, meta) {
    if (!cont.enabled) return;
    if (!sendJson({ type: 'voice.start', mime: 'audio/wav' })) {
      voice.transcribing = false;
      addSys('还没连上服务，这段语音没发出去');
      restoreConn();
      return;
    }
    if (!sendVoiceBytes(wavBytes) || !sendJson({ type: 'voice.end', mime: 'audio/wav' })) {
      voice.transcribing = false;
      setVoiceUI('idle');
      addSys('这段语音没发完整，请再说一次');
      restoreConn();
      return;
    }
    voice.transcribing = true;
    setConn('识别中…');
    armSttWatchdog();
    if (window.console && console.debug) {
      console.debug('连续语音提交', meta && meta.reason, meta && meta.durationMs, wavBytes.length);
    }
  }

  function enableContinuous() {
    if (cont.enabled || cont.pending) return;
    if (!ws || ws.readyState !== WebSocket.OPEN) { addSys('还没连上服务，请稍候再试…'); return; }
    if (voice.recording || voice.pending) return;
    wakeIdle();
    unlockAudio();
    const ctx = ensureAudioGraph();
    const createProc = ctx && (ctx.createScriptProcessor || ctx.createJavaScriptNode);
    if (!ctx || !createProc || !window.hpVoice || typeof window.hpVoice.createContinuousVoice !== 'function') {
      addSys('当前浏览器不支持连续语音');
      return;
    }
    cont.pending = true;
    const myToken = ++cont.token;
    setConn('准备麦克风…');
    navigator.mediaDevices.getUserMedia({ audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true } })
      .then(function (stream) {
        if (!cont.pending || cont.token !== myToken) {
          stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} });
          return;
        }
        cont.pending = false;
        cont.stream = stream;
        cont.enabled = true;
        const vcfg = voiceConfig();
        try {
          const src = ctx.createMediaStreamSource(stream);
          const proc = createProc.call(ctx, 2048, 1, 1);
          const sink = ctx.createGain();
          sink.gain.value = 0;                  // 只借道拉取音频处理，不把麦克风回放到扬声器
          const engine = window.hpVoice.createContinuousVoice({
            sampleRate: ctx.sampleRate,
            vad: vcfg.vad || {},
            prerollMs: (typeof vcfg.prerollMs === 'number') ? vcfg.prerollMs : undefined,
            echoTailMs: (typeof vcfg.echoTailMs === 'number') ? vcfg.echoTailMs : undefined,
            isAssistantBusy: isAssistantActive,
            isEchoActive: isPlaybackEchoActive,
            onInterrupt: onContinuousInterrupt,
            onStateChange: onContinuousState,
            onUtterance: sendContinuousUtterance,
          });
          cont.source = src; cont.processor = proc; cont.sink = sink;
          cont.voice = engine; cont.sampleRate = ctx.sampleRate;
          proc.onaudioprocess = function (ev) {
            if (!cont.enabled || !cont.voice) return;
            if (pendingApproval) return;        // 审批等待期间暂停识别，避免误抢答/打断
            let input = null;
            try { input = ev.inputBuffer.getChannelData(0); } catch (e) { return; }
            if (!input || !input.length) return;
            setContLevel(window.hpVoice.frameRms(input));    // 按钮底部实时电平条
            cont.voice.pushFrame(new Float32Array(input));   // 拷贝当前帧（底层 buffer 会复用）
          };
          src.connect(proc);
          proc.connect(sink);
          sink.connect(ctx.destination);
        } catch (err) {
          try { stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) {}
          cont.enabled = false; cont.stream = null;
          setContUI();
          addSys('无法启动连续对话：' + (err && err.message ? err.message : String(err)));
          restoreConn();
          return;
        }
        try {
          if (ctx.state === 'suspended') {
            const p = ctx.resume();
            if (p && p.catch) p.catch(function () {});
          }
        } catch (e) { /* 忽略 */ }
        setContUI();
        if (!cont.hintShown) {
          cont.hintShown = true;
          addSys('连续对话已开启：直接说话会自动发送；她说话时开口即可打断。建议戴耳机，外放可能被回声误打断。');
        }
        restoreConn();
      })
      .catch(function (err) {
        if (cont.token !== myToken) return;
        cont.pending = false;
        cont.enabled = false;
        setContUI();
        addSys('无法使用麦克风：' + (err && err.name ? err.name : String(err)));
        restoreConn();
      });
  }

  function disableContinuous() {
    cont.token += 1;
    cont.pending = false;
    const was = cont.enabled || !!cont.stream || !!cont.processor;
    cont.enabled = false;
    clearContNote();
    if (contBtn) {
      contBtn.style.setProperty('--contLvl', '0');
      cont.lastLvlAt = 0;
    }
    if (cont.voice) {
      try { cont.voice.cancel(); } catch (e) { /* 忽略 */ }
      cont.voice = null;
    }
    if (cont.processor) {
      try { cont.processor.onaudioprocess = null; } catch (e) { /* 忽略 */ }
      try { cont.processor.disconnect(); } catch (e) { /* 忽略 */ }
      cont.processor = null;
    }
    if (cont.source) {
      try { cont.source.disconnect(); } catch (e) { /* 忽略 */ }
      cont.source = null;
    }
    if (cont.sink) {
      try { cont.sink.disconnect(); } catch (e) { /* 忽略 */ }
      cont.sink = null;
    }
    if (cont.stream) {
      try { cont.stream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) {} }); } catch (e) { /* 忽略 */ }
      cont.stream = null;
    }
    cont.speaking = false;
    setContUI();
    clearListeningPreset();
    if (presence && presence.getState() === 'listening') presence.enterIdle();
    armIdle();
    return was;
  }

  function toggleContinuous() {
    if (cont.enabled || cont.pending) {
      disableContinuous();
      restoreConn();
      return;
    }
    enableContinuous();
  }

  /* ---------------- P6.16 语音识别引擎下拉框 ---------------- */
  function updateSttNote() {
    if (!sttNote) return;
    if (!sttState.ready) { sttNote.textContent = ''; return; }
    if (sttState.engine === 'tinyasr') {
      sttNote.textContent = sttState.tinyasr_available ? 'TinyASR 已就绪' : 'TinyASR 未安装，将回退';
    } else if (sttState.engine === 'auto') {
      sttNote.textContent = sttState.tinyasr_available ? '优先 TinyASR' : '用 faster-whisper';
    } else {
      sttNote.textContent = 'faster-whisper small';
    }
  }

  function applySttState(info) {
    const data = (info && typeof info === 'object') ? info : {};
    if (Array.isArray(data.choices)) {
      const choices = data.choices.filter(function (c) { return STT_ENGINES.indexOf(c) >= 0; });
      if (choices.length) sttState.choices = choices;
    }
    if (typeof data.engine === 'string' && sttState.choices.indexOf(data.engine) >= 0) {
      sttState.engine = data.engine;
    }
    if (typeof data.tinyasr_available === 'boolean') sttState.tinyasr_available = data.tinyasr_available;
    sttState.ready = true;
    if (sttSelect) {
      const tinyOpt = sttSelect.querySelector('option[value="tinyasr"]');
      if (tinyOpt) tinyOpt.textContent = sttState.tinyasr_available ? 'TinyASR' : 'TinyASR（未安装）';
      sttSelect.value = sttState.engine;
      sttSelect.disabled = false;
    }
    updateSttNote();
  }

  function rememberSttEngine(engine) {
    savedSttEngine = engine;
    try { localStorage.setItem(STT_ENGINE_KEY, engine); } catch (e) { /* 忽略配额/隐私模式 */ }
  }

  if (sttSelect) sttSelect.addEventListener('change', function () {
    const engine = sttSelect.value;
    if (!ws || ws.readyState !== WebSocket.OPEN) {
      sttSelect.value = sttState.engine;
      return;
    }
    if (sttNote) sttNote.textContent = '切换中…';
    sendJson({ type: 'stt.set', engine: engine });
  });

  /* ---------------- 收到服务器消息 ---------------- */
  function onServerMessage(msg) {
    if (!msg || typeof msg !== 'object') return;
    seqTracker.observe(msg);          // run 消息逐条 +1；回放帧按 _seq 对齐；非 run 消息不计数（含 pong）
    switch (msg.type) {
      case 'pong':
        break;                        // P4.7：心跳回包（sock.onmessage 已先 heartbeat.onSeen()）
      case 'stt.state':
        applySttState(msg);
        rememberSttEngine(sttState.engine);
        break;
      case 'stt.error':
        if (sttSelect) sttSelect.value = sttState.engine;
        updateSttNote();
        addSys('语音识别引擎切换失败：' + (msg.message || '未知错误'));
        break;
      case 'hello.ok':
        if (window.rig && msg.catalog) rig.setCatalog(msg.catalog);
        if (msg.session_id) {
          savedSessionId = msg.session_id;
          try { localStorage.setItem(SESSION_KEY, savedSessionId); } catch (e) { /* 忽略配额/隐私模式 */ }
        }
        if (msg.stt) {
          applySttState(msg.stt);
          if (savedSttEngine && savedSttEngine !== sttState.engine) rememberSttEngine(sttState.engine);
        }
        if (pendingResume) {
          pendingResume = false;
          sendJson(window.hpReconnect.resumeMessage(curRunId, seqTracker.get()));
          setConn('正在续传上一轮回复…');
        } else {
          restoreConn();
          armIdle();
        }
        break;
      case 'resume.ok':
        pendingResume = false;
        curState = msg.state || 'idle';
        wakeIdle();
        if (presence) {
          if (msg.state === 'thinking') presence.enterThinking();
          else if (msg.state === 'speaking') presence.enterSpeaking();
          else presence.enterIdle();
        }
        if (msg.state === 'idle') {
          runActive = false;
          setBusy(false);
          restoreConn();
          armIdle();
        } else {
          runActive = true;
          setBusy(true);
          setConn(msg.state === 'thinking' ? '思考中…' : speakingConnLabel());
        }
        if (pendingPlaybackDone && isPlaybackIdle()) {
          const ridDone = pendingPlaybackDone;
          pendingPlaybackDone = null;
          sendJson({ type: 'playback.done', run_id: ridDone });
        }
        if (msg.state === 'idle') {
          assistantDone = true;
          if (pendingLocalDrain && isPlaybackIdle()) flushPlaybackDone();
        }
        break;
      case 'resume.miss':
        pendingResume = false;
        pendingPlaybackDone = null;
        wakeIdle();
        runActive = false;
        curState = 'idle';
        curRunId = null;
        hideApproval();
        setBusy(false);
        stopPlayback(false);
        finishCharBubble();
        seqTracker.reset();
        applyRig({ emote: 'neutral' });
        if (presence) presence.reset('neutral');
        addSys('连接已恢复，但上一轮回复中断了');
        restoreConn();
        armIdle();
        break;
      case 'status':
        curState = msg.state || 'idle';
        if (msg.state !== 'idle') wakeIdle();
        if (msg.run_id) curRunId = msg.run_id;
        else if (msg.state === 'thinking') curRunId = null;
        if (msg.state === 'idle') {
          runActive = false;
          if (pendingApproval) hideApproval();
          if (presence) presence.enterIdle();
        } else {
          runActive = true;
          if (msg.state === 'thinking' && presence) presence.enterThinking();
        }
        setBusy(msg.state !== 'idle');
        if (msg.state === 'thinking') {
          assistantDone = false;
          pendingLocalDrain = false;
        }
        if (cont.enabled && cont.speaking) {
          setConn('听你说…');
          applyListeningPreset();
        } else if (msg.state === 'thinking') setConn('思考中…');
        else if (msg.state === 'speaking') setConn(speakingConnLabel());
        else { restoreConn(); armIdle(); }
        break;
      case 'rig':
        if (msg.cmd) applyRig(msg.cmd);
        break;
      case 'assistant.delta':
        if (!curCharBubble) {
          const r = addBubble('char', '');
          curCharRow = r.row;
          curCharBubble = r.bubble;
        }
        curCharBubble.textContent += (msg.delta || '');
        scrollBottom();
        break;
      case 'assistant.done':
        if (!curCharBubble && msg.text) {
          const r2 = addBubble('char', msg.text);
          curCharRow = r2.row;
          curCharBubble = r2.bubble;
        } else if (curCharBubble && typeof msg.text === 'string' && msg.text) {
          curCharBubble.textContent = msg.text;
        }
        scrollBottom();
        finishCharBubble();
        assistantDone = true;
        if (pendingLocalDrain && isPlaybackIdle()) flushPlaybackDone();
        break;
      case 'tool':
        showTool(msg);
        break;
      case 'approval':
        if (msg.phase === 'request') {
          wakeIdle();
          applyRig({ emote: 'neutral' });
          showApproval(msg);
          setConn('等待你确认…');
        } else if (msg.phase === 'resolved') {
          hideApproval();
          if (APPROVAL_DONE_TEXT[msg.choice]) addSys(APPROVAL_DONE_TEXT[msg.choice]);
          restoreConn();
        } else if (msg.phase === 'closed') {
          hideApproval();
          restoreConn();
        } else if (msg.phase === 'error') {
          if (pendingApproval && msg.request_id && msg.request_id !== pendingApproval.request_id) break;
          approvalErr.textContent = msg.message || '审批提交失败';
          approvalErr.hidden = false;
          enableApprovalBtns();
          restoreConn();
        }
        break;
      case 'run.error':
        clearSttWatchdog();
        addSys('出错了：' + (msg.message || '未知错误'));
        if (voice.transcribing) { voice.transcribing = false; setVoiceUI('idle'); }
        restoreConn();
        break;
      case 'transcript':
        clearSttWatchdog();
        voice.transcribing = false;
        setVoiceUI('idle');
        if (msg.text) {
          finishCharBubble();
          addBubble('user', msg.text);
          saveHistory('user', msg.text);
          seqTracker.reset();
          curRunId = null;
          assistantDone = false;
          pendingLocalDrain = false;
          runActive = true;           // 服务端随后自动 submit_chat（buffer 从 status thinking 重新编号）
        } else {
          restoreConn();              // 空转写：不留在「识别中…」，随后 run.error 会给出提示
        }
        break;
      case 'tts.segment':
        onTtsSegment(msg);
        break;
      default:
        break;
    }
  }

  /* ---------------- WebSocket（P2.4 自动重连 + 续传） ---------------- */
  function fmtDelay(ms) {
    return (ms < 1000 ? (ms / 1000).toFixed(1) : String(ms / 1000)) + ' 秒';
  }

  function onSocketClosed() {
    wakeIdle();
    // 无参签名兼容旧调用；心跳判死时通过 arguments[0] 传 { immediate, reason } 走即时重连
    const opts = arguments[0] || {};
    heartbeat.stop();
    sendBtn.disabled = true;
    voiceBtn.disabled = true;
    if (contBtn) contBtn.disabled = true;
    if (sttSelect) sttSelect.disabled = true;
    clearSttWatchdog();
    abortVoice();
    disableContinuous();                          // 断线释放麦克风，重连后不自动重开
    if (runActive || busy) pendingResume = true;   // 重连后要 resume 续传；本地播放队列保留继续播
    if (reconnectTimer) clearTimeout(reconnectTimer);
    if (opts.immediate) {
      setConn(opts.reason || '连接已断开，正在重连…');
      reconnectTimer = setTimeout(function () { reconnectTimer = null; connect(); }, 0);
      return;
    }
    const delay = backoff.next();
    setConn('连接已断开，' + fmtDelay(delay) + '后重连…');
    reconnectTimer = setTimeout(function () { reconnectTimer = null; connect(); }, delay);
  }

  function detachSocket(sock) {
    if (!sock) return;
    sock.onopen = function () {};
    sock.onmessage = function () {};
    sock.onclose = function () {};
    sock.onerror = function () {};
    try { sock.close(); } catch (e) { /* 忽略 */ }
  }

  function onHeartbeatDead(reason) {
    if (!ws) return;
    const old = ws;
    ws = null;                                    // 先摘掉：旧 socket 迟到的 onclose/message 全部失效
    heartbeat.stop();
    detachSocket(old);
    onSocketClosed({ immediate: true, reason: '连接无响应，正在重连…' });
  }

  function connect() {
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    const cid = wsClientId();
    const wsUrl = proto + '://' + location.host + '/ws' + (cid ? '?client_id=' + encodeURIComponent(cid) : '');
    const sock = new WebSocket(wsUrl);
    ws = sock;
    sock.onopen = function () {
      if (ws !== sock) return;
      backoff.reset();                          // 连上就重置：下次断线重新从 0.5s 起
      sendBtn.disabled = false;
      voiceBtn.disabled = false;
      if (contBtn) contBtn.disabled = false;
      const hello = { type: 'hello' };
      if (savedSessionId) hello.session_id = savedSessionId;
      if (savedSttEngine) hello.stt_engine = savedSttEngine;
      sendJson(hello);
      heartbeat.start();                        // P4.7：建连即启动常驻心跳（立即 ping 一次 + 定时探活）
    };
    sock.onmessage = function (ev) {
      if (ws !== sock) return;
      heartbeat.onSeen();                       // 任意服务端消息（含 pong）都证明连接存活
      let msg = null;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      onServerMessage(msg);
    };
    sock.onclose = function () {
      if (ws !== sock) return;
      ws = null;
      heartbeat.stop();
      onSocketClosed();
    };
    sock.onerror = function () {
      if (ws !== sock) return;
      setConn('连接出错，正在重连…');
    };
  }

  function sendJson(obj) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    try {
      ws.send(JSON.stringify(obj));
      return true;
    } catch (e) {
      return false;
    }
  }

  /* ---------------- 用户操作 ---------------- */
  function submitChat() {
    const text = (input.value || '').trim();
    if (!text) return;
    unlockAudio();                // 首次用户手势里解锁 AudioContext（自动播放策略）
    cancelContinuousSpeech();     // 正在收录的连续语音作废（已提交的转写由服务端新消息作废）
    clearSttWatchdog();
    if (voice.transcribing) { voice.transcribing = false; setVoiceUI('idle'); }
    if (!sendJson({ type: 'chat', text: text })) {
      addSys('还没连上服务，请稍候再试…');
      return;
    }
    stopPlayback();               // 打断上一轮还没播完的语音
    hideApproval();               // 新消息：旧审批条作废（服务端同步清空 _approval）
    finishCharBubble();           // 上一条未完成的角色气泡归档
    seqTracker.reset();           // 新 run 的计数从 0 起（服务端新 buffer 的 seq 也从 1 起）
    curRunId = null;
    pendingResume = false;
    runActive = true;
    wakeIdle();
    if (presence) presence.enterThinking();
    addBubble('user', text);
    saveHistory('user', text);
    input.value = '';
    input.focus();
  }

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    submitChat();
  });

  stopBtn.addEventListener('click', function () {
    unlockAudio();
    sendJson({ type: 'stop' });
    hideApproval();
    wakeIdle();
    stopPlayback();               // 立即静音 + 清队列 + 收 talk 帧
    applyRig({ emote: 'neutral' });
    if (presence) presence.reset('neutral');
    armIdle();
    finishCharBubble();
    cancelContinuousSpeech();     // 连续模式下丢弃当前半句，麦克风保持监听
    clearSttWatchdog();
    if (voice.transcribing) { voice.transcribing = false; setVoiceUI('idle'); }
    if (cont.enabled) restoreConn();
  });

  /* 连续对话开关（P4.2）：点击开启/关闭免按住监听 */
  if (contBtn) contBtn.addEventListener('click', function () {
    unlockAudio();
    toggleContinuous();
  });

  /* 按住说话：pointerdown 开始录，pointerup/cancel 松手发送 */
  voiceBtn.addEventListener('pointerdown', function (e) {
    e.preventDefault();
    try { voiceBtn.setPointerCapture(e.pointerId); } catch (err) { /* 忽略 */ }
    beginVoice();
  });
  voiceBtn.addEventListener('pointerup', function (e) { e.preventDefault(); endVoice(); });
  voiceBtn.addEventListener('pointercancel', function () { endVoice(); });
  voiceBtn.addEventListener('lostpointercapture', function () { if (voice.recording || voice.pending) endVoice(); });
  voiceBtn.addEventListener('contextmenu', function (e) { e.preventDefault(); });

  /* ---------------- P3.2 置顶小窗（Electron preload 暴露 window.hermesDesktop） ---------------- */
  if (window.hermesDesktop) document.documentElement.classList.add('is-electron');
  const winMinBtn = $('winMin');
  const winCloseBtn = $('winClose');
  if (winMinBtn) winMinBtn.addEventListener('click', function () {
    if (window.hermesDesktop) window.hermesDesktop.minimize();
  });
  if (winCloseBtn) winCloseBtn.addEventListener('click', function () {
    if (window.hermesDesktop) window.hermesDesktop.close();
  });

  /* ---------------- P4.7 页面唤醒/网络恢复探活 ---------------- */
  function checkSocketAlive() {
    if (ws) {
      if (ws.readyState === WebSocket.OPEN) heartbeat.probe();   // 立即 ping，5s 无回包即判死重连
      return;                                                    // CONNECTING/CLOSING 交给现有生命周期处理
    }
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null; }
    backoff.reset();                                             // 网络/页面已恢复：不再等长退避
    connect();
  }
  window.addEventListener('online', checkSocketAlive);
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) checkSocketAlive();
  });
  window.addEventListener('pageshow', function (ev) {
    if (ev && ev.persisted) checkSocketAlive();
  });

  /* ---------------- 启动 ---------------- */
  loadHistory();
  try { savedSessionId = localStorage.getItem(SESSION_KEY) || ''; } catch (e) { savedSessionId = ''; }
  try { savedSttEngine = localStorage.getItem(STT_ENGINE_KEY) || ''; } catch (e) { savedSttEngine = ''; }
  if (sttSelect) sttSelect.disabled = true;
  sendBtn.disabled = true;
  voiceBtn.disabled = true;
  if (contBtn) contBtn.disabled = true;
  stopBtn.disabled = true;
  connect();
})();
