"""Hermes 陪伴端 Dashboard 插件入口。

本插件只在 Hermes Dashboard 侧边栏增加「陪伴端」标签页（前端 iframe 嵌入
http://127.0.0.1:8790/），不向 agent 注册任何工具、钩子或平台适配器，
因此 register() 为空实现，仅用于让 Hermes 插件系统识别与启用本插件。
"""


def register(ctx):
    """Dashboard 插件无需 agent 侧注册，保留空实现即可。"""
    return None
