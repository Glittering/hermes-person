/* P6.12 闲时自处小活动调度器单测（node --test app/tests/test_idle.js）
 * 纯逻辑：闲下来（无互动、非倾听/思考/说话/审批）一段时间后，偶尔自己找点事做：
 *   想事情 think / 打盹 doze / 伸个懒腰 stretch，做完回 neutral；任何互动立即 wake 取消。
 * 关键性质：
 *   1) 首次活动要等 grace（9–14s），不能刚打开就动；之后间隔 16–32s，避免频繁刷存在感；
 *   2) 相邻两次不重复同一活动；
 *   3) arm 幂等、wake 取消所有定时器（等待中/进行中都不会泄漏旧回调）；
 *   4) canRun=false（不可见/非 idle）时延后重试，不在错误状态做动作。
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const idle = require(path.join(__dirname, '..', 'static', 'idle.js'));

function makeHarness(opts) {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const starts = [];
  const ends = [];
  const seq = [];
  function setTimer(fn, ms) {
    const id = nextId++;
    timers.set(id, { id, fn, at: now + Math.max(0, Number(ms) || 0) });
    return id;
  }
  function clearTimer(id) { timers.delete(id); }
  function advance(ms) {
    const end = now + ms;
    for (;;) {
      let hit = null;
      for (const t of timers.values()) {
        if (t.at <= end && (!hit || t.at < hit.at || (t.at === hit.at && t.id < hit.id))) hit = t;
      }
      if (!hit) break;
      timers.delete(hit.id);
      now = hit.at;
      hit.fn();
    }
    now = end;
  }
  const h = idle.createIdle(Object.assign({
    onStart(act) { starts.push({ t: now, id: act.id, act }); seq.push('start:' + act.id); },
    onEnd(act) { ends.push({ t: now, id: act.id, act }); seq.push('end:' + act.id); },
    setTimer,
    clearTimer,
  }, opts || {}));
  return { h, starts, ends, seq, advance, pending: () => timers.size, now: () => now };
}

test('P6.12 默认参数与活动表：9–14s 首次宽限、16–32s 间隔、think/doze/stretch 三个活动', () => {
  assert.equal(idle.GRACE_MIN_MS, 9000);
  assert.equal(idle.GRACE_JITTER_MS, 5000);
  assert.equal(idle.GAP_MIN_MS, 16000);
  assert.equal(idle.GAP_MAX_MS, 32000);
  const acts = idle.ACTIVITIES;
  assert.deepEqual(acts.map((a) => a.id), ['think', 'doze', 'stretch']);
  for (const a of acts) {
    assert.ok(a.holdMs >= 2400 && a.holdMs <= 3600, `${a.id} holdMs 应在 2.4–3.6s：${a.holdMs}`);
  }
  assert.ok(acts.find((a) => a.id === 'think').holdMs >= 2600);
  assert.ok(acts.find((a) => a.id === 'doze').holdMs >= 3000);
});

test('P6.12 首次活动只在 grace 之后开始：9s 前不动，到点开始，结束后按 gap 排下一次', () => {
  const h = makeHarness({ random: () => 0 });
  assert.equal(h.h.arm(), true);
  h.advance(8999);
  assert.deepEqual(h.starts, [], '9s 宽限内不能自己动');
  h.advance(1);
  assert.equal(h.starts.length, 1);
  assert.equal(h.starts[0].id, 'think');
  assert.equal(h.starts[0].t, 9000);
  h.advance(2999);
  assert.equal(h.ends.length, 0);
  h.advance(1);
  assert.equal(h.ends.length, 1);
  assert.equal(h.ends[0].t, 12000);
  h.advance(15999);
  assert.equal(h.starts.length, 1, '结束后要等 16s gap');
  h.advance(1);
  assert.equal(h.starts.length, 2);
  assert.equal(h.starts[1].id, 'doze', '相邻两次不重复（random=0 选池中第一个）');
  assert.equal(h.starts[1].t, 28000);
});

test('P6.12 活动选择随机且相邻不重复', () => {
  const acts = [
    { id: 'a', holdMs: 100 }, { id: 'b', holdMs: 100 }, { id: 'c', holdMs: 100 },
  ];
  let r = 0.99;
  const h = makeHarness({
    activities: acts, graceMinMs: 0, graceJitterMs: 0, gapMinMs: 0, gapMaxMs: 0,
    random: () => r,
  });
  h.h.arm();
  h.advance(1000);
  const ids = h.starts.map((s) => s.id);
  assert.ok(ids.length >= 5, `应连续跑多次，实际 ${ids.length}`);
  assert.equal(ids[0], 'c');
  for (let i = 1; i < ids.length; i++) assert.notEqual(ids[i], ids[i - 1], `相邻重复: ${ids.join(',')}`);
  assert.equal(h.ends.length, h.starts.length - 1, '采样截止时最后一次活动正在收尾，此前活动均正常结束');
});

test('P6.12 等待中 wake：撤掉已排活动，之后 advance 再久也不会自己启动', () => {
  const h = makeHarness({ random: () => 0 });
  h.h.arm();
  h.advance(5000);
  assert.equal(h.h.isArmed(), true);
  assert.equal(h.h.wake(), null);
  assert.equal(h.h.isArmed(), false);
  assert.equal(h.pending(), 0);
  h.advance(120000);
  assert.deepEqual(h.starts, []);
  assert.deepEqual(h.ends, []);
});

test('P6.12 进行中 wake：返回活动 id，取消结束定时器且不触发 onEnd / 不排下一次', () => {
  const h = makeHarness({ random: () => 0 });
  h.h.arm();
  h.advance(9000);
  assert.equal(h.h.getActive(), 'think');
  assert.equal(h.h.wake(), 'think');
  assert.equal(h.h.getActive(), null);
  h.advance(120000);
  assert.equal(h.starts.length, 1);
  assert.deepEqual(h.ends, [], '被打断的活动不应再 onEnd');
  assert.equal(h.pending(), 0);
  // 重新 arm 后还能正常启动
  assert.equal(h.h.arm(), true);
  h.advance(9000);
  assert.equal(h.starts.length, 2);
});

test('P6.12 arm 幂等：重复 arm 不叠加定时器；进行中 arm 返回 false', () => {
  const h = makeHarness({ random: () => 0 });
  assert.equal(h.h.arm(), true);
  assert.equal(h.h.arm(), false);
  assert.equal(h.pending(), 1, '重复 arm 不应重置/叠加 grace 定时器');
  h.advance(9000);
  assert.equal(h.pending(), 1, '活动期间只有结束定时器');
  assert.equal(h.h.arm(), false, '活动进行中不能再 arm');
  h.advance(3000);
  assert.equal(h.pending(), 1, '活动结束后只有下一次 gap 定时器');
  assert.equal(h.h.arm(), false, '已 armed 等下一次时不重复排');
  assert.equal(h.h.wake(), null);
  assert.equal(h.h.wake(), null);
});

test('P6.12 canRun=false 时延后重试，不进入活动；条件满足后再启动', () => {
  let ok = false;
  const h = makeHarness({ random: () => 0, retryMs: 4000, canRun: () => ok });
  h.h.arm();
  h.advance(9000);
  assert.deepEqual(h.starts, [], '不可运行时不能开始');
  assert.equal(h.h.isArmed(), true);
  h.advance(3999);
  assert.deepEqual(h.starts, []);
  ok = true;
  h.advance(1);
  assert.equal(h.starts.length, 1);
  assert.equal(h.starts[0].id, 'think');
});

test('P6.12 多次交互后旧定时器绝不泄漏：wake→arm 循环只保留最后一次调度', () => {
  const h = makeHarness({ random: () => 0 });
  h.h.arm();
  h.advance(9000);
  assert.equal(h.starts.length, 1);          // think active
  h.advance(500);
  h.h.wake();                                 // 用户互动打断
  h.h.arm();
  h.advance(4000);
  h.h.wake();
  h.h.arm();
  assert.equal(h.pending(), 1);
  h.advance(8999);
  assert.equal(h.starts.length, 1, '旧 grace 绝不能提前触发');
  h.advance(1);
  assert.equal(h.starts.length, 2);
  assert.equal(h.starts[1].id, 'doze');
  h.advance(3200);
  assert.equal(h.ends.length, 1);
  h.advance(16000);
  assert.equal(h.starts.length, 3);
  assert.equal(h.starts[2].id, 'think');
  assert.equal(h.seq.filter((x) => x.startsWith('end:')).length, 1);
});
