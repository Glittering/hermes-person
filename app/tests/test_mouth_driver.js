/* P2.3 音量→口型驱动器单测（node --test app/tests/test_mouth_driver.js）
 * 纯逻辑：把 rAF 替换成按时间戳喂 RMS 序列，断言平滑（α=0.35）、迟滞阈值（开>0.06 / 关<0.03）、
 * 每帧最多切一次、切后 80ms 冷却防抖，以及「talk 帧 / 基础表情帧」的切换次数与间隔。 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const md = require(path.join(__dirname, '..', 'static', 'mouth.js'));

test('默认常量符合计划（α=0.35 / 开>0.06 / 关<0.03 / 冷却 80ms）', () => {
  assert.equal(md.ALPHA, 0.35);
  assert.equal(md.ON, 0.06);
  assert.equal(md.OFF, 0.03);
  assert.equal(md.COOLDOWN_MS, 80);
});

test('平滑：level += α*(rms-level)，输入限幅到 0..1', () => {
  const d = md.create();
  let r = d.step(1.0, 0);
  assert.ok(Math.abs(r.level - 0.35) < 1e-9);
  r = d.step(0.0, 100);
  assert.ok(Math.abs(r.level - 0.2275) < 1e-9);
  r = d.step(0.0, 200);
  assert.ok(Math.abs(r.level - 0.147875) < 1e-9);
  const d2 = md.create();
  assert.ok(Math.abs(d2.step(5, 0).level - 0.35) < 1e-9);        // rms>1 先限幅到 1
  assert.ok(Math.abs(d2.step(-3, 100).level - 0.2275) < 1e-9);   // rms<0 先限幅到 0
});

test('rAF 喂 [0.0×10, 0.5×3, 0.02×14, 0.0×3] @16ms：开 1 次(t=160) → 关 1 次(t=336)，中间带保持不抖', () => {
  const d = md.create();
  const seq = [];
  for (let i = 0; i < 10; i++) seq.push(0.0);        // t=0..144 静音：不开
  seq.push(0.5, 0.5, 0.5);                            // t=160：level 0.175 > 0.06 → 开
  for (let i = 0; i < 14; i++) seq.push(0.02);        // 平滑衰减，穿过 0.03 才关（0.03~0.06 带内保持）
  seq.push(0.0, 0.0, 0.0);
  const changes = [];
  const trace = [];
  seq.forEach((rms, i) => {
    const r = d.step(rms, i * 16);
    trace.push(r);
    if (r.changed) changes.push({ i: i, t: i * 16, talking: r.talking, level: r.level });
  });
  assert.equal(changes.length, 2, JSON.stringify(changes));
  assert.deepEqual([changes[0].i, changes[0].t, changes[0].talking], [10, 160, true]);
  assert.deepEqual([changes[1].i, changes[1].t, changes[1].talking], [21, 336, false]);
  assert.ok(changes[1].t - changes[0].t >= 80);
  // 中间带（t=272..320，level 在 0.03~0.06 之间）保持张嘴，不提前关
  for (const i of [17, 18, 19, 20]) {
    assert.ok(trace[i].level >= 0.03 && trace[i].level <= 0.06, `i=${i} level=${trace[i].level}`);
    assert.equal(trace[i].talking, true);
    assert.equal(trace[i].changed, false);
  }
  // 关掉之后处于 0.03~0.06 之间不重新开
  const r = d.step(0.05, 400);
  assert.equal(r.talking, false);
  assert.equal(r.changed, false);
});

test('迟滞阈值（α=1 隔离平滑）：恰好 0.06 不开、恰好 0.03 不关，中间带保持原状态', () => {
  const d = md.create({ alpha: 1 });
  let r = d.step(0.04, 0);
  assert.equal(r.talking, false);          // 低于开阈值
  r = d.step(0.06, 100);
  assert.equal(r.talking, false);          // 严格 > ON，恰好 0.06 不开
  r = d.step(0.061, 200);
  assert.deepEqual([r.talking, r.changed], [true, true]);
  r = d.step(0.04, 300);
  assert.deepEqual([r.talking, r.changed], [true, false]);   // 中间带保持开
  r = d.step(0.03, 400);
  assert.deepEqual([r.talking, r.changed], [true, false]);   // 严格 < OFF，恰好 0.03 不关
  r = d.step(0.029, 500);
  assert.deepEqual([r.talking, r.changed], [false, true]);
  r = d.step(0.05, 600);
  assert.deepEqual([r.talking, r.changed], [false, false]);  // 中间带保持关
  r = d.step(0.07, 700);
  assert.deepEqual([r.talking, r.changed], [true, true]);
});

test('冷却防抖：切后 80ms 内不切换（α=1 全幅输入）', () => {
  const d = md.create({ alpha: 1, cooldownMs: 80 });
  let r = d.step(0.5, 0);
  assert.deepEqual([r.talking, r.changed], [true, true]);
  r = d.step(0.0, 16);
  assert.deepEqual([r.talking, r.changed], [true, false]);    // 想关但冷却中
  r = d.step(0.0, 79);
  assert.deepEqual([r.talking, r.changed], [true, false]);
  r = d.step(0.0, 80);
  assert.deepEqual([r.talking, r.changed], [false, true]);    // 冷却到点才关
  r = d.step(0.5, 96);
  assert.deepEqual([r.talking, r.changed], [false, false]);   // 重新开也受冷却
  r = d.step(0.5, 159);
  assert.deepEqual([r.talking, r.changed], [false, false]);
  r = d.step(0.5, 160);
  assert.deepEqual([r.talking, r.changed], [true, true]);
});

test('狂闪输入被防抖压住：α=1 每帧 16ms 全幅交替 2s → 每 80ms 才切一次', () => {
  const d = md.create({ alpha: 1 });
  const changes = [];
  for (let i = 0; i < 125; i++) {            // 2s @ 16ms
    const r = d.step(i % 2 ? 0.0 : 1.0, i * 16);
    if (r.changed) changes.push({ t: i * 16, talking: r.talking });
  }
  assert.ok(changes.length >= 24 && changes.length <= 26, 'switches=' + changes.length);
  for (let i = 1; i < changes.length; i++) {
    assert.ok(changes[i].t - changes[i - 1].t >= 80, 'gap=' + (changes[i].t - changes[i - 1].t));
    assert.notEqual(changes[i].talking, changes[i - 1].talking);   // 每帧最多切一次、方向交替
  }
});

test('默认平滑下快流语音（0.4/0.02 每 4 帧交替）不会每帧抖：切换次数受限且间隔 ≥80ms', () => {
  const d = md.create();
  const changes = [];
  for (let i = 0; i < 250; i++) {            // 4s @ 16ms
    const rms = (Math.floor(i / 4) % 2) ? 0.02 : 0.4;
    const r = d.step(rms, i * 16);
    if (r.changed) changes.push({ t: i * 16, talking: r.talking });
  }
  assert.ok(changes.length >= 2 && changes.length <= 40, 'switches=' + changes.length);
  for (let i = 1; i < changes.length; i++) {
    assert.ok(changes[i].t - changes[i - 1].t >= 80, 'gap=' + (changes[i].t - changes[i - 1].t));
  }
});

test('reset 清零电平与口型状态；state() 只读快照', () => {
  const d = md.create({ alpha: 1 });
  d.step(0.5, 0);
  assert.deepEqual(d.state(), { level: 0.5, talking: true });
  d.reset();
  assert.deepEqual(d.state(), { level: 0, talking: false });
  const r = d.step(0.5, 10);                 // reset 后冷却也重置
  assert.deepEqual([r.talking, r.changed], [true, true]);
});
