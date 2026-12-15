#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""一键构建 knet Studio Windows 绿色免安装便携桌面版。

产出目录：
    desktop/dist/knet-Studio-win-x64/
    ├── knet-studio.exe          # Rust + Tauri v2 原生桌面程序（无黑框、原生 WebView2）
    ├── 使用说明.txt             # 给普通用户的快速上手说明
    ├── 详细使用说明.md          # 带截图的使用说明
    ├── portable.flag            # 绿色便携标志：数据与 WebView 缓存全部存同级 data/
    ├── data/                    # knet_agent.db、config.json、logs/engine.log、webview/
    └── runtime/
        ├── boot_desktop.py      # 桌面引擎启动器（自动避让端口、stdin EOF 优雅退出）
        ├── python/              # 精简裁剪的便携 Python 3.12 标准库运行时（零系统依赖）
        └── app/
            ├── server/          # 纯标准库后端
            ├── web/app/         # 原生前端
            └── data/graph.json  # 280 节点只读基座图谱
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent.parent
DESKTOP = ROOT / "desktop"
TAURI_DIR = DESKTOP / "src-tauri"
DEFAULT_OUT = DESKTOP / "dist" / "knet-Studio-win-x64"

PYTHON_EXCLUDE_DIRS = {
    "__pycache__", "test", "tests", "tkinter", "turtledemo", "idlelib",
    "ensurepip", "venv", "lib2to3", "pydoc_data", "site-packages",
    "distutils", "unittest", "curses",
}
PYTHON_EXCLUDE_DLLS = {
    "_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "zlib1.dll",
}


def find_python_home() -> Path:
    candidates = [
        Path(sys.executable).resolve().parent,
        Path.home() / ".dsh" / "dsh-runtimes" / "dsh-primary-runtime" / "dependencies" / "python",
    ]
    for path in candidates:
        if (path / "python.exe").exists() and (path / "Lib").exists():
            return path
    raise FileNotFoundError("未找到可用的独立 Python 3.12 目录")


def copy_trimmed_python(src_py: Path, dst_py: Path) -> None:
    if dst_py.exists():
        shutil.rmtree(dst_py)
    dst_py.mkdir(parents=True, exist_ok=True)

    # Top-level executables & DLLs
    for item in src_py.iterdir():
        if item.is_file() and item.suffix.lower() in (".exe", ".dll", ".txt"):
            if item.name.lower() in ("pythonw.exe",):
                continue
            shutil.copy2(item, dst_py / item.name)

    # DLLs (skip tcl/tk GUI libs)
    src_dlls = src_py / "DLLs"
    if src_dlls.exists():
        dst_dlls = dst_py / "DLLs"
        dst_dlls.mkdir(exist_ok=True)
        for item in src_dlls.iterdir():
            if not item.is_file():
                continue
            low = item.name.lower()
            if low in PYTHON_EXCLUDE_DLLS or low.startswith(("tcl", "tk", "libtk", "libtcl")) or low.endswith(".ico"):
                continue
            shutil.copy2(item, dst_dlls / item.name)

    # Lib (trim heavy stdlib tests/GUI/packaging modules)
    src_lib = src_py / "Lib"
    dst_lib = dst_py / "Lib"

    def _ignore(directory: str, names: list[str]) -> set[str]:
        ignored: set[str] = set()
        for name in names:
            if name in PYTHON_EXCLUDE_DIRS or name.endswith((".pyc", ".pyo")):
                ignored.add(name)
        return ignored

    shutil.copytree(src_lib, dst_lib, ignore=_ignore)

    # 隔离文件：python.exe 同级存在 pythonXY._pth 时进入 isolated 模式，
    # 忽略宿主 PYTHONHOME / PYTHONPATH，也不加载 %APPDATA%\Python 用户包，
    # 避免换机后因目标机器旧 Python / Anaconda 环境变量导致秒崩。
    pth_name = f"python{sys.version_info.major}{sys.version_info.minor}._pth"
    (dst_py / pth_name).write_text(".\nLib\nDLLs\n", encoding="ascii")


def copy_app_assets(dst_app: Path) -> None:
    if dst_app.exists():
        shutil.rmtree(dst_app)
    dst_app.mkdir(parents=True, exist_ok=True)

    def _ignore_py(_dir: str, names: list[str]) -> set[str]:
        return {n for n in names if n == "__pycache__" or n.endswith((".pyc", ".pyo"))}

    shutil.copytree(ROOT / "server", dst_app / "server", ignore=_ignore_py)
    shutil.copytree(ROOT / "web" / "app", dst_app / "web" / "app")
    (dst_app / "data").mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / "data" / "graph.json", dst_app / "data" / "graph.json")


