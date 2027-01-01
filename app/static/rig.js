/* 立绘表演器（从「对话立绘试玩页」抽离）
 *
 * 对外只暴露：window.rig = { apply(cmd), setTalking(bool), setCatalog(c), setMouthLevel(v), setMouthOpen(bool) }
 *   - apply({emote?, act?, fx?, tilt?, listen?})  执行一条表演指令：
 *       P5.1 情绪生命周期：emote 更新“当前底色”并保持到下一次显式 emote；
 *       act 只负责一次性动作（+动作自带 fx），不再覆盖表情底色，动作结束也不自动回 smile；
 *       tilt 会 clamp 到白名单范围并保持；
 *       P6.7 listen:true/false 进入/退出倾听态（只切换 headLife 反馈节奏与动画，不改 emote/act 状态）
 *       P6.9 口型走 #talkMouth 覆盖层（只遮嘴部，不再切整张 talk 脸）；
 *            表情切换叠层交接；在途动画被接替时从当前计算姿态起手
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

  /* P5.3 句级轻量微动作：只动头部、短促、不改表情/状态/特效（P6.5 起走独立 microWrap 图层，可与动作叠加） */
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

  /* P6.5 待机持续生命感：不说话时自动播放的视线（faceGaze 层）与倾听/待机头部微动（headLife 层）。
   * 幅度刻意小于句级 micro / 主动作，且各占独立图层，不会覆盖动作或表情帧。 */
  const LIFE = {
    gazeLeft:  { layer: 'gaze', dur: 1900, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateX(-0.55%) rotate(-0.45deg)', offset:.35},
      {transform:'translateX(-0.55%) rotate(-0.45deg)', offset:.65},
      {transform:'none', offset:1}] },
    gazeRight: { layer: 'gaze', dur: 1900, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateX(0.55%) rotate(0.45deg)', offset:.35},
      {transform:'translateX(0.55%) rotate(0.45deg)', offset:.65},
      {transform:'none', offset:1}] },
    gazeUp:    { layer: 'gaze', dur: 2300, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateY(-0.38%) rotate(-0.6deg)', offset:.35},
      {transform:'translateY(-0.38%) rotate(-0.6deg)', offset:.7},
      {transform:'none', offset:1}] },
    listenNod:  { layer: 'head', dur: 2300, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateY(1.0%) rotate(-0.9deg)', offset:.3},
      {transform:'translateY(0.2%) rotate(-0.2deg)', offset:.55},
      {transform:'none', offset:1}] },
    listenTilt: { layer: 'head', dur: 2800, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'rotate(1.4deg)', offset:.35},
      {transform:'rotate(1.4deg)', offset:.65},
      {transform:'none', offset:1}] },
    listenSway: { layer: 'head', dur: 3000, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'rotate(-1.0deg)', offset:.3},
      {transform:'rotate(1.0deg)', offset:.65},
      {transform:'none', offset:1}] }
  };

  /* P6.7 倾听态反馈：用户说话时在 headLife 层播放比待机更明显、更密的点头/歪头/轻晃；
   * 只动 headLife 独立图层，不改 emote/act 状态，也不遮挡句级 micro/主动作。 */
  const LISTEN = {
    nod:  { dur: 1300, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'translateY(1.6%) rotate(-1.5deg)', offset:.35},
      {transform:'translateY(0.4%) rotate(-0.3deg)', offset:.6},
      {transform:'none', offset:1}] },
    tilt: { dur: 2200, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'rotate(2.0deg)', offset:.32},
      {transform:'rotate(1.4deg)', offset:.66},
      {transform:'none', offset:1}] },
    sway: { dur: 2000, easing: 'ease-in-out', frames: [
      {transform:'none', offset:0},
      {transform:'rotate(-1.4deg) translateY(0.5%)', offset:.28},
      {transform:'rotate(1.2deg) translateY(0.4%)', offset:.62},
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
  const state = { emote: 'smile', act: '待机中', actId: null, tilt: TILT.def,
    talking: false, mouthOpen: false, voice: 0, listening: false };
  let seq = 0;
  let actionTimer = null;
  let bodyTimer = null;
  let activeBody = null;
  let shownExpr = null;
  const leaveTimers = new Map();
  let blinkTimer = null;
  let lifeTimer = null;
  let lifeCount = 0;
  let listenCount = 0;
  let headAnim = null;
  let microAnim = null;
  let lifeAnim = null;
  let gazeAnim = null;
  let catalog = null;

  function cancelAnim(anim) {
    if (anim) { try { anim.cancel(); } catch (err) {} }
    return null;
  }

  /* P6.5 呼吸参数：按当前底色表情更新 CSS 变量（身体层 CSS 动画读取） */
  function applyBreath() {
    const b = BREATH[state.emote] || BREATH.smile;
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
    // P6.9：body 动画由独立 bodyTimer 负责收尾，头动新动作不打断仍在播放的身体动作。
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

  function playAction(id) {
    const A = ACTIONS[id];
    const e = bind();
    if (!A || !e) return;
    // P6.9：同一动作仍在途（如连续模式反复下发 lean 倾听预设）不重启，避免身体/头部抖动
    if (state.actId === id && actionTimer) return;
    clearAction();
    const my = seq;
    if (A.body) {
      ACTION_KEYS.forEach((k) => e.motion.classList.remove('act-' + k));
      void e.motion.offsetWidth;
      e.motion.classList.add('act-' + id);
      activeBody = id;
      clearTimeout(bodyTimer);
      bodyTimer = setTimeout(() => {
        bodyTimer = null;
        if (activeBody === id) {
          e.motion.classList.remove('act-' + id);
          activeBody = null;
        }
      }, A.dur + 20);
    }
    if (A.head && e.headWrap) {
      headAnim = startSmoothAnim(e.headWrap, headAnim, A.head, { duration: A.dur, easing: 'ease-in-out', fill: 'none' });
    }
    state.act = A.label;
    state.actId = id;
    // P5.1：动作只表演身体/头部，不覆盖当前表情底色（显式 emote 由 apply 负责）
    updateStatus();
    if (A.fx) spawnFx(A.fx);
    actionTimer = setTimeout(() => {
      if (my !== seq) return;
      actionTimer = null;
      state.actId = null;
      state.act = '待机中';
      updateStatus();
    }, A.dur + 60);
  }

  function playMicro(id) {
    const M = MICRO[id];
    const e = bind();
    if (!M || !e || !e.microWrap || typeof e.microWrap.animate !== 'function') return false;
    microAnim = startSmoothAnim(e.microWrap, microAnim, M.head, { duration: M.dur, easing: M.easing, fill: 'none' });
    return true;
  }

  /* ===== P6.5 待机生命感（呼吸由 CSS 动画持续驱动，这里负责视线与倾听微动） ===== */
  function canIdleLife() {
    return !state.talking && state.act === '待机中' && state.emote !== 'sleepy';
  }

  function pickLifeKey() {
    if (state.emote === 'thinking') {
      return (lifeCount++ % 2 === 0) ? 'gazeUp' : 'listenTilt';
    }
    const cycle = ['gazeLeft', 'listenNod', 'gazeRight', 'listenTilt', 'listenSway'];
    return cycle[(lifeCount++) % cycle.length];
  }

  function playLifeEvent() {
    const e = bind();
    if (!e) return false;
    const ev = LIFE[pickLifeKey()];
    if (!ev) return false;
    if (ev.layer === 'gaze') {
      if (!e.faceGaze || typeof e.faceGaze.animate !== 'function') return false;
      gazeAnim = startSmoothAnim(e.faceGaze, gazeAnim, ev.frames, { duration: ev.dur, easing: ev.easing, fill: 'none' });
      return true;
    }
    if (!e.headLife || typeof e.headLife.animate !== 'function') return false;
    lifeAnim = startSmoothAnim(e.headLife, lifeAnim, ev.frames, { duration: ev.dur, easing: ev.easing, fill: 'none' });
    return true;
  }

  /* P6.7 倾听态：进入时立即取消在途待机动画，避免侧目/旧微动残留；退出时也清理在途点头 */
  function cancelLifeAnims() {
    lifeAnim = cancelAnim(lifeAnim);
    gazeAnim = cancelAnim(gazeAnim);
  }

  function canListenLife() {
    return state.listening && !state.talking && state.emote !== 'sleepy';
  }

  function playListenEvent() {
    const e = bind();
    if (!e) return false;
    const ev = LISTEN[LISTEN_CYCLE[(listenCount++) % LISTEN_CYCLE.length]];
    if (!ev || !e.headLife || typeof e.headLife.animate !== 'function') return false;
    lifeAnim = startSmoothAnim(e.headLife, lifeAnim, ev.frames, { duration: ev.dur, easing: ev.easing, fill: 'none' });
    return true;
  }

  function scheduleLife() {
    clearTimeout(lifeTimer);
    lifeTimer = null;
    const delay = state.listening ? (1200 + Math.random() * 900) : (2600 + Math.random() * 2000);
    lifeTimer = setTimeout(() => {
      lifeTimer = null;
      if (state.listening) {
        if (canListenLife()) playListenEvent();
      } else if (canIdleLife()) {
        playLifeEvent();
      }
      scheduleLife();
    }, delay);
  }

  /* ===== 对外：apply ===== */
  function apply(cmd) {
    if (!cmd || typeof cmd !== 'object') return false;
    const e = bind();
    if (!e) return false;
    if (typeof cmd.listen === 'boolean' && cmd.listen !== state.listening) {
      state.listening = cmd.listen;
      cancelLifeAnims();
      if (cmd.listen) listenCount = 0;
      scheduleLife();
    }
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
    if (on && state.listening) {
      state.listening = false;
      cancelLifeAnims();
      scheduleLife();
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
    setEmotion('smile');
    scheduleBlink();
    scheduleLife();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }

  window.rig = { apply, setTalking, setCatalog, setMouthLevel, setMouthOpen };
})();
