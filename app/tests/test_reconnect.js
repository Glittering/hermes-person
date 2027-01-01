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

test('RunSeqTracker：普通 run 消息逐条 +1，非 run 消息（含心跳 pong）不计数', () => {
  const s = rc.createSeqTracker();
  assert.equal(s.get(), 0);
  assert.equal(s.observe({ type: 'hello.ok', catalog: {}, session_id: 'x' }), 0);
  assert.equal(s.observe({ type: 'transcript', text: '你好', final: true }), 0);
  assert.equal(s.observe({ type: 'resume.ok', run_id: 'r', replayed: 0 }), 0);
  assert.equal(s.observe({ type: 'resume.miss', run_id: 'r' }), 0);
  assert.equal(s.observe({ type: 'pong', id: 1 }), 0);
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


/* ================================================================
 * P4.7：WebSocket 常驻心跳（纯逻辑，注入时钟/定时器便于单测）
 * ================================================================ */

function makeFakeClock() {
  let now = 0;
  let nextId = 1;
  const intervals = new Map();
  const timeouts = new Map();
  return {
    now: () => now,
    setInterval(fn, ms) {
      const id = nextId++;
      intervals.set(id, { fn, ms: Math.max(1, ms), next: now + Math.max(1, ms) });
      return id;
    },
    clearInterval(id) { intervals.delete(id); },
    setTimeout(fn, ms) {
      const id = nextId++;
      timeouts.set(id, { fn, at: now + Math.max(0, ms) });
      return id;
    },
    clearTimeout(id) { timeouts.delete(id); },
    pendingTimeouts: () => timeouts.size,
    pendingIntervals: () => intervals.size,
    tick(ms) {
      const target = now + ms;
      while (true) {
        let nextAt = Infinity, nextKind = null, nextId = null;
        for (const [id, t] of timeouts) if (t.at <= target && t.at < nextAt) { nextAt = t.at; nextKind = 't'; nextId = id; }
        for (const [id, iv] of intervals) if (iv.next <= target && iv.next < nextAt) { nextAt = iv.next; nextKind = 'i'; nextId = id; }
        if (nextKind === null) break;
        now = nextAt;
        if (nextKind === 't') {
          const t = timeouts.get(nextId);
          timeouts.delete(nextId);
          t.fn();
        } else {
          const iv = intervals.get(nextId);
          iv.next += iv.ms;
          iv.fn();
        }
      }
      now = target;
    }
  };
}

test('heartbeat 默认配置 15s 探活 / 5s 超时，非法配置回退默认', () => {
  assert.deepEqual(rc.HEARTBEAT_DEFAULTS, { intervalMs: 15000, timeoutMs: 5000 });
  const T = makeFakeClock();
  const pings = [], dead = [];
  const hb = rc.createHeartbeat({
    now: T.now, setInterval: T.setInterval, clearInterval: T.clearInterval,
    setTimeout: T.setTimeout, clearTimeout: T.clearTimeout,
    sendPing: (id) => { pings.push(id); }, onDead: (r) => dead.push(r)
  });
  hb.start();
  assert.deepEqual(pings, [1]);                 // 建连后立即探活
  T.tick(100);
  hb.onSeen();                                  // 服务端 hello.ok / pong 到达，首轮探活通过
  T.tick(14899);
  assert.deepEqual(pings, [1]);
  T.tick(1);                                    // 15s 到：第二次探活
  assert.deepEqual(pings, [1, 2]);
  T.tick(4999);
  assert.deepEqual(dead, []);
  T.tick(1);                                    // 第二次探活 5s 无任何回包/消息：判死
  assert.deepEqual(dead, ['pong_timeout']);
  T.tick(60000);
  assert.deepEqual(dead, ['pong_timeout']);     // onDead 只触发一次
});

test('heartbeat 收到消息/pong 清除超时，连接持续存活', () => {
  const T = makeFakeClock();
  const pings = [], dead = [];
  const hb = rc.createHeartbeat({
    intervalMs: 1000, timeoutMs: 400,
    now: T.now, setInterval: T.setInterval, clearInterval: T.clearInterval,
    setTimeout: T.setTimeout, clearTimeout: T.clearTimeout,
    sendPing: (id) => { pings.push(id); }, onDead: (r) => dead.push(r)
  });
  hb.start();
  T.tick(200);
  hb.onSeen();                                  // 收到 pong 或其他服务端消息 → 本次探活通过
  assert.equal(T.pendingTimeouts(), 0);
  T.tick(700);                                  // now=900，还没到第二次 interval
  assert.deepEqual(pings, [1]);
  assert.deepEqual(dead, []);
  T.tick(100);                                  // now=1000：第二次探活
  assert.deepEqual(pings, [1, 2]);
  T.tick(300);
  hb.onSeen();                                  // 第二次也在超时前收到消息
  T.tick(600);
  assert.deepEqual(dead, []);
});

test('heartbeat 发送失败立即判死，stop 取消定时器且不再判死', () => {
  const T = makeFakeClock();
  const dead = [];
  const hb = rc.createHeartbeat({
    intervalMs: 1000, timeoutMs: 400,
    now: T.now, setInterval: T.setInterval, clearInterval: T.clearInterval,
    setTimeout: T.setTimeout, clearTimeout: T.clearTimeout,
    sendPing: () => false, onDead: (r) => dead.push(r)
  });
  hb.start();
  assert.deepEqual(dead, ['send_failed']);
  assert.equal(T.pendingTimeouts(), 0);
  assert.equal(T.pendingIntervals(), 0);

  const T2 = makeFakeClock();
  const dead2 = [];
  const hb2 = rc.createHeartbeat({
    intervalMs: 1000, timeoutMs: 400,
    now: T2.now, setInterval: T2.setInterval, clearInterval: T2.clearInterval,
    setTimeout: T2.setTimeout, clearTimeout: T2.clearTimeout,
    sendPing: () => true, onDead: (r) => dead2.push(r)
  });
  hb2.start();
  hb2.stop();
  assert.equal(T2.pendingTimeouts(), 0);
  assert.equal(T2.pendingIntervals(), 0);
  T2.tick(10000);
  assert.deepEqual(dead2, []);
});

test('heartbeat.probe 立即重新探活并重置超时（唤醒/网络恢复用）', () => {
  const T = makeFakeClock();
  const pings = [], dead = [];
  const hb = rc.createHeartbeat({
    intervalMs: 15000, timeoutMs: 5000,
    now: T.now, setInterval: T.setInterval, clearInterval: T.clearInterval,
    setTimeout: T.setTimeout, clearTimeout: T.clearTimeout,
    sendPing: (id) => { pings.push(id); }, onDead: (r) => dead.push(r)
  });
  hb.start();
  T.tick(3000);
  assert.equal(hb.probe(), true);
  assert.deepEqual(pings, [1, 2]);               // 立即发第二次 ping
  T.tick(4999);
  assert.deepEqual(dead, []);                    // 旧超时已清，按 probe 时刻重新计 5s
  T.tick(1);
  assert.deepEqual(dead, ['pong_timeout']);
});

test('heartbeat onSeen/stop 在未启动时安全，重复 start 不叠加定时器', () => {
  const T = makeFakeClock();
  const pings = [];
  const hb = rc.createHeartbeat({
    intervalMs: 1000, timeoutMs: 400,
    now: T.now, setInterval: T.setInterval, clearInterval: T.clearInterval,
    setTimeout: T.setTimeout, clearTimeout: T.clearTimeout,
    sendPing: (id) => { pings.push(id); }, onDead: () => {}
  });
  hb.onSeen();
  hb.stop();
  assert.equal(T.pendingIntervals(), 0);         // 未启动/已停止无 interval
  const hb2 = rc.createHeartbeat({
    intervalMs: 1000, timeoutMs: 400,
    now: T.now, setInterval: T.setInterval, clearInterval: T.clearInterval,
    setTimeout: T.setTimeout, clearTimeout: T.clearTimeout,
    sendPing: (id) => { pings.push(id); }, onDead: () => {}
  });
  hb2.start();
  hb2.start();
  assert.equal(pings.length, 1);                 // 重复 start 不重复立即 ping
  assert.equal(T.pendingIntervals(), 1);         // 只保留 hb2 的一个 interval
  hb2.stop();
  assert.equal(T.pendingIntervals(), 0);
});
