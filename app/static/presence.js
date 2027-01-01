/* 对话在场节奏控制器（app/static/presence.js；P6.11）
 * 把「面对面聊天」的表情基线/等待/余温落成与 DOM 无关的状态机，供 app.js 接进对话生命周期：
 *   - 初识/待机/说完回落基线：neutral（温和平静，闭嘴轻微笑；不再默认露齿笑 smile）；
 *   - 思考等待：enterThinking() 先保持思考脸，waitMs（2600ms）后仍无回复音频开播则回 neutral，
 *     不让角色顶着一张思考脸干等十几秒；音频真正开播时 enterSpeaking() 取消等待回落；
 *   - 做完自己的闲时小活动：enterIdleActivity() 进入 idleActivity（不排任何回落）；活动结束 apply neutral 后 enterIdle() 回 idle；
 *   - 说完话：enterIdle() 按当前情绪保留短暂余温（900–2000ms）后回 neutral；
 *     余温期间开始新话题/倾听/说话会取消旧定时器，旧表情绝不回写覆盖新状态；
 *   - 情绪属于当前话语，不跨轮/跨话题延续（服务端不再做跨轮 mood 染色）。
 * 浏览器由 app.js 创建并驱动；Node 单测（test_presence.js）直接 require。
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.hpPresence = api;
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this), function () {
  'use strict';

  var DEFAULT_EMOTE = 'neutral';
  var WAIT_RELAX_MS = 2600;
  var FALLBACK_SETTLE_MS = 1600;
  var SETTLE_MS = {
    neutral: 0,
    thinking: 900,
    smile: 1400,
    surprised: 1500,
    speechless: 1500,
    sleepy: 1600,
    happy: 1800,
    shy: 1800,
    sad: 2000,
    angry: 2000,
  };

  function settleDelay(emote) {
    if (!emote) return 0;
    if (Object.prototype.hasOwnProperty.call(SETTLE_MS, emote)) return SETTLE_MS[emote];
    return FALLBACK_SETTLE_MS;
  }

  function createPresence(opts) {
    var o = opts || {};
    var apply = (typeof o.apply === 'function') ? o.apply : function () {};
    var setTimer = (typeof o.setTimer === 'function') ? o.setTimer : function (fn, ms) { return setTimeout(fn, ms); };
    var clearTimer = (typeof o.clearTimer === 'function') ? o.clearTimer : function (id) { clearTimeout(id); };
    var waitMs = Number.isFinite(Number(o.waitMs)) ? Number(o.waitMs) : WAIT_RELAX_MS;
    var state = 'idle';
    var emote = (typeof o.initialEmote === 'string' && o.initialEmote) ? o.initialEmote : DEFAULT_EMOTE;
    var waitTimer = null;
    var settleTimer = null;

    function cancelWait() {
      if (waitTimer !== null) { clearTimer(waitTimer); waitTimer = null; }
    }

    function cancelSettle() {
      if (settleTimer !== null) { clearTimer(settleTimer); settleTimer = null; }
    }

    function scheduleSettle() {
      cancelSettle();
      var delay = settleDelay(emote);
      if (!(delay > 0)) return;
      var target = emote;
      settleTimer = setTimer(function () {
        settleTimer = null;
        if (state !== 'idle' || emote !== target) return;
        emote = DEFAULT_EMOTE;
        apply({ emote: DEFAULT_EMOTE });
      }, delay);
    }

    function enterThinking() {
      cancelSettle();
      cancelWait();
      state = 'thinking';
      waitTimer = setTimer(function () {
        waitTimer = null;
        if (state !== 'thinking' || emote !== 'thinking') return;
        emote = DEFAULT_EMOTE;
        apply({ emote: DEFAULT_EMOTE });
      }, waitMs);
    }

    function enterSpeaking() {
      cancelWait();
      cancelSettle();
      state = 'speaking';
    }

    function enterListening() {
      cancelWait();
      cancelSettle();
      state = 'listening';
    }

    function enterIdle() {
      cancelWait();
      cancelSettle();
      state = 'idle';
      scheduleSettle();
    }

    // P6.12：闲时自处小活动（自己找事做）期间不排余温/等待回落；任意交互状态可直接覆盖
    function enterIdleActivity() {
      cancelWait();
      cancelSettle();
      state = 'idleActivity';
    }

    function noteEmote(next) {
      if (typeof next !== 'string' || !next) return;
      emote = next;
      if (state === 'idle') {
        cancelSettle();
        scheduleSettle();
      } else if (state === 'speaking' || state === 'listening') {
        cancelWait();
      }
      // thinking 阶段保留等待定时器；回调只在当前仍是 thinking 表情时回落中性，approval 等主动改 neutral 后自然失效
    }

    function reset(next) {
      cancelWait();
      cancelSettle();
      state = 'idle';
      emote = (typeof next === 'string' && next) ? next : DEFAULT_EMOTE;
    }

    return {
      enterThinking: enterThinking,
      enterSpeaking: enterSpeaking,
      enterListening: enterListening,
      enterIdle: enterIdle,
      enterIdleActivity: enterIdleActivity,
      noteEmote: noteEmote,
      reset: reset,
      getState: function () { return state; },
      getEmote: function () { return emote; },
    };
  }

  return {
    DEFAULT_EMOTE: DEFAULT_EMOTE,
    WAIT_RELAX_MS: WAIT_RELAX_MS,
    SETTLE_MS: SETTLE_MS,
    settleDelay: settleDelay,
    createPresence: createPresence,
  };
});
