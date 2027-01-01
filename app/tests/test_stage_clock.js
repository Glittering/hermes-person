'use strict';
const test = require('node:test');
const assert = require('node:assert');
const hpStage = require('../static/stage.js');

test('cueDelayMs 按有效字比例映射到音频时长（忽略标点）', () => {
  const text = '别哭，我陪着你。'; // 6 个有效字
  assert.strictEqual(hpStage.effectiveLen(text), 6);
  assert.strictEqual(hpStage.cueDelayMs(text, 0, 2400), 0);
  // offset=3 在「我」之前，前面有效字 2 个（别哭）→ 2/6 * 2400 = 800ms
  assert.strictEqual(hpStage.cueDelayMs(text, 3, 2400), 800);
  assert.strictEqual(hpStage.cueDelayMs(text, 999, 2400), 2400);
  assert.strictEqual(hpStage.cueDelayMs('', 0, 2400), 0);
});

test('planSegmentCues 把服务端 cues 映射为 rig 指令并按时间排序', () => {
  const seg = {
    text: '别哭，我陪着你。',
    cues: [
      { kind: 'act', value: 'lean', offset: 3 },
      { kind: 'emote', value: 'sad', offset: 0 },
      { kind: 'bogus', value: 'nope', offset: 0 },
      { kind: 'fx', value: 'sweat', offset: 0 },
    ],
  };
  const plan = hpStage.planSegmentCues(seg, 2400);
  assert.deepStrictEqual(plan, [
    { atMs: 0, cmd: { emote: 'sad' } },
    { atMs: 0, cmd: { fx: 'sweat' } },
    { atMs: 800, cmd: { act: 'lean' } },
  ]);
});

test('createRunner 立即执行 0ms cue、定时执行后续 cue，cancel 后未到点 cue 不触发', () => {
  const timers = [];
  const applied = [];
  const runner = hpStage.createRunner(function (cmd) { applied.push(cmd); }, {
    setTimer: function (fn, ms) {
      timers.push({ fn: fn, ms: ms, cleared: false });
      return timers.length - 1;
    },
    clearTimer: function (id) { if (timers[id]) timers[id].cleared = true; },
  });
  const seg = {
    text: '别哭，我陪着你。',
    cues: [
      { kind: 'emote', value: 'sad', offset: 0 },
      { kind: 'act', value: 'lean', offset: 3 },
    ],
  };
  runner.start(seg, 2400);
  assert.deepStrictEqual(applied, [{ emote: 'sad' }]);
  assert.strictEqual(timers.length, 1);
  assert.strictEqual(timers[0].ms, 800);
  timers[0].fn();
  assert.deepStrictEqual(applied, [{ emote: 'sad' }, { act: 'lean' }]);

  runner.start(seg, 2400);          // 重开先取消上一轮未触发定时器
  assert.strictEqual(timers[0].cleared, true);
  runner.cancel();
  timers[1].fn();                   // 即便旧回调被误触发，也不能再 apply
  assert.strictEqual(applied.length, 3); // 只多了第二次 start 的 0ms emote
});

test('planSegmentCues 兼容旧 segment（无 cues）并支持 micro/tilt', () => {
  assert.deepStrictEqual(hpStage.planSegmentCues({ text: '你好。' }, 1000), []);
  const plan = hpStage.planSegmentCues({
    text: '嗯，好。',
    cues: [
      { kind: 'tilt', value: -12, offset: 0 },
      { kind: 'micro', value: 'nod', offset: 0 },
    ],
  }, 1000);
  assert.deepStrictEqual(plan, [
    { atMs: 0, cmd: { tilt: -12 } },
    { atMs: 0, cmd: { micro: 'nod' } },
  ]);
});
