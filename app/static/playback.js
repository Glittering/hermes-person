/* 语音播放管线纯逻辑（app/static/playback.js；P4.1.1）
 * 背景：edge_tts 每个短句 mp3 自带 ~0.19s 开头静音 + ~0.87s 结尾静音，按逗号切句后
 * 每个标点处会出现 ~1.1s 空白；且旧实现等上一段 ended 才 new Audio 下一段（不预取）。
 * 本模块：
 *   - pauseAfterMs(text, pauses?)：逗号/顿号/冒号 220ms，句号/问号/叹号/省略号 460ms，默认 200ms；
 *     pauses 可覆盖 {commaMs, periodMs, defaultMs}（P4.1.2）；
 *   - trimSilenceRange(buffer, opts?)：按幅度阈值裁掉首尾静音（留 20ms/40ms 缓冲），返回起止秒；
 *     opts 可覆盖 {threshold, padStart, padEnd}（P4.1.2）；引擎 opts.trim / opts.pauses 透传；
 *   - createPlaybackEngine(...)：入队即预取解码（≤3 并发），当前段播完后按标点停顿再播下一段，
 *     失败/全静音段跳过，clear() 立即停源、abort 未完成加载、清定时器并丢弃迟到回调（打断即放弃未播）。
 * 浏览器由 app.js 接 WebAudio（AudioBufferSourceNode → analyser → destination），Node 单测直接 require。
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.hpPlayback = api;
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this), function () {
  'use strict';

  var COMMA_PAUSE_MS = 220;
  var PERIOD_PAUSE_MS = 460;
  var DEFAULT_PAUSE_MS = 200;

  var COMMA_END = { '，': 1, ',': 1, '、': 1, '：': 1, ':': 1 };
  var PERIOD_END = { '。': 1, '！': 1, '？': 1, '；': 1, '…': 1, '!': 1, '?': 1, ';': 1, '.': 1 };
  var CLOSERS = { '”': 1, '’': 1, '」': 1, '』': 1, '）': 1, '】': 1, '》': 1, '"': 1, "'": 1, ')': 1, ']': 1 };

  var TRIM_DEFAULTS = { threshold: 0.01, padStart: 0.02, padEnd: 0.04 };

  function _pauseNum(v, fallback) {
    return (typeof v === 'number' && isFinite(v) && v >= 0) ? v : fallback;
  }

  function pauseAfterMs(text, pauses) {
    var cfg = (pauses && typeof pauses === 'object') ? pauses : {};
    var s = String(text == null ? '' : text).trim();
    while (s && (CLOSERS[s.charAt(s.length - 1)] || /\s/.test(s.charAt(s.length - 1)))) {
      s = s.slice(0, -1);
    }
    var ch = s ? s.charAt(s.length - 1) : '';
    if (COMMA_END[ch]) return _pauseNum(cfg.commaMs, COMMA_PAUSE_MS);
    if (PERIOD_END[ch]) return _pauseNum(cfg.periodMs, PERIOD_PAUSE_MS);
    return _pauseNum(cfg.defaultMs, DEFAULT_PAUSE_MS);
  }

  function trimSilenceRange(buffer, opts) {
    if (!buffer || !buffer.sampleRate || !buffer.length) return null;
    var o = opts || {};
    var threshold = (typeof o.threshold === 'number') ? o.threshold : TRIM_DEFAULTS.threshold;
    var padStart = (typeof o.padStart === 'number') ? o.padStart : TRIM_DEFAULTS.padStart;
    var padEnd = (typeof o.padEnd === 'number') ? o.padEnd : TRIM_DEFAULTS.padEnd;
    var nch = Math.max(1, buffer.numberOfChannels || 1);
    var chans = [];
    for (var c = 0; c < nch; c++) {
      var d = buffer.getChannelData(c);
      if (d && d.length) chans.push(d);
    }
    if (!chans.length) return null;
    var len = Math.min(buffer.length || chans[0].length, chans[0].length);
    var first = -1, i, j, hit;
    for (i = 0; i < len; i++) {
      hit = false;
      for (j = 0; j < chans.length; j++) {
        if (Math.abs(chans[j][i]) > threshold) { hit = true; break; }
      }
      if (hit) { first = i; break; }
    }
    if (first < 0) return null;
    var last = first;
    for (i = len - 1; i >= first; i--) {
      hit = false;
      for (j = 0; j < chans.length; j++) {
        if (Math.abs(chans[j][i]) > threshold) { hit = true; break; }
      }
      if (hit) { last = i; break; }
    }
    var sr = buffer.sampleRate;
    var start = Math.max(0, first / sr - padStart);
    var end = Math.min(len / sr, (last + 1) / sr + padEnd);
    if (!(end > start)) return null;
    return { start: start, end: end, duration: end - start };
  }

  function createPlaybackEngine(opts) {
    var o = opts || {};
    if (typeof o.load !== 'function' || typeof o.play !== 'function') {
      throw new TypeError('createPlaybackEngine requires load() and play()');
    }
    var load = o.load;
    var play = o.play;
    var pauseCfg = o.pauses || null;
    var pauseMs = (typeof o.pauseMs === 'function') ? o.pauseMs : function (seg) { return pauseAfterMs(seg && seg.text, pauseCfg); };
    var prefetchLimit = (typeof o.prefetchLimit === 'number' && o.prefetchLimit > 0) ? o.prefetchLimit : 3;
    var trimOpts = o.trim || null;
    var setTimer = o.setTimer || function (fn, ms) { return setTimeout(fn, ms); };
    var clearTimer = o.clearTimer || function (t) { clearTimeout(t); };
    var onPlayStart = o.onPlayStart || function () {};
    var onPlayEnd = o.onPlayEnd || function () {};
    var onSkip = o.onSkip || function () {};
    var onIdle = o.onIdle || function () {};

    var gen = 0;
    var queue = [];
    var prefetchQueue = [];
    var prefetchActive = 0;
    var playing = null;
    var playingHandle = null;
    var timerId = null;
    var waiting = false;
    var hadEntries = false;
    var idleNotified = true;

    function makeController() {
      try {
        if (typeof AbortController !== 'undefined') return new AbortController();
      } catch (e) { /* ignore */ }
      return null;
    }

    function _maybeIdle() {
      if (!playing && !waiting && !queue.length && prefetchActive === 0 && !idleNotified && hadEntries) {
        idleNotified = true;
        hadEntries = false;
        try { onIdle(); } catch (e) { /* ignore */ }
      }
    }

    function _pumpPrefetch() {
      while (prefetchActive < prefetchLimit && prefetchQueue.length) {
        var entry = prefetchQueue.shift();
        if (!entry || entry.gen !== gen) continue;
        entry.state = 'loading';
        prefetchActive += 1;
        (function (e) {
          var p;
          try {
            p = load(e.seg.url, e.ctrl ? e.ctrl.signal : undefined, e.seg);
          } catch (err) {
            p = Promise.reject(err);
          }
          Promise.resolve(p).then(function (buffer) {
            if (e.gen !== gen) return;
            try {
              var range = trimSilenceRange(buffer, trimOpts);
              if (!range) {
                e.state = 'error';
                e.error = new Error('silent clip');
                return;
              }
              e.clip = { buffer: buffer, start: range.start, end: range.end };
              e.state = 'ready';
            } catch (err) {
              e.state = 'error';
              e.error = err;
            }
          }, function (err) {
            if (e.gen !== gen) return;
            e.state = 'error';
            e.error = err;
          }).then(function () {
            if (e.gen !== gen) return;        // clear() 后的迟到加载：不计入新代计数
            prefetchActive -= 1;
            _pumpPrefetch();
            _pumpPlayback();
          });
        })(entry);
      }
    }

    function _pumpPlayback() {
      if (playing || waiting) return;
      while (queue.length) {
        var entry = queue[0];
        if (entry.gen !== gen) { queue.shift(); continue; }
        if (entry.state === 'error') {
          queue.shift();
          try { onSkip(entry.seg, entry.error); } catch (e) { /* ignore */ }
          continue;
        }
        if (entry.state !== 'ready') return;  // 仍在加载：等加载回调再 pump

        queue.shift();
        playing = entry;
        var ended = false;
        var myGen = gen;
        var finished = function () {
          if (entry.gen !== myGen || playing !== entry || ended) return;
          ended = true;
          playing = null;
          playingHandle = null;
          try { onPlayEnd(entry.seg); } catch (e) { /* ignore */ }
          var ms = 0;
          try { ms = Math.max(0, Number(pauseMs(entry.seg)) || 0); } catch (e) { ms = 0; }
          waiting = true;
          timerId = setTimer(function () {
            if (myGen !== gen) return;
            timerId = null;
            waiting = false;
            _pumpPlayback();
          }, ms);
        };

        try {
          playingHandle = play(entry.clip, finished);
        } catch (err) {
          playing = null;
          playingHandle = null;
          try { onSkip(entry.seg, err); } catch (e) { /* ignore */ }
          continue;
        }
        if (entry.gen !== gen || playing !== entry) return;   // 防御：play() 内同步 clear
        try { onPlayStart(entry.seg, entry.clip); } catch (e) { /* ignore */ }
        return;
      }
      _maybeIdle();
    }

    function enqueue(seg) {
      if (!seg || !seg.url) return false;
      var entry = {
        seg: seg, gen: gen, ctrl: makeController(),
        state: 'queued', clip: null, error: null,
      };
      queue.push(entry);
      prefetchQueue.push(entry);
      hadEntries = true;
      idleNotified = false;
      _pumpPrefetch();
      _pumpPlayback();
      return true;
    }

    function clear() {
      gen += 1;
      if (timerId !== null) {
        try { clearTimer(timerId); } catch (e) { /* ignore */ }
        timerId = null;
      }
      waiting = false;
      var oldEntries = queue;
      if (playing) oldEntries.push(playing);
      playing = null;
      var handle = playingHandle;
      playingHandle = null;
      queue = [];
      prefetchQueue = [];
      prefetchActive = 0;
      hadEntries = false;
      idleNotified = true;
      if (handle && typeof handle.stop === 'function') {
        try { handle.stop(); } catch (e) { /* ignore */ }
      }
      for (var i = 0; i < oldEntries.length; i++) {
        var e = oldEntries[i];
        if (e && e.ctrl) {
          try { e.ctrl.abort(); } catch (err) { /* ignore */ }
        }
      }
    }

    function isIdle() {
      return !playing && !waiting && !queue.length && prefetchActive === 0;
    }

    function pendingCount() {
      return queue.length + (playing ? 1 : 0);
    }

    return { enqueue: enqueue, clear: clear, isIdle: isIdle, pendingCount: pendingCount };
  }

  return {
    COMMA_PAUSE_MS: COMMA_PAUSE_MS,
    PERIOD_PAUSE_MS: PERIOD_PAUSE_MS,
    DEFAULT_PAUSE_MS: DEFAULT_PAUSE_MS,
    TRIM_DEFAULTS: TRIM_DEFAULTS,
    pauseAfterMs: pauseAfterMs,
    trimSilenceRange: trimSilenceRange,
    createPlaybackEngine: createPlaybackEngine,
  };
});
