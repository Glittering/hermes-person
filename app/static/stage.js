/* 具身导演舞台时钟（app/static/stage.js；P6.2 / P6.4）
 * 服务端给每段 TTS 附带段内锚点 cues：[{kind:'emote|act|fx|tilt|micro', value, offset}]，
 * offset 是干净正文的字符下标。
 * P6.4：优先使用服务端从 Edge WordBoundary 采集的词时间戳 seg.words（[{text,startMs,endMs}]，
 * 相对原始 mp3 起点），按「有效字累计位置」找到 offset 所在词并取该词 startMs，再扣除前端裁剪的
 * clipStartMs（clip.start*1000）；没有 words / 词表覆盖不到时回退 P6.2 的有效字比例估时。
 *   - effectiveLen(text)：忽略空白/标点后的有效字数；
 *   - wordTimeMs(text, offset, words, clipStartMs)：词级时间（毫秒）或 null；
 *   - cueDelayMs(text, offset, durationMs, words?, clipStartMs?)：offset 对应的段内毫秒（0..durationMs）；
 *   - planSegmentCues(seg, durationMs, opts?)：映射为 [{atMs, cmd}] 并按时间稳定排序；
 *   - createRunner(apply, opts)：start(seg, durationMs, opts?) / cancel()；重开/停止取消未触发定时器。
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

  function cueDelayMs(text, offset, durationMs, words, clipStartMs) {
    var dur = Number(durationMs);
    if (!isFinite(dur) || dur <= 0) return 0;
    var s = String(text == null ? '' : text);
    var off = Number(offset);
    if (!isFinite(off) || off <= 0) return 0;
    if (Array.isArray(words) && words.length) {
      var timed = wordTimeMs(s, off, words, clipStartMs);
      if (timed !== null) {
        return Math.round(Math.max(0, Math.min(dur, timed)));
      }
    }
    var total = effectiveLen(s);
    if (total <= 0) return 0;
    var pos = Math.min(s.length, Math.floor(off));
    var before = effectiveLen(s.slice(0, pos));
    var frac = Math.max(0, Math.min(1, before / total));
    return Math.round(frac * dur);
  }

  function wordTimeMs(text, offset, words, clipStartMs) {
    if (!Array.isArray(words) || !words.length) return null;
    var s = String(text == null ? '' : text);
    var off = Number(offset);
    if (!isFinite(off) || off <= 0) return 0;
    var pos = Math.min(s.length, Math.floor(off));
    var target = effectiveLen(s.slice(0, pos));
    var startMs = Number(clipStartMs);
    if (!isFinite(startMs)) startMs = 0;
    var acc = 0;
    for (var i = 0; i < words.length; i++) {
      var w = words[i];
      if (!w || typeof w !== 'object') continue;
      var n = effectiveLen(w.text);
      if (n <= 0) continue;
      if (target < acc + n) {
        var st = Number(w.startMs);
        if (!isFinite(st)) return null;
        return Math.max(0, st - startMs);
      }
      acc += n;
    }
    return null;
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

  function planSegmentCues(seg, durationMs, opts) {
    if (!seg || !Array.isArray(seg.cues)) return [];
    var o = opts || {};
    var text = String(seg.text == null ? '' : seg.text);
    var words = Array.isArray(seg.words) ? seg.words : null;
    var clipStartMs = Number(o.clipStartMs);
    if (!isFinite(clipStartMs)) clipStartMs = 0;
    var items = [];
    for (var i = 0; i < seg.cues.length; i++) {
      var cue = seg.cues[i];
      var cmd = cueToCmd(cue);
      if (!cmd) continue;
      items.push({ atMs: cueDelayMs(text, cue.offset, durationMs, words, clipStartMs), cmd: cmd, seq: i });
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

    function start(seg, durationMs, opts) {
      cancel();
      var myGen = gen;
      var items = planSegmentCues(seg, durationMs, opts);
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
    wordTimeMs: wordTimeMs,
    cueDelayMs: cueDelayMs,
    planSegmentCues: planSegmentCues,
    createRunner: createRunner,
  };
});
