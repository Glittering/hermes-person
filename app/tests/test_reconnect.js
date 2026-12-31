/* P2.4 WS 重连退避 + 断点续传序号追踪单测（node --test app/tests/test_reconnect.js）
 * 纯逻辑：重连退避序列 0.5/1/2/5s 封顶、断线重连时 last_seq 的计数/回放对齐、resume 消息构造。 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const rc = require(path.join(__dirname, '..', 'static', 'reconnect.js'));

test('默认退避常量 [500, 1000, 2000, 5000] 毫秒', () => {
  assert.deepEqual(rc.DELAYS, [500, 1000, 2000, 5000]);
});

test('退避序列：0.5 → 1 → 2 → 5 → 5（封顶）秒，reset 后回到 0.5', () => {
  const b = rc.createBackoff();
  assert.equal(b.next(), 500);
  assert.equal(b.next(), 1000);
  assert.equal(b.next(), 2000);
  assert.equal(b.next(), 5000);
  assert.equal(b.next(), 5000);
  assert.equal(b.attempts(), 5);
  b.reset();
  assert.equal(b.attempts(), 0);
  assert.equal(b.next(), 500);
});

test('自定义 delays 生效且非数组/空数组回退默认', () => {
  const b = rc.createBackoff({ delays: [10, 20] });
  assert.deepEqual([b.next(), b.next(), b.next()], [10, 20, 20]);
  const d = rc.createBackoff({ delays: [] });
  assert.equal(d.next(), 500);
  const e = rc.createBackoff(null);
  assert.equal(e.next(), 500);
});

test('RunSeqTracker：普通 run 消息逐条 +1，非 run 消息不计数', () => {
  const s = rc.createSeqTracker();
  assert.equal(s.get(), 0);
  assert.equal(s.observe({ type: 'hello.ok', catalog: {}, session_id: 'x' }), 0);
  assert.equal(s.observe({ type: 'transcript', text: '你好', final: true }), 0);
  assert.equal(s.observe({ type: 'resume.ok', run_id: 'r', replayed: 0 }), 0);
  assert.equal(s.observe({ type: 'resume.miss', run_id: 'r' }), 0);
  assert.equal(s.observe({ type: 'status', state: 'thinking', run_id: null }), 1);
  assert.equal(s.observe({ type: 'rig', cmd: { act: 'think' } }), 2);
  assert.equal(s.observe({ type: 'assistant.delta', delta: '你好' }), 3);
  assert.equal(s.get(), 3);
});

test('RunSeqTracker：回放帧带 _seq 时对齐到服务器序号，之后继续 +1', () => {
  const s = rc.createSeqTracker();
  s.observe({ type: 'status' });          // 1
  s.observe({ type: 'rig' });             // 2
  assert.equal(s.observe({ type: 'assistant.delta', delta: '补', _seq: 7 }), 7);
  assert.equal(s.observe({ type: 'assistant.done', text: '补完' }), 8);
  // tts.segment 自带业务字段 seq（句子序号 0），不得当作续传序号
  assert.equal(s.observe({ type: 'tts.segment', seq: 0, text: '补', url: '/x.mp3', run_id: 'r' }), 9);
  s.reset();
  assert.equal(s.get(), 0);
  assert.equal(s.observe({ type: 'status', _seq: 'bad' }), 1);
});

test('resumeMessage：生成 {type:"resume",run_id,last_seq}，空值归一', () => {
  assert.deepEqual(rc.resumeMessage('run_1', 7), { type: 'resume', run_id: 'run_1', last_seq: 7 });
  assert.deepEqual(rc.resumeMessage(null, 0), { type: 'resume', run_id: null, last_seq: 0 });
  assert.deepEqual(rc.resumeMessage('', -3), { type: 'resume', run_id: null, last_seq: 0 });
  assert.deepEqual(rc.resumeMessage('run_1'), { type: 'resume', run_id: 'run_1', last_seq: 0 });
});

test('isRunMessage：非对象/非 run 类型为 false', () => {
  assert.equal(rc.isRunMessage(null), false);
  assert.equal(rc.isRunMessage({ type: 'hello.ok' }), false);
  assert.equal(rc.isRunMessage({ type: 'resume.ok' }), false);
  assert.equal(rc.isRunMessage({ type: 'assistant.delta', delta: 'a' }), true);
  assert.equal(rc.isRunMessage({ type: 'tts.segment', seq: 0 }), true);
});
