/* P3.2 置顶小窗（Electron 壳）纯逻辑 + 文件契约单测（node --test）。
 * 运行：node --test app/tests/test_p32_desktop.js
 */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { spawnSync } = require('node:child_process');

const ROOT = path.resolve(__dirname, '..', '..');
const DESKTOP = path.join(ROOT, 'desktop');
const CONFIG_PATH = path.join(DESKTOP, 'window_config.js');
const MAIN_PATH = path.join(DESKTOP, 'main.js');
const PRELOAD_PATH = path.join(DESKTOP, 'preload.js');
const OFFLINE_PATH = path.join(DESKTOP, 'offline.html');
const PKG_PATH = path.join(DESKTOP, 'package.json');

function read(file) {
  return fs.readFileSync(file, 'utf8');
}

function loadConfig() {
  // 红测阶段文件可能尚不存在：直接 require 让失败信息明确指向缺失的 window_config.js
  return require(CONFIG_PATH);
}

test('window_config: 默认启动 URL 指向 8790 并带 mini=1，允许 HERMES_PERSON_URL 覆盖且保留原 query', () => {
  const cfg = loadConfig();
  assert.equal(cfg.DEFAULT_APP_URL, 'http://127.0.0.1:8790/');
  assert.equal(cfg.resolveStartupUrl({}), 'http://127.0.0.1:8790/?mini=1');
  assert.equal(cfg.resolveStartupUrl({ HERMES_PERSON_URL: 'http://127.0.0.1:9000/foo?x=1' }),
    'http://127.0.0.1:9000/foo?x=1&mini=1');
  // 非法地址回退默认，不抛异常
  assert.equal(cfg.resolveStartupUrl({ HERMES_PERSON_URL: 'not a url' }), 'http://127.0.0.1:8790/?mini=1');
  // 空白值也回退默认
  assert.equal(cfg.resolveStartupUrl({ HERMES_PERSON_URL: '   ' }), 'http://127.0.0.1:8790/?mini=1');
});

test('window_config: buildWindowOptions 固定为无边框 + 透明 + 置顶 + 小巧不可缩放 + 安全 preload', () => {
  const cfg = loadConfig();
  const preload = '/tmp/desktop/preload.js';
  const opts = cfg.buildWindowOptions({ preload });
  assert.equal(opts.width, 420);
  assert.equal(opts.height, 700);
  assert.equal(opts.useContentSize, true);
  assert.equal(opts.frame, false);
  assert.equal(opts.transparent, true);
  assert.equal(opts.backgroundColor, '#00000000');
  assert.equal(opts.hasShadow, false);
  assert.equal(opts.alwaysOnTop, true);
  assert.equal(opts.skipTaskbar, true);
  assert.equal(opts.resizable, false);
  assert.equal(opts.maximizable, false);
  assert.equal(opts.fullscreenable, false);
  assert.equal(opts.minimizable, true);
  assert.equal(opts.movable, true);
  assert.equal(opts.show, false);
  assert.equal(typeof opts.title, 'string');
  assert.ok(opts.title.length > 0);
  assert.deepEqual(opts.webPreferences, {
    preload,
    contextIsolation: true,
    nodeIntegration: false,
    sandbox: true,
    spellcheck: false,
    backgroundThrottling: false,
  });
  // 传给 Electron 的必须是纯对象（可 JSON 序列化，不含函数/undefined）
  assert.deepEqual(JSON.parse(JSON.stringify(opts)), opts);
  // 不传 preload 时构造函数应抛错，避免静默创建没有桥接的窗口
  assert.throws(() => cfg.buildWindowOptions({}), /preload/i);
});

test('window_config: ensureNoAutoStart 不开启开机自启；若此前被开启则显式关闭；异常吞掉', () => {
  const cfg = loadConfig();
  const calls = [];
  const offApp = {
    getLoginItemSettings: () => ({ openAtLogin: false }),
    setLoginItemSettings: (v) => calls.push(v),
  };
  assert.equal(cfg.ensureNoAutoStart(offApp), false);
  assert.deepEqual(calls, [], '默认关闭时不应写登录项');

  const onApp = {
    getLoginItemSettings: () => ({ openAtLogin: true }),
    setLoginItemSettings: (v) => calls.push(v),
  };
  assert.equal(cfg.ensureNoAutoStart(onApp), true);
  assert.deepEqual(calls, [{ openAtLogin: false }]);

  // 老 Electron/测试替身缺少 API 或抛异常时不崩
  assert.equal(cfg.ensureNoAutoStart({}), false);
  assert.equal(cfg.ensureNoAutoStart({ getLoginItemSettings: () => { throw new Error('boom'); } }), false);
  assert.equal(cfg.ensureNoAutoStart(null), false);
});

