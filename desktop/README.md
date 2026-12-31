# Hermes 陪伴端 · 置顶小窗（P3.2）

Electron 壳加载本地 `http://127.0.0.1:8790/?mini=1`，无边框 + 透明 + 置顶 + 可拖拽，不开机自启。

## 安装与启动

```bash
# 1. 先启动本地后端（仓库根目录；默认 127.0.0.1:8790）
bash app/run.sh

# 2. 安装 Electron（国内可用 npmmirror 镜像）并启动小窗
cd desktop
npm install
# 若 Electron 二进制下载慢：ELECTRON_MIRROR=https://npmmirror.com/mirrors/electron/ npm install
npm start
```

## 小窗操作

- **拖动**：按住顶部标题栏或立绘区域拖动窗口。
- **最小化 / 关闭**：右上角 `–` / `×`（关闭即退出应用，不留后台）。
- **始终置顶**：窗口固定 floating 层级，不会随普通窗口被遮挡。
- **服务未启动**：显示透明离线提示页并自动探测 `8790/api/health`，服务起来后自动进入小窗；无需手动刷新。
- **无系统开机自启**：代码不注册登录项；若系统此前意外开启会显式关闭。

## 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `HERMES_PERSON_URL` | `http://127.0.0.1:8790/` | 自定义后端地址；壳会自动追加 `mini=1` |

## 测试

```bash
node --test ../app/tests/test_p32_desktop.js
```
