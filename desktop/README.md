# knet Studio Desktop（Windows 绿色免安装便携版）

> 给普通用户的操作步骤（解压、双击、SmartScreen、备份、数据位置）见 [docs/08-小白使用说明.md](../docs/08-小白使用说明.md)。
> 便携包内同时附带 `使用说明.txt` 与 `详细使用说明.md`。

参考 `dsh-superagent/desktop` 的 **Rust + Tauri v2** 架构，并针对纯标准库 Python 后端做了精简优化：

```text
desktop/dist/knet-Studio-win-x64/
├── knet-studio.exe          # 双击直接运行（原生 WebView2、无黑框、单实例防多开）
├── 使用说明.txt             # 快速上手说明（打包时自动带入）
├── 详细使用说明.md          # 带截图的使用说明（打包时自动带入）
├── screenshots/             # 详细使用说明引用的界面截图
├── portable.flag            # 绿色便携标志：数据与 WebView 缓存全留在同级 data/
├── data/                    # knet_agent.db、config.json、logs/engine.log、webview/
└── runtime/
    ├── boot_desktop.py      # 引擎启动器（自动避让端口 8765+、stdin EOF 优雅退出）
    ├── python/              # 精简裁剪的便携 Python 3.12 标准库运行时（无需系统预装）
    └── app/                 # server/ + web/app/ + data/graph.json
```

## 亮点

- **绿色免安装、零外部依赖**：不写注册表，目标电脑无需安装 Python / Node；整个文件夹拷贝即迁移，删除即彻底卸载。
- **自动端口避让**：默认探测 `8765..8799` 可用端口（兜底 OS 分配），即使同时运行网页版服务也互不冲突。
- **直觉退出**：关闭主窗口立即通过 stdin EOF 信号优雅关闭本地 Python 服务与 SQLite，无僵尸进程残留；运行期间提供右下角系统托盘快捷菜单（打开工作台 / 浏览器打开 / 打开数据目录 / 重启引擎 / 退出）。

## 一键重新打包

```powershell
python desktop\scripts\pack_portable.py
```

若仅修改了 `server/` 或 `web/app/` 而未改 Rust 外壳，可加 `--skip-cargo` 秒级重打包：

```powershell
python desktop\scripts\pack_portable.py --skip-cargo
```
