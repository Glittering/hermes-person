/* 音量→口型驱动器（P2.3 纯逻辑，无 DOM / WebAudio 依赖）
 * 浏览器里由 app.js 在 requestAnimationFrame 里每帧喂 (rms, now)；
 * Node 单测（app/tests/test_mouth_driver.js）用假时间戳直接喂 RMS 序列。
 *
 * 规则（docs/开发计划.md §4 P2.3）：
 *  - 平滑：level += alpha * (rms - level)（alpha = 0.35）
 *  - 迟滞：闭→开需 level > ON(0.06)；开→闭需 level < OFF(0.03)；中间带保持原状态
 *  - 防抖：每帧最多切一次；切后 COOLDOWN_MS(80ms) 冷却内不切换
 * 返回 step(rms, now) → { level, talking, changed, frame }
 */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.mouthDriver = factory();
})(typeof self !== 'undefined' ? self : this, function () {
  'use strict';
  var ALPHA = 0.35, ON = 0.06, OFF = 0.03, COOLDOWN_MS = 80;

  function create(opts) {
    opts = opts || {};
    var alpha = (typeof opts.alpha === 'number') ? opts.alpha : ALPHA;
    var onTh = (typeof opts.on === 'number') ? opts.on : ON;
    var offTh = (typeof opts.off === 'number') ? opts.off : OFF;
    var cooldown = (typeof opts.cooldownMs === 'number') ? opts.cooldownMs : COOLDOWN_MS;
    var level = 0, talking = false, lastSwitch = -Infinity, frames = 0;

    function step(rms, now) {
      frames += 1;
      rms = Number(rms);
      if (!isFinite(rms)) rms = 0;
      rms = Math.max(0, Math.min(1, rms));
      level += alpha * (rms - level);
      var changed = false;
      if (now - lastSwitch >= cooldown) {
        if (!talking && level > onTh) { talking = true; changed = true; lastSwitch = now; }
        else if (talking && level < offTh) { talking = false; changed = true; lastSwitch = now; }
      }
      return { level: level, talking: talking, changed: changed, frame: frames };
    }
    function reset() { level = 0; talking = false; lastSwitch = -Infinity; frames = 0; }
    function state() { return { level: level, talking: talking }; }
    return { step: step, reset: reset, state: state };
  }
  return { create: create, ALPHA: ALPHA, ON: ON, OFF: OFF, COOLDOWN_MS: COOLDOWN_MS };
});
