/* P5.1 情绪生命周期单测（node --test app/tests/test_rig_lifecycle.js）
 * 用最小 fake DOM + 假定时器加载 app/static/rig.js，验证：
 * 1) emote 会保持，不再 4.2s 自动回 smile；
 * 2) 动作结束回到 baseEmote，而不是覆盖成动作自带表情；
 * 3) 动作（如收尾 nod）不覆盖底色，也不会把难过切回微笑；
 * 4) 动作期间插入 emote-only 指令，动作仍会正常收尾（不会卡在“动作：xxx”）。
 */
'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const RIG_SRC = fs.readFileSync(path.join(__dirname, '..', 'static', 'rig.js'), 'utf8');

class FakeClassList {
  constructor() { this.set = new Set(); }
  add(...cs) { cs.forEach((c) => this.set.add(c)); }
  remove(...cs) { cs.forEach((c) => this.set.delete(c)); }
  contains(c) { return this.set.has(c); }
  toggle(c, force) {
    if (force === undefined) {
      if (this.set.has(c)) { this.set.delete(c); return false; }
      this.set.add(c); return true;
    }
    if (force) this.set.add(c); else this.set.delete(c);
    return !!force;
  }
}

function makeEl(attrs) {
  return {
    dataset: (attrs && attrs.dataset) || {},
    classList: new FakeClassList(),
    style: {},
    textContent: '',
    children: [],
    offsetWidth: 100,
    appendChild(c) { this.children.push(c); },
    remove() {},
    animate() { return { cancel() {} }; },
  };
}

function loadRig() {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  function setTimeoutFake(fn, ms) {
    const id = nextId++;
    timers.set(id, { id, fn, at: now + Math.max(0, Number(ms) || 0) });
    return id;
  }
  function clearTimeoutFake(id) { timers.delete(id); }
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

  const exprKeys = ['smile', 'neutral', 'happy', 'shy', 'surprised', 'sad', 'angry',
    'thinking', 'speechless', 'sleepy', 'talk', 'blink'];
  const heads = {};
  exprKeys.forEach((k) => { heads[k] = makeEl({ dataset: { expr: k } }); });
  const motion = makeEl();
  const headWrap = makeEl();
  const animCalls = [];
  headWrap.animate = function (frames, opts) {
    animCalls.push({ frames, opts });
    return { cancel() {} };
  };
  const fxLayer = makeEl();
  const stage = {
    querySelectorAll(sel) { return sel === '.head' ? exprKeys.map((k) => heads[k]) : []; },
    querySelector(sel) {
      if (sel === '#charMotion') return motion;
      if (sel === '#headWrap') return headWrap;
      if (sel === '#fxLayer') return fxLayer;
      return null;
    },
  };
  const statusPill = makeEl();
  const statusEmote = makeEl();
  const statusAct = makeEl();
  const rootStyleProps = {};
  const document = {
    readyState: 'complete',
    documentElement: { style: { setProperty(k, v) { rootStyleProps[k] = v; } } },
    getElementById(id) {
      if (id === 'stage') return stage;
      if (id === 'statusPill') return statusPill;
      if (id === 'statusEmote') return statusEmote;
      if (id === 'statusAct') return statusAct;
      return null;
    },
    createElement() { return makeEl(); },
    addEventListener() {},
  };
  const sandbox = {
    window: {},
    document,
    console,
    Math,
    Number,
    String,
    isNaN,
    isFinite,
    setTimeout: setTimeoutFake,
    clearTimeout: clearTimeoutFake,
  };
  vm.runInNewContext(RIG_SRC, sandbox, { filename: 'rig.js' });
  return {
    rig: sandbox.window.rig,
    advance,
    emoteText: () => statusEmote.textContent,
    actText: () => statusAct.textContent,
    statusPill,
    animCalls,
  };
}

test('P5.1 显式 emote 会保持，不再 4.2s 自动回 smile', () => {
  const { rig, advance, emoteText } = loadRig();
  assert.equal(emoteText(), '微笑 smile');
  rig.apply({ emote: 'sad' });
  assert.equal(emoteText(), '难过 sad');
  advance(12000);
  assert.equal(emoteText(), '难过 sad');
});

