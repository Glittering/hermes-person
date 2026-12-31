/* P3.3 Hermes Dashboard 插件前端包（dist/index.js）纯逻辑 + 契约单测（node --test）。
 * 运行：node --test app/tests/test_p33_plugin.js
 */
'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '..', '..');
const DASH = path.join(ROOT, 'plugin', 'dashboard');
const BUNDLE_PATH = path.join(DASH, 'dist', 'index.js');
const CSS_PATH = path.join(DASH, 'dist', 'style.css');
const MANIFEST_PATH = path.join(DASH, 'manifest.json');

function loadBundle() {
  // 红测阶段文件可能尚不存在：直接 require 让失败信息指向缺失的 index.js
  delete require.cache[require.resolve(BUNDLE_PATH)];
  return require(BUNDLE_PATH);
}

function fakeReact() {
  // 最小 React.createElement：返回可遍历的普通对象，足以检查组件树与属性
  return {
    createElement(tag, props, ...children) {
      return { tag, props: props || {}, children };
    },
  };
}

function walk(node, fn) {
  if (!node || typeof node !== 'object') return;
  fn(node);
  for (const c of node.children || []) walk(c, fn);
}

function findAll(tree, pred) {
  const out = [];
  walk(tree, (n) => { if (n && n.tag && pred(n)) out.push(n); });
  return out;
}

test('manifest 与 bundle 使用同一插件名；默认指向 8790 陪伴端', () => {
  const manifest = JSON.parse(fs.readFileSync(MANIFEST_PATH, 'utf8'));
  const b = loadBundle();
  assert.equal(b.PLUGIN_NAME, 'hermes-person');
  assert.equal(manifest.name, b.PLUGIN_NAME);
  assert.equal(b.DEFAULT_APP_URL, 'http://127.0.0.1:8790/');
  assert.equal(b.DEFAULT_IFRAME_TITLE, '白裙少女 · Hermes 陪伴端');
});

test('resolveAppUrl：默认 8790；合法 http(s) 全局覆盖生效；非法/空白回退默认', () => {
  const b = loadBundle();
  assert.equal(b.resolveAppUrl({}), 'http://127.0.0.1:8790/');
  assert.equal(b.resolveAppUrl(null), 'http://127.0.0.1:8790/');
  assert.equal(b.resolveAppUrl({ __HERMES_PERSON_URL__: 'http://127.0.0.1:9000/foo?x=1' }),
    'http://127.0.0.1:9000/foo?x=1');
  assert.equal(b.resolveAppUrl({ __HERMES_PERSON_URL__: '  https://127.0.0.1:9443/  ' }),
    'https://127.0.0.1:9443/');
  for (const bad of ['', '   ', 'not a url', 'javascript:alert(1)', 'file:///etc/passwd', 'ftp://127.0.0.1/', 42, null]) {
    assert.equal(b.resolveAppUrl({ __HERMES_PERSON_URL__: bad }), 'http://127.0.0.1:8790/', String(bad));
  }
});

test('displayEndpoint：展示 host(:port)+path，便于工具栏一眼看出连的是哪', () => {
  const b = loadBundle();
  assert.equal(b.displayEndpoint('http://127.0.0.1:8790/'), '127.0.0.1:8790');
  assert.equal(b.displayEndpoint('http://127.0.0.1:9000/foo?x=1'), '127.0.0.1:9000/foo?x=1');
  assert.equal(b.displayEndpoint('https://example.test:9443/embed'), 'example.test:9443/embed');
  assert.equal(b.displayEndpoint('bad'), 'bad');
});

