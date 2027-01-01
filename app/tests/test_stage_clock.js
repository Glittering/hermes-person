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

test('cueDelayMs 优先使用 WordBoundary 词时间戳并扣除裁剪起点', () => {
  const text = '别哭，我陪着你。';
  const words = [
    { text: '别', startMs: 100, endMs: 287.5 },
    { text: '哭', startMs: 287.5, endMs: 637.5 },
    { text: '我', startMs: 850, endMs: 987.5 },
    { text: '陪', startMs: 987.5, endMs: 1175 },
    { text: '着', startMs: 1175, endMs: 1300 },
    { text: '你', startMs: 1300, endMs: 1475 },
  ];
  // offset=3「我」：词边界 850ms - 裁剪起点 158.7ms = 691.3ms
  assert.strictEqual(hpStage.cueDelayMs(text, 3, 3487, words, 158.7), 691);
  assert.strictEqual(hpStage.cueDelayMs(text, 1, 3487, words, 158.7), 129);
  // 标点处 offset 落入停顿：对齐到下一词起点（与 offset=3 相同）
  assert.strictEqual(hpStage.cueDelayMs(text, 2, 3487, words, 158.7), 691);
  assert.strictEqual(hpStage.cueDelayMs(text, 0, 3487, words, 158.7), 0);
  // 词起点早于裁剪起点 / 晚于裁剪终点：夹到 0..durationMs
  assert.strictEqual(hpStage.cueDelayMs(text, 1, 3487, words, 500), 0);
  assert.strictEqual(hpStage.cueDelayMs(text, 3, 3487, words, 0), 850);
  assert.strictEqual(hpStage.cueDelayMs(text, 3, 500, words, 158.7), 500);
  // 词表为空或覆盖不到目标字：回退有效字比例估时（旧行为）
  assert.strictEqual(hpStage.cueDelayMs(text, 3, 3487, [], 158.7), 1162);
  assert.strictEqual(hpStage.cueDelayMs(text, 3, 3487, [{ text: '别', startMs: 100, endMs: 287.5 }], 158.7), 1162);
});

test('planSegmentCues / createRunner 透传 words 与 clipStartMs', () => {
  const words = [
    { text: '别', startMs: 100, endMs: 287.5 },
    { text: '哭', startMs: 287.5, endMs: 637.5 },
    { text: '我', startMs: 850, endMs: 987.5 },
  ];
  const seg = {
    text: '别哭，我陪着你。',
    words: words,
    cues: [
      { kind: 'emote', value: 'sad', offset: 0 },
      { kind: 'act', value: 'lean', offset: 3 },
    ],
  };
  assert.deepStrictEqual(hpStage.planSegmentCues(seg, 3487, { clipStartMs: 158.7 }), [
    { atMs: 0, cmd: { emote: 'sad' } },
    { atMs: 691, cmd: { act: 'lean' } },
  ]);

  const timers = [];
  const runner = hpStage.createRunner(function () {}, {
    setTimer: function (fn, ms) { timers.push({ fn: fn, ms: ms }); return timers.length - 1; },
    clearTimer: function () {},
  });
  runner.start(seg, 3487, { clipStartMs: 158.7 });
  assert.strictEqual(timers.length, 1);
  assert.strictEqual(timers[0].ms, 691);
});

test('P6.8 首段无主动作时在分句处补词级对齐的轻量节拍（nod）', () => {
  const words = [
    { text: '今天', startMs: 100, endMs: 400 },
    { text: '多云', startMs: 400, endMs: 700 },
    { text: '风', startMs: 900, endMs: 1100 },
    { text: '有点', startMs: 1100, endMs: 1400 },
    { text: '大', startMs: 1400, endMs: 1600 },
  ];
  const seg = { text: '今天多云，风有点大。', words: words, cues: [{ kind: 'emote', value: 'smile', offset: 0 }] };
  assert.deepStrictEqual(hpStage.planSegmentCues(seg, 2200, { clipStartMs: 158.7 }), [
    { atMs: 0, cmd: { emote: 'smile' } },
    { atMs: 741, cmd: { micro: 'nod' } },
  ]);
  // 无 words 时按有效字比例估算：4/8 * 2000 = 1000ms
  const seg2 = { text: '今天多云，风有点大。', cues: [{ kind: 'emote', value: 'smile', offset: 0 }] };
  assert.deepStrictEqual(hpStage.planSegmentCues(seg2, 2000), [
    { atMs: 0, cmd: { emote: 'smile' } },
    { atMs: 1000, cmd: { micro: 'nod' } },
  ]);
});

test('P6.8 疑问句分句节拍用轻歪头；有主动作/已有 micro/过短/无分句不补', () => {
  const q = { text: '周末要不要一起出门，还是在家休息？', cues: [{ kind: 'emote', value: 'thinking', offset: 0 }] };
  const plan = hpStage.planSegmentCues(q, 3000);
  assert.strictEqual(plan.length, 2);
  assert.deepStrictEqual(plan[1], { atMs: 1800, cmd: { micro: 'tilt' } });

  const actSeg = {
    text: '别难过，我陪着你。',
    cues: [
      { kind: 'emote', value: 'sad', offset: 0 },
      { kind: 'act', value: 'lean', offset: 4 },
    ],
  };
  assert.deepStrictEqual(hpStage.planSegmentCues(actSeg, 2400).map((x) => x.cmd), [
    { emote: 'sad' }, { act: 'lean' },
  ]);

  const microSeg = { text: '今天多云，风有点大。', micro: 'nod', cues: [{ kind: 'emote', value: 'smile', offset: 0 }] };
  assert.deepStrictEqual(hpStage.planSegmentCues(microSeg, 2000), [{ atMs: 0, cmd: { emote: 'smile' } }]);

  const shortSeg = { text: '你好，呀。', cues: [{ kind: 'emote', value: 'smile', offset: 0 }] };
  assert.deepStrictEqual(hpStage.planSegmentCues(shortSeg, 1000), [{ atMs: 0, cmd: { emote: 'smile' } }]);

  const noPunct = { text: '今天天气不错哦。', cues: [{ kind: 'emote', value: 'smile', offset: 0 }] };
  assert.deepStrictEqual(hpStage.planSegmentCues(noPunct, 1500), [{ atMs: 0, cmd: { emote: 'smile' } }]);
});
