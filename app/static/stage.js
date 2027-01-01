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
 *     P6.8：段内无主动作且已有段级 micro 为空时，在分句标点（，、；：）后的下一个分句起点自动补
 *     一个轻量节拍（micro: nod，疑问句为 tilt），优先按 WordBoundary 词起点对齐，让首段/长句不再静默；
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

  // P6.8：分句标点（不包含句末 。！？，它们在 TTS 切句时通常已独立成段）
  var CLAUSE_PUNCT = /[，,、；;：:]/;

  function clauseBeatOffset(text) {
    var s = String(text == null ? '' : text);
    var total = effectiveLen(s);
    if (total < 8) return null;                 // 太短的两分句不补，避免一顿一顿
    var mid = total / 2;
    var best = null;
    var bestDiff = Infinity;
    for (var i = 0; i < s.length; i++) {
      if (!CLAUSE_PUNCT.test(s.charAt(i))) continue;
      var j = i + 1;
      while (j < s.length && PUNCT_RE.test(s.charAt(j))) j++;   // 跳过连续标点/空白
      if (j >= s.length) continue;
      var before = effectiveLen(s.slice(0, j));
      var after = total - before;
      if (before < 3 || after < 3) continue;    // 前后都要有足够字数，节拍才落在有内容处
      var diff = Math.abs(before - mid);
      if (diff < bestDiff) { bestDiff = diff; best = j; }   // 取最靠近句子中点的分句起点，平手取前
    }
    return best;
  }

  function pickClauseBeat(text) {
    return /[?？]/.test(String(text == null ? '' : text)) ? 'tilt' : 'nod';
  }

  function planSegmentCues(seg, durationMs, opts) {
    if (!seg || !Array.isArray(seg.cues) || !seg.cues.length) return [];
    var o = opts || {};
    var text = String(seg.text == null ? '' : seg.text);
    var words = Array.isArray(seg.words) ? seg.words : null;
    var clipStartMs = Number(o.clipStartMs);
    if (!isFinite(clipStartMs)) clipStartMs = 0;
    var items = [];
    var hasAct = false;
    for (var i = 0; i < seg.cues.length; i++) {
      var cue = seg.cues[i];
      if (cue && cue.kind === 'act') hasAct = true;
      var cmd = cueToCmd(cue);
      if (!cmd) continue;
      items.push({ atMs: cueDelayMs(text, cue.offset, durationMs, words, clipStartMs), cmd: cmd, seq: i });
    }
    // P6.8：本段没有锚定主动作、也没有开播 micro（通常是首段或没有后续段级 micro 的长句）时，
    // 在中点附近的分句起点补一个轻量节拍；有主动作/已有 micro 时保持原有编排，不叠发。
    var dur = Number(durationMs);
    if (!hasAct && !seg.micro && isFinite(dur) && dur > 0) {
      var off = clauseBeatOffset(text);
      if (off !== null) {
        var beatAt = cueDelayMs(text, off, dur, words, clipStartMs);
        if (beatAt > 0 && beatAt < dur) {
          items.push({ atMs: beatAt, cmd: { micro: pickClauseBeat(text) }, seq: items.length });
        }
      }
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