test('main.js: 使用配置建窗、IPC 控制窗口、崩溃/失败回退 offline、关窗即退出、不注册开机自启', () => {
  const cfg = loadConfig();
  assert.equal(typeof cfg.buildWindowOptions, 'function');
  assert.ok(fs.existsSync(MAIN_PATH), 'desktop/main.js 不存在');
  const src = read(MAIN_PATH);
  assert.match(src, /require\(['"]\.\/window_config['"]\)/);
  assert.match(src, /buildWindowOptions/);
  assert.match(src, /resolveStartupUrl/);
  assert.match(src, /ensureNoAutoStart/);
  assert.match(src, /requestSingleInstanceLock/);
  assert.match(src, /second-instance/);
  assert.match(src, /ready-to-show/);
  assert.match(src, /setAlwaysOnTop\(\s*true/);
  assert.match(src, /ipcMain\.on\(\s*['"]desktop:minimize['"]/);
  assert.match(src, /ipcMain\.on\(\s*['"]desktop:close['"]/);
  assert.match(src, /BrowserWindow\.fromWebContents\(/);
  assert.match(src, /did-fail-load/);
  assert.match(src, /offline\.html/);
  assert.match(src, /window-all-closed/);
  // 关窗即退出（包括 macOS）——用 app.quit() 收尾，不残留后台
  assert.match(src, /window-all-closed[\s\S]{0,160}app\.quit\(\)/);
  // 明确禁止任何地方启用开机自启
  assert.doesNotMatch(src, /openAtLogin\s*:\s*true/);
  assert.doesNotMatch(src, /setLoginItemSettings\(\s*\{\s*openAtLogin\s*:\s*true/);
  assert.doesNotMatch(src, /auto-?launch/i);
  assert.doesNotMatch(src, /setLoginItemSettings\(\s*\{\s*openAtLogin\s*:\s*false\s*\}\s*\)\s*;?\s*\/\/\s*enable/i);
});

test('preload.js: contextBridge 仅暴露 isDesktop/platform/minimize/close，并在 DOM 就绪时标记 is-electron', () => {
  assert.ok(fs.existsSync(PRELOAD_PATH), 'desktop/preload.js 不存在');
  const src = read(PRELOAD_PATH);
  assert.match(src, /require\(['"]electron['"]\)/);
  assert.match(src, /contextBridge\.exposeInMainWorld\(\s*['"]hermesDesktop['"]/);
  assert.match(src, /isDesktop\s*:\s*true/);
  assert.match(src, /minimize\s*:\s*\(\s*\)\s*=>\s*ipcRenderer\.send\(\s*['"]desktop:minimize['"]\s*\)/);
  assert.match(src, /close\s*:\s*\(\s*\)\s*=>\s*ipcRenderer\.send\(\s*['"]desktop:close['"]\s*\)/);
  assert.match(src, /DOMContentLoaded/);
  assert.match(src, /classList\.add\(\s*['"]is-electron['"]\s*\)/);
  assert.doesNotMatch(src, /exposeInMainWorld\(\s*['"]hermesDesktop['"][\s\S]{0,400}ipcRenderer\s*[,}]/);
});

test('offline.html: 透明离线页、可拖拽、自动探测 8790 恢复后跳转，不出现开机自启脚本', () => {
  assert.ok(fs.existsSync(OFFLINE_PATH), 'desktop/offline.html 不存在');
  const html = read(OFFLINE_PATH);
  assert.match(html, /-webkit-app-region\s*:\s*drag/);
  assert.match(html, /background\s*:\s*transparent/);
  assert.match(html, /hermesDesktop/);
  assert.match(html, /fetch\(/);
  assert.match(html, /\/api\/health/);
  assert.match(html, /no-cors/);
  assert.match(html, /location\.replace/);
  assert.match(html, /location\.search/);
  assert.match(html, /winMin|winClose/);
});

test('package.json / .gitignore / README：Electron 固定版本、启动脚本、依赖忽略与启动说明', () => {
  assert.ok(fs.existsSync(PKG_PATH), 'desktop/package.json 不存在');
  const pkg = JSON.parse(read(PKG_PATH));
  assert.equal(pkg.name, 'hermes-person-desktop');
  assert.equal(pkg.private, true);
  assert.equal(pkg.main, 'main.js');
  assert.equal(pkg.scripts.start, 'electron .');
  assert.equal(pkg.devDependencies.electron, '45.8.3');
  assert.doesNotMatch(JSON.stringify(pkg), /login|autostart|auto-start/i);
  const gi = read(path.join(ROOT, '.gitignore'));
  assert.match(gi, /desktop\/node_modules\//);
  const readme = path.join(DESKTOP, 'README.md');
  assert.ok(fs.existsSync(readme), 'desktop/README.md 不存在');
  const r = read(readme);
  assert.match(r, /npm install/i);
  assert.match(r, /npm start/);
  assert.match(r, /8790/);
});

test('desktop 下所有 JS 语法合法（node --check）且未引用任何开机自启/登录项开启', () => {
  for (const file of [CONFIG_PATH, MAIN_PATH, PRELOAD_PATH]) {
    assert.ok(fs.existsSync(file), `${file} 不存在`);
    const r = spawnSync(process.execPath, ['--check', file], { encoding: 'utf8' });
    assert.equal(r.status, 0, `${path.basename(file)} 语法错误:\n${r.stderr}`);
  }
  for (const file of [CONFIG_PATH, MAIN_PATH, PRELOAD_PATH]) {
    const src = read(file);
    assert.doesNotMatch(src, /openAtLogin\s*:\s*true/, `${path.basename(file)} 不应开启开机自启`);
  }
});
