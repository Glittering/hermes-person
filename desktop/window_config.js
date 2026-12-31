/* P3.2 置顶小窗：Electron 窗口配置纯函数（无 Electron 依赖，node --test 可直测）。
 * 配置目标：420x700 小巧固定窗、无边框、透明、置顶、可拖动、无系统开机自启。
 */
'use strict';

const DEFAULT_APP_URL = 'http://127.0.0.1:8790/';
const WINDOW_SIZE = Object.freeze({ width: 420, height: 700 });

/**
 * 解析小窗要加载的页面 URL：默认加载本地 8790 的 mini 模式；
 * 可用 HERMES_PERSON_URL 覆盖（测试/自定义端口），始终强制带上 mini=1；非法值回退默认。
 */
function resolveStartupUrl(env = process.env) {
  const raw = env && typeof env.HERMES_PERSON_URL === 'string' ? env.HERMES_PERSON_URL.trim() : '';
  let url;
  try {
    url = new URL(raw || DEFAULT_APP_URL);
    if (url.protocol !== 'http:' && url.protocol !== 'https:') throw new Error('unsupported protocol');
  } catch (_) {
    url = new URL(DEFAULT_APP_URL);
  }
  url.searchParams.set('mini', '1');
  return url.toString();
}

/**
 * 构造 BrowserWindow 选项。纯对象（可 JSON 序列化），Electron main 直接用。
 */
function buildWindowOptions({ preload } = {}) {
  if (typeof preload !== 'string' || !preload.trim()) {
    throw new Error('buildWindowOptions requires a preload path');
  }
  return {
    width: WINDOW_SIZE.width,
    height: WINDOW_SIZE.height,
    useContentSize: true,
    frame: false,
    transparent: true,
    backgroundColor: '#00000000',
    hasShadow: false,
    alwaysOnTop: true,
    skipTaskbar: true,
    resizable: false,
    maximizable: false,
    fullscreenable: false,
    minimizable: true,
    movable: true,
    show: false,
    title: '白裙少女 · Hermes 陪伴端',
    webPreferences: {
      preload,
      contextIsolation: true,
      nodeIntegration: false,
      sandbox: true,
      spellcheck: false,
      backgroundThrottling: false,
    },
  };
}

/**
 * 确保不启用系统开机自启：默认什么都不做；若系统里此前已被开启过，显式关掉。
 * 返回是否执行了关闭动作（便于测试/日志）。
 */
function ensureNoAutoStart(app) {
  try {
    if (!app || typeof app.getLoginItemSettings !== 'function') return false;
    const cur = app.getLoginItemSettings();
    if (cur && cur.openAtLogin && typeof app.setLoginItemSettings === 'function') {
      app.setLoginItemSettings({ openAtLogin: false });
      return true;
    }
  } catch (_) {
    /* 平台不支持/权限受限时静默忽略，绝不尝试开启 */
  }
  return false;
}

module.exports = {
  DEFAULT_APP_URL,
  WINDOW_SIZE,
  resolveStartupUrl,
  buildWindowOptions,
  ensureNoAutoStart,
};
