/* P4.2/P4.3 连续语音纯逻辑单测（app/static/voice.js / app/tests/test_voice_vad.js）
 * 覆盖：VAD 起始确认、静音断句且累计语音足够才提交、短噪声丢弃、单段最长兜底、
 * 播报期回声门限（高门限不误触发/高能量可打断）、预录缓冲组包 WAV、取消/手动停止不提交。 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const voice = require(path.join(__dirname, '..', 'static', 'voice.js'));

function cfg(extra) {
  return Object.assign({
    threshold: 0.02, startMs: 100, endSilenceMs: 200, minSpeechMs: 300,
    maxSegmentMs: 1000, lowFactor: 0.5, echoFactor: 2.0,
  }, extra || {});
}

function frameOf(rms, n) {
  n = n || 50;
  const a = new Float32Array(n);
  a.fill(rms);          // 常值幅度，RMS 即 |rms|
  return a;
}

function pushFrames(vad, rms, count, dt, echo) {
  const all = [];
  for (let i = 0; i < count; i++) all.push(...vad.push(rms, dt, !!echo));
  return all;
}

test('frameRms：常值/正弦/空数组', () => {
  assert.ok(Math.abs(voice.frameRms(frameOf(0.1, 100)) - 0.1) < 1e-6);
  assert.equal(voice.frameRms(new Float32Array(0)), 0);
  const sin = new Float32Array(100);
  for (let i = 0; i < sin.length; i++) sin[i] = Math.sin(i / 5) * 0.3;
  const r = voice.frameRms(sin);
  assert.ok(r > 0.15 && r < 0.25, 'rms=' + r);
});

test('encodeWav：mono 16bit PCM、RIFF 头与采样值正确', () => {
  const sr = 16000;
  const chunks = [new Float32Array([0, 0.5, -0.5, 1, -1]), new Float32Array([0.25])];
  const wav = voice.encodeWav(chunks, sr);
  assert.ok(wav instanceof Uint8Array);
  assert.equal(wav.length, 44 + 6 * 2);
  const dv = new DataView(wav.buffer, wav.byteOffset, wav.byteLength);
  const ascii = (off, len) => String.fromCharCode(...wav.subarray(off, off + len));
  assert.equal(ascii(0, 4), 'RIFF');
  assert.equal(dv.getUint32(4, true), 36 + 12);
  assert.equal(ascii(8, 4), 'WAVE');
  assert.equal(ascii(12, 4), 'fmt ');
  assert.equal(dv.getUint32(16, true), 16);
  assert.equal(dv.getUint16(20, true), 1);          // PCM
  assert.equal(dv.getUint16(22, true), 1);          // mono
  assert.equal(dv.getUint32(24, true), sr);
  assert.equal(dv.getUint32(28, true), sr * 2);
  assert.equal(dv.getUint16(32, true), 2);
  assert.equal(dv.getUint16(34, true), 16);
  assert.equal(ascii(36, 4), 'data');
  assert.equal(dv.getUint32(40, true), 12);
  assert.equal(dv.getInt16(44, true), 0);
  assert.ok(Math.abs(dv.getInt16(46, true) - 16383) <= 2);
  assert.ok(Math.abs(dv.getInt16(48, true) + 16384) <= 2);
  assert.equal(dv.getInt16(50, true), 32767);
  assert.equal(dv.getInt16(52, true), -32768);
  assert.ok(Math.abs(dv.getInt16(54, true) - 8191) <= 2);
});

test('VAD：静音不触发；有效语音后静音 700ms/200ms 才断句提交', () => {
  const vad = voice.createVad(cfg());
  assert.equal(vad.state(), 'idle');
  assert.deepEqual(pushFrames(vad, 0.001, 20, 50), [], '持续静音不应触发');
  assert.equal(vad.state(), 'idle');

  const ev1 = pushFrames(vad, 0.1, 6, 50);  // 300ms 语音：100ms 时确认起始
  assert.equal(ev1.filter((e) => e.type === 'start').length, 1);
  assert.equal(ev1[0].type, 'start');
  assert.equal(vad.state(), 'speaking');

  const ev2 = pushFrames(vad, 0.001, 3, 50);  // 150ms 静音不足
  assert.equal(ev2.length, 0, '静音不足 endSilenceMs 不应断句');
  assert.equal(vad.state(), 'speaking');

  const ev3 = pushFrames(vad, 0.001, 1, 50);  // 累计 200ms 静音
  assert.equal(ev3.length, 1);
  assert.deepEqual(ev3[0], { type: 'end', reason: 'silence' });
  assert.equal(vad.state(), 'idle');
});

test('VAD：累计语音不足 minSpeechMs 的短促噪声被丢弃，不提交', () => {
  const vad = voice.createVad(cfg());
  const ev1 = pushFrames(vad, 0.1, 2, 50);       // 100ms 触发 start
  assert.equal(ev1[0].type, 'start');
  const ev2 = pushFrames(vad, 0.001, 4, 50);     // 200ms 静音，但语音只有 100ms < 300ms
  assert.deepEqual(ev2, [{ type: 'discard', reason: 'too_short' }]);
  assert.equal(vad.state(), 'idle');
});

test('VAD：单段达到 maxSegmentMs 强制结束，带 maxlen 原因；之后可重新开始', () => {
  const vad = voice.createVad(cfg({ maxSegmentMs: 600, minSpeechMs: 200 }));
  const events = [];
  for (let i = 0; i < 12; i++) events.push(...vad.push(0.1, 50, false));  // 100ms start + 到 600ms 封顶
  const starts = events.filter((e) => e.type === 'start');
  const ends = events.filter((e) => e.type === 'end');
  assert.equal(starts.length, 1);
  assert.equal(ends.length, 1);
  assert.equal(ends[0].reason, 'maxlen');
  assert.equal(vad.state(), 'idle');
  const again = pushFrames(vad, 0.1, 4, 50);
  assert.equal(again.filter((e) => e.type === 'start').length, 1);
});

test('VAD：回声门限——播报期低能量不启用起始，足够大的插话才触发；开口后按正常门限累计', () => {
  const vad = voice.createVad(cfg({ threshold: 0.02, echoFactor: 2.0 }));
  // 0.03 > 基础门限 0.02，但 < 回声门限 0.04：播报期不应触发
  assert.deepEqual(pushFrames(vad, 0.03, 20, 50, true), []);
  assert.equal(vad.state(), 'idle');
  // 0.06 >= 0.04：播报期用户大声开口，2 帧（100ms）确认 start
  const ev = pushFrames(vad, 0.06, 2, 50, true);
  assert.equal(ev.filter((e) => e.type === 'start').length, 1);
  // speak 期间即使 echo=true 也按正常低门限累计能量
  const more = pushFrames(vad, 0.03, 6, 50, true);
  const end = pushFrames(vad, 0.001, 4, 50, true);
  assert.equal(more.length, 0);
  assert.deepEqual(end, [{ type: 'end', reason: 'silence' }]);
});

test('VAD：reset() 立即回到 idle，不产出 end', () => {
  const vad = voice.createVad(cfg());
  pushFrames(vad, 0.1, 4, 50);
  assert.equal(vad.state(), 'speaking');
  vad.reset();
  assert.equal(vad.state(), 'idle');
  assert.deepEqual(pushFrames(vad, 0.001, 10, 50), []);
});

test('ContinuousVoice：静音不产出；有效语音自动断句组 WAV（含 preroll）并回调提交', () => {
  const states = [], interrupts = [], utterances = [];
  let busy = false;
  const cv = voice.createContinuousVoice({
    sampleRate: 1000, vad: cfg(), prerollMs: 150,
    isAssistantBusy: () => busy,
    onInterrupt: (info) => interrupts.push(info),
    onStateChange: (s, info) => states.push({ state: s, info }),
    onUtterance: (wav, meta) => utterances.push({ wav, meta }),
  });
  // 5 帧静音（250ms）→ preroll 只保留最后 150ms
  for (let i = 0; i < 5; i++) cv.pushFrame(frameOf(0.001));
  assert.equal(utterances.length, 0);
  assert.equal(states.length, 0, '静音不改变状态');

  // 6 帧语音 300ms → start 在 100ms 处；继续；4 帧静音 200ms 断句
  for (let i = 0; i < 6; i++) cv.pushFrame(frameOf(0.1));
  assert.equal(states.filter((s) => s.state === 'speaking').length, 1);
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.001));
  assert.equal(utterances.length, 1, '有效语音应在静音 200ms 后自动提交一次');
  assert.equal(interrupts.length, 0, '空闲时开口不触发打断');
  const { wav, meta } = utterances[0];
  assert.equal(meta.reason, 'silence');
  assert.equal(meta.sampleRate, 1000);
  assert.equal(wav.length, 44 + (wav.length - 44) / 2 * 2);
  const samples = (wav.length - 44) / 2;
  // preroll 150ms + 语音 300ms + 尾部静音 200ms = 650ms（含起始确认帧）
  assert.ok(samples >= 500 && samples <= 700, 'samples=' + samples);
  assert.ok(meta.durationMs >= 500 && meta.durationMs <= 700, 'dur=' + meta.durationMs);
  assert.equal(states[states.length - 1].state, 'listening');
  assert.equal(cv.isSpeaking(), false);
});

test('ContinuousVoice：短噪声不提交；播报期低噪不误打断，大声插话触发 interrupt 并完成下一轮提交', () => {
  const states = [], interrupts = [], utterances = [];
  let busy = true;
  const cv = voice.createContinuousVoice({
    sampleRate: 1000, vad: cfg(), prerollMs: 150,
    isAssistantBusy: () => busy,
    onInterrupt: (info) => interrupts.push(info),
    onStateChange: (s, info) => states.push({ state: s, info }),
    onUtterance: (wav, meta) => utterances.push({ wav, meta }),
  });
  // 播报期 0.03 低于回声门限 0.04：持续很久也不触发
  for (let i = 0; i < 20; i++) cv.pushFrame(frameOf(0.03));
  assert.equal(interrupts.length, 0, '播报期低能量不应打断');
  assert.equal(utterances.length, 0);
  assert.equal(states.length, 0);

  // 大声插话 0.08：2 帧触发 start → 立即 interrupt 一次
  cv.pushFrame(frameOf(0.08));
  cv.pushFrame(frameOf(0.08));
  assert.equal(interrupts.length, 1, '播报期开口应立即触发打断');
  assert.equal(states[0].state, 'speaking');

  // 打断后继续说话（能量 0.03 也按正常门限累计）4 帧，再安静 4 帧 → 提交
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.03));
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.001));
  assert.equal(interrupts.length, 1, '同一段只触发一次打断');
  assert.equal(utterances.length, 1);
  assert.equal(utterances[0].meta.reason, 'silence');
  assert.equal(states[states.length - 1].state, 'listening');
});

test('ContinuousVoice：短促杂音丢弃不提交；cancel() 取消当前录音不产出；空闲后仍可重新开始', () => {
  const utterances = [], states = [], interrupts = [];
  const cv = voice.createContinuousVoice({
    sampleRate: 1000, vad: cfg(), prerollMs: 100,
    isAssistantBusy: () => false,
    onInterrupt: (i) => interrupts.push(i),
    onStateChange: (s, info) => states.push({ state: s, info }),
    onUtterance: (wav, meta) => utterances.push({ wav, meta }),
  });
  // 短杂音：2 帧语音（触发 start）后 4 帧静音 → 丢弃，不产出
  for (let i = 0; i < 2; i++) cv.pushFrame(frameOf(0.1));
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.001));
  assert.equal(utterances.length, 0, '短杂音不应提交');
  assert.equal(states[states.length - 1].info.reason, 'too_short');
  assert.equal(cv.isSpeaking(), false);

  // 开始说话后 cancel（用户关闭连续对话/点停止）
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.1));
  assert.equal(cv.isSpeaking(), true);
  cv.cancel();
  assert.equal(cv.isSpeaking(), false);
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.001));
  assert.equal(utterances.length, 0, 'cancel 后不得补交');

  // 仍可正常重新开始并提交
  for (let i = 0; i < 6; i++) cv.pushFrame(frameOf(0.1));
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.001));
  assert.equal(utterances.length, 1);
});

test('ContinuousVoice：达到最长单段（15s 默认语义）也会兜底提交', () => {
  const utterances = [];
  const cv = voice.createContinuousVoice({
    sampleRate: 1000, vad: cfg({ maxSegmentMs: 600, minSpeechMs: 200 }), prerollMs: 100,
    isAssistantBusy: () => false,
    onStateChange: () => {},
    onUtterance: (wav, meta) => utterances.push({ wav, meta }),
  });
  for (let i = 0; i < 12; i++) cv.pushFrame(frameOf(0.1));  // 到 600ms 封顶提交
  assert.equal(utterances.length, 1);
  assert.equal(utterances[0].meta.reason, 'maxlen');
  assert.equal(cv.isSpeaking(), false);
  // 达到上限后 VAD 复位，可以继续下一段
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.1));
  assert.equal(cv.isSpeaking(), true, '封顶提交后应能重新检测下一段');
  assert.equal(utterances.length, 1, '未到下一段上限/静音前不应重复提交');
});

test('默认值：单段上限 15000ms、静音 700ms、最短 400ms、起始确认 160ms、回声系数 >1、回声尾 400ms', () => {
  const d = voice.VAD_DEFAULTS;
  assert.equal(d.maxSegmentMs, 15000);
  assert.equal(d.endSilenceMs, 700);
  assert.equal(d.minSpeechMs, 400);
  assert.equal(d.startMs, 160);
  assert.ok(d.echoFactor > 1);
  assert.equal(voice.DEFAULTS.prerollMs, 300);
  assert.equal(voice.DEFAULTS.echoTailMs, 400);
});

test('P4.3 默认参数：约 500ms 的短句（如「你好」）也能自动断句提交', () => {
  const vad = voice.createVad();
  const frames = [];
  for (let i = 0; i < 10; i++) frames.push(...vad.push(0.08, 50, false));   // 500ms 语音
  for (let i = 0; i < 14; i++) frames.push(...vad.push(0.001, 50, false));  // 700ms 静音断句
  const ends = frames.filter((e) => e.type === 'end');
  assert.equal(ends.length, 1);
  assert.equal(ends[0].reason, 'silence');
  assert.equal(frames.filter((e) => e.type === 'discard').length, 0);
});

test('P4.3 ContinuousVoice：丢弃短音时回调带 durationMs/peakRms，便于前端提示「太短了」', () => {
  const states = [], utterances = [];
  const cv = voice.createContinuousVoice({
    sampleRate: 1000, vad: cfg(), prerollMs: 100,
    isAssistantBusy: () => false,
    onStateChange: (s, info) => states.push({ state: s, info }),
    onUtterance: (wav, meta) => utterances.push({ wav, meta }),
  });
  for (let i = 0; i < 2; i++) cv.pushFrame(frameOf(0.1));
  for (let i = 0; i < 4; i++) cv.pushFrame(frameOf(0.001));
  assert.equal(utterances.length, 0);
  const last = states[states.length - 1];
  assert.equal(last.state, 'listening');
  assert.equal(last.info.discarded, true);
  assert.equal(last.info.reason, 'too_short');
  assert.ok(last.info.durationMs >= 200 && last.info.durationMs <= 400, 'dur=' + last.info.durationMs);
  assert.ok(Math.abs(last.info.peakRms - 0.1) < 1e-6, 'peak=' + last.info.peakRms);
});

test('P4.3 ContinuousVoice：思考期（busy 但无播放回声）用正常门限，可轻声打断', () => {
  const interrupts = [], states = [];
  const cv = voice.createContinuousVoice({
    sampleRate: 1000, vad: cfg({ threshold: 0.02, echoFactor: 2.0 }), prerollMs: 100,
    isAssistantBusy: () => true,     // 正在思考/等待：需要打断 run
    isEchoActive: () => false,       // 没有 TTS 播放：不需要回声门限
    onInterrupt: (info) => interrupts.push(info),
    onStateChange: (s, info) => states.push({ state: s, info }),
    onUtterance: () => {},
  });
  for (let i = 0; i < 2; i++) cv.pushFrame(frameOf(0.03));   // 0.03 > 0.02 基础门限
  assert.equal(states[0].state, 'speaking');
  assert.equal(interrupts.length, 1);
  assert.equal(interrupts[0].reason, 'barge_in');
});

test('P4.3 ContinuousVoice：回声尾保持——播放停止后 echoTailMs 内仍用回声门限，之后恢复正常', () => {
  const states = [];
  let echo = false;
  const cv = voice.createContinuousVoice({
    sampleRate: 1000, vad: cfg({ threshold: 0.02, echoFactor: 2.0, startMs: 100 }), prerollMs: 0,
    echoTailMs: 300,
    isAssistantBusy: () => false,
    isEchoActive: () => echo,
    onStateChange: (s, info) => states.push({ state: s, info }),
    onUtterance: () => {},
  });
  echo = true;
  for (let i = 0; i < 2; i++) cv.pushFrame(frameOf(0.03));  // 回声期低能量：不触发
  assert.equal(states.length, 0);
  echo = false;                                              // 播放刚结束
  for (let i = 0; i < 6; i++) cv.pushFrame(frameOf(0.03));  // 300ms 内仍低于回声门限 0.04
  assert.equal(states.length, 0, '回声尾 300ms 内不应触发');
  cv.pushFrame(frameOf(0.03));
  cv.pushFrame(frameOf(0.03));                               // 超过 300ms 后按正常门限，100ms 确认
  assert.equal(states.length, 1);
  assert.equal(states[0].state, 'speaking');
});
