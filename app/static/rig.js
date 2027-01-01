/* 立绘表演器（从「对话立绘试玩页」抽离）
 *
 * 对外只暴露：window.rig = { apply(cmd), setTalking(bool), setCatalog(c), setMouthLevel(v), setMouthOpen(bool) }
 *   - apply({emote?, act?, fx?, tilt?})  执行一条表演指令：
 *       P5.1 情绪生命周期：emote 更新“当前底色”并保持到下一次显式 emote；
 *       act 只负责一次性动作（+动作自带 fx），不再覆盖表情底色，动作结束也不自动回 smile；
 *       tilt 会 clamp 到白名单范围并保持
 *   - setTalking(true/false)              说话会话开/关：true 默认张嘴（无音量驱动时保持 talk 帧，兼容旧行为），
 *                                         false 恢复 base emote；会话期间眨眼基线照常（P2.3）
 *   - setMouthOpen(bool)                  音量驱动口型（P2.3）：说话中 true→talk 帧，false→base emote 帧
 *   - setMouthLevel(v 0..1)               写 CSS 变量 --voice：说话中 #charMotion 轻微跟随（scale/translateY）
 *   - setCatalog(c)                       接收 /api/catalog（目前只同步 tilt 范围）
 *
 * EMOTIONS / ACTIONS / FX / TILT 常量必须与 app/catalog.py 双向一致（test_catalog_consistency.py 守护）。
 */
