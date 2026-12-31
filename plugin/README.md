# Hermes Dashboard 插件 · 白裙少女陪伴端

把 2D 白裙少女陪伴端（文字 / 语音 / 实时语音流 + 表情动作）封装成 **Hermes Dashboard 原生插件**：Dashboard 侧边栏多出「陪伴端」标签页（`/hermes-person`），页面内用 iframe 直接嵌入本地陪伴端 `http://127.0.0.1:8790/`。

## 目录

```
plugin/
├── plugin.yaml                 # Hermes 原生插件清单（Dashboard-only，register 为空实现）
├── __init__.py                 # register(ctx) -> None（不注册工具/钩子，不改 agent 行为）
├── README.md
└── dashboard/
    ├── manifest.json           # Dashboard manifest：name=hermes-person, tab.path=/hermes-person, entry/css
    └── dist/
        ├── index.js            # 无构建 IIFE：通过宿主 SDK/Registry 注册标签页组件（iframe + 刷新/新窗口）
        └── style.css           # 主题变量自适应工具栏与全高 iframe
```

## 安装

在仓库根目录执行（默认装到 `~/.hermes/plugins/hermes-person` 并调用 `hermes plugins enable hermes-person`）：

```bash
bash scripts/install_dashboard_plugin.sh
```

可选参数：`--hermes-home <路径>` 指定其他 Hermes 目录；`--no-enable` 只复制文件不启用。

手动安装等价于：

```bash
mkdir -p ~/.hermes/plugins/hermes-person
rsync -a --delete plugin/ ~/.hermes/plugins/hermes-person/
hermes plugins enable hermes-person
```

## 使用

1. 启动陪伴端后端（必须先有 8790）：

   ```bash
   bash app/run.sh
   ```

2. 启动 Hermes Dashboard（默认 9119）：

   ```bash
   hermes dashboard --no-open --skip-build
   ```

3. 浏览器打开 `http://127.0.0.1:9119`，左侧栏点「陪伴端」，或直接访问 `http://127.0.0.1:9119/hermes-person`。
   - 页面内 iframe 即陪伴端：可文字聊天、按住语音、实时语音流，角色按事件做表情动作；
   - 工具栏「刷新」重载 iframe；「新窗口打开」在浏览器新标签页独立打开 `http://127.0.0.1:8790/`（等价于 Electron 小窗之外的完整页面）。

## 地址覆盖

默认 iframe 指向 `http://127.0.0.1:8790/`。如需换端口，在 Dashboard 页面的 `window` 上设置 `window.__HERMES_PERSON_URL__ = 'http://127.0.0.1:9000/'`（须为 `http:` / `https:`，非法值自动回退默认地址），或在插件 `dist/index.js` 的 `DEFAULT_APP_URL` 调整。

## 边界

- 插件不挂 `plugin_api.py`、不反向代理 WebSocket，也不改 Hermes 全局人格/配置（仅按插件机制加入 `plugins.enabled`）；陪伴端自身仍是独立进程，8790 不可用时 iframe 内会显示连接失败，启动 `bash app/run.sh` 后点「刷新」即可。
- 需要在 Dashboard 的 iframe 中使用麦克风：插件已声明 `allow="microphone; autoplay; clipboard-read; clipboard-write"`；首次按住说话时浏览器仍会询问麦克风权限。
- 卸载：`hermes plugins disable hermes-person`，再删除 `~/.hermes/plugins/hermes-person`。

## 测试

```bash
node --test app/tests/test_p33_plugin.js
HERMES_PY=<hermes venv python> uv run --python "$HERMES_PY" --with pytest -m pytest app/tests/test_p33_plugin.py app/tests/test_p33_node.py -q
```