test('P5.1 动作结束后回到 baseEmote（不是动作自带表情，也不是自动 smile）', () => {
  const { rig, advance, emoteText, actText } = loadRig();
  rig.apply({ emote: 'sad' });
  rig.apply({ act: 'shake' });
  assert.equal(emoteText(), '难过 sad');            // 动作不改表情底色
  assert.equal(actText(), '动作：摇头');
  advance(760);                                      // shake dur 700 + 60
  assert.equal(actText(), '头部 -10°');
  assert.equal(emoteText(), '难过 sad');            // 动作结束仍是本轮底色，而不是 smile
  advance(12000);
  assert.equal(emoteText(), '难过 sad');
});

test('P5.1 收尾 nod 全程保留当前情绪，不把难过覆盖成微笑', () => {
  const { rig, advance, emoteText, actText } = loadRig();
  rig.apply({ emote: 'sad' });
  rig.apply({ act: 'nod' });
  assert.equal(emoteText(), '难过 sad');            // 动作中也不切 smile
  assert.equal(actText(), '动作：点头');
  advance(960);                                      // nod dur 900 + 60
  assert.equal(actText(), '头部 -10°');
  assert.equal(emoteText(), '难过 sad');
});

test('P5.1 thinking 作为底色在动作结束后继续保持，不闪回 smile', () => {
  const { rig, advance, emoteText, actText } = loadRig();
  rig.apply({ emote: 'thinking', act: 'think' });
  assert.equal(emoteText(), '思考 thinking');
  assert.equal(actText(), '动作：托腮思考');
  advance(1560);                                     // think dur 1500 + 60
  assert.equal(actText(), '头部 -10°');
  assert.equal(emoteText(), '思考 thinking');
});

test('P5.1 动作进行中收到 emote-only 指令：表情更新，动作仍正常收尾并回到底色', () => {
  const { rig, advance, emoteText, actText } = loadRig();
  rig.apply({ emote: 'happy' });
  rig.apply({ act: 'bounce' });                      // dur 950 + 60，动作不改表情
  assert.equal(emoteText(), '开心 happy');
  rig.apply({ emote: 'surprised' });                 // 动作中模型又发了显式 emote
  assert.equal(emoteText(), '惊讶 surprised');
  assert.equal(actText(), '动作：蹦跳');
  advance(1010);
  assert.equal(actText(), '头部 -10°');             // 动作没有因为 emote-only 卡死
  assert.equal(emoteText(), '惊讶 surprised');       // 收尾回到新的底色
});

test('P5.3 micro 轻量动作不改变表情/动作状态，主动作期间跳过', () => {
  const { rig, advance, emoteText, actText, animCalls } = loadRig();
  rig.apply({ emote: 'sad' });
  const n0 = animCalls.length;
  assert.equal(rig.apply({ micro: 'nod' }), true);
  assert.equal(animCalls.length, n0 + 1);
  assert.equal(animCalls[n0].opts.duration, 320);
  assert.equal(emoteText(), '难过 sad');
  assert.equal(actText(), '头部 -10°');

  // 主动作进行中不做 micro，避免和主表演抢头部骨骼
  rig.apply({ act: 'nod' });
  const n1 = animCalls.length;
  assert.equal(actText(), '动作：点头');
  assert.equal(rig.apply({ micro: 'tilt' }), true);
  assert.equal(animCalls.length, n1);
  assert.equal(emoteText(), '难过 sad');

  // 主动作结束后恢复 micro
  advance(960);
  assert.equal(actText(), '头部 -10°');
  assert.equal(rig.apply({ micro: 'tilt' }), true);
  assert.equal(animCalls.length, n1 + 1);
  assert.equal(animCalls[n1].opts.duration, 460);
  assert.equal(emoteText(), '难过 sad');
  assert.equal(actText(), '头部 -10°');
});

test('P5.3 未知 micro 忽略，不改变状态也不抛错', () => {
  const { rig, emoteText, actText, animCalls } = loadRig();
  const n0 = animCalls.length;
  assert.equal(rig.apply({ micro: 'bounce' }), true);
  assert.equal(animCalls.length, n0);
  assert.equal(emoteText(), '微笑 smile');
  assert.equal(actText(), '头部 -10°');
});
