/* P2.4 WS 重连退避 + 断点续传序号追踪（纯逻辑，无 DOM / WebSocket 依赖）
 * 浏览器里由 app.js 使用：
 *  - createBackoff()：断线后重连间隔 0.5s → 1s → 2s → 5s → 5s（封顶）；连上后 reset()；
 *  - createSeqTracker()：统计本 run 已处理的服务器消息序号（= 服务端 RunBuffer 的 seq）。
 *    服务端普通消息不带序号逐条 +1；resume 回放的帧带 `_seq`（1 基）→ 对齐到该值后继续 +1；
 *    非 run 消息（hello.ok / transcript / resume.ok / resume.miss）不计数。
 *  - resumeMessage(runId, lastSeq)：构造 {type:'resume', run_id, last_seq}。
 * Node 单测见 app/tests/test_reconnect.js。
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.hpReconnect = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  var DELAYS = [500, 1000, 2000, 5000];
  var NON_RUN_TYPES = { 'hello.ok': 1, 'transcript': 1, 'resume.ok': 1, 'resume.miss': 1 };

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

  return {
    DELAYS: DELAYS,
    createBackoff: createBackoff,
    createSeqTracker: createSeqTracker,
    isRunMessage: isRunMessage,
    resumeMessage: resumeMessage
  };
});