test('buildView：工具栏 + iframe 嵌入 8790，含刷新按钮与新窗口打开，麦克风/自动播放放行', () => {
  const b = loadBundle();
  const React = fakeReact();
  const onClick = () => {};
  const url = 'http://127.0.0.1:8790/';
  const tree = b.buildView(React, { url, reloadKey: 3, onReload: onClick });

  assert.equal(tree.tag, 'div');
  assert.ok(String(tree.props.className).includes('hp-plugin-root'));

  const frames = findAll(tree, (n) => n.tag === 'iframe');
  assert.equal(frames.length, 1);
  const frame = frames[0];
  assert.equal(frame.props.src, url);
  assert.equal(frame.props.title, '白裙少女 · Hermes 陪伴端');
  assert.ok(String(frame.props.className).includes('hp-plugin-frame'));
  assert.equal(frame.props.key, 3);
  assert.match(String(frame.props.allow), /microphone/);
  assert.match(String(frame.props.allow), /autoplay/);
  assert.equal(frame.props.sandbox, undefined);

  const buttons = findAll(tree, (n) => n.tag === 'button');
  assert.equal(buttons.length, 1);
  assert.equal(buttons[0].props.type, 'button');
  assert.equal(buttons[0].props.onClick, onClick);
  assert.ok(JSON.stringify(buttons[0].children).includes('刷新'));

  const links = findAll(tree, (n) => n.tag === 'a');
  assert.equal(links.length, 1);
  assert.equal(links[0].props.href, url);
  assert.equal(links[0].props.target, '_blank');
  assert.match(String(links[0].props.rel), /noopener/);
  assert.ok(JSON.stringify(links[0].children).includes('新窗口'));

  // 整棵树可序列化结构里应出现地址信息（无函数之外的不可序列化内容）
  const visible = JSON.stringify(tree.children);
  assert.ok(visible.includes('127.0.0.1:8790'));
  assert.ok(visible.includes('白裙少女'));
});

test('registerHermesPerson：读取宿主 SDK 并注册 hermes-person；缺 SDK/registry 时安全返回 false', () => {
  const b = loadBundle();
  const React = Object.assign(fakeReact(), { useState: () => [0, () => {}], useCallback: (f) => f });
  const calls = [];
  const win = {
    __HERMES_PLUGIN_SDK__: { React },
    __HERMES_PLUGINS__: { register: (name, comp) => calls.push([name, comp]) },
  };
  assert.equal(b.registerHermesPerson(win), true);
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], 'hermes-person');
  assert.equal(typeof calls[0][1], 'function');

  assert.equal(b.registerHermesPerson({}), false);
  assert.equal(b.registerHermesPerson({ __HERMES_PLUGINS__: { register() {} } }), false);
  assert.equal(b.registerHermesPerson({ __HERMES_PLUGIN_SDK__: { React } }), false);
  assert.equal(b.registerHermesPerson(null), false);
  assert.doesNotThrow(() => b.registerHermesPerson({ __HERMES_PLUGIN_SDK__: {}, __HERMES_PLUGINS__: { register() {} } }));
});

test('浏览器自动注册：script 在真实 window 全局执行时调用 register(hermes-person, Component)', () => {
  const code = fs.readFileSync(BUNDLE_PATH, 'utf8');
  // 用 vm 模拟没有 CommonJS 的浏览器全局
  const calls = [];
  const fakeWindow = {
    __HERMES_PLUGIN_SDK__: { React: fakeReact() },
    __HERMES_PLUGINS__: { register: (name, comp) => calls.push([name, comp]) },
  };
  const sandbox = { window: fakeWindow, URL, console };
  vm.runInNewContext(code, sandbox, { filename: BUNDLE_PATH });
  assert.equal(calls.length, 1);
  assert.equal(calls[0][0], 'hermes-person');
  assert.equal(typeof calls[0][1], 'function');

  // 宿主还没暴露 SDK 时执行不抛错、不注册
  const calls2 = [];
  const sandbox2 = {
    window: { __HERMES_PLUGINS__: { register: (...a) => calls2.push(a) } },
    URL,
    console,
  };
  assert.doesNotThrow(() => vm.runInNewContext(code, sandbox2, { filename: BUNDLE_PATH }));
  assert.equal(calls2.length, 0);
});

test('CSS 契约：根容器纵向占满内容区，iframe 无边框填满，工具栏可读', () => {
  const css = fs.readFileSync(CSS_PATH, 'utf8');
  assert.match(css, /\.hp-plugin-root\s*\{[^}]*display:\s*flex/);
  assert.match(css, /\.hp-plugin-root\s*\{[^}]*flex-direction:\s*column/);
  assert.match(css, /\.hp-plugin-root\s*\{[^}]*height:\s*calc\(100vh\s*-\s*\d+px\)/);
  assert.match(css, /\.hp-plugin-frame\s*\{[^}]*flex:\s*1/);
  assert.match(css, /\.hp-plugin-frame\s*\{[^}]*border:\s*(?:0|none)/);
  assert.match(css, /\.hp-plugin-frame\s*\{[^}]*width:\s*100%/);
  assert.match(css, /\.hp-plugin-url\s*\{/);
  assert.match(css, /\.hp-plugin-btn\s*\{/);
});
