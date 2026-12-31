/* hermes-person 前端：WS 客户端 + 聊天窗（P1.4）
 * 协议见 docs/开发计划.md §3.2：
 *   client → server: hello / chat{text} / stop / playback.done{run_id}
 *   server → client: hello.ok{catalog,session_id} / status{state,run_id} / assistant.delta{delta} /
 *                    assistant.done{text} / rig{cmd} / tool{phase,tool,preview?,error?,duration?} / run.error{message}
 */
(function () {
  'use strict';

  const $ = (id) => document.getElementById(id);
  const messagesEl = $('messages');
  const emptyHint = $('emptyHint');
  const form = $('chatForm');
  const input = $('chatInput');
  const sendBtn = $('sendBtn');
  const stopBtn = $('stopBtn');
  const connHint = $('connHint');
  const toolLine = $('toolLine');
  const toolText = $('toolText');

  const HISTORY_KEY = 'hermes-person.history.v1';
  const HISTORY_MAX = 50;

  let ws = null;
  let busy = false;
  let curCharBubble = null;   // 正在流式写入的角色气泡
  let curCharRow = null;
  let toolHideTimer = null;

  /* ---------------- 气泡 ---------------- */
  function removeEmpty() {
    if (emptyHint && emptyHint.parentNode) emptyHint.remove();
  }

  function scrollBottom() {
    messagesEl.scrollTop = messagesEl.scrollHeight;
  }

  function addBubble(who, text) {
    removeEmpty();
    const row = document.createElement('div');
    row.className = 'msg ' + who;
    const b = document.createElement('div');
    b.className = 'bubble';
    b.textContent = text || '';
    row.appendChild(b);
    messagesEl.appendChild(row);
    scrollBottom();
    return { row: row, bubble: b };
  }

  function addSys(text) {
    return addBubble('sys', text);
  }

  /* ---------------- 历史记录（localStorage 最近 50 条） ---------------- */
  function loadHistory() {
    let saved = [];
    try { saved = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch (e) { saved = []; }
    if (!Array.isArray(saved)) return;
    saved.slice(-HISTORY_MAX).forEach(function (m) {
      if (m && (m.who === 'user' || m.who === 'char') && typeof m.text === 'string' && m.text) {
        addBubble(m.who, m.text);
      }
    });
  }

  function saveHistory(who, text) {
    if (!text) return;
    let list = [];
    try { list = JSON.parse(localStorage.getItem(HISTORY_KEY) || '[]'); } catch (e) { list = []; }
    if (!Array.isArray(list)) list = [];
    list.push({ who: who, text: text, ts: Date.now() });
    while (list.length > HISTORY_MAX) list.shift();
    try { localStorage.setItem(HISTORY_KEY, JSON.stringify(list)); } catch (e) { /* 忽略配额/隐私模式 */ }
  }

  /* ---------------- 状态 / 按钮 ---------------- */
  function setBusy(v) {
    busy = !!v;
    stopBtn.disabled = !busy;
  }

  function setConn(text) {
    connHint.textContent = text;
  }

  function finishCharBubble() {
    if (curCharBubble && curCharRow) {
      saveHistory('char', curCharBubble.textContent);
    }
    curCharBubble = null;
    curCharRow = null;
  }

  /* ---------------- 工具行 ---------------- */
  function hideTool() {
    toolLine.hidden = true;
    toolLine.classList.remove('err');
  }

  function showTool(msg) {
    clearTimeout(toolHideTimer);
    toolLine.hidden = false;
    toolLine.classList.toggle('err', !!msg.error);
    if (msg.phase === 'started') {
      const prev = msg.preview ? (' · ' + String(msg.preview).slice(0, 60)) : '';
      toolText.textContent = '工具运行中：' + (msg.tool || '') + prev;
    } else if (msg.error) {
      toolText.textContent = '工具出错：' + (msg.tool || '');
      toolHideTimer = setTimeout(hideTool, 5000);
    } else {
      const d = (typeof msg.duration === 'number') ? (' · ' + msg.duration.toFixed(1) + 's') : '';
      toolText.textContent = '工具完成：' + (msg.tool || '') + d;
      toolHideTimer = setTimeout(hideTool, 2500);
    }
  }

  /* ---------------- 收到服务器消息 ---------------- */
  function onServerMessage(msg) {
    if (!msg || typeof msg !== 'object') return;
    switch (msg.type) {
      case 'hello.ok':
        if (window.rig && msg.catalog) rig.setCatalog(msg.catalog);
        setConn('已连接 · Hermes');
        break;
      case 'status':
        setBusy(msg.state !== 'idle');
        if (msg.state === 'thinking') setConn('思考中…');
        else if (msg.state === 'speaking') setConn('回复中…');
        else setConn('已连接 · Hermes');
        break;
      case 'rig':
        if (window.rig && msg.cmd) rig.apply(msg.cmd);
        break;
      case 'assistant.delta':
        if (!curCharBubble) {
          const r = addBubble('char', '');
          curCharRow = r.row;
          curCharBubble = r.bubble;
        }
        curCharBubble.textContent += (msg.delta || '');
        scrollBottom();
        break;
      case 'assistant.done':
        if (!curCharBubble && msg.text) {
          const r2 = addBubble('char', msg.text);
          curCharRow = r2.row;
          curCharBubble = r2.bubble;
        } else if (curCharBubble && typeof msg.text === 'string' && msg.text) {
          curCharBubble.textContent = msg.text;
        }
        scrollBottom();
        finishCharBubble();
        break;
      case 'tool':
        showTool(msg);
        break;
      case 'run.error':
        addSys('出错了：' + (msg.message || '未知错误'));
        break;
      case 'tts.segment':
        // P1.5 接入音频队列
        break;
      default:
        break;
    }
  }

  /* ---------------- WebSocket ---------------- */
  function connect() {
    const proto = location.protocol === 'https:' ? 'wss' : 'ws';
    ws = new WebSocket(proto + '://' + location.host + '/ws');
    ws.onopen = function () {
      sendBtn.disabled = false;
      ws.send(JSON.stringify({ type: 'hello' }));
    };
    ws.onmessage = function (ev) {
      let msg = null;
      try { msg = JSON.parse(ev.data); } catch (e) { return; }
      onServerMessage(msg);
    };
    ws.onclose = function () {
      sendBtn.disabled = true;
      setConn('连接已断开（刷新页面重连）');
    };
    ws.onerror = function () {
      setConn('连接出错');
    };
  }

  function sendJson(obj) {
    if (!ws || ws.readyState !== WebSocket.OPEN) return false;
    ws.send(JSON.stringify(obj));
    return true;
  }

  /* ---------------- 用户操作 ---------------- */
  function submitChat() {
    const text = (input.value || '').trim();
    if (!text) return;
    if (!sendJson({ type: 'chat', text: text })) {
      addSys('还没连上服务，请稍候再试…');
      return;
    }
    finishCharBubble();           // 上一条未完成的角色气泡归档
    addBubble('user', text);
    saveHistory('user', text);
    input.value = '';
    input.focus();
  }

  form.addEventListener('submit', function (e) {
    e.preventDefault();
    submitChat();
  });

  stopBtn.addEventListener('click', function () {
    sendJson({ type: 'stop' });
    finishCharBubble();
  });

  /* ---------------- 启动 ---------------- */
  loadHistory();
  sendBtn.disabled = true;
  stopBtn.disabled = true;
  connect();
})();
