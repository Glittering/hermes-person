/* P3.2 置顶小窗 preload：仅向页面暴露最小窗口控制桥（contextIsolation + sandbox），
 * 并给 <html> 加 is-electron 类，供 mini 模式显示窗口控制按钮/透明样式。
 */
'use strict';

const { contextBridge, ipcRenderer } = require('electron');

contextBridge.exposeInMainWorld('hermesDesktop', {
  isDesktop: true,
  platform: process.platform,
  minimize: () => ipcRenderer.send('desktop:minimize'),
  close: () => ipcRenderer.send('desktop:close'),
});

window.addEventListener('DOMContentLoaded', () => {
  document.documentElement.classList.add('is-electron');
});
