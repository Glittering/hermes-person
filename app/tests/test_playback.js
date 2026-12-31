/* 语音播放管线纯逻辑单测（app/static/playback.js + app/tests/test_playback.js）
 * 覆盖：标点停顿映射、首尾静音裁剪、预取解码、按停顿顺序播放、失败跳过、打断丢弃（abort/stop/清队列/迟到回调忽略）。 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const pb = require(path.join(__dirname, '..', 'static', 'playback.js'));

function speechBuffer({ id = 'x', sr = 1000, dur = 2, from = 0.2, to = 1.0, amp = 0.5 } = {}) {
  const len = Math.round(sr * dur);
  const data = new Float32Array(len);
  const a = Math.round(from * sr), b = Math.round(to * sr);
  for (let i = a; i < b && i < len; i++) data[i] = (i % 2 ? amp : -amp);
  return {
    _id: id, sampleRate: sr, length: len, duration: len / sr, numberOfChannels: 1,
    getChannelData: function () { return data; }, _data: data,
  };
}

function deferred() {
  let resolve, reject;
  const promise = new Promise((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
}

const flush = () => new Promise((r) => setImmediate(r));

function setup(extra) {
  const loads = [], plays = [], timers = [], skips = [], starts = [], ends = [], idles = [];
  const engine = pb.createPlaybackEngine(Object.assign({
    load: function (url, signal) {
      const d = deferred();
      loads.push({ url, signal, d });
      return d.promise;
    },
    play: function (clip, onEnded) {
      const h = { clip, onEnded, stopped: 0 };
      plays.push(h);
      return { stop: function () { h.stopped += 1; } };
    },
    setTimer: function (fn, ms) {
      const t = { fn, ms, cancelled: false };
      timers.push(t);
      return t;
    },
    clearTimer: function (t) { t.cancelled = true; },
    onPlayStart: function (seg) { starts.push(seg); },
    onPlayEnd: function (seg) { ends.push(seg); },
    onSkip: function (seg, err) { skips.push({ seg, err }); },
    onIdle: function () { idles.push(true); },
  }, extra || {}));
  return { engine, loads, plays, timers, skips, starts, ends, idles };
}

test('pauseAfterMs：逗号/顿号/冒号 220ms，句号/问号/叹号（含后置引号）460ms，无标点默认 200ms', () => {
  assert.equal(pb.COMMA_PAUSE_MS, 220);
  assert.equal(pb.PERIOD_PAUSE_MS, 460);
  assert.equal(pb.pauseAfterMs('我没有真正的年龄，'), 220);
  assert.equal(pb.pauseAfterMs('再帮你查资料、'), 220);
  assert.equal(pb.pauseAfterMs('听着：'), 220);
  assert.equal(pb.pauseAfterMs('不会过生日。'), 460);
  assert.equal(pb.pauseAfterMs('有什么想聊的吗？'), 460);
  assert.equal(pb.pauseAfterMs('太好了！'), 460);
  assert.equal(pb.pauseAfterMs('他说：“你好。”'), 460);
  assert.equal(pb.pauseAfterMs('“等等……”'), 460);
  assert.equal(pb.pauseAfterMs('嗯'), 200);
  assert.equal(pb.pauseAfterMs(''), 200);
  assert.equal(pb.pauseAfterMs(null), 200);
});

test('trimSilenceRange：裁掉首尾静音并保留 20ms/40ms 缓冲，返回精确起止秒', () => {
  const buf = speechBuffer({ sr: 1000, dur: 2, from: 0.2, to: 1.0 });
  const r = pb.trimSilenceRange(buf);
  assert.ok(r);
  assert.ok(Math.abs(r.start - 0.18) < 1e-9, 'start=' + r.start);
  assert.ok(Math.abs(r.end - 1.04) < 1e-9, 'end=' + r.end);
  assert.ok(Math.abs(r.duration - 0.86) < 1e-9);
});

test('trimSilenceRange：低于阈值的底噪被裁掉；全静音返回 null；立体声任一通道有声都算', () => {
  const sr = 1000, len = 1000;
  const noise = new Float32Array(len).fill(0.004);   // < 0.01 阈值
  for (let i = 300; i < 700; i++) noise[i] = 0.3;
  const noisy = { sampleRate: sr, length: len, duration: 1, numberOfChannels: 1, getChannelData: () => noise };
  const rn = pb.trimSilenceRange(noisy);
  assert.ok(rn.start <= 0.3 && rn.start >= 0.27);
  assert.ok(rn.end >= 0.7 && rn.end <= 0.75);

  const silent = new Float32Array(len).fill(0.001);
  const sbuf = { sampleRate: sr, length: len, duration: 1, numberOfChannels: 1, getChannelData: () => silent };
  assert.equal(pb.trimSilenceRange(sbuf), null);

  const ch0 = new Float32Array(len), ch1 = new Float32Array(len);
  for (let i = 400; i < 600; i++) ch1[i] = -0.4;
  const st = { sampleRate: sr, length: len, duration: 1, numberOfChannels: 2, getChannelData: (c) => (c === 0 ? ch0 : ch1) };
  const rs = pb.trimSilenceRange(st);
  assert.ok(rs && Math.abs(rs.start - 0.38) < 1e-9 && Math.abs(rs.end - 0.64) < 1e-9);
});

test('PlaybackEngine：入队即预取；当前段播完按标点停顿再播下一段；末段后 onIdle 一次', async () => {
  const { engine, loads, plays, timers, skips, starts, ends, idles } = setup();
  const bufA = speechBuffer({ id: 'A' }), bufB = speechBuffer({ id: 'B' });

  engine.enqueue({ seq: 0, text: '你好，', url: '/a' });
  assert.equal(loads.length, 1, '入队立即开始加载');
  assert.equal(plays.length, 0, '加载完成前不播放');
  loads[0].d.resolve(bufA);
  await flush();
  assert.equal(plays.length, 1);
  assert.equal(plays[0].clip.buffer._id, 'A');
  assert.ok(plays[0].clip.start > 0 && plays[0].clip.end < 2, '播放使用裁剪后的区间');
  assert.deepEqual(starts.map((s) => s.seq), [0]);

  // 当前在播时入队第二段：立即预取（不是等第一段结束才加载）
  engine.enqueue({ seq: 1, text: '再见。', url: '/b' });
  assert.equal(loads.length, 2);
  loads[1].d.resolve(bufB);
  await flush();
  assert.equal(plays.length, 1, '第一段未结束前不能提前播第二段');

  plays[0].onEnded();
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 220, '逗号后 220ms');
  assert.equal(plays.length, 1, '停顿期间不播下一段');
  timers[0].fn();
  await flush();
  assert.equal(plays.length, 2);
  assert.equal(plays[1].clip.buffer._id, 'B');
  assert.deepEqual(ends.map((s) => s.seq), [0]);
  assert.deepEqual(starts.map((s) => s.seq), [0, 1]);

  plays[1].onEnded();
  assert.equal(timers.length, 2);
  assert.equal(timers[1].ms, 460, '句号后 460ms');
  assert.equal(idles.length, 0);
  timers[1].fn();
  await flush();
  assert.deepEqual(ends.map((s) => s.seq), [0, 1]);
  assert.equal(idles.length, 1);
  assert.equal(engine.isIdle(), true);
  assert.equal(skips.length, 0);
});

test('PlaybackEngine：预取并发上限 3；某段加载完成立刻补进下一段', async () => {
  const { engine, loads } = setup({ prefetchLimit: 3 });
  for (let i = 0; i < 5; i++) engine.enqueue({ seq: i, text: '第' + i + '段，', url: '/s' + i });
  assert.equal(loads.length, 3);
  loads[0].d.resolve(speechBuffer({ id: '0' }));
  await flush();
  assert.equal(loads.length, 4, '空出并发槽后补第 4 段');
  loads[1].d.resolve(speechBuffer({ id: '1' }));
  await flush();
  assert.equal(loads.length, 5);
});

test('PlaybackEngine：加载失败或全静音片段被跳过，不阻塞后续段，也不产生空档异常', async () => {
  const { engine, loads, plays, timers, skips, idles } = setup();
  engine.enqueue({ seq: 0, text: '坏的，', url: '/bad' });
  engine.enqueue({ seq: 1, text: '静音，', url: '/silent' });
  engine.enqueue({ seq: 2, text: '好的。', url: '/ok' });
  loads[0].d.reject(new Error('HTTP 502'));
  await flush();
  assert.equal(skips.length, 1);
  assert.equal(plays.length, 0, '还有段在加载，不能提前 onIdle');
  loads[1].d.resolve({ sampleRate: 1000, length: 1000, duration: 1, numberOfChannels: 1, getChannelData: () => new Float32Array(1000) });
  await flush();
  assert.equal(skips.length, 2);
  loads[2].d.resolve(speechBuffer({ id: 'ok' }));
  await flush();
  assert.equal(plays.length, 1);
  assert.equal(plays[0].clip.buffer._id, 'ok');
  plays[0].onEnded();
  assert.equal(timers[0].ms, 460);
  timers[0].fn();
  await flush();
  assert.equal(idles.length, 1);
});

test('PlaybackEngine：clear() 打断——停当前源、abort 未完成加载、清定时器、丢弃迟到加载/ended 回调、可重新入队', async () => {
  const { engine, loads, plays, timers, idles, starts } = setup();
  engine.enqueue({ seq: 0, text: '第一段，', url: '/a' });
  loads[0].d.resolve(speechBuffer({ id: 'A' }));
  await flush();
  assert.equal(plays.length, 1);
  engine.enqueue({ seq: 1, text: '第二段。', url: '/b' });
  assert.equal(loads.length, 2);
  const lateEnded = plays[0].onEnded;

  engine.clear();
  assert.equal(plays[0].stopped, 1, '当前源必须 stop');
  assert.equal(loads[1].signal.aborted, true, '未完成加载必须 abort');

  // 迟到的 ended / 加载结果都不能再触发播放或定时器
  lateEnded();
  loads[1].d.resolve(speechBuffer({ id: 'B' }));
  await flush();
  assert.equal(plays.length, 1);
  assert.equal(timers.length, 0);
  assert.equal(idles.length, 0);
  assert.equal(engine.isIdle(), true);

  // clear 之后新的一轮可正常播放，不被旧代加载/计数干扰
  engine.enqueue({ seq: 0, text: '新一段，', url: '/c' });
  assert.equal(loads.length, 3);
  loads[2].d.resolve(speechBuffer({ id: 'C' }));
  await flush();
  assert.equal(plays.length, 2);
  assert.equal(plays[1].clip.buffer._id, 'C');
  assert.equal(starts.length, 2);
});

test('PlaybackEngine：clear() 在仅预取、尚未播放时打断，不触发 onPlayStart/onSkip/onIdle', async () => {
  const { engine, loads, plays, starts, skips, idles } = setup();
  engine.enqueue({ seq: 0, text: '还没好，', url: '/a' });
  engine.enqueue({ seq: 1, text: '也没好。', url: '/b' });
  assert.equal(loads.length, 2);
  engine.clear();
  assert.equal(loads[0].signal.aborted, true);
  assert.equal(loads[1].signal.aborted, true);
  loads[0].d.reject(new Error('aborted'));
  await flush();
  assert.equal(plays.length, 0);
  assert.equal(starts.length, 0);
  assert.equal(skips.length, 0);
  assert.equal(idles.length, 0);
});

test('PlaybackEngine：play() 抛错时跳过该段继续播下一段', async () => {
  const { engine, loads, plays, timers, skips, idles } = setup();
  let firstCall = true;
  const origPlay = plays;
  const e2 = pb.createPlaybackEngine({
    load: function (url, signal) { const d = deferred(); loads.push({ url, signal, d }); return d.promise; },
    play: function (clip, onEnded) {
      if (firstCall) { firstCall = false; throw new Error('start failed'); }
      const h = { clip, onEnded, stopped: 0 }; origPlay.push(h); return { stop: function () { h.stopped++; } };
    },
    setTimer: function (fn, ms) { const t = { fn, ms }; timers.push(t); return t; },
    clearTimer: function () {},
    onSkip: function (seg, err) { skips.push({ seg, err }); },
    onIdle: function () { idles.push(true); },
  });
  e2.enqueue({ seq: 0, text: '坏源，', url: '/x' });
  e2.enqueue({ seq: 1, text: '好源。', url: '/y' });
  loads[0].d.resolve(speechBuffer({ id: 'X' }));
  await flush();
  assert.equal(skips.length, 1);
  loads[1].d.resolve(speechBuffer({ id: 'Y' }));
  await flush();
  assert.equal(origPlay.length, 1);
  assert.equal(origPlay[0].clip.buffer._id, 'Y');
});


test('pauseAfterMs：支持 pauses 覆盖配置，缺省字段沿用默认值', () => {
  assert.equal(pb.pauseAfterMs('你好，', { commaMs: 180 }), 180);
  assert.equal(pb.pauseAfterMs('好了。', { commaMs: 180, periodMs: 380 }), 380);
  assert.equal(pb.pauseAfterMs('嗯', { commaMs: 180, periodMs: 380, defaultMs: 120 }), 120);
  assert.equal(pb.pauseAfterMs('好了。', { commaMs: 180 }), 460);
  assert.equal(pb.pauseAfterMs('你好，', {}), 220);
});

test('PlaybackEngine：pauses 覆盖配置驱动停顿计时器；trim 覆盖配置参与裁剪', async () => {
  const { engine, loads, plays, timers } = setup({
    pauses: { commaMs: 180, periodMs: 380, defaultMs: 120 },
    trim: { threshold: 0.01, padStart: 0.01, padEnd: 0.02 },
  });
  engine.enqueue({ seq: 0, text: '你好，', url: '/a' });
  engine.enqueue({ seq: 1, text: '好了。', url: '/b' });
  loads[0].d.resolve(speechBuffer({ id: 'A' }));
  loads[1].d.resolve(speechBuffer({ id: 'B' }));
  await flush();
  assert.equal(plays.length, 1);
  assert.ok(Math.abs(plays[0].clip.start - 0.19) < 1e-9, 'padStart 0.01 -> 0.19, got ' + plays[0].clip.start);
  assert.ok(Math.abs(plays[0].clip.end - 1.02) < 1e-9, 'padEnd 0.02 -> 1.02, got ' + plays[0].clip.end);
  plays[0].onEnded();
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 180, '逗号覆盖为 180ms');
  timers[0].fn();
  await flush();
  assert.equal(plays.length, 2);
  plays[1].onEnded();
  assert.equal(timers.length, 2);
  assert.equal(timers[1].ms, 380, '句号覆盖为 380ms');
});
