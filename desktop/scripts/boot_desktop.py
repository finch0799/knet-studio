#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""knet Studio 桌面端引擎启动器。

由 Tauri 桌面外壳通过子进程静默拉起：
- 自动定位项目根（便携包 `runtime/app/` 或源码仓库根）；
- 自动解析便携数据目录（`<exe>/data/`）并创建 `logs/engine.log`；
- 自动探测可用本机端口（8765..8799，兜底由 OS 分配），避免与已有服务冲突；
- 通过 stdout 协议向 Tauri 汇报 `KNET_STATUS` / `KNET_READY` / `KNET_ERROR`；
- 监听 stdin EOF，主窗口退出时立刻优雅关闭 HTTP 服务与 SQLite。
"""
from __future__ import annotations

import json
import os
import socket
import sys
import threading
import traceback
from datetime import datetime
from pathlib import Path


def emit_stdout(prefix: str, payload) -> None:
    line = f"{prefix} {payload}" if isinstance(payload, str) else f"{prefix} {json.dumps(payload, ensure_ascii=False)}"
    sys.stdout.write(line + "\n")
    sys.stdout.flush()


def emit_error(message: str, data_dir: Path | None = None) -> None:
    payload = {"message": message}
    if data_dir:
        payload["dataDir"] = str(data_dir)
    sys.stderr.write("KNET_ERROR " + json.dumps(payload, ensure_ascii=False) + "\n")
    sys.stderr.flush()


def _port_is_available(host: str, port: int) -> bool:
    """判断端口是否真的可被 server/app.py 的 HTTPServer 独占监听。

    Windows 的 SO_REUSEADDR 与 Linux 语义不同：它允许重复绑定已被另一个
    SO_REUSEADDR 进程监听的端口。因此这里不使用 SO_REUSEADDR，而是在可用时
    优先设置 SO_EXCLUSIVEADDRUSE，并用 connect_ex 二次确认没有现存监听者。
    """
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            except OSError:
                pass
        try:
            sock.bind((host, port))
        except OSError:
            return False
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.settimeout(0.25)
        try:
            if probe.connect_ex((host, port)) == 0:
                return False
        finally:
            probe.close()
        return True
    finally:
        sock.close()


def find_free_port(host: str = "127.0.0.1", preferred: int = 8765, span: int = 35) -> int:
    for port in range(preferred, preferred + span):
        if _port_is_available(host, port):
            return port
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind((host, 0))
        return int(sock.getsockname()[1])


def resolve_app_root() -> Path:
    here = Path(__file__).resolve().parent
    # Portable layout: runtime/boot_desktop.py beside runtime/app/server/app.py
    bundled_app = here / "app"
    if (bundled_app / "server" / "app.py").exists():
        return bundled_app
    # Dev layout: desktop/scripts/boot_desktop.py -> repo root
    repo_root = here.parent.parent
    if (repo_root / "server" / "app.py").exists():
        return repo_root
    raise FileNotFoundError(f"找不到 server/app.py（已检查 {bundled_app} 与 {repo_root}）")


def resolve_data_dir(app_root: Path) -> Path:
    env_dir = os.environ.get("KNET_DATA_DIR", "").strip()
    if env_dir:
        path = Path(env_dir).expanduser().resolve()
    else:
        path = (app_root / "workspace").resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def setup_log_file(data_dir: Path):
    logs_dir = data_dir / "logs"
    logs_dir.mkdir(parents=True, exist_ok=True)
    log_path = logs_dir / "engine.log"
    fh = log_path.open("a", encoding="utf-8", buffering=1)
    fh.write(f"\n===== knet Studio 启动 {datetime.now().strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    return fh


def main() -> int:
    data_dir: Path | None = None
    log_fh = None
    try:
        emit_stdout("KNET_STATUS", "正在加载 280 节点知识基座与本地数据库…")
        app_root = resolve_app_root()
        data_dir = resolve_data_dir(app_root)
        log_fh = setup_log_file(data_dir)

        if str(app_root) not in sys.path:
            sys.path.insert(0, str(app_root))

        from server.app import create_server

        host = os.environ.get("KNET_HOST", "127.0.0.1").strip() or "127.0.0.1"
        preferred_port = int(os.environ.get("KNET_PORT", "8765") or "8765")
        port = find_free_port(host, preferred_port)

        db_path = data_dir / "knet_agent.db"
        config_path = data_dir / "config.json"
        web_dir = app_root / "web" / "app"

        server = create_server(
            host=host,
            port=port,
            db_path=db_path,
            config_path=config_path,
            root=app_root,
            web_dir=web_dir,
        )
        url = f"http://{host}:{port}"
        log_fh.write(f"Listening on {url} | root={app_root} | data={data_dir}\n")
        log_fh.flush()

        # Redirect HTTP access logs to engine.log after startup so stderr stays clean for KNET_ERROR.
        class _StderrTee:
            def write(self, s: str):
                try:
                    log_fh.write(s)
                    log_fh.flush()
                except Exception:
                    pass
                return len(s)

            def flush(self):
                try:
                    log_fh.flush()
                except Exception:
                    pass

        sys.stderr = _StderrTee()

        # Watch stdin EOF so closing the Tauri desktop app cleanly shuts down Python & SQLite.
        def _watch_stdin():
            try:
                while sys.stdin.read(1):
                    pass
            except Exception:
                pass
            try:
                log_fh.write("stdin closed, shutting down cleanly...\n")
                log_fh.flush()
            except Exception:
                pass
            server.shutdown()

        threading.Thread(target=_watch_stdin, daemon=True).start()

        emit_stdout("KNET_READY", {"url": url, "dataDir": str(data_dir), "port": port})
        try:
            server.serve_forever(poll_interval=0.25)
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            if log_fh:
                log_fh.write("server closed.\n")
                log_fh.close()
        return 0
    except Exception as exc:
        detail = f"{type(exc).__name__}: {exc}\n{traceback.format_exc()}"
        if log_fh:
            try:
                log_fh.write(detail + "\n")
                log_fh.flush()
            except Exception:
                pass
        emit_error(detail[:1400], data_dir)
        return 1


if __name__ == "__main__":
    sys.exit(main())
