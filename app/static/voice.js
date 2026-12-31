/* 连续语音对话纯逻辑（app/static/voice.js；P4.2）
 * 不依赖 DOM / WebAudio，浏览器由 app.js 接入 ScriptProcessor 采集帧，Node 单测直接 require：
 *   - frameRms(samples)：一帧 PCM 的均方根；
 *   - encodeWav(chunks, sampleRate)：mono 16-bit PCM WAV 编码（浏览器发 audio/wav 走现有 voice.* 协议）；
 *   - createVad(opts)：能量 VAD 状态机——连续开口 startMs 确认开始，静音 endSilenceMs 且累计语音
 *     ≥ minSpeechMs 才 end（否则 discard 短噪声），单段 ≥ maxSegmentMs 强制 end(maxlen) 兜底；
 *     echo 模式下起始门限 × echoFactor（播报期防回声误打断），开口后仍按正常门限累计；
 *   - createContinuousVoice(opts)：滚动 pre-roll 缓冲 + VAD + WAV 组包；开口时若 isAssistantBusy()
 *     为真则先 onInterrupt() 再进入说话态；有效结束回调 onUtterance(wav, meta)，随后 onStateChange('listening')。
 *     取消/关闭连续模式走 cancel()：清空当前录音，不产出任何提交。
 */
