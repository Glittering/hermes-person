/* 闲时自处小活动调度器（app/static/idle.js；P6.12）
 * 纯逻辑、无 DOM：角色闲下来（无人互动、非倾听/思考/说话/审批）一阵后，偶尔自己找点事做，
 * 每次 2.6–3.2s 后结束回 neutral；任何互动立即 wake 取消，绝不抢正在进行的对话。
 * 节奏：首次等 9–14s（刚打开/刚聊完先安静陪着），之后间隔 16–32s，相邻两次不重复，避免刷存在感。
 * 活动：think（想事情）/ doze（打盹）/ stretch（伸个懒腰）。动作与表情映射由 app.js 负责。
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.hpIdle = api;
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this), function () {
  'use strict';

  var GRACE_MIN_MS = 9000;
  var GRACE_JITTER_MS = 5000;
  var GAP_MIN_MS = 16000;
  var GAP_MAX_MS = 32000;
  var RETRY_MS = 4000;
  var ACTIVITIES = [
    { id: 'think', holdMs: 3000 },
    { id: 'doze', holdMs: 3200 },
    { id: 'stretch', holdMs: 2600 }
  ];

  function createIdle(opts) {
    var o = opts || {};
    var onStart = (typeof o.onStart === 'function') ? o.onStart : function () {};
    var onEnd = (typeof o.onEnd === 'function') ? o.onEnd : function () {};
    var setTimer = (typeof o.setTimer === 'function') ? o.setTimer : function (fn, ms) { return setTimeout(fn, ms); };
    var clearTimer = (typeof o.clearTimer === 'function') ? o.clearTimer : function (id) { clearTimeout(id); };
    var random = (typeof o.random === 'function') ? o.random : Math.random;
    var canRun = (typeof o.canRun === 'function') ? o.canRun : function () { return true; };
    var acts = (Array.isArray(o.activities) && o.activities.length) ? o.activities : ACTIVITIES;
    var graceMin = Number.isFinite(Number(o.graceMinMs)) ? Number(o.graceMinMs) : GRACE_MIN_MS;
    var graceJitter = Number.isFinite(Number(o.graceJitterMs)) ? Number(o.graceJitterMs) : GRACE_JITTER_MS;
    var gapMin = Number.isFinite(Number(o.gapMinMs)) ? Number(o.gapMinMs) : GAP_MIN_MS;
    var gapMax = Number.isFinite(Number(o.gapMaxMs)) ? Number(o.gapMaxMs) : GAP_MAX_MS;
    var retryMs = Number.isFinite(Number(o.retryMs)) ? Number(o.retryMs) : RETRY_MS;

    var armed = false;
    var active = null;
    var lastId = null;
    var nextTimer = null;
    var endTimer = null;

    function rand() {
      var r = Number(random());
      if (!isFinite(r) || r < 0) return 0;
      return r >= 1 ? 0.999999 : r;
    }

    function clearNext() {
      if (nextTimer !== null) { clearTimer(nextTimer); nextTimer = null; }
    }

    function clearEnd() {
      if (endTimer !== null) { clearTimer(endTimer); endTimer = null; }
    }

    function delayIn(min, max) {
      var lo = Math.max(0, min);
      var hi = Math.max(lo, max);
      return Math.floor(lo + rand() * (hi - lo + 1));
    }

    function scheduleNext(delay) {
      clearNext();
      if (!armed || active) return;
      nextTimer = setTimer(function () {
        nextTimer = null;
        if (!armed || active) return;
        if (!canRun()) {
          scheduleNext(retryMs);
          return;
        }
        startActivity();
      }, delay);
    }

    function startActivity() {
      var pool = acts.filter(function (a) { return a.id !== lastId; });
      if (!pool.length) pool = acts;
      var idx = Math.min(pool.length - 1, Math.floor(rand() * pool.length));
      if (idx < 0) idx = 0;
      var act = pool[idx];
      lastId = act.id;
      active = act;
      onStart(act);
      endTimer = setTimer(function () {
        endTimer = null;
        if (active !== act) return;
        active = null;
        onEnd(act);
        if (armed) scheduleNext(delayIn(gapMin, gapMax));
      }, Math.max(0, Number(act.holdMs) || 0));
    }

    function arm() {
      if (active || armed) return false;
      armed = true;
      scheduleNext(delayIn(graceMin, graceMin + graceJitter));
      return true;
    }

    function wake() {
      clearNext();
      clearEnd();
      var was = active;
      active = null;
      armed = false;
      return was ? was.id : null;
    }

    return {
      arm: arm,
      wake: wake,
      isArmed: function () { return armed; },
      getActive: function () { return active ? active.id : null; }
    };
  }

  return {
    GRACE_MIN_MS: GRACE_MIN_MS,
    GRACE_JITTER_MS: GRACE_JITTER_MS,
    GAP_MIN_MS: GAP_MIN_MS,
    GAP_MAX_MS: GAP_MAX_MS,
    ACTIVITIES: ACTIVITIES,
    createIdle: createIdle
  };
});
