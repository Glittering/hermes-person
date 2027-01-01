/* 立绘表演器（从「对话立绘试玩页」抽离）
 *
 * 对外只暴露：window.rig = { apply(cmd), setTalking(bool), setCatalog(c), setMouthLevel(v), setMouthOpen(bool) }
 *   - apply({emote?, act?, fx?, tilt?, listen?})  执行一条表演指令：
 *       P5.1/P6.11 情绪生命周期：emote 更新“当前底色”并保持到下一次显式 emote（对话级余温回落由 presence.js 管）；
 *       act 只负责一次性动作（+动作自带 fx），不再覆盖表情底色，动作结束也不自动回 smile；
 *       tilt 会 clamp 到白名单范围并保持；
 *       P6.7 listen:true/false 进入/退出倾听态（只切换 headLife 反馈节奏与动画，不改 emote/act 状态）
 *       P6.9 口型走 #talkMouth 覆盖层（只遮嘴部，不再切整张 talk 脸）；
 *            表情切换叠层交接；在途动画被接替时从当前计算姿态起手
 *       P6.10 待机静养（不再自动播放整头 LIFE 动画，headLife 只用于倾听）；
 *             眨眼只取 blink 帧的双眼眼睑蒙版；动作幅度收敛为单次舒缓运动；
 *             身体动作改 WAAPI（BODY_MOTION）平滑接替；头部动作开始时收拢在途 micro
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
    nod:      { label: '点头',     desc: '同意 / 收到',      emote: 'smile',      fx: null,       dur: 820,
                head: [{transform:'none', offset:0},{transform:'translateY(1.4%) rotate(-1.6deg)', offset:.42},{transform:'translateY(0.2%) rotate(-0.25deg)', offset:.72},{transform:'none', offset:1}] },
    shake:    { label: '摇头',     desc: '不同意 / 不知道',  emote: 'speechless', fx: null,       dur: 820,
                head: [{transform:'none', offset:0},{transform:'rotate(-3.4deg)', offset:.22},{transform:'rotate(3.0deg)', offset:.5},{transform:'rotate(-1.5deg)', offset:.74},{transform:'none', offset:1}] },
    tilt:     { label: '歪头',     desc: '好奇 / 疑惑',      emote: 'thinking',   fx: 'question', dur: 1100,
                head: [{transform:'none', offset:0},{transform:'rotate(4deg)', offset:.3},{transform:'rotate(4deg)', offset:.7},{transform:'none', offset:1}] },
    bounce:   { label: '蹦跳',     desc: '开心 / 兴奋',      emote: 'happy',      fx: 'sparkle',  dur: 950,  body: true },
    cheer:    { label: '加油',     desc: '鼓励 / 打气',      emote: 'happy',      fx: 'sparkle',  dur: 1150, body: true },
    surprise: { label: '后仰',     desc: '惊讶 / 吓一跳',    emote: 'surprised',  fx: 'exclaim',  dur: 750,  body: true,
                head: [{transform:'none', offset:0},{transform:'translateY(1.1%) rotate(1.6deg)', offset:.26},{transform:'translateY(.7%) rotate(.9deg)', offset:.62},{transform:'none', offset:1}] },
    shy:      { label: '害羞躲闪', desc: '被夸 / 心动',      emote: 'shy',        fx: 'heart',    dur: 1150, body: true,
                head: [{transform:'none', offset:0},{transform:'rotate(-2.5deg) translateX(-.7%)', offset:.26},{transform:'rotate(-2.5deg) translateX(-.7%)', offset:.7},{transform:'none', offset:1}] },
    think:    { label: '托腮思考', desc: '思考 / 斟酌',      emote: 'thinking',   fx: 'question', dur: 1400,
                head: [{transform:'none', offset:0},{transform:'rotate(-4.2deg) translateY(.7%)', offset:.25},{transform:'rotate(-4.2deg) translateY(.7%)', offset:.78},{transform:'none', offset:1}] },
    lean:     { label: '凑近',     desc: '认真听 / 悄悄话',  emote: 'smile',      fx: null,       dur: 900, body: true },
    sway:     { label: '摇摆',     desc: '开心哼歌 / 得意',  emote: 'happy',      fx: 'music',    dur: 1400, body: true },
    doze:     { label: '打盹',     desc: '犯困 / 晚安',      emote: 'sleepy',     fx: 'zzz',      dur: 2600, body: true,
                head: [{transform:'none', offset:0},{transform:'rotate(2.4deg) translateY(1.1%)', offset:.3},{transform:'rotate(3.4deg) translateY(1.9%)', offset:.65},{transform:'none', offset:1}] },
    peek:     { label: '探头',     desc: '出现 / 上线',      emote: 'smile',      fx: null,       dur: 1100, body: true }
  };

  /* P6.10 身体动作关键帧（WAAPI 驱动，替代原 CSS act-* 类）：
   * 统一走 startSmoothAnim，可读取当前计算矩阵从当前姿态接替，杜绝中途切换时硬跳回 none。
   * 幅度整体较旧版收敛（bounce -34→-20px、cheer -26→-16px、lean 1.09→1.05、sway ±6°→±4°）。 */
  const BODY_MOTION = {
    bounce:   { dur: 950, easing: 'cubic-bezier(.3,.7,.4,1)', frames: [
      {transform:'none', offset:0},
      {transform:'translateY(-20px) scale(1.008,.994)', offset:.2},
      {transform:'translateY(0) scale(.992,1.008)', offset:.4},
      {transform:'translateY(-9px)', offset:.6},
      {transform:'translateY(0) scale(.996,1.004)', offset:.78},
      {transform:'none', offset:1}] },
    cheer:    { dur: 1150, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateY(-16px) rotate(-2.5deg)', offset:.15},
      {transform:'translateY(0) rotate(2deg)', offset:.32},
      {transform:'translateY(-13px) rotate(-2deg)', offset:.48},
      {transform:'translateY(0) rotate(1.2deg)', offset:.64},
      {transform:'translateY(-5px)', offset:.8},
      {transform:'none', offset:1}] },
    surprise: { dur: 750, easing: 'cubic-bezier(.2,.8,.3,1)', frames: [
      {transform:'none', offset:0},
      {transform:'translateY(11px) scale(.982) rotate(1deg)', offset:.26},
      {transform:'translateY(7px) scale(.987) rotate(.6deg)', offset:.6},
      {transform:'none', offset:1}] },
    shy:      { dur: 1150, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateX(-7px) rotate(2.4deg) scale(.98)', offset:.26},
      {transform:'translateX(-7px) rotate(2.4deg) scale(.98)', offset:.7},
      {transform:'none', offset:1}] },
    lean:     { dur: 900, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'scale(1.05) translateY(6px)', offset:.36},
      {transform:'scale(1.05) translateY(6px)', offset:.68},
      {transform:'none', offset:1}] },
    sway:     { dur: 1400, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'rotate(-4deg)', offset:.2},
      {transform:'rotate(4deg)', offset:.4},
      {transform:'rotate(-3.2deg)', offset:.6},
      {transform:'rotate(2.4deg)', offset:.8},
      {transform:'none', offset:1}] },
    doze:     { dur: 2600, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'rotate(2.2deg) translateY(6px)', offset:.3},
      {transform:'rotate(3.4deg) translateY(11px)', offset:.65},
      {transform:'none', offset:1}] },
    peek:     { dur: 1100, easing: 'cubic-bezier(.2,.8,.3,1)', frames: [
      {transform:'translateX(36%) rotate(2.2deg)', opacity:.25, offset:0},
      {transform:'translateX(-2.5%) rotate(-1.2deg)', opacity:1, offset:.55},
      {transform:'none', opacity:1, offset:1}] }
  };

  /* P6.12 闲时小活动：伸懒腰/换坐姿，只走 charMotion 的轻量身体伸展，不改表情/动作状态条，不喷特效。 */
  const IDLE_MOTION = {
    stretch: { dur: 2600, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateY(-5px) scale(1.012) rotate(-.6deg)', offset:.36},
      {transform:'translateY(-5px) scale(1.012) rotate(-.6deg)', offset:.62},
      {transform:'none', offset:1}] }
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

  /* P5.3 句级轻量微动作：只动头部、短促、不改表情/状态/特效（P6.5 起走独立 microWrap 图层，可与动作叠加） */
  const MICRO = {
    nod:  { dur: 360, easing: 'ease-in-out', head: [
      {transform:'none', offset:0},
      {transform:'translateY(1.05%) rotate(-0.85deg)', offset:.42},
      {transform:'translateY(0.15%) rotate(-0.12deg)', offset:.72},
      {transform:'none', offset:1}] },
    tilt: { dur: 460, easing: 'ease-in-out', head: [
      {transform:'none', offset:0},
      {transform:'rotate(1.6deg)', offset:.45},
      {transform:'none', offset:1}] },
    sway: { dur: 520, easing: 'ease-in-out', head: [
      {transform:'none', offset:0},
      {transform:'rotate(-1.1deg)', offset:.3},
      {transform:'rotate(1.1deg)', offset:.65},
      {transform:'none', offset:1}] }
  };

  /* P6.10 倾听态反馈（headLife 只用于倾听时）：幅度较 P6.7 再收敛，待机不再自动播放任何整头 LIFE 动画。
   * 只动 headLife 独立图层，不改 emote/act 状态，也不遮挡句级 micro/主动作。 */
  const LISTEN = {
    nod:  { dur: 1300, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateY(1.0%) rotate(-1.0deg)', offset:.35},
      {transform:'translateY(0.2%) rotate(-0.2deg)', offset:.6},
      {transform:'none', offset:1}] },
    tilt: { dur: 2200, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'rotate(1.5deg)', offset:.32},
      {transform:'rotate(1.0deg)', offset:.66},
      {transform:'none', offset:1}] },
    sway: { dur: 2000, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'rotate(-1.1deg) translateY(0.3%)', offset:.28},
      {transform:'rotate(0.9deg) translateY(0.25%)', offset:.62},
      {transform:'none', offset:1}] }
  };
  const LISTEN_CYCLE = ['nod', 'tilt', 'sway', 'nod', 'tilt'];

  /* P6.5 按表情调节呼吸节奏与幅度（写入 CSS 变量，身体呼吸层单独持有一个 transform） */
  const BREATH = {
    smile:      { dur: '4.8s', y: '-3px' },
    neutral:    { dur: '5.0s', y: '-2.8px' },
    happy:      { dur: '4.2s', y: '-3.4px' },
    shy:        { dur: '4.2s', y: '-3.1px' },
    surprised:  { dur: '4.4s', y: '-3px' },
    sad:        { dur: '5.8s', y: '-2.1px' },
    angry:      { dur: '4.4s', y: '-2.8px' },
    thinking:   { dur: '5.4s', y: '-2.3px' },
    speechless: { dur: '5.0s', y: '-2.6px' },
    sleepy:     { dur: '6.6s', y: '-4.2px' },
    talk:       { dur: '4.4s', y: '-3px' },
    blink:      { dur: '4.8s', y: '-3px' }
  };

  /* P6.10：blink 帧改为只取双眼眼睑的蒙版叠加（见 rig.css），可与所有表情底帧叠加，不再因整脸笑嘴穿帮而限制表情 */
  const BLINKABLE = ['smile', 'neutral', 'happy', 'shy', 'surprised', 'sad', 'angry', 'thinking', 'speechless', 'sleepy', 'talk'];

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
      headLife: stage.querySelector('#headLife'),
      headWrap: stage.querySelector('#headWrap'),
      microWrap: stage.querySelector('#microWrap'),
      faceGaze: stage.querySelector('#faceGaze'),
      mouth: stage.querySelector('#talkMouth'),
      fxLayer: stage.querySelector('#fxLayer'),
      headEls: headEls,
      statusPill: $id('statusPill'),
      statusEmote: $id('statusEmote'),
      statusAct: $id('statusAct')
    };
    return els;
  }

  /* ===== 状态 ===== */
  const state = { emote: 'neutral', act: '待机中', actId: null, tilt: TILT.def,
    talking: false, mouthOpen: false, voice: 0, listening: false };
  let seq = 0;
  let actionTimer = null;
  let bodyTimer = null;
  let activeBody = null;
  let bodyAnim = null;
  let shownExpr = null;
  const leaveTimers = new Map();
  let blinkTimer = null;
  let lifeTimer = null;
  let listenCount = 0;
  let headAnim = null;
  let microAnim = null;
  let microTimer = null;
  let lifeAnim = null;
  let catalog = null;

  function cancelAnim(anim) {
    if (anim) { try { anim.cancel(); } catch (err) {} }
    return null;
  }

  /* P6.5 呼吸参数：按当前底色表情更新 CSS 变量（身体层 CSS 动画读取） */
  function applyBreath() {
    const b = BREATH[state.emote] || BREATH.neutral;
    const style = document.documentElement.style;
    if (!style || typeof style.setProperty !== 'function') return;
    style.setProperty('--breath-dur', b.dur);
    style.setProperty('--breath-y', b.y);
  }

  /* ===== 头部角度（骨骼） ===== */
  function setTilt(v) {
    v = Math.max(TILT.min, Math.min(TILT.max, Math.round(v * 2) / 2));
    state.tilt = v;
    document.documentElement.style.setProperty('--tilt', v);
    return v;
  }

  /* ===== 表情 / 说话帧（P6.9：底帧稳定 + 叠层交接 + 独立口型覆盖层） ===== */
  function clearLeave(expr) {
    const t = leaveTimers.get(expr);
    if (t) { clearTimeout(t); leaveTimers.delete(expr); }
  }

  // 新帧在顶层淡入、旧帧留在下层保持不透明再淡出：避免两张 0.5/0.5 交叉淡入造成整脸发虚/闪一下
  function showBase(expr) {
    const e = bind();
    if (!e) return;
    if (shownExpr === expr) return;
    const prev = shownExpr;
    shownExpr = expr;
    Object.keys(e.headEls).forEach((k) => {
      if (k === 'blink') return;
      const el = e.headEls[k];
      if (k === expr) {
        clearLeave(k);
        el.classList.remove('leaving');
        el.classList.remove('out');
        el.classList.remove('on');
        void el.offsetWidth;
        el.classList.add('on');
      } else if (k === prev && el.classList.contains('on')) {
        clearLeave(k);
        el.classList.remove('on');
        el.classList.add('leaving');
        void el.offsetWidth;
        el.classList.add('out');
        const timer = setTimeout(() => {
          leaveTimers.delete(k);
          el.classList.remove('leaving');
          el.classList.remove('out');
        }, 380);
        leaveTimers.set(k, timer);
      } else {
        clearLeave(k);
        el.classList.remove('on');
        el.classList.remove('leaving');
        el.classList.remove('out');
      }
    });
  }

  function renderHead() {
    const e = bind();
    if (!e) return;
    showBase(state.emote);
    // P6.9：说话只驱动口型覆盖层，底帧始终是当前 emote（嘴型帧不再替换整张脸）
    if (e.mouth) e.mouth.classList.toggle('on', !!(state.talking && state.mouthOpen));
    if (!BLINKABLE.includes(state.emote) && e.headEls.blink) e.headEls.blink.classList.remove('on');
  }

  function setEmotion(id) {
    if (!EMOTIONS[id]) return false;
    if (state.emote !== id) {
      state.emote = id;
      applyBreath();
    }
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
    const blink = e.headEls.blink;
    if (!blink) return;
    // P6.9：眨眼帧叠在底帧之上（z-index 更高），不再撤掉底帧；底帧持续不透明，无闪暗
    blink.classList.add('on');
    setTimeout(() => { blink.classList.remove('on'); }, 120);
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
    // P6.5：micro 在独立 microWrap 图层，不再随动作清除；动作自身只管理 headWrap / body 层。
    // P6.9：body 动画独立 bodyTimer 收尾，头动新动作不打断仍在播放的身体动作。
    // P6.10：身体动作改 WAAPI 后同样独立收尾；同动作幂等避免重复重启。
  }

  function headActionActive() {
    return !!(actionTimer && state.actId && ACTIONS[state.actId] && ACTIONS[state.actId].head);
  }

  // 读取图层当前计算 transform，用于在途动画被接替时“从当前姿态接住”，避免 cancel 瞬间跳回 none
  function readTransform(el) {
    try {
      if (typeof getComputedStyle === 'function') {
        const t = getComputedStyle(el).transform;
        if (t && t !== 'none') return t;
      }
    } catch (err) {}
    return null;
  }

  function startSmoothAnim(el, prev, frames, opts) {
    if (!el || typeof el.animate !== 'function') return null;
    const from = readTransform(el);
    if (prev) cancelAnim(prev);
    let kf = frames;
    if (from) {
      kf = frames.map((f, i) => (i === 0 ? Object.assign({}, f, { transform: from }) : f));
    }
    return el.animate(kf, opts);
  }

  // 头部主动作开始时，把在途 micro 从当前姿态 140ms 收拢回 none，避免两个头部动作叠加成大幅上下抖
  function settleMicro() {
    const e = bind();
    if (!e || !e.microWrap || !microAnim) return;
    clearTimeout(microTimer);
    microTimer = null;
    const settled = startSmoothAnim(e.microWrap, microAnim, [
      {transform:'none', offset:0},
      {transform:'none', offset:1}], { duration: 140, easing: 'ease-out', fill: 'none' });
    microAnim = settled;
    if (!settled) return;
    microTimer = setTimeout(() => {
      if (microAnim === settled) { microAnim = null; microTimer = null; }
    }, 160);
  }

  function playAction(id, silentFx) {
    const A = ACTIONS[id];
    const e = bind();
    if (!A || !e) return;
    // P6.9：同一动作仍在途（如连续模式反复下发 lean 倾听预设）不重启，避免身体/头部抖动
    if (state.actId === id && actionTimer) return;
    clearAction();
    const my = seq;
    if (A.head) {
      settleMicro();               // 在途句级微动作先收拢，不与头部主动作叠加
      cancelLifeAnims();           // 倾听反馈让位给主动作，动作结束后由倾听循环自然接续
    }
    const BM = BODY_MOTION[id];
    if (A.body && BM && e.motion && typeof e.motion.animate === 'function') {
      bodyAnim = startSmoothAnim(e.motion, bodyAnim, BM.frames, { duration: BM.dur, easing: BM.easing, fill: 'none' });
      activeBody = id;
      clearTimeout(bodyTimer);
      bodyTimer = setTimeout(() => {
        bodyTimer = null;
        if (activeBody === id) {
          activeBody = null;
          bodyAnim = null;
        }
      }, BM.dur + 20);
    }
    if (A.head && e.headWrap) {
      headAnim = startSmoothAnim(e.headWrap, headAnim, A.head, { duration: A.dur, easing: 'ease-in-out', fill: 'none' });
    }
    state.act = A.label;
    state.actId = id;
    // P5.1：动作只表演身体/头部，不覆盖当前表情底色（显式 emote 由 apply 负责）
    updateStatus();
    if (A.fx && !silentFx) spawnFx(A.fx);
    actionTimer = setTimeout(() => {
      if (my !== seq) return;
      actionTimer = null;
      state.actId = null;
      state.act = '待机中';
      updateStatus();
    }, A.dur + 60);
  }

  function playIdleMotion(id) {
    const IM = IDLE_MOTION[id];
    const e = bind();
    if (!IM || !e || !e.motion || typeof e.motion.animate !== 'function') return false;
    if (state.talking || state.listening || actionTimer || activeBody) return false;
    bodyAnim = startSmoothAnim(e.motion, bodyAnim, IM.frames, { duration: IM.dur, easing: IM.easing, fill: 'none' });
    activeBody = 'idle:' + id;
    clearTimeout(bodyTimer);
    bodyTimer = setTimeout(() => {
      bodyTimer = null;
      if (activeBody === 'idle:' + id) {
        activeBody = null;
        bodyAnim = null;
      }
    }, IM.dur + 20);
    return true;
  }

  // 用户一有互动：立刻收掉闲时小活动占用的头/身动画，不把打盹/托腮残影带进回应
  function stopIdlePresentation() {
    if (actionTimer) {
      clearAction();
      headAnim = cancelAnim(headAnim);
      clearTimeout(bodyTimer);
      bodyTimer = null;
      bodyAnim = cancelAnim(bodyAnim);
      activeBody = null;
      state.actId = null;
      state.act = '待机中';
      updateStatus();
      return;
    }
    if (activeBody && activeBody.indexOf('idle:') === 0) {
      clearTimeout(bodyTimer);
      bodyTimer = null;
      bodyAnim = cancelAnim(bodyAnim);
      activeBody = null;
    }
  }

  function playMicro(id) {
    const M = MICRO[id];
    const e = bind();
    if (!M || !e || !e.microWrap || typeof e.microWrap.animate !== 'function') return false;
    // P6.10：头部主动作在途时抑制新 micro，避免两个头部图层叠加成连续上下点头
    if (headActionActive()) return false;
    clearTimeout(microTimer);
    microTimer = null;
    microAnim = startSmoothAnim(e.microWrap, microAnim, M.head, { duration: M.dur, easing: M.easing, fill: 'none' });
    const cur = microAnim;
    if (cur) {
      microTimer = setTimeout(() => {
        if (microAnim === cur) { microAnim = null; microTimer = null; }
      }, M.dur + 20);
    }
    return true;
  }

  /* ===== P6.10 倾听态生命感（待机静养：不再自动播放整头 LIFE 动画，headLife 只留给倾听） ===== */
  function cancelLifeAnims() {
    lifeAnim = cancelAnim(lifeAnim);
  }

  function canListenLife() {
    return state.listening && !state.talking && state.emote !== 'sleepy' && !headActionActive();
  }

  function playListenEvent() {
    const e = bind();
    if (!e) return false;
    const ev = LISTEN[LISTEN_CYCLE[(listenCount++) % LISTEN_CYCLE.length]];
    if (!ev || !e.headLife || typeof e.headLife.animate !== 'function') return false;
    lifeAnim = startSmoothAnim(e.headLife, lifeAnim, ev.frames, { duration: ev.dur, easing: ev.easing, fill: 'none' });
    return true;
  }

  function scheduleListen() {
    clearTimeout(lifeTimer);
    lifeTimer = null;
    if (!state.listening) return;
    const delay = 1200 + Math.random() * 900;
    lifeTimer = setTimeout(() => {
      lifeTimer = null;
      if (!state.listening) return;
      if (canListenLife()) playListenEvent();
      scheduleListen();
    }, delay);
  }

  function stopListenLoop() {
    clearTimeout(lifeTimer);
    lifeTimer = null;
  }

  /* ===== 对外：apply ===== */
  function apply(cmd) {
    if (!cmd || typeof cmd !== 'object') return false;
    const e = bind();
    if (!e) return false;
    if (typeof cmd.listen === 'boolean' && cmd.listen !== state.listening) {
      state.listening = cmd.listen;
      cancelLifeAnims();
      stopListenLoop();
      if (cmd.listen) {
        listenCount = 0;
        scheduleListen();
      }
    }
    if (cmd.tilt !== undefined && cmd.tilt !== null && cmd.tilt !== '' && !isNaN(Number(cmd.tilt))) {
      setTilt(Number(cmd.tilt));
    }
    const act = (typeof cmd.act === 'string' && ACTIONS[cmd.act]) ? cmd.act : null;
    const emote = (typeof cmd.emote === 'string' && EMOTIONS[cmd.emote]) ? cmd.emote : null;
    const silentFx = cmd.fx === null;   // P6.12：显式 fx:null 只压制动作自带特效（闲时活动不弹疑问符/zzz）
    if (emote) {
      setEmotion(emote);
    }
    if (act) {
      playAction(act, silentFx);   // 动作不改表情；也不取消正在进行的动作收尾逻辑
    }
    const fxList = Array.isArray(cmd.fx) ? cmd.fx : (cmd.fx ? [cmd.fx] : []);
    fxList.forEach((f) => { if (FX[f]) spawnFx(f); });
    if (cmd.idle === 'stop') {
      stopIdlePresentation();
    } else if (typeof cmd.idle === 'string' && IDLE_MOTION[cmd.idle]) {
      playIdleMotion(cmd.idle);
    }
    const micro = (typeof cmd.micro === 'string' && MICRO[cmd.micro]) ? cmd.micro : null;
    if (micro) playMicro(micro);
    updateStatus();
    return true;
  }

  /* ===== 对外：setTalking / setMouthOpen / setMouthLevel（P2.3） ===== */
  function setTalking(on) {
    on = !!on;
    if (state.talking === on) return;
    if (on) {
      state.listening = false;
      cancelLifeAnims();       // P6.10：进入说话无条件取消在途倾听/待机头部动画，避免拖进开场
      stopListenLoop();
    }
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
    applyBreath();
    setEmotion('neutral');
    scheduleBlink();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.rig = { apply, setTalking, setCatalog, setMouthLevel, setMouthOpen };
})();
