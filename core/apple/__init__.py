"""Apple Music（AMDL）集成模块。

- client.py：AmdlClient，AMDL HTTP API 客户端（不依赖 Flask/DB）
- bridge.py：AmdlBridge，amdl serve 子进程管理 + 运行配置下发
- mover.py：缓存文件按 Deen 命名规则搬运
- playlist_adapter.py：歌单同步适配器
"""