(function () {
  'use strict';

  /* ===== 数据定义（与 app/catalog.py 一致） ===== */
  const EMOTIONS = {
    smile:      { label: '微笑' },
    neutral:    { label: '平静' },
    happy:      { label: '开心' },
    shy:        { label: '害羞' },
    surprised:  { label: '惊讶' },
    sad:        { label: '难过' },
    angry:      { label: '生气' },
    thinking:   { label: '思考' },
    speechless: { label: '无语' },
    sleepy:     { label: '困倦' },
    talk:       { label: '说话' },
    blink:      { label: '眨眼' }
  };

  /* 头部骨骼角度：-10 = 扶正（默认），0 = 原图姿势，正值 = 更歪 */
  const TILT = { min: -16, max: 6, def: -10 };

  /* 动作：body=整身 CSS 动作类；head=头部骨骼关键帧（绕颈部支点，WAAPI） */
  const ACTIONS = {
    nod:      { label: '点头',     desc: '同意 / 收到',      emote: 'smile',      fx: null,       dur: 900,
                head: [{transform:'none', offset:0},{transform:'translateY(2.4%) rotate(-2.6deg)', offset:.22},{transform:'none', offset:.44},{transform:'translateY(2.4%) rotate(-2.6deg)', offset:.66},{transform:'none', offset:1}] },
    shake:    { label: '摇头',     desc: '不同意 / 不知道',  emote: 'speechless', fx: null,       dur: 700,
                head: [{transform:'none', offset:0},{transform:'rotate(-4.6deg)', offset:.15},{transform:'rotate(4.6deg)', offset:.35},{transform:'rotate(-3.5deg)', offset:.55},{transform:'rotate(2.6deg)', offset:.75},{transform:'none', offset:1}] },
    tilt:     { label: '歪头',     desc: '好奇 / 疑惑',      emote: 'thinking',   fx: 'question', dur: 1100,
                head: [{transform:'none', offset:0},{transform:'rotate(5deg)', offset:.3},{transform:'rotate(5deg)', offset:.7},{transform:'none', offset:1}] },
    bounce:   { label: '蹦跳',     desc: '开心 / 兴奋',      emote: 'happy',      fx: 'sparkle',  dur: 950,  body: true },
    cheer:    { label: '加油',     desc: '鼓励 / 打气',      emote: 'happy',      fx: 'sparkle',  dur: 1150, body: true },
    surprise: { label: '后仰',     desc: '惊讶 / 吓一跳',    emote: 'surprised',  fx: 'exclaim',  dur: 750,  body: true,
                head: [{transform:'none', offset:0},{transform:'translateY(1.6%) rotate(2.2deg)', offset:.25},{transform:'translateY(1%) rotate(1.2deg)', offset:.6},{transform:'none', offset:1}] },
    shy:      { label: '害羞躲闪', desc: '被夸 / 心动',      emote: 'shy',        fx: 'heart',    dur: 1150, body: true,
                head: [{transform:'none', offset:0},{transform:'rotate(-3.6deg) translateX(-1%)', offset:.25},{transform:'rotate(-3.6deg) translateX(-1%)', offset:.7},{transform:'none', offset:1}] },
    think:    { label: '托腮思考', desc: '思考 / 斟酌',      emote: 'thinking',   fx: 'question', dur: 1500,
                head: [{transform:'none', offset:0},{transform:'rotate(-5.5deg) translateY(1%)', offset:.25},{transform:'rotate(-5.5deg) translateY(1%)', offset:.78},{transform:'none', offset:1}] },
    lean:     { label: '凑近',     desc: '认真听 / 悄悄话',  emote: 'smile',      fx: null,       dur: 1000, body: true },
    sway:     { label: '摇摆',     desc: '开心哼歌 / 得意',  emote: 'happy',      fx: 'music',    dur: 1500, body: true },
    doze:     { label: '打盹',     desc: '犯困 / 晚安',      emote: 'sleepy',     fx: 'zzz',      dur: 2600, body: true,
                head: [{transform:'none', offset:0},{transform:'rotate(3.5deg) translateY(1.6%)', offset:.3},{transform:'rotate(5.2deg) translateY(2.6%)', offset:.65},{transform:'none', offset:1}] },
    peek:     { label: '探头',     desc: '出现 / 上线',      emote: 'smile',      fx: null,       dur: 1100, body: true }
  };

  const FX = {
    heart:    { char: '💗', n: 3 },
    sparkle:  { char: '✨', n: 5 },
    sweat:    { char: '💧', n: 1 },
    question: { char: '❓', n: 2 },
    exclaim:  { char: '❗', n: 1 },
    anger:    { char: '💢', n: 1 },
    zzz:      { char: '💤', n: 3 },
    music:    { char: '🎵', n: 3 },
    flower:   { char: '🌸', n: 4 }
  };

  /* P5.3 句级轻量微动作：只动头部、短促、不改表情/状态/特效；主动作进行中跳过 */
  const MICRO = {
    nod:  { dur: 320, easing: 'ease-in-out', head: [
      {transform:'none', offset:0},
      {transform:'translateY(1.5%) rotate(-1.2deg)', offset:.4},
      {transform:'none', offset:1}] },
    tilt: { dur: 460, easing: 'ease-in-out', head: [
      {transform:'none', offset:0},
      {transform:'rotate(2.4deg)', offset:.45},
      {transform:'none', offset:1}] },
    sway: { dur: 520, easing: 'ease-in-out', head: [
      {transform:'none', offset:0},
      {transform:'rotate(-1.6deg)', offset:.3},
      {transform:'rotate(1.6deg)', offset:.65},
      {transform:'none', offset:1}] }
  };

  const BLINKABLE = ['smile', 'neutral', 'talk', 'thinking']; // 其他表情闭眼帧不匹配，跳过

  /* ===== DOM 绑定 ===== */
  const $id = (id) => document.getElementById(id);
  let els = null;

  function bind() {
    if (els) return els;
    const stage = $id('stage');
    if (!stage) return null;
    const headEls = {};
    stage.querySelectorAll('.head').forEach((el) => { headEls[el.dataset.expr] = el; });
    els = {
      stage: stage,
      motion: stage.querySelector('#charMotion'),
      headWrap: stage.querySelector('#headWrap'),
      fxLayer: stage.querySelector('#fxLayer'),
      headEls: headEls,
      statusPill: $id('statusPill'),
      statusEmote: $id('statusEmote'),
      statusAct: $id('statusAct')
    };
    return els;
  }

  /* ===== 状态 ===== */
  const state = { emote: 'smile', act: '待机中', tilt: TILT.def,
    talking: false, mouthOpen: false, voice: 0 };
  let seq = 0;
  let actionTimer = null;
  let blinkTimer = null;
  let headAnim = null;
  let microAnim = null;
  let catalog = null;

  /* ===== 头部角度（骨骼） ===== */
  function setTilt(v) {
    v = Math.max(TILT.min, Math.min(TILT.max, Math.round(v * 2) / 2));
    state.tilt = v;
    document.documentElement.style.setProperty('--tilt', v);
    return v;
  }

  /* ===== 表情 / 说话帧 ===== */
  function renderHead() {
    const e = bind();
    if (!e) return;
    // P2.3：说话会话中由音量驱动张嘴（talk 帧）/ 闭嘴（base emote 帧）
    const show = state.talking ? (state.mouthOpen ? 'talk' : state.emote) : state.emote;
    Object.keys(e.headEls).forEach((k) => e.headEls[k].classList.toggle('on', k === show));
  }

  function setEmotion(id) {
    if (!EMOTIONS[id]) return false;
    state.emote = id;
    renderHead();
    updateStatus();
    return true;
  }

  function updateStatus() {
    const e = bind();
    if (!e) return;
    if (e.statusEmote && EMOTIONS[state.emote]) {
      e.statusEmote.textContent = EMOTIONS[state.emote].label + ' ' + state.emote;
    }
    if (e.statusAct) {
      e.statusAct.textContent = state.act === '待机中' ? ('头部 ' + state.tilt + '°') : ('动作：' + state.act);
    }
    if (e.statusPill) e.statusPill.classList.toggle('acting', state.act !== '待机中');
  }

  /* ===== 自动眨眼（P2.3：说话中也保持眨眼基线，张嘴/闭嘴上叠加 120ms 眨眼帧） ===== */
  function scheduleBlink() {
    clearTimeout(blinkTimer);
    blinkTimer = null;
    blinkTimer = setTimeout(() => {
      doBlink();
      scheduleBlink();
    }, 2400 + Math.random() * 2600);
  }

  function doBlink() {
    const e = bind();
    if (!e) return;
    if (!BLINKABLE.includes(state.emote)) return;
    const showExpr = state.talking ? (state.mouthOpen ? 'talk' : state.emote) : state.emote;
    const cur = e.headEls[showExpr];
    const blink = e.headEls.blink;
    if (!cur || !blink) return;
    blink.classList.add('on');
    cur.classList.remove('on');
    setTimeout(() => {
      blink.classList.remove('on');
      renderHead(); // 眨眼期间状态可能变了（说话/闭嘴/切表情），按当前状态还原
    }, 120);
  }

  /* ===== 特效 ===== */
  function spawnFx(type) {
    const e = bind();
    const cfg = FX[type];
    if (!e || !cfg || !e.fxLayer) return;
    for (let i = 0; i < cfg.n; i++) {
      const s = document.createElement('span');
      s.className = 'fx-item';
      s.textContent = cfg.char;
      s.style.left = (24 + Math.random() * 50) + '%';
      s.style.top = (20 + Math.random() * 34) + '%';
      s.style.fontSize = (24 + Math.random() * 14) + 'px';
      s.style.animationDelay = (i * 0.13) + 's';
      e.fxLayer.appendChild(s);
      setTimeout(() => s.remove(), 1900 + i * 130);
    }
  }

  /* ===== 动作 ===== */
  const ACTION_KEYS = Object.keys(ACTIONS);

  function clearAction() {
    seq++;
    clearTimeout(actionTimer);
    actionTimer = null;
    if (microAnim) { try { microAnim.cancel(); } catch (err) {} microAnim = null; }
  }

  function playAction(id) {
    const A = ACTIONS[id];
    const e = bind();
    if (!A || !e) return;
    clearAction();
    const my = seq;
    ACTION_KEYS.forEach((k) => e.motion.classList.remove('act-' + k));
    void e.motion.offsetWidth;
    if (A.body) e.motion.classList.add('act-' + id);
    if (headAnim) { try { headAnim.cancel(); } catch (err) {} headAnim = null; }
    if (A.head && e.headWrap && e.headWrap.animate) {
      headAnim = e.headWrap.animate(A.head, { duration: A.dur, easing: 'ease-in-out', fill: 'none' });
    }
    state.act = A.label;
    // P5.1：动作只表演身体/头部，不覆盖当前表情底色（显式 emote 由 apply 负责）
    updateStatus();
    if (A.fx) spawnFx(A.fx);
    actionTimer = setTimeout(() => {
      if (my !== seq) return;
      actionTimer = null;
      if (A.body) e.motion.classList.remove('act-' + id);
      state.act = '待机中';
      updateStatus();
    }, A.dur + 60);
  }

  function playMicro(id) {
    const M = MICRO[id];
    const e = bind();
    if (!M || !e || !e.headWrap || typeof e.headWrap.animate !== 'function') return false;
    if (state.act !== '待机中') return false;          // 主表演优先，不和动作抢头部骨骼
    if (microAnim) { try { microAnim.cancel(); } catch (err) {} microAnim = null; }
    microAnim = e.headWrap.animate(M.head, { duration: M.dur, easing: M.easing, fill: 'none' });
    return true;
  }

  /* ===== 对外：apply ===== */
  function apply(cmd) {
    if (!cmd || typeof cmd !== 'object') return false;
    const e = bind();
    if (!e) return false;
    if (cmd.tilt !== undefined && cmd.tilt !== null && cmd.tilt !== '' && !isNaN(Number(cmd.tilt))) {
      setTilt(Number(cmd.tilt));
    }
    const act = (typeof cmd.act === 'string' && ACTIONS[cmd.act]) ? cmd.act : null;
    const emote = (typeof cmd.emote === 'string' && EMOTIONS[cmd.emote]) ? cmd.emote : null;
    if (emote) {
      setEmotion(emote);
    }
    if (act) {
      playAction(act);             // 动作不改表情；也不取消正在进行的动作收尾逻辑
    }
    const fxList = Array.isArray(cmd.fx) ? cmd.fx : (cmd.fx ? [cmd.fx] : []);
    fxList.forEach((f) => { if (FX[f]) spawnFx(f); });
    const micro = (typeof cmd.micro === 'string' && MICRO[cmd.micro]) ? cmd.micro : null;
    if (micro) playMicro(micro);
    updateStatus();
    return true;
  }

  /* ===== 对外：setTalking / setMouthOpen / setMouthLevel（P2.3） ===== */
  function setTalking(on) {
    on = !!on;
    if (state.talking === on) return;
    state.talking = on;
    state.mouthOpen = on;          // 进入说话会话先默认张嘴；音量驱动器每帧会按 RMS 校正
    renderHead();
    scheduleBlink();               // 说话中继续眨眼基线（不再暂停）
  }

  function setMouthOpen(on) {
    on = !!on;
    if (state.mouthOpen === on) return;
    state.mouthOpen = on;
    if (state.talking) renderHead();
  }

  function setMouthLevel(v) {
    v = Number(v);
    if (!isFinite(v)) v = 0;
    v = Math.max(0, Math.min(1, Math.round(v * 1000) / 1000));
    if (v === state.voice) return;
    state.voice = v;
    document.documentElement.style.setProperty('--voice', String(v));
  }

  /* ===== 对外：setCatalog ===== */
  function setCatalog(c) {
    if (!c || typeof c !== 'object') return;
    catalog = c;
    if (c.tilt && Number.isFinite(c.tilt.min) && Number.isFinite(c.tilt.max)) {
      TILT.min = Number(c.tilt.min);
      TILT.max = Number(c.tilt.max);
      if (Number.isFinite(c.tilt.def)) TILT.def = Number(c.tilt.def);
    }
  }

  /* ===== 启动 ===== */
  function init() {
    const e = bind();
    if (!e) return;
    setTilt(TILT.def);
    setEmotion('smile');
    scheduleBlink();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.rig = { apply, setTalking, setCatalog, setMouthLevel, setMouthOpen };
})();