(function (root, factory) {
  'use strict';
  var api = factory();
  if (typeof module === 'object' && module.exports) module.exports = api;
  if (root) root.hpVoice = api;
})(typeof window !== 'undefined' ? window : (typeof globalThis !== 'undefined' ? globalThis : this), function () {
  'use strict';

  var VAD_DEFAULTS = {
    threshold: 0.025,       // 基础语音 RMS 门限
    startMs: 160,           // 连续超过门限多久确认开口
    endSilenceMs: 700,      // 静音多久断句
    minSpeechMs: 400,       // 单段累计语音至少多久才提交（短杂音丢弃；400ms 覆盖「你好」等短句）
    maxSegmentMs: 15000,    // 单段最长兜底
    lowFactor: 0.55,        // 说话段内判定“有声”的门限 = threshold * lowFactor
    echoFactor: 2.2,        // 播报/思考中起始门限倍数（防回声自打断）
  };
  var DEFAULTS = { vad: VAD_DEFAULTS, prerollMs: 300, echoTailMs: 400 };

  function _num(v, fallback, min) {
    var n = Number(v);
    if (!isFinite(n)) return fallback;
    if (typeof min === 'number' && n < min) return min;
    return n;
  }

  function frameRms(samples) {
    if (!samples || !samples.length) return 0;
    var sum = 0;
    for (var i = 0; i < samples.length; i++) {
      var x = samples[i];
      sum += x * x;
    }
    return Math.sqrt(sum / samples.length);
  }

  function encodeWav(chunks, sampleRate) {
    var sr = Math.round(_num(sampleRate, 48000, 1));
    var total = 0, i, j, c;
    for (i = 0; i < chunks.length; i++) total += chunks[i] ? chunks[i].length : 0;
    var out = new Uint8Array(44 + total * 2);
    var dv = new DataView(out.buffer, out.byteOffset, out.byteLength);
    function ascii(off, s) { for (var k = 0; k < s.length; k++) out[off + k] = s.charCodeAt(k); }
    ascii(0, 'RIFF');
    dv.setUint32(4, 36 + total * 2, true);
    ascii(8, 'WAVE');
    ascii(12, 'fmt ');
    dv.setUint32(16, 16, true);
    dv.setUint16(20, 1, true);              // PCM
    dv.setUint16(22, 1, true);              // mono
    dv.setUint32(24, sr, true);
    dv.setUint32(28, sr * 2, true);         // byte rate
    dv.setUint16(32, 2, true);              // block align
    dv.setUint16(34, 16, true);             // bits
    ascii(36, 'data');
    dv.setUint32(40, total * 2, true);
    var off = 44;
    for (i = 0; i < chunks.length; i++) {
      c = chunks[i];
      if (!c) continue;
      for (j = 0; j < c.length; j++) {
        var s = c[j];
        if (!isFinite(s)) s = 0;
        if (s > 1) s = 1;
        else if (s < -1) s = -1;
        dv.setInt16(off, s < 0 ? Math.round(s * 0x8000) : Math.round(s * 0x7fff), true);
        off += 2;
      }
    }
    return out;
  }

  function createVad(opts) {
    var o = opts || {};
    var cfg = {
      threshold: _num(o.threshold, VAD_DEFAULTS.threshold, 0),
      startMs: _num(o.startMs, VAD_DEFAULTS.startMs, 0),
      endSilenceMs: _num(o.endSilenceMs, VAD_DEFAULTS.endSilenceMs, 0),
      minSpeechMs: _num(o.minSpeechMs, VAD_DEFAULTS.minSpeechMs, 0),
      maxSegmentMs: _num(o.maxSegmentMs, VAD_DEFAULTS.maxSegmentMs, 1),
      lowFactor: _num(o.lowFactor, VAD_DEFAULTS.lowFactor, 0),
      echoFactor: _num(o.echoFactor, VAD_DEFAULTS.echoFactor, 1),
    };
    var state = 'idle';
    var onsetMs = 0, speechMs = 0, silenceMs = 0, totalMs = 0;

    function resetCounters() {
      onsetMs = 0; speechMs = 0; silenceMs = 0; totalMs = 0;
    }

    function push(rms, dtMs, echo) {
      var dt = _num(dtMs, 0, 0);
      var events = [];
      if (!(dt > 0)) return events;
      var r = _num(rms, 0, 0);
      if (state === 'idle') {
        var gate = cfg.threshold * (echo ? cfg.echoFactor : 1);
        if (r >= gate) onsetMs += dt;
        else onsetMs = 0;
        if (onsetMs >= cfg.startMs) {
          state = 'speaking';
          speechMs = onsetMs;
          totalMs = onsetMs;
          silenceMs = 0;
          onsetMs = 0;
          events.push({ type: 'start' });
        }
        return events;
      }
      // speaking
      totalMs += dt;
      var low = cfg.threshold * cfg.lowFactor;
      if (r >= low) {
        speechMs += dt;
        silenceMs = 0;
      } else {
        silenceMs += dt;
      }
      if (silenceMs >= cfg.endSilenceMs) {
        if (speechMs >= cfg.minSpeechMs) events.push({ type: 'end', reason: 'silence' });
        else events.push({ type: 'discard', reason: 'too_short' });
        state = 'idle';
        resetCounters();
      } else if (totalMs >= cfg.maxSegmentMs) {
        if (speechMs >= cfg.minSpeechMs) events.push({ type: 'end', reason: 'maxlen' });
        else events.push({ type: 'discard', reason: 'maxlen' });
        state = 'idle';
        resetCounters();
      }
      return events;
    }

    function reset() {
      state = 'idle';
      resetCounters();
    }

    return {
      push: push,
      reset: reset,
      state: function () { return state; },
      speechMs: function () { return speechMs; },
      silenceMs: function () { return silenceMs; },
      config: cfg,
    };
  }

  function createContinuousVoice(opts) {
    var o = opts || {};
    var sampleRate = _num(o.sampleRate, 48000, 1);
    var vadOpts = o.vad || {};
    var prerollMs = _num(o.prerollMs, DEFAULTS.prerollMs, 0);
    var isAssistantBusy = (typeof o.isAssistantBusy === 'function') ? o.isAssistantBusy : function () { return false; };
    var isEchoActive = (typeof o.isEchoActive === 'function') ? o.isEchoActive : isAssistantBusy;
    var echoTailMs = _num(o.echoTailMs, DEFAULTS.echoTailMs, 0);
    var onInterrupt = (typeof o.onInterrupt === 'function') ? o.onInterrupt : function () {};
    var onStateChange = (typeof o.onStateChange === 'function') ? o.onStateChange : function () {};
    var onUtterance = (typeof o.onUtterance === 'function') ? o.onUtterance : function () {};
    var vad = createVad(vadOpts);

    var ring = [];        // 空闲时的滚动 pre-roll 帧
    var ringMs = 0;
    var utter = null;     // { chunks: [Float32Array], peakRms: number }
    var speaking = false;
    var echoHoldMs = 0;   // P4.3：TTS 播放停止后的回声尾保持（期间起始门限仍按回声门限）

    function safe(fn, a, b) {
      try { fn(a, b); } catch (e) { /* 回调异常不影响采集状态机 */ }
    }

    function _trimRing() {
      while (ringMs > prerollMs + 1e-6 && ring.length > 1) {
        var dropped = ring.shift();
        if (dropped) ringMs -= dropped.length / sampleRate * 1000;
      }
    }

    function _utterDurationMs() {
      var total = 0;
      for (var i = 0; i < utter.chunks.length; i++) total += utter.chunks[i].length;
      return total / sampleRate * 1000;
    }

    function _peakOf(chunks) {
      var peak = 0;
      for (var i = 0; i < chunks.length; i++) {
        var r = frameRms(chunks[i]);
        if (r > peak) peak = r;
      }
      return peak;
    }

    function pushFrame(samples) {
      if (!samples || !samples.length) return;
      var dtMs = samples.length / sampleRate * 1000;
      var rms = frameRms(samples);
      var busy = !!isAssistantBusy();           // 是否在忙（需要打断）
      var echo = !!isEchoActive();              // 当前是否真有播放回声（决定是否抬高门限）
      if (echo) echoHoldMs = echoTailMs;
      else if (echoHoldMs > 0) {
        echo = true;
        echoHoldMs = Math.max(0, echoHoldMs - dtMs);
      }
      var events, i, ev;
      if (!speaking) {
        ring.push(samples);
        ringMs += dtMs;
        _trimRing();
        events = vad.push(rms, dtMs, echo);
        for (i = 0; i < events.length; i++) {
          ev = events[i];
          if (ev.type !== 'start') continue;
          speaking = true;
          utter = { chunks: ring.slice(), peakRms: _peakOf(ring) };
          ring = [];
          ringMs = 0;
          // 回声尾只影响起始门限；是否打断仍看 busy（思考/识别中也会停掉当前 run）
          if (busy) safe(onInterrupt, { reason: 'barge_in' });
          safe(onStateChange, 'speaking', { interrupted: busy });
        }
        return;
      }
      // speaking：当前帧属于本段录音（含尾部静音）
      var evs = vad.push(rms, dtMs, false);
      utter.chunks.push(samples);
      if (rms > utter.peakRms) utter.peakRms = rms;
      for (i = 0; i < evs.length; i++) {
        ev = evs[i];
        if (ev.type === 'end' && speaking) {
          var durationMs = _utterDurationMs();
          var wav = encodeWav(utter.chunks, sampleRate);
          var meta = {
            reason: ev.reason,
            sampleRate: sampleRate,
            durationMs: Math.round(durationMs * 10) / 10,
          };
          utter = null;
          speaking = false;
          safe(onUtterance, wav, meta);
          safe(onStateChange, 'listening', { reason: ev.reason, discarded: false });
        } else if (ev.type === 'discard' && speaking) {
          var discardInfo = {
            reason: ev.reason,
            discarded: true,
            durationMs: Math.round(_utterDurationMs() * 10) / 10,
            peakRms: Math.round(utter.peakRms * 10000) / 10000,
          };
          utter = null;
          speaking = false;
          safe(onStateChange, 'listening', discardInfo);
        }
      }
    }

    function cancel() {
      vad.reset();
      ring = [];
      ringMs = 0;
      utter = null;
      speaking = false;
      echoHoldMs = 0;
    }

    return {
      pushFrame: pushFrame,
      cancel: cancel,
      state: function () { return speaking ? 'speaking' : 'idle'; },
      isSpeaking: function () { return speaking; },
    };
  }

  return {
    VAD_DEFAULTS: VAD_DEFAULTS,
    DEFAULTS: DEFAULTS,
    frameRms: frameRms,
    encodeWav: encodeWav,
    createVad: createVad,
    createContinuousVoice: createContinuousVoice,
  };
});
