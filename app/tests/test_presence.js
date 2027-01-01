/* P6.11 对话表情基线与余温回落纯逻辑单测（node --test app/tests/test_presence.js）
 * 目标：把「两个人的面对面节奏」抽成与 DOM 无关的 presence 控制器：
 *   1) 默认/初识基线与停顿回落都是 neutral（温和平静，不默认咧嘴笑）；
 *   2) 思考等待超过 waitMs 自动回 neutral，不会顶着一张思考脸干等；
 *   3) 说完话保留短暂余温（按情绪 900–2000ms），之后平滑回 neutral；
 *   4) 新一轮开始/倾听/说话会取消旧定时器，旧的回落绝不覆盖新状态；停止/断线可硬重置。
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const presence = require(path.join(__dirname, '..', 'static', 'presence.js'));

function makeHarness(opts) {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const calls = [];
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
  const p = presence.createPresence(Object.assign({
    apply(cmd) { calls.push(cmd); },
    setTimer,
    clearTimer,
  }, opts || {}));
  return { p, calls, advance, pending: () => timers.size };
}

test('P6.11 默认基线与表情余温表：初始 neutral，露齿笑/强情绪有短暂余温后回 neutral', () => {
  assert.equal(presence.DEFAULT_EMOTE, 'neutral');
  assert.equal(presence.WAIT_RELAX_MS, 2600);
  assert.equal(presence.settleDelay('neutral'), 0);
  assert.equal(presence.settleDelay('smile'), 1400);
  assert.equal(presence.settleDelay('thinking'), 900);
  assert.equal(presence.settleDelay('happy'), 1800);
  assert.equal(presence.settleDelay('shy'), 1800);
  assert.equal(presence.settleDelay('surprised'), 1500);
  assert.equal(presence.settleDelay('speechless'), 1500);
  assert.equal(presence.settleDelay('sad'), 2000);
  assert.equal(presence.settleDelay('angry'), 2000);
  assert.equal(presence.settleDelay('sleepy'), 1600);
  assert.equal(presence.settleDelay('unknown'), 1600);
  assert.equal(presence.settleDelay(''), 0);
  const { p, calls } = makeHarness();
  assert.equal(p.getEmote(), 'neutral');
  assert.equal(p.getState(), 'idle');
  p.enterIdle();
  assert.deepEqual(calls, [], '已经 neutral 时 idle 不应重复下发 neutral');
});

test('P6.11 说完话保留余温后回 neutral：开心 1800ms、难过 2000ms、思考 900ms', () => {
  const h = makeHarness();
  h.p.enterSpeaking();
  h.p.noteEmote('happy');
  h.p.enterIdle();
  h.advance(1799);
  assert.equal(h.p.getEmote(), 'happy');
  assert.deepEqual(h.calls, []);
  h.advance(1);
  assert.deepEqual(h.calls, [{ emote: 'neutral' }]);
  assert.equal(h.p.getEmote(), 'neutral');
  assert.equal(h.p.getState(), 'idle');

  h.calls.length = 0;
  h.p.enterSpeaking();
  h.p.noteEmote('sad');
  h.p.enterIdle();
  h.advance(1999);
  assert.deepEqual(h.calls, []);
  h.advance(1);
  assert.deepEqual(h.calls, [{ emote: 'neutral' }]);

  h.calls.length = 0;
  h.p.enterSpeaking();
  h.p.noteEmote('thinking');
  h.p.enterIdle();
  h.advance(900);
  assert.deepEqual(h.calls, [{ emote: 'neutral' }]);
});

test('P6.11 长等待回神：思考超过 2600ms 回 neutral；听到回复开播后取消等待回落', () => {
  const h = makeHarness();
  h.p.enterThinking();
  h.p.noteEmote('thinking');
  h.advance(2599);
  assert.deepEqual(h.calls, [], '2.6s 内保持思考脸，短思考不闪回');
  h.advance(1);
  assert.deepEqual(h.calls, [{ emote: 'neutral' }]);
  assert.equal(h.p.getEmote(), 'neutral');

  h.calls.length = 0;
  h.p.enterThinking();
  h.p.noteEmote('thinking');
  h.advance(1200);
  h.p.enterSpeaking();                 // 音频真正开播
  h.p.noteEmote('sad');
  h.advance(5000);
  assert.deepEqual(h.calls, [], '开播后旧等待定时器不得再回落');
  assert.equal(h.p.getEmote(), 'sad');
});

test('P6.11 思考期间状态已是 speaking 但音频未开播时，等待回落仍生效', () => {
  const h = makeHarness();
  h.p.enterThinking();
  h.p.noteEmote('thinking');
  h.advance(1500);
  // 只收到服务端 status:speaking（文本首包），TTS 音频还没开始 → 不调用 enterSpeaking
  h.advance(1100);
  assert.deepEqual(h.calls, [{ emote: 'neutral' }]);
});

test('P6.11 新一轮/倾听会取消旧余温定时器，旧表情绝不会回写覆盖新状态', () => {
  const h = makeHarness();
  h.p.enterSpeaking();
  h.p.noteEmote('sad');
  h.p.enterIdle();
  h.advance(1000);
  h.p.enterThinking();                 // 用户发新消息
  h.p.noteEmote('thinking');
  h.advance(1500);                     // 原 idle 2000ms 已过
  assert.deepEqual(h.calls, [], '旧 sad 的余温定时器必须被取消');
  assert.equal(h.p.getEmote(), 'thinking');

  h.p.enterListening();                // 用户开口/按住说话
  h.p.noteEmote('neutral');
  h.advance(5000);
  assert.deepEqual(h.calls, []);
  assert.equal(h.p.getEmote(), 'neutral');
});

test('P6.11 倾听/录音中不启动余温定时器；停止后服务端补发 neutral 会取消已排队的回落', () => {
  const h = makeHarness();
  h.p.enterListening();
  h.p.noteEmote('neutral');
  assert.equal(h.pending(), 0, '倾听态不应排任何回落定时器');

  // stop 顺序：先 status idle，再收到 rig emote neutral
  h.p.enterSpeaking();
  h.p.noteEmote('sad');
  h.p.enterIdle();
  assert.equal(h.pending(), 1);
  h.p.noteEmote('neutral');
  assert.equal(h.pending(), 0, '收到 neutral 后取消 sad 余温回落');
  h.advance(5000);
  assert.deepEqual(h.calls, [], '已经 neutral，无需再下发');
});

test('P6.11 空闲期间收到新的服务端表情会按新表情重排余温；reset 清空所有定时器', () => {
  const h = makeHarness();
  h.p.enterIdle();
  h.p.noteEmote('speechless');         // 错误提示等空闲态表情
  h.advance(1500);
  assert.deepEqual(h.calls, [{ emote: 'neutral' }]);

  h.calls.length = 0;
  h.p.noteEmote('sad');
  assert.equal(h.pending(), 1);
  h.p.reset('neutral');
  assert.equal(h.pending(), 0);
  assert.equal(h.p.getState(), 'idle');
  assert.equal(h.p.getEmote(), 'neutral');
  h.advance(5000);
  assert.deepEqual(h.calls, []);
});


test('P6.12 闲时小活动态：清空旧余温；活动期间换 thinking/sleepy 不排回落定时器', () => {
  const h = makeHarness();
  h.p.enterSpeaking();
  h.p.noteEmote('sad');
  h.p.enterIdle();                     // 排了 2000ms 余温
  assert.equal(h.pending(), 1);
  h.p.enterIdleActivity();
  assert.equal(h.p.getState(), 'idleActivity');
  assert.equal(h.pending(), 0, '进入闲时活动必须取消尚未触发的余温');
  h.p.noteEmote('thinking');
  h.p.noteEmote('sleepy');
  h.advance(10000);
  assert.deepEqual(h.calls, [], '闲时活动期间不能触发余温回落');
  assert.equal(h.p.getEmote(), 'sleepy');
});

test('P6.12 闲时活动结束：enterIdle 按当前表情兜底回落；任意交互状态可覆盖 idleActivity', () => {
  const h = makeHarness();
  h.p.enterIdleActivity();
  h.p.noteEmote('thinking');
  h.p.enterIdle();                     // 正常流程会先 apply neutral，这里验证兜底
  h.advance(899);
  assert.deepEqual(h.calls, []);
  h.advance(1);
  assert.deepEqual(h.calls, [{ emote: 'neutral' }]);

  h.calls.length = 0;
  h.p.enterIdleActivity();
  h.p.noteEmote('sleepy');
  h.p.enterThinking();                 // 用户突然发消息
  assert.equal(h.p.getState(), 'thinking');
  h.advance(5000);
  assert.deepEqual(h.calls, [], '进入 thinking 后旧的 idleActivity 不得回写');
});
