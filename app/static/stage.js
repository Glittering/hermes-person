/* 具身导演舞台时钟（app/static/stage.js；P6.2）
 * 服务端给每段 TTS 附带段内锚点 cues：[{kind:'emote|act|fx|tilt|micro', value, offset}]，
 * offset 是干净正文的字符下标。本模块把字符偏移按“有效字比例”映射到该段音频时长（先子句级估时，
 * 后续可替换为 WordBoundary 词时间戳），再用定时器在对应时刻调用 rig.apply。
 *   - effectiveLen(text)：忽略空白/标点后的有效字数；
 *   - cueDelayMs(text, offset, durationMs)：offset 对应的段内毫秒（0..durationMs）；
 *   - planSegmentCues(seg, durationMs)：映射为 [{atMs, cmd}] 并按时间稳定排序；
 *   - createRunner(apply, opts)：start(seg, durationMs) / cancel()；重开/停止取消未触发定时器。
 * 浏览器由 app.js 在 onPlayStart/onPlayEnd/stopPlayback 接 rig；Node 单测直接 require。
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.hpStage = api;
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this), function () {
  'use strict';

  var PUNCT_RE = /[\s，。！？、；：,.!?;:…~～"'“”‘’「」『』（）()【】\[\]《》〈〉—\-]/;
  var CUE_KINDS = { emote: 1, act: 1, fx: 1, tilt: 1, micro: 1 };

  function effectiveLen(text) {
    var s = String(text == null ? '' : text);
    var n = 0;
    for (var i = 0; i < s.length; i++) {
      if (!PUNCT_RE.test(s.charAt(i))) n += 1;
    }
    return n;
  }

  function cueDelayMs(text, offset, durationMs) {
    var dur = Number(durationMs);
    if (!isFinite(dur) || dur <= 0) return 0;
    var s = String(text == null ? '' : text);
    var total = effectiveLen(s);
    if (total <= 0) return 0;
    var off = Number(offset);
    if (!isFinite(off) || off <= 0) return 0;
    var pos = Math.min(s.length, Math.floor(off));
    var before = effectiveLen(s.slice(0, pos));
    var frac = Math.max(0, Math.min(1, before / total));
    return Math.round(frac * dur);
  }

  function cueToCmd(cue) {
    if (!cue || typeof cue !== 'object') return null;
    var kind = cue.kind;
    if (typeof kind !== 'string' || !CUE_KINDS[kind]) return null;
    var value = cue.value;
    if (value === undefined || value === null || value === '') return null;
    var cmd = {};
    cmd[kind] = value;
    return cmd;
  }

  function planSegmentCues(seg, durationMs) {
    if (!seg || !Array.isArray(seg.cues)) return [];
    var text = String(seg.text == null ? '' : seg.text);
    var items = [];
    for (var i = 0; i < seg.cues.length; i++) {
      var cue = seg.cues[i];
      var cmd = cueToCmd(cue);
      if (!cmd) continue;
      items.push({ atMs: cueDelayMs(text, cue.offset, durationMs), cmd: cmd, seq: i });
    }
    items.sort(function (a, b) { return a.atMs - b.atMs || a.seq - b.seq; });
    return items.map(function (it) { return { atMs: it.atMs, cmd: it.cmd }; });
  }

  function createRunner(apply, opts) {
    var o = opts || {};
    var doApply = (typeof apply === 'function') ? apply : function () {};
    var setTimer = (typeof o.setTimer === 'function') ? o.setTimer : function (fn, ms) { return setTimeout(fn, ms); };
    var clearTimer = (typeof o.clearTimer === 'function') ? o.clearTimer : function (id) { clearTimeout(id); };
    var gen = 0;
    var timers = [];

    function cancel() {
      gen += 1;
      for (var i = 0; i < timers.length; i++) {
        try { clearTimer(timers[i]); } catch (e) { /* ignore */ }
      }
      timers = [];
    }

    function start(seg, durationMs) {
      cancel();
      var myGen = gen;
      var items = planSegmentCues(seg, durationMs);
      for (var i = 0; i < items.length; i++) {
        (function (item) {
          if (item.atMs <= 0) {
            try { doApply(item.cmd); } catch (e) { /* ignore */ }
            return;
          }
          var id = setTimer(function () {
            if (myGen !== gen) return;
            try { doApply(item.cmd); } catch (e) { /* ignore */ }
          }, item.atMs);
          timers.push(id);
        })(items[i]);
      }
    }

    return { start: start, cancel: cancel };
  }

  return {
    effectiveLen: effectiveLen,
    cueDelayMs: cueDelayMs,
    planSegmentCues: planSegmentCues,
    createRunner: createRunner,
  };
});
