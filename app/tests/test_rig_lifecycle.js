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
  const headLife = makeEl();
  const headWrap = makeEl();
  const microWrap = makeEl();
  const faceGaze = makeEl();
  const mouthLayer = makeEl();
  const computedTransforms = new Map();
  const animCalls = [];
  [headLife, headWrap, microWrap, faceGaze].forEach((el) => {
    el.animate = function (frames, opts) {
      const rec = { target: el, frames, opts, cancelled: false };
      rec.cancel = function () { rec.cancelled = true; };
      animCalls.push(rec);
      return rec;
    };
  });
  const fxLayer = makeEl();
  const stage = {
    querySelectorAll(sel) { return sel === '.head' ? exprKeys.map((k) => heads[k]) : []; },
    querySelector(sel) {
      if (sel === '#charMotion') return motion;
      if (sel === '#headLife') return headLife;
      if (sel === '#headWrap') return headWrap;
      if (sel === '#microWrap') return microWrap;
      if (sel === '#faceGaze') return faceGaze;
      if (sel === '#talkMouth') return mouthLayer;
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
    getComputedStyle(el) { return { transform: computedTransforms.get(el) || 'none' }; },
  };
  vm.runInNewContext(RIG_SRC, sandbox, { filename: 'rig.js' });
  return {
    rig: sandbox.window.rig,
    advance,
    emoteText: () => statusEmote.textContent,
    actText: () => statusAct.textContent,
    statusPill,
    animCalls,
    headLife,
    headWrap,
    microWrap,
    faceGaze,
    mouthLayer,
    heads,
    setComputedTransform(el, v) { computedTransforms.set(el, v); },
    rootStyleProps,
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

test('P6.5 micro 走独立 microWrap 图层：不改变状态，主动作期间仍可叠加', () => {
  const { rig, advance, emoteText, actText, animCalls, headWrap, microWrap } = loadRig();
  rig.apply({ emote: 'sad' });
  const n0 = animCalls.length;
  assert.equal(rig.apply({ micro: 'nod' }), true);
  assert.equal(animCalls.length, n0 + 1);
  assert.equal(animCalls[n0].target, microWrap);
  assert.equal(animCalls[n0].opts.duration, 320);
  assert.equal(emoteText(), '难过 sad');
  assert.equal(actText(), '头部 -10°');

  // P6.5 分层：动作在 headWrap，句级微动作在 microWrap，互不取消、可同时收尾
  rig.apply({ act: 'nod' });
  assert.equal(actText(), '动作：点头');
  assert.equal(animCalls[animCalls.length - 1].target, headWrap);
  const n1 = animCalls.length;
  assert.equal(rig.apply({ micro: 'tilt' }), true);
  assert.equal(animCalls.length, n1 + 1);
  assert.equal(animCalls[n1].target, microWrap);
  assert.equal(animCalls[n1].opts.duration, 460);
  assert.equal(emoteText(), '难过 sad');
  assert.equal(actText(), '动作：点头');

  advance(960);
  assert.equal(actText(), '头部 -10°');
  assert.equal(emoteText(), '难过 sad');
});

test('P5.3 未知 micro 忽略，不改变状态也不抛错', () => {
  const { rig, emoteText, actText, animCalls } = loadRig();
  const n0 = animCalls.length;
  assert.equal(rig.apply({ micro: 'bounce' }), true);
  assert.equal(animCalls.length, n0);
  assert.equal(emoteText(), '微笑 smile');
  assert.equal(actText(), '头部 -10°');
});

test('P6.5 待机持续生命感：不说话时自动在 headLife / faceGaze 上产生微动', () => {
  const { advance, emoteText, actText, animCalls, headLife, faceGaze } = loadRig();
  advance(14000);
  const idle = animCalls.filter((c) => c.target === headLife || c.target === faceGaze);
  assert.ok(idle.length >= 2, `14s 内应至少触发 2 次待机微动，实际 ${idle.length}`);
  assert.ok(idle.some((c) => c.target === faceGaze), '应包含视线微动（faceGaze 层）');
  assert.ok(idle.some((c) => c.target === headLife), '应包含倾听/待机头部微动（headLife 层）');
  assert.equal(emoteText(), '微笑 smile');
  assert.equal(actText(), '头部 -10°');
});

test('P6.5 说话中暂停待机微动，停止说话后恢复', () => {
  const { rig, advance, animCalls, headLife, faceGaze } = loadRig();
  rig.setTalking(true);
  const n0 = animCalls.length;
  advance(26000);
  const during = animCalls.slice(n0).filter((c) => c.target === headLife || c.target === faceGaze);
  assert.equal(during.length, 0, '说话期间不应叠加待机头部/视线动画');

  rig.setTalking(false);
  advance(14000);
  const after = animCalls.slice(n0).filter((c) => c.target === headLife || c.target === faceGaze);
  assert.ok(after.length >= 2, '停止说话后应恢复待机生命感');
});

test('P6.5 呼吸按表情调节节奏与幅度（CSS 变量）', () => {
  const { rig, rootStyleProps } = loadRig();
  assert.equal(rootStyleProps['--breath-dur'], '4.8s');
  assert.equal(rootStyleProps['--breath-y'], '-3px');
  rig.apply({ emote: 'sleepy' });
  assert.equal(rootStyleProps['--breath-dur'], '6.6s');
  assert.equal(rootStyleProps['--breath-y'], '-4.2px');
  rig.apply({ emote: 'sad' });
  assert.equal(rootStyleProps['--breath-dur'], '5.8s');
  rig.apply({ emote: 'happy' });
  assert.equal(rootStyleProps['--breath-dur'], '4.2s');
  rig.apply({ emote: 'thinking' });
  assert.equal(rootStyleProps['--breath-dur'], '5.4s');
});


test('P6.7 倾听态：apply({listen:true}) 在 headLife 以更快节奏播放更强点头/歪头，不改表情/动作状态', () => {
  const { rig, advance, animCalls, headLife, emoteText, actText } = loadRig();
  rig.apply({ emote: 'neutral' });
  const n0 = animCalls.length;
  assert.equal(rig.apply({ listen: true }), true);
  advance(5000);
  const listens = animCalls.slice(n0).filter((c) => c.target === headLife);
  assert.ok(listens.length >= 2, `5s 内至少 2 次倾听反馈，实际 ${listens.length}`);
  assert.ok(listens.every((c) => [1300, 2200, 2000].includes(c.opts.duration)), '倾听节奏动画时长应为 1300/2200/2000');
  assert.equal(emoteText(), '平静 neutral');
  assert.equal(actText(), '头部 -10°');
});

test('P6.7 退出倾听会取消在途动画并恢复待机 LIFE；进入说话自动结束倾听', () => {
  const { rig, advance, animCalls, headLife, faceGaze } = loadRig();
  rig.apply({ listen: true, emote: 'neutral' });
  advance(2200);
  const firstBatch = animCalls.filter((c) => c.target === headLife);
  assert.ok(firstBatch.length >= 1, '倾听态 2.2s 内应已有 1 次 headLife 反馈');
  const last = firstBatch[firstBatch.length - 1];
  assert.equal(last.cancelled, false);
  const n1 = animCalls.length;
  rig.apply({ listen: false });
  assert.equal(last.cancelled, true, '退出倾听应取消在途动画');
  advance(15000);
  const after = animCalls.slice(n1);
  assert.ok(after.length >= 2, '退出倾听后应恢复待机微动');
  assert.ok(after.every((c) => [1900, 2300, 2800, 3000].includes(c.opts.duration)), '退出后应回到待机 LIFE 时长');

  rig.apply({ listen: true, emote: 'neutral' });
  advance(2200);
  const active = animCalls[animCalls.length - 1];
  assert.equal(active.target, headLife);
  const beforeTalk = animCalls.length;
  rig.setTalking(true);
  assert.equal(active.cancelled, true, '进入说话应取消在途倾听动画');
  advance(26000);
  const during = animCalls.slice(beforeTalk).filter((c) => c.target === headLife || c.target === faceGaze);
  assert.equal(during.length, 0, '说话中不应播放倾听动画');
});


/* ===== P6.9 表情/动作/动画衔接自然化红测 ===== */

test('P6.9 说话口型走独立覆盖层：张嘴/闭嘴不再切换整张 talk 脸，底帧始终是当前表情', () => {
  const { rig, heads, mouthLayer, emoteText } = loadRig();
  rig.apply({ emote: 'sad' });
  assert.equal(heads.sad.classList.contains('on'), true);
  assert.equal(heads.talk.classList.contains('on'), false);

  rig.setTalking(true);
  assert.equal(heads.sad.classList.contains('on'), true, '进入说话仍保持 sad 底帧');
  assert.equal(heads.talk.classList.contains('on'), false, 'talk 不能作为整张脸替换 sad');
  assert.equal(mouthLayer.classList.contains('on'), true, '默认张嘴应打开口型覆盖层');

  // 模拟连续口型开合：底帧不能被 talk 换掉
  for (let i = 0; i < 8; i++) {
    rig.setMouthOpen(false);
    assert.equal(heads.sad.classList.contains('on'), true, '闭嘴帧底帧仍是 sad');
    assert.equal(heads.talk.classList.contains('on'), false);
    assert.equal(mouthLayer.classList.contains('on'), false);
    rig.setMouthOpen(true);
    assert.equal(heads.sad.classList.contains('on'), true, '张嘴帧底帧仍是 sad');
    assert.equal(heads.talk.classList.contains('on'), false);
    assert.equal(mouthLayer.classList.contains('on'), true);
  }
  assert.equal(emoteText(), '难过 sad');

  rig.setTalking(false);
  assert.equal(heads.sad.classList.contains('on'), true);
  assert.equal(mouthLayer.classList.contains('on'), false);
});

test('P6.9 眨眼作为叠加层：不撤销底帧、不触发整脸淡出', () => {
  const { advance, heads } = loadRig();
  let blinkSeen = false;
  for (let i = 0; i < 700; i++) {
    advance(10);
    if (heads.blink.classList.contains('on')) { blinkSeen = true; break; }
  }
  assert.equal(blinkSeen, true, '应能等到一次眨眼');
  assert.equal(heads.smile.classList.contains('on'), true, '眨眼时底帧 smile 仍保持 on');
  advance(140);
  assert.equal(heads.blink.classList.contains('on'), false);
  assert.equal(heads.smile.classList.contains('on'), true, '眨眼结束底帧仍保持 smile');
});

test('P6.9 表情切换采用叠层交接：新帧淡入、旧帧保留在下方淡出，不直接摘掉旧帧', () => {
  const { rig, heads, advance } = loadRig();
  rig.apply({ emote: 'sad' });
  assert.equal(heads.sad.classList.contains('on'), true);
  assert.equal(heads.smile.classList.contains('leaving'), true, '旧帧 smile 应保留为 leaving 叠层');
  assert.equal(heads.smile.classList.contains('out'), true, '旧帧应在下方淡出');
  assert.equal(heads.smile.classList.contains('on'), false);
  advance(400);
  assert.equal(heads.smile.classList.contains('leaving'), false, '过渡结束后清理旧帧叠层');
  assert.equal(heads.sad.classList.contains('on'), true);
});

test('P6.9 同一动作/倾听预设重复下发时不重启在途动作', () => {
  const { rig, advance, animCalls, actText, headWrap } = loadRig();
  // 倾听预设 lean 是纯身体 CSS 动作：用动作结束时间验证中途重复下发不延长/不重启
  rig.apply({ emote: 'neutral' });
  rig.apply({ act: 'lean' });                 // dur 1000 + 60 = 1060ms
  advance(600);
  assert.equal(rig.apply({ listen: true, act: 'lean', emote: 'neutral' }), true);
  assert.equal(rig.apply({ act: 'lean' }), true);
  assert.equal(actText(), '动作：凑近');
  advance(500);                               // 累计 1100ms：未重启则已收尾
  assert.equal(actText(), '头部 -10°', '中途重复下发不应延长/重启 lean');

  // 带头部 WAAPI 的 nod：只统计 headWrap 图层（倾听态 headLife 仍可能按自身节奏播放）
  const nodCalls = () => animCalls.filter((c) => c.target === headWrap).length;
  const n0 = nodCalls();
  rig.apply({ act: 'nod' });                  // dur 900 + 60
  assert.equal(nodCalls(), n0 + 1);
  rig.apply({ act: 'nod' });
  assert.equal(nodCalls(), n0 + 1, 'nod 仍在进行时重复下发不应重新起动画');
  advance(400);
  rig.apply({ act: 'nod' });
  assert.equal(nodCalls(), n0 + 1, '中途重复下发同样不应重启');
  advance(600);                               // 累计 1000ms > 960ms，已收尾
  rig.apply({ act: 'nod' });
  assert.equal(nodCalls(), n0 + 2, '动作收尾后再次下发应允许重新播放');
});

test('P6.9 在途动画被新动画接替时从当前姿态起手，避免瞬间跳回原位', () => {
  const { rig, microWrap, headWrap, setComputedTransform, animCalls } = loadRig();
  setComputedTransform(microWrap, 'matrix(1, 0, 0, 1, 0, 3)');
  rig.apply({ micro: 'nod' });
  const first = animCalls[animCalls.length - 1];
  assert.equal(first.frames[0].transform, 'matrix(1, 0, 0, 1, 0, 3)', '首条动画在无旧动画时也应能读取当前姿态');

  const midPose = 'matrix(0.99, 0.1, -0.1, 0.99, 0, 5)';
  setComputedTransform(microWrap, midPose);
  rig.apply({ micro: 'tilt' });
  const second = animCalls[animCalls.length - 1];
  assert.equal(first.cancelled, true, '旧微动作应被取消');
  assert.equal(second.frames[0].transform, midPose, '新微动作首帧应接住旧动画当前姿态');
  assert.equal(second.frames[1].transform, 'rotate(2.4deg)', '其余关键帧保持不变');
  assert.equal(second.opts.duration, 460);

  // 主动作层同样从当前姿态接续
  setComputedTransform(headWrap, 'matrix(1, 0, 0, 1, 0, 6)');
  rig.apply({ act: 'nod' });
  const a1 = animCalls[animCalls.length - 1];
  setComputedTransform(headWrap, 'matrix(1, 0, 0, 1, 0, 2)');
  rig.apply({ act: 'shake' });
  const a2 = animCalls[animCalls.length - 1];
  assert.equal(a1.cancelled, true);
  assert.equal(a2.frames[0].transform, 'matrix(1, 0, 0, 1, 0, 2)');
});
