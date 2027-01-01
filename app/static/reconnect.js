/* P2.4 WS 重连退避 + 断点续传序号追踪（纯逻辑，无 DOM / WebSocket 依赖）
 * 浏览器里由 app.js 使用：
 *  - createBackoff()：断线后重连间隔 0.5s → 1s → 2s → 5s → 5s（封顶）；连上后 reset()；
 *  - createSeqTracker()：统计本 run 已处理的服务器消息序号（= 服务端 RunBuffer 的 seq）。
 *    服务端普通消息不带序号逐条 +1；resume 回放的帧带 `_seq`（1 基）→ 对齐到该值后继续 +1；
 *    非 run 消息（hello.ok / transcript / resume.ok / resume.miss）不计数。
 *  - resumeMessage(runId, lastSeq)：构造 {type:'resume', run_id, last_seq}。
 *  - P4.7 createHeartbeat()：WebSocket 常驻心跳（默认每 15s 发 ping，5s 无任何服务端消息/pong 判死），
 *    由 app.js 在建连后启动；收到任意服务端消息 onSeen() 清除超时；probe() 立即探活；
 *    判死回调 onDead(reason) 触发强制断开 + 即时重连（不走退避等待）。
 * Node 单测见 app/tests/test_reconnect.js。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.hpReconnect = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  var DELAYS = [500, 1000, 2000, 5000];
  var NON_RUN_TYPES = { 'hello.ok': 1, 'transcript': 1, 'resume.ok': 1, 'resume.miss': 1, 'pong': 1 };
  var HEARTBEAT_DEFAULTS = { intervalMs: 15000, timeoutMs: 5000 };

  function createBackoff(opts) {
    opts = opts || {};
    var delays = (Array.isArray(opts.delays) && opts.delays.length) ? opts.delays.slice() : DELAYS.slice();
    var attempt = 0;
    function next() {
      var d = delays[Math.min(attempt, delays.length - 1)];
      attempt += 1;
      return d;
    }
    function reset() { attempt = 0; }
    function attempts() { return attempt; }
    return { next: next, reset: reset, attempts: attempts, delays: delays };
  }

  function isRunMessage(msg) {
    return !!msg && typeof msg === 'object' && !NON_RUN_TYPES[msg.type];
  }

  function createSeqTracker() {
    var value = 0;
    function reset() { value = 0; }
    function observe(msg) {
      if (!isRunMessage(msg)) return value;
      if (typeof msg._seq === 'number' && isFinite(msg._seq)) value = msg._seq;
      else value += 1;
      return value;
    }
    function get() { return value; }
    return { reset: reset, observe: observe, get: get };
  }

  function resumeMessage(runId, lastSeq) {
    var ls = (typeof lastSeq === 'number' && isFinite(lastSeq) && lastSeq >= 0) ? Math.floor(lastSeq) : 0;
    return { type: 'resume', run_id: (typeof runId === 'string' && runId) ? runId : null, last_seq: ls };
  }

  function _positiveNum(v, fallback) {
    return (typeof v === 'number' && isFinite(v) && v > 0) ? v : fallback;
  }

  function createHeartbeat(opts) {
    opts = opts || {};
    var intervalMs = _positiveNum(opts.intervalMs, HEARTBEAT_DEFAULTS.intervalMs);
    var timeoutMs = _positiveNum(opts.timeoutMs, HEARTBEAT_DEFAULTS.timeoutMs);
    var now = (typeof opts.now === 'function') ? opts.now : function () { return Date.now(); };
    var setIntervalFn = (typeof opts.setInterval === 'function') ? opts.setInterval : setInterval;
    var clearIntervalFn = (typeof opts.clearInterval === 'function') ? opts.clearInterval : clearInterval;
    var setTimeoutFn = (typeof opts.setTimeout === 'function') ? opts.setTimeout : setTimeout;
    var clearTimeoutFn = (typeof opts.clearTimeout === 'function') ? opts.clearTimeout : clearTimeout;
    var sendPing = (typeof opts.sendPing === 'function') ? opts.sendPing : function () { return true; };
    var onDead = (typeof opts.onDead === 'function') ? opts.onDead : function () {};

    var running = false;
    var dead = false;
    var pingSeq = 0;
    var seenToken = 0;
    var intervalId = null;
    var timeoutId = null;

    function clearPongTimer() {
      if (timeoutId !== null) {
        clearTimeoutFn(timeoutId);
        timeoutId = null;
      }
    }

    function clearAllTimers() {
      if (intervalId !== null) {
        clearIntervalFn(intervalId);
        intervalId = null;
      }
      clearPongTimer();
    }

    function markDead(reason) {
      if (!running || dead) return;
      dead = true;
      running = false;
      clearAllTimers();
      try { onDead(reason); } catch (e) { /* 忽略回调异常，避免打断清理 */ }
    }

    function pingNow() {
      if (!running || dead) return false;
      clearPongTimer();
      pingSeq += 1;
      var id = pingSeq;
      var token = seenToken;
      var ok = true;
      try { ok = sendPing(id, now()); } catch (e) { ok = false; }
      if (ok === false) {
        markDead('send_failed');
        return false;
      }
      timeoutId = setTimeoutFn(function () {
        timeoutId = null;
        if (running && !dead && seenToken === token) markDead('pong_timeout');
      }, timeoutMs);
      return true;
    }

    function start() {
      if (running) return;
      running = true;
      dead = false;
      seenToken = 0;
      pingSeq = 0;
      intervalId = setIntervalFn(function () { pingNow(); }, intervalMs);
      pingNow();
    }

    function stop() {
      running = false;
      dead = false;
      clearAllTimers();
    }

    function onSeen() {
      if (!running || dead) return;
      seenToken += 1;
      clearPongTimer();
    }

    function probe() {
      return pingNow();
    }

    return {
      start: start,
      stop: stop,
      onSeen: onSeen,
      probe: probe,
      isRunning: function () { return running; },
      isDead: function () { return dead; },
      intervalMs: intervalMs,
      timeoutMs: timeoutMs
    };
  }

  return {
    DELAYS: DELAYS,
    HEARTBEAT_DEFAULTS: HEARTBEAT_DEFAULTS,
    createBackoff: createBackoff,
    createSeqTracker: createSeqTracker,
    isRunMessage: isRunMessage,
    resumeMessage: resumeMessage,
    createHeartbeat: createHeartbeat
  };
});
