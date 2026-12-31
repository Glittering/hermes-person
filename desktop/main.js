/* P3.2 置顶小窗 Electron 主进程：
 * - 窗口：420x700、frame:false、transparent、alwaysOnTop、不可缩放、可拖动（页面 CSS -webkit-app-region: drag）
 * - 加载：http://127.0.0.1:8790/?mini=1（HERMES_PERSON_URL 可覆盖）
 * - 服务未启动：自动回退 desktop/offline.html，页面内轮询 /api/health，就绪后自动跳回应用
 * - 窗口控制：preload 桥接 IPC 'desktop:minimize' / 'desktop:close'
 * - 无系统开机自启：ensureNoAutoStart 只关不开；关窗即 app.quit()，不留后台
 */
'use strict';

const path = require('path');
const { app, BrowserWindow, ipcMain, shell } = require('electron');
const { resolveStartupUrl, buildWindowOptions, ensureNoAutoStart } = require('./window_config');

let mainWindow = null;

function createWindow() {
  if (mainWindow && !mainWindow.isDestroyed()) return mainWindow;

  const appUrl = resolveStartupUrl(process.env);
  const win = new BrowserWindow(buildWindowOptions({
    preload: path.join(__dirname, 'preload.js'),
  }));
  mainWindow = win;
  // 显式置顶到 floating 层，保证在普通窗口/全屏应用之上；不改变窗口大小与透明度
  win.setAlwaysOnTop(true, 'floating');

  win.on('ready-to-show', () => {
    if (!win.isDestroyed()) win.show();
  });
  win.on('closed', () => {
    if (mainWindow === win) mainWindow = null;
  });

  // 外部链接交给系统浏览器，不在小窗内打开新窗口
  win.webContents.setWindowOpenHandler(({ url }) => {
    if (/^https?:\/\//i.test(url)) shell.openExternal(url);
    return { action: 'deny' };
  });

  let offlineShown = false;
  function showOffline() {
    if (win.isDestroyed() || offlineShown) return;
    offlineShown = true;
    win.loadFile(path.join(__dirname, 'offline.html'), { query: { url: appUrl } }).catch(() => {});
  }

  win.webContents.on('did-fail-load', (_event, errorCode, _desc, _validatedURL, isMainFrame) => {
    // -3 = ERR_ABORTED（正常导航被另一次导航打断），不算加载失败
    if (isMainFrame && errorCode !== -3) showOffline();
  });
  win.webContents.on('did-finish-load', () => {
    if (win.isDestroyed()) return;
    if (win.webContents.getURL().startsWith('http')) offlineShown = false;
    if (!win.isVisible()) win.show();
  });

  win.loadURL(appUrl).catch(() => {});
  return win;
}

function registerIpc() {
  ipcMain.on('desktop:minimize', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (win && !win.isDestroyed()) win.minimize();
  });
  ipcMain.on('desktop:close', (event) => {
    const win = BrowserWindow.fromWebContents(event.sender);
    if (win && !win.isDestroyed()) win.close();
  });
}

function bootstrap() {
  if (!app.requestSingleInstanceLock()) {
    app.quit();
    return;
  }
  app.on('second-instance', () => {
    if (!mainWindow || mainWindow.isDestroyed()) return;
    if (mainWindow.isMinimized()) mainWindow.restore();
    mainWindow.show();
    mainWindow.focus();
  });
  app.whenReady().then(() => {
    ensureNoAutoStart(app);
    registerIpc();
    createWindow();
  });
  app.on('window-all-closed', () => {
    app.quit();
  });
}

if (require.main === module) bootstrap();

module.exports = { bootstrap, createWindow };