def dir_size_mb(path: Path) -> float:
    return sum(f.stat().st_size for f in path.rglob("*") if f.is_file()) / (1024 * 1024)


def make_zip_archive(out_dir: Path, zip_path: Path) -> Path:
    if zip_path.exists():
        zip_path.unlink()
    root_name = out_dir.name
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=9) as zf:
        # Ensure clean empty data/ directory exists inside archive without packing local user DB/cache
        zf.writestr(f"{root_name}/data/", "")
        for path in sorted(out_dir.rglob("*")):
            rel = path.relative_to(out_dir)
            parts = rel.parts
            if not parts:
                continue
            if parts[0] == "data" or "__pycache__" in parts:
                continue
            if path.is_file():
                zf.write(path, f"{root_name}/{rel.as_posix()}")
    return zip_path


def main() -> int:
    parser = argparse.ArgumentParser(description="构建 knet Studio 绿色便携桌面版")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="输出目录")
    parser.add_argument("--skip-cargo", action="store_true", help="跳过 cargo build（复用已编译 exe）")
    parser.add_argument("--no-zip", action="store_true", help="跳过生成 .zip 分发包")
    args = parser.parse_args()

    out_dir = Path(args.out).resolve()
    icons_dir = TAURI_DIR / "icons"
    if not (icons_dir / "icon.ico").exists():
        print("[1/4] 生成桌面图标…")
        subprocess.run([sys.executable, str(DESKTOP / "scripts" / "gen_icons.py")], check=True)
    else:
        print("[1/4] 图标已存在，跳过生成。")

    if not args.skip_cargo:
        print("[2/4] 编译 Rust + Tauri v2 Release 桌面外壳…")
        subprocess.run(["cargo", "build", "--release"], cwd=str(TAURI_DIR), check=True)
    else:
        print("[2/4] 跳过 Cargo 编译（复用现有二进制）。")

    exe_name = "knet-studio.exe" if os.name == "nt" else "knet-studio"
    built_exe = TAURI_DIR / "target" / "release" / exe_name
    if not built_exe.exists():
        raise FileNotFoundError(f"找不到编译产物：{built_exe}")

    print(f"[3/4] 组装便携目录：{out_dir}")
    # Preserve existing user data/ if rebuilding in place!
    data_dir = out_dir / "data"
    runtime_dir = out_dir / "runtime"
    out_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    shutil.copy2(built_exe, out_dir / exe_name)
    (out_dir / "portable.flag").write_text("portable=1\n", encoding="utf-8")
    guide_txt = DESKTOP / "使用说明.txt"
    if guide_txt.exists():
        shutil.copy2(guide_txt, out_dir / "使用说明.txt")
    guide_md = ROOT / "docs" / "08-小白使用说明.md"
    if guide_md.exists():
        shutil.copy2(guide_md, out_dir / "详细使用说明.md")
    src_shots = ROOT / "docs" / "screenshots"
    dst_shots = out_dir / "screenshots"
    if dst_shots.exists():
        shutil.rmtree(dst_shots)
    if src_shots.exists():
        shutil.copytree(src_shots, dst_shots)

    if runtime_dir.exists():
        shutil.rmtree(runtime_dir)
    runtime_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(DESKTOP / "scripts" / "boot_desktop.py", runtime_dir / "boot_desktop.py")

    py_home = find_python_home()
    print(f"      裁剪复制便携 Python 3.12 运行时（源：{py_home}）…")
    copy_trimmed_python(py_home, runtime_dir / "python")
    copy_app_assets(runtime_dir / "app")

    print("[4/4] 打包完成！")
    print(f"      可执行文件：{out_dir / exe_name} ({(out_dir / exe_name).stat().st_size / (1024*1024):.1f} MB)")
    print(f"      裁剪 Python：{dir_size_mb(runtime_dir / 'python'):.1f} MB")
    print(f"      应用代码+图谱：{dir_size_mb(runtime_dir / 'app'):.1f} MB")
    print(f"      便携包总大小：{dir_size_mb(out_dir):.1f} MB")
    if not args.no_zip:
        zip_path = out_dir.with_suffix(".zip")
        print(f"[5/5] 正在压缩绿色分发 ZIP：{zip_path} …")
        make_zip_archive(out_dir, zip_path)
        print(f"      ZIP 压缩包：{zip_path} ({zip_path.stat().st_size / (1024*1024):.2f} MB)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
