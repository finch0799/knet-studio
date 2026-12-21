#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""knet-agent HTTP 服务：静态托管 + REST JSON + `text/event-stream` SSE。

运行：
    python server/app.py --host 127.0.0.1 --port 8765

测试隔离：
    create_server(host, port, db_path=..., config_path=...) 可指定独立 DB / Config。
    也支持环境变量 KNET_DB_PATH / KNET_CONFIG_PATH。
"""
from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import sqlite3
import sys
import time
import traceback
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

# 同时支持 `python server/app.py` 直接启动与 `python -m server.app` / 测试导入
if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from server import agent_provider, prompts  # noqa: E402
from server.agent_provider import (  # noqa: E402
    ConfigStore,
    ProviderError,
    build_provider,
    provider_model,
    provider_name,
)
from server.db import GLOBAL_SCOPE, PROGRESS_STATUSES, Database  # noqa: E402
from server.graph_engine import DOMAINS, GraphEngine, clean_str  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_DB_PATH = ROOT / "workspace" / "knet_agent.db"
DEFAULT_CONFIG_PATH = ROOT / "workspace" / "config.json"
DEFAULT_WEB_DIR = ROOT / "web" / "app"
MAX_BODY = 4 * 1024 * 1024
MAX_BACKUP_BODY = MAX_BODY
LOOPBACK_HOSTNAMES = frozenset({"127.0.0.1", "localhost", "::1"})


class PayloadTooLargeError(Exception):
    """HTTP 请求体超过服务端允许的最大字节数（返回 413）。"""


def _host_header_is_loopback(value: str | None) -> bool:
    """Host 头必须是本机回环地址（含可选端口），防止 DNS rebinding。"""
    if not value:
        return False
    raw = value.strip()
    if not raw or any(ch in raw for ch in "/\\@?#,"):
        return False
    try:
        parsed = urlsplit("//" + raw)
    except ValueError:
        return False
    if parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in LOOPBACK_HOSTNAMES:
        return False
    try:
        parsed.port
    except ValueError:
        return False
    return True


def _origin_is_loopback(value: str | None) -> bool:
    """Origin 必须是本机回环地址的 http(s) 源，主机名精确匹配 127.0.0.1 / localhost / [::1]。"""
    if not value:
        return False
    raw = value.strip()
    if not raw:
        return False
    try:
        parsed = urlsplit(raw)
    except ValueError:
        return False
    if parsed.scheme.lower() not in ("http", "https"):
        return False
    if parsed.username is not None or parsed.password is not None:
        return False
    if parsed.path or parsed.query or parsed.fragment:
        return False
    hostname = (parsed.hostname or "").lower()
    if hostname not in LOOPBACK_HOSTNAMES:
        return False
    try:
        parsed.port
    except ValueError:
        return False
    return True


class ClientDisconnectedError(Exception):
    """SSE 客户端已断开（例如前端点了「■ 停止」或窗口被关闭）。"""


def sse_emit(handler: "KnetHandler", event: str, data: Any) -> None:
    """发送 SSE 事件；客户端断开时立即中止生成，避免继续跑完模型并写入残余回答。"""
    if not handler.sse_send(event, data):
        raise ClientDisconnectedError()


def sse_stage_or_abort(handler: "KnetHandler", step: str, message: str) -> None:
    if not handler.sse_stage(step, message):
        raise ClientDisconnectedError()

MIME_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".map": "application/json; charset=utf-8",
}


class KnetHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, address, handler, *, db: Database, config_store: ConfigStore,
                 engine: GraphEngine, web_dir: Path):
        super().__init__(address, handler)
        self.db = db
        self.config_store = config_store
        self.engine = engine
        self.web_dir = web_dir.resolve()


def auto_backup_database(db: Database, *, force: bool = False, keep: int = 7,
                         min_interval_seconds: float = 6 * 3600) -> Path | None:
    """把当前 SQLite 数据备份到同目录 backups/，默认 6 小时最多一次、保留最近 7 份。"""
    try:
        if not any(db.counts().values()):
            return None
        backup_dir = db.path.parent / "backups"
        backup_dir.mkdir(parents=True, exist_ok=True)
        existing = sorted(backup_dir.glob("knet_agent-*.db"), key=lambda item: item.stat().st_mtime)
        if existing and not force:
            newest = existing[-1]
            if time.time() - newest.stat().st_mtime < min_interval_seconds:
                return newest
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        target = backup_dir / f"knet_agent-{stamp}.db"
        counter = 1
        while target.exists():
            target = backup_dir / f"knet_agent-{stamp}-{counter}.db"
            counter += 1
        source_conn = sqlite3.connect(str(db.path), timeout=15.0)
        target_conn = sqlite3.connect(str(target))
        try:
            source_conn.backup(target_conn)
        finally:
            target_conn.close()
            source_conn.close()
        for stale in sorted(backup_dir.glob("knet_agent-*.db"), key=lambda item: item.stat().st_mtime)[:-keep]:
            try:
                stale.unlink()
            except OSError:
                pass
        return target
    except Exception:  # noqa: BLE001 - 备份失败不能影响主流程
        traceback.print_exc()
        return None


class KnetHandler(BaseHTTPRequestHandler):
    server: KnetHTTPServer
    server_version = "knet-agent/1.0"

    # ------------------------------------------------------------------ utils
    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write(f"[{datetime.now().strftime('%H:%M:%S')}] {self.address_string()} {fmt % args}\n")

    def _cors_origin(self) -> str | None:
        """仅当 Host 与 Origin 都是本机回环地址时才回显精确 Origin，绝不返回通配符。"""
        if not _host_header_is_loopback(self.headers.get("Host")):
            return None
        origin = self.headers.get("Origin")
        if origin is None:
            return None
        origin = origin.strip()
        return origin if _origin_is_loopback(origin) else None

    def _cors(self) -> None:
        origin = self._cors_origin()
        if not origin:
            return
        self.send_header("Access-Control-Allow-Origin", origin)
        self.send_header("Vary", "Origin")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")
        self.send_header("Access-Control-Max-Age", "86400")

    def _local_request_guard(self) -> bool:
        """拒绝非本机 Host 或非回环 Origin，防止 DNS rebinding 与任意网页跨域读取/改写本机数据。"""
        if not _host_header_is_loopback(self.headers.get("Host")):
            self.send_error_json(403, "仅允许通过本机回环地址访问", "forbidden_host")
            return False
        origin = self.headers.get("Origin")
        if origin is not None and not _origin_is_loopback(origin.strip()):
            self.send_error_json(403, "仅允许本机同源页面跨源访问", "forbidden_origin")
            return False
        return True

    def send_json(self, payload: Any, status: int = 200, extra_headers: dict | None = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        for key, value in (extra_headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def send_error_json(self, status: int, message: str, code: str = "error") -> None:
        self.send_json({"ok": False, "error": message, "code": code}, status=status)

    def _drain_unread_body(self, cap_bytes: int = 8 * 1024 * 1024) -> None:
        """返回 413 后按块丢弃残留请求体（O(1) 内存），避免 Windows 关闭带未读缓冲的套接字触发 TCP RST。"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            return
        if length <= 0 or length > cap_bytes:
            return
        remaining = length
        prev_timeout = self.connection.gettimeout()
        try:
            self.connection.settimeout(0.5)
            while remaining > 0:
                chunk = self.rfile.read(min(remaining, 65536))
                if not chunk:
                    break
                remaining -= len(chunk)
        except OSError:
            pass
        finally:
            try:
                self.connection.settimeout(prev_timeout)
            except OSError:
                pass

    def read_json(self, *, max_bytes: int = MAX_BODY) -> dict:
        raw_length = self.headers.get("Content-Length")
        try:
            length = int(raw_length or 0)
        except (TypeError, ValueError) as exc:
            raise ValueError("Content-Length 非法") from exc
        if length < 0:
            raise ValueError("Content-Length 不能为负数")
        if length == 0:
            return {}
        if length > max_bytes:
            limit_label = (
                f"{max_bytes / (1024 * 1024):.1f} MB"
                if max_bytes >= 1024 * 1024
                else f"{max_bytes} 字节"
            )
            raise PayloadTooLargeError(f"请求体过大，单次上限为 {limit_label}")
        raw = self.rfile.read(length)
        if len(raw) > max_bytes:
            raise PayloadTooLargeError("请求体超过允许大小上限")
        try:
            data = json.loads(raw.decode("utf-8"))
        except (ValueError, UnicodeDecodeError) as exc:
            raise ValueError(f"请求体不是合法 JSON：{exc}") from exc
        if not isinstance(data, dict):
            raise ValueError("请求体必须是 JSON 对象")
        return data

    # ------------------------------------------------------------------- SSE
    def sse_start(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self._cors()
        self.end_headers()
        try:
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def sse_send(self, event: str, data: Any) -> bool:
        payload = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        frame = f"event: {event}\ndata: {payload}\n\n".encode("utf-8")
        try:
            self.wfile.write(frame)
            self.wfile.flush()
            return True
        except (BrokenPipeError, ConnectionResetError, OSError):
            return False

    def sse_stage(self, step: str, message: str) -> bool:
        return self.sse_send("stage", {"step": step, "message": message})

    # --------------------------------------------------------------- dispatch
    def do_OPTIONS(self) -> None:  # noqa: N802
        if not self._local_request_guard():
            return
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802
        self._dispatch("DELETE")

    def do_PATCH(self) -> None:  # noqa: N802
        self._dispatch("PATCH")

    def _dispatch(self, method: str) -> None:
        if not self._local_request_guard():
            return
        path = unquote(urlparse(self.path).path)
        try:
            if path.startswith("/api/"):
                self._api(method, path)
            elif method == "GET":
                self._serve_static(path)
            else:
                self.send_error_json(405, "静态资源只支持 GET", "method_not_allowed")
        except PayloadTooLargeError as exc:
            self.close_connection = True
            self.send_json(
                {"ok": False, "error": str(exc), "code": "payload_too_large"},
                status=413,
                extra_headers={"Connection": "close"},
            )
            self._drain_unread_body()
        except ValueError as exc:
            self.send_error_json(400, str(exc), "bad_request")
        except KeyError as exc:
            self.send_error_json(404, str(exc).strip("'"), "not_found")
        except ProviderError as exc:
            self.send_error_json(502, str(exc), "provider_error")
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.send_error_json(500, f"服务器内部错误：{exc}", "internal_error")

    # ------------------------------------------------------------------ API
    def _api(self, method: str, path: str) -> None:
        if path == "/api/health" and method == "GET":
            return self._health()
        if path == "/api/config" and method == "GET":
            return self._get_config()
        if path == "/api/config" and method == "PUT":
            return self._put_config()
        if path == "/api/config/test" and method == "POST":
            return self._test_config()
        if path == "/api/graph" and method == "GET":
            return self.send_json(self.server.engine.base_payload())
        if path == "/api/goals" and method == "GET":
            return self._list_goals()
        if path == "/api/goals/generate" and method == "POST":
            return self._generate_goal()
        if path == "/api/workspace/chat" and method == "POST":
            return self._workspace_chat()
        if path == "/api/backup/export" and method == "GET":
            return self._export_backup()
        if path == "/api/backup/import" and method == "POST":
            return self._import_backup()

        match = re.fullmatch(r"/api/goals/([^/]+)/messages", path)
        if match and method == "GET":
            return self._list_goal_messages(match.group(1))
        if match and method == "DELETE":
            return self._clear_goal_messages(match.group(1))

        match = re.fullmatch(r"/api/goals/([^/]+)/undo", path)
        if match and method == "POST":
            return self._undo_goal_batch(match.group(1))

        match = re.fullmatch(r"/api/goals/([^/]+)/nodes/attach", path)
        if match and method == "POST":
            return self._attach_node(match.group(1))

        match = re.fullmatch(r"/api/goals/([^/]+)/nodes/([^/]+)", path)
        if match and method == "DELETE":
            return self._delete_goal_node(match.group(1), match.group(2))
        if match and method == "PATCH":
            return self._patch_goal_node(match.group(1), match.group(2))

        match = re.fullmatch(r"/api/goals/([^/]+)", path)
        if match and method == "GET":
            return self._get_goal(match.group(1))
        if match and method == "PATCH":
            return self._patch_goal(match.group(1))

        match = re.fullmatch(r"/api/goals/([^/]+)/graph", path)
        if match and method == "GET":
            graph = self.server.engine.goal_graph(match.group(1))
            if not graph:
                raise KeyError(f"目标不存在：{match.group(1)}")
            return self.send_json(graph)

        match = re.fullmatch(r"/api/goals/([^/]+)", path)
        if match and method == "DELETE":
            if not self.server.db.delete_goal(match.group(1)):
                raise KeyError(f"目标不存在：{match.group(1)}")
            return self.send_json({"ok": True, "deleted": match.group(1)})

        match = re.fullmatch(r"/api/goals/([^/]+)/expand", path)
        if match and method == "POST":
            return self._expand_node(match.group(1))

        match = re.fullmatch(r"/api/goals/([^/]+)/nodes/([^/]+)/state", path)
        if match and method == "GET":
            return self._node_state(match.group(1), match.group(2))

        match = re.fullmatch(r"/api/goals/([^/]+)/nodes/([^/]+)/chat", path)
        if match and method == "POST":
            return self._node_chat(match.group(1), match.group(2))
        if match and method == "DELETE":
            cleared = self.server.db.clear_messages(match.group(1), match.group(2))
            return self.send_json({"ok": True, "cleared": cleared})

        match = re.fullmatch(r"/api/goals/([^/]+)/nodes/([^/]+)/progress", path)
        if match and method == "PUT":
            return self._update_progress(match.group(1), match.group(2))

        match = re.fullmatch(r"/api/goals/([^/]+)/nodes/([^/]+)/study-guide", path)
        if match and method == "POST":
            return self._study_guide(match.group(1), match.group(2))

        match = re.fullmatch(r"/api/goals/([^/]+)/nodes/([^/]+)/note", path)
        if match and method == "PUT":
            return self._save_note(match.group(1), match.group(2))

        match = re.fullmatch(r"/api/goals/([^/]+)/nodes/([^/]+)/note/append", path)
        if match and method == "POST":
            return self._append_note(match.group(1), match.group(2))

        match = re.fullmatch(r"/api/goals/([^/]+)/export/markdown", path)
        if match and method == "GET":
            return self._export_markdown(match.group(1))

        raise KeyError(f"未知 API：{method} {path}")

    # --------------------------------------------------------------- backup
    def _export_backup(self) -> None:
        snapshot = self.server.db.export_backup()
        body = json.dumps(snapshot, ensure_ascii=False, indent=2).encode("utf-8")
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        filename = f"knet-backup-{stamp}.json"
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _import_backup(self) -> None:
        body = self.read_json(max_bytes=MAX_BACKUP_BODY)
        if not body:
            raise ValueError("备份请求体不能为空")
        raw_mode = body.get("mode")
        if raw_mode is None or raw_mode == "":
            mode = "merge"
        else:
            mode = clean_str(raw_mode)
            if mode not in ("merge", "replace"):
                raise ValueError("无效的导入模式，仅支持 merge 或 replace")
        if "backup" in body:
            if not isinstance(body["backup"], dict):
                raise ValueError("备份数据格式无效：backup 必须是 JSON 对象")
            snapshot = body["backup"]
        else:
            snapshot = body
        self.server.db.validate_backup(snapshot)
        if mode == "replace":
            auto_backup_database(self.server.db, force=True)
        imported = self.server.db.import_backup(snapshot, mode=mode)
        self.send_json({
            "ok": True,
            "mode": mode,
            "imported": imported,
            "db": self.server.db.counts(),
        })

    # --------------------------------------------------------------- health
    def _provider_bundle(self):
        config = self.server.config_store.load()
        catalog = self.server.engine.catalog()
        provider = build_provider(config, catalog)
        return config, catalog, provider

    def _scope_goal(self, goal_id: str) -> dict | None:
        if goal_id == GLOBAL_SCOPE:
            return self.server.engine.global_goal()
        return self.server.db.get_goal(goal_id)

    def _scope_stats(self, goal_id: str, goal: dict | None = None) -> dict:
        if goal_id == GLOBAL_SCOPE:
            return self.server.engine.global_stats()
        goal = goal or self.server.db.get_goal(goal_id)
        return self.server.engine.goal_stats(goal) if goal else {}

    def _prereq_status_text(self, context: dict) -> str:
        labels = {"mastered": "已掌握", "learning": "学习中", "skipped": "已跳过", "unstarted": "未开始"}
        items = []
        for item in context.get("prereq", [])[:10]:
            node = item.get("node") or {}
            status = (node.get("_progress") or {}).get("status", "unstarted")
            items.append(f"{node.get('name', item.get('id'))}：{labels.get(status, status)}")
        return "、".join(items) or "无先修"

    def _health(self) -> None:
        config, catalog, provider = self._provider_bundle()
        self.send_json({
            "ok": True,
            "base_nodes": len(catalog),
            "provider": provider_name(provider),
            "requested_provider": config.get("provider", "demo"),
            "model": provider_model(provider, config),
            "thinking_mode": config.get("thinking_mode", "auto"),
            "has_api_key": bool(config.get("api_key")),
            "goals": len(self.server.db.list_goals()),
            "db": self.server.db.counts(),
        })

    def _get_config(self) -> None:
        catalog = self.server.engine.catalog()
        public = self.server.config_store.public(len(catalog), self.server.db.counts())
        public["data_dir"] = str(self.server.db.path.parent)
        self.send_json(public)

    def _put_config(self) -> None:
        body = self.read_json()
        saved = self.server.config_store.update(body)
        catalog = self.server.engine.catalog()
        public = self.server.config_store.public(len(catalog), self.server.db.counts())
        public["data_dir"] = str(self.server.db.path.parent)
        public["ok"] = True
        public["saved_provider"] = saved.get("provider")
        self.send_json(public)

    def _test_config(self) -> None:
        body = self.read_json()
        stored = self.server.config_store.load()
        candidate = dict(stored)
        for field in ("provider", "base_url", "model", "temperature", "thinking_mode"):
            if field in body and body[field] is not None:
                candidate[field] = body[field]
        candidate["provider"] = str(candidate.get("provider") or "demo").strip().lower()
        candidate["base_url"] = str(candidate.get("base_url") or "").strip()
        candidate["model"] = str(candidate.get("model") or "").strip()

        target_service = str(body.get("service") or "").strip().lower() or agent_provider.detect_service_id(
            candidate["provider"], candidate["base_url"]
        )
        raw_key = str(body.get("api_key") or "").strip() if "api_key" in body else ""
        if raw_key and "****" not in raw_key and raw_key != "__KEEP__":
            candidate["api_key"] = raw_key
        elif target_service in ("demo", "ollama"):
            candidate["api_key"] = ""
        else:
            candidate["api_key"] = (stored.get("service_keys") or {}).get(target_service, "")
        try:
            candidate["temperature"] = float(candidate.get("temperature", 0.4))
        except (TypeError, ValueError):
            candidate["temperature"] = 0.4

        # 显式测试真实服务时，绝不静默回退到示例模式返回“连接成功”
        if candidate["provider"] in ("openai", "anthropic"):
            if candidate["provider"] == "openai" and not candidate["base_url"]:
                self.send_json({
                    "ok": False,
                    "message": "请先展开「高级设置」，填写接口地址（Base URL）。",
                    "provider": candidate["provider"],
                    "effective_provider": "demo",
                    "model": candidate["model"],
                    "thinking_mode": candidate.get("thinking_mode", "auto"),
                })
                return
            if target_service == "custom" and not candidate["model"]:
                self.send_json({
                    "ok": False,
                    "message": "请先展开「高级设置」，填写模型名称（Model）。",
                    "provider": candidate["provider"],
                    "effective_provider": "demo",
                    "model": candidate["model"],
                    "thinking_mode": candidate.get("thinking_mode", "auto"),
                })
                return
            if agent_provider.effective_provider(candidate) == "demo":
                self.send_json({
                    "ok": False,
                    "message": "还没有填写 API Key。请先粘贴 Key，再点「测试并保存」。",
                    "provider": candidate["provider"],
                    "effective_provider": "demo",
                    "model": candidate["model"],
                    "thinking_mode": candidate.get("thinking_mode", "auto"),
                })
                return

        catalog = self.server.engine.catalog()
        provider = build_provider(candidate, catalog)
        result = provider.test_connection()
        result.update({
            "provider": provider_name(provider),
            "effective_provider": agent_provider.effective_provider(candidate),
            "model": provider_model(provider, candidate),
            "thinking_mode": candidate.get("thinking_mode", "auto"),
        })
        self.send_json(result)

    # ---------------------------------------------------------------- goals
    def _list_goals(self) -> None:
        goals = []
        for goal in self.server.db.list_goals():
            item = dict(goal)
            item["stats"] = self.server.engine.goal_stats(goal)
            goals.append(item)
        self.send_json({"goals": goals, "count": len(goals)})

    def _get_goal(self, goal_id: str) -> None:
        goal = self.server.db.get_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        goal["stats"] = self.server.engine.goal_stats(goal)
        self.send_json(goal)

    # ------------------------------------------------------------- workspace
    ROUTE_LABELS = {
        "clarify_goal": "先选一个具体的学习目标",
        "confirm_switch_goal": "发现相似目标，先确认",
        "create_goal": "新建学习目标",
        "expand_node": "补充相关知识点",
        "locate_and_chat": "找到相关知识点",
        "chat_focused": "针对这个知识点回答",
        "chat_general": "回答",
        "switch_goal": "切换目标",
    }

    def _auto_learning(self, goal_id: str, node_id: str) -> dict:
        progress = self.server.db.get_progress(goal_id, node_id)
        if progress and progress.get("status") != "unstarted":
            return progress
        progress = self.server.db.upsert_progress(goal_id, node_id, status="learning")
        if goal_id != GLOBAL_SCOPE:
            self.server.db.upsert_progress(
                GLOBAL_SCOPE, node_id, status="learning",
                cando_checked=progress.get("cando_checked") or [],
                custom_cando=progress.get("custom_cando") or [],
            )
        return progress

    def _goal_messages_payload(self, goal_id: str, focus_node_id: str = "") -> dict:
        return {
            "goal_id": goal_id,
            "focus_node_id": focus_node_id,
            "messages": self.server.db.list_goal_messages(goal_id, focus_node_id or None),
        }

    def _list_goal_messages(self, goal_id: str) -> None:
        if not self._scope_goal(goal_id):
            raise KeyError(f"目标不存在：{goal_id}")
        query = parse_qs(urlparse(self.path).query)
        focus = clean_str((query.get("focus_node_id") or [""])[0])
        self.send_json(self._goal_messages_payload(goal_id, focus))

    def _clear_goal_messages(self, goal_id: str) -> None:
        if not self._scope_goal(goal_id):
            raise KeyError(f"目标不存在：{goal_id}")
        cleared = self.server.db.clear_goal_messages(goal_id)
        self.send_json({"ok": True, "cleared": cleared, "goal_id": goal_id})

    def _route_event(self, intent: str, *, target_goal_id: str = "", target_node_id: str = "",
                     highlight_domain: str = "", clarify_options: list | None = None,
                     confirm_actions: list | None = None, fallback_actions: list | None = None) -> dict:
        return {
            "intent": intent,
            "label": self.ROUTE_LABELS.get(intent, intent),
            "target_goal_id": target_goal_id or "",
            "target_node_id": target_node_id or "",
            "highlight_domain": highlight_domain or "",
            "clarify_options": clarify_options or [],
            "confirm_actions": confirm_actions or [],
            "fallback_actions": fallback_actions or [],
        }

    def _explicit_intent(self, action: dict) -> dict:
        kind = clean_str(action.get("type") or action.get("intent"))
        target_goal = clean_str(action.get("target_goal_id") or action.get("goal_id"))
        target_node = clean_str(action.get("target_node_id") or action.get("node_id"))
        operator = clean_str(action.get("operator"))
        mapping = {
            "create_goal": "create_goal",
            "switch_goal": "switch_goal",
            "expand_node": "expand_node",
            "chat_focused": "chat_focused",
            "chat_general": "chat_general",
            "locate_and_chat": "locate_and_chat",
        }
        intent = mapping.get(kind, "chat_general")
        return {
            "intent": intent,
            "target_goal_id": target_goal,
            "target_node_id": target_node,
            "operator": operator,
            "highlight_domain": clean_str(action.get("highlight_domain")),
            "clarify_options": action.get("clarify_options") or [],
            "confirm_actions": action.get("confirm_actions") or [],
            "fallback_actions": action.get("fallback_actions") or [],
            "confidence": 1.0,
            "reason": "前端显式动作",
        }

    def _layer1_intent(self, message: str, focus_node: dict | None, graph: dict) -> dict | None:
        strong = re.search(r"(新建|建一个|做一个|上线|切换|换到|扩散|继续拆|补先修|补前置|对比|排障|单独建)", message)
        if focus_node and not strong:
            return {
                "intent": "chat_focused", "target_goal_id": "", "target_node_id": focus_node["id"],
                "operator": "", "highlight_domain": "", "clarify_options": [],
                "confirm_actions": [], "fallback_actions": [], "confidence": 1.0,
                "reason": "已锁定节点且无强动作，直接节点对话",
            }
        if re.search(r"[?？]|什么|怎么|为什么|讲讲|解释|区别|如何", message):
            for node in graph.get("nodes") or []:
                names = [str(node.get("name") or ""), *[str(a) for a in (node.get("aliases") or [])]]
                for name in names:
                    if len(name) >= 2 and name in message:
                        return {
                            "intent": "locate_and_chat", "target_goal_id": "", "target_node_id": node["id"],
                            "operator": "", "highlight_domain": node.get("domain", ""),
                            "clarify_options": [], "confirm_actions": [], "fallback_actions": [],
                            "confidence": 1.0, "reason": f"精确命中节点「{name}」",
                        }
        return None

    def _workspace_chat(self) -> None:
        body = self.read_json()
        message = clean_str(body.get("message"))
        if not message:
            raise ValueError("message 不能为空")
        active_id = clean_str(body.get("active_goal_id")) or GLOBAL_SCOPE
        if active_id != GLOBAL_SCOPE and not self.server.db.get_goal(active_id):
            active_id = GLOBAL_SCOPE
        depth_pref = clean_str(body.get("depth_pref")) or "standard"
        if depth_pref not in ("quick", "standard", "deep"):
            depth_pref = "standard"
        focus_id = clean_str(body.get("focus_node_id"))
        explicit = body.get("explicit_action") if isinstance(body.get("explicit_action"), dict) else None

        goal = self._scope_goal(active_id)
        graph = self.server.engine.goal_graph(active_id)
        by_id = {node["id"]: node for node in (graph or {}).get("nodes", [])}
        if focus_id and focus_id not in by_id:
            focus_id = ""
        focus_node = by_id.get(focus_id) if focus_id else None

        _config, catalog, provider = self._provider_bundle()
        is_demo = provider_name(provider) == "demo"
        if explicit:
            route = self._explicit_intent(explicit)
        else:
            route = self._layer1_intent(message, focus_node, graph or {})
            if route is None:
                try:
                    route = provider.route_intent(
                        message=message,
                        active_goal=goal,
                        focus_node=focus_node,
                        goals=self.server.db.list_goals(),
                        catalog=prompts.catalog_text(catalog),
                        history=self.server.db.list_goal_messages(active_id),
                    )
                except Exception:  # 路由失败不阻塞主对话
                    route = {"intent": "chat_general", "reason": "路由兜底"}

        intent = clean_str(route.get("intent")) or "chat_general"
        if intent not in self.ROUTE_LABELS:
            intent = "chat_general"
        if intent == "clarify_goal":
            prior = self.server.db.list_goal_messages(active_id)
            if any((item.get("meta") or {}).get("intent") == "clarify_goal" for item in prior):
                # 绝不连续追问超过 1 轮：第二次直接按方向给通用入门路径。
                intent = "create_goal"
                track = agent_provider.DemoProvider._beginner_track(message)
                fallback_goal = {
                    "python": {
                        "type": "create_goal",
                        "title": "零基础用 Python 做第一个小工具",
                        "prompt": "从完全零基础开始，学会写简单 Python 代码，做出一个能自动整理文件的小工具。",
                    },
                    "ai": {
                        "type": "create_goal",
                        "title": "零基础学会用 AI 帮自己干活",
                        "prompt": "从零开始搞懂 AI 能做什么、怎么写清晰提示词，并做出一套自己的日常效率模板。",
                    },
                }.get(track) or {
                    "type": "create_goal",
                    "title": "零基础做第一个网页",
                    "prompt": "从完全零基础开始，学会做一个能展示自我介绍的小网页，并发布到网上。",
                }
                explicit = explicit or fallback_goal
        target_goal_id = clean_str(route.get("target_goal_id"))
        target_node_id = clean_str(route.get("target_node_id")) or focus_id
        if target_node_id and target_node_id not in by_id:
            target_node_id = ""
        highlight_domain = clean_str(route.get("highlight_domain"))
        clarify_options = route.get("clarify_options") if isinstance(route.get("clarify_options"), list) else []
        confirm_actions = route.get("confirm_actions") if isinstance(route.get("confirm_actions"), list) else []
        fallback_actions = route.get("fallback_actions") if isinstance(route.get("fallback_actions"), list) else []
        if intent == "clarify_goal":
            clarify_options = clarify_options[:3]
            fallback_actions = fallback_actions + [{
                "action": "skip_clarify", "label": "⚡ 先按通用入门直接生成",
            }]

        self.sse_start()
        route_payload = self._route_event(
            intent, target_goal_id=target_goal_id, target_node_id=target_node_id,
            highlight_domain=highlight_domain, clarify_options=clarify_options,
            confirm_actions=confirm_actions, fallback_actions=fallback_actions,
        )
        route_payload["demo"] = is_demo
        self.sse_send("route", route_payload)

        # 显式切换目标：不静默，直接告诉前端切换结果
        if intent == "switch_goal":
            target = target_goal_id if target_goal_id != GLOBAL_SCOPE else GLOBAL_SCOPE
            if target != GLOBAL_SCOPE and not self.server.db.get_goal(target):
                self.sse_send("error", {"message": "目标不存在，无法切换"})
                return
            self.sse_send("done", {
                "goal_id": target, "focus_node_id": "", "switched_to_goal_id": target,
                "user_message": None, "assistant_message": None,
                "fallback_actions": fallback_actions,
            })
            return

        # 澄清：绝不连续追问超过 1 轮
        if intent == "clarify_goal":
            lines = [
                "## 先把目标变具体",
                "",
                f"「{message}」是一个学习方向，还不是可验收的交付目标。选一个具体场景，我就能直接生成路径：",
                "",
            ]
            for index, option in enumerate(clarify_options, 1):
                lines.append(f"{index}. **{option.get('title')}** — {option.get('prompt', '')}")
            lines += ["", "也可以点下方「⚡ 先按通用入门直接生成」，我会给一条通用入门路径。"]
            answer = "\n".join(lines)
            user_msg = self.server.db.add_goal_message(
                active_id, "user", message, focus_id,
                {"intent": intent, "route_label": route_payload["label"], "highlight_domain": highlight_domain},
            )
            assistant = self.server.db.add_goal_message(
                active_id, "assistant", answer, focus_id,
                {"intent": intent, "route_label": route_payload["label"],
                 "clarify_options": clarify_options, "highlight_domain": highlight_domain,
                 "fallback_actions": fallback_actions, "demo": is_demo},
            )
            for line in answer.splitlines(True):
                self.sse_send("delta", {"text": line})
            self.sse_send("done", {
                "goal_id": active_id, "focus_node_id": focus_id,
                "user_message": user_msg, "assistant_message": assistant,
                "fallback_actions": fallback_actions,
            })
            return

        # 跨目标确认：绝不静默切换
        if intent == "confirm_switch_goal":
            target = next((g for g in self.server.db.list_goals() if g["id"] == target_goal_id), None)
            answer = (
                f"## 发现一个相似目标\n\n你提到的内容与已有目标「{target.get('title') if target else target_goal_id}」高度重合。\n\n"
                "请确认接下来怎么做：\n\n"
                + "\n".join(f"- **{item.get('label')}**" for item in confirm_actions)
                + "\n\n我不会自动切换当前目标。"
            )
            user_msg = self.server.db.add_goal_message(
                active_id, "user", message, focus_id,
                {"intent": intent, "route_label": route_payload["label"], "target_goal_id": target_goal_id},
            )
            assistant = self.server.db.add_goal_message(
                active_id, "assistant", answer, focus_id,
                {"intent": intent, "route_label": route_payload["label"],
                 "target_goal_id": target_goal_id, "confirm_actions": confirm_actions,
                 "demo": is_demo},
            )
            for line in answer.splitlines(True):
                self.sse_send("delta", {"text": line})
            self.sse_send("done", {
                "goal_id": active_id, "focus_node_id": focus_id,
                "user_message": user_msg, "assistant_message": assistant,
                "confirm_actions": confirm_actions, "fallback_actions": fallback_actions,
            })
            return

        # 新建目标：生成后把首轮对话无缝写入新目标会话
        if intent == "create_goal":
            title = clean_str((explicit or {}).get("title")) or message
            prompt = clean_str((explicit or {}).get("prompt")) or message
            background = clean_str((explicit or {}).get("background")) or (goal or {}).get("user_background", "")
            domain = clean_str((explicit or {}).get("domain")) or highlight_domain
            if domain:
                prompt = f"{prompt}（重点领域：{DOMAINS.get(domain, domain)}）"
            self.sse_stage("parse", "正在理解你的目标与当前基础…")
            thinking_chunks: list[str] = []
            try:
                payload = provider.generate_goal(
                    title=title, prompt=prompt, user_background=background,
                    depth=depth_pref, catalog=prompts.catalog_text(catalog),
                    on_delta=lambda text: sse_emit(self, "delta", {"text": text}),
                    on_stage=lambda step, msg: sse_stage_or_abort(self, step, msg),
                    on_thinking=lambda text: (thinking_chunks.append(text), sse_emit(self, "thinking", {"text": text})),
                )
                sse_stage_or_abort(self, "validate", "正在检查学习顺序是否连贯…")
                result = self.server.engine.create_goal_from_payload(title, prompt, background, depth_pref, payload)
                new_goal_id = result["goal_id"]
                new_goal = self.server.db.get_goal(new_goal_id)
                report = result["report"]
                stats = self.server.engine.goal_stats(new_goal)
                batch_id = result.get("batch_id", "")
                meta_route = {
                    "intent": intent, "route_label": route_payload["label"],
                    "target_goal_id": new_goal_id, "demo": is_demo,
                }
                meta_new = {**meta_route, "batch_id": batch_id}
                original_user = self.server.db.add_goal_message(active_id, "user", message, focus_id, meta_route)
                summary_text = (
                    f"学习目标「{title}」已经建好，共 {stats.get('node_count', 0)} 个知识点。"
                )
                self.server.db.add_goal_message(
                    active_id, "assistant", summary_text, focus_id,
                    {**meta_route, "route_label": "已创建并切换"},
                )
                new_user = self.server.db.add_goal_message(new_goal_id, "user", message, "", meta_new)
                receipt = (
                    f"## 学习路径已生成\n\n"
                    f"**{title}**\n\n"
                    f"- 共 {stats.get('node_count', 0)} 个知识点（{stats.get('reused_base_count', 0)} 个来自公共知识库，{stats.get('agent_node_count', 0)} 个为新增）\n"
                    f"- 分为 {len(new_goal.get('steps') or [])} 个学习阶段\n"
                    f"- 学完后你能做到：{new_goal.get('done', '')}\n"
                    + (f"- 本次新增：{'、'.join(n.get('name', n['id']) for n in report.get('added_nodes', [])[:8])}\n" if report.get("added_nodes") else "")
                    + "\n从「学习路径」里的第一个阶段开始就行。"
                )
                new_assistant = self.server.db.add_goal_message(
                    new_goal_id, "assistant", receipt, "",
                    {**meta_new, "route_label": "学习路径已生成",
                     "added_nodes": report.get("added_nodes", []),
                     "reused_ids": report.get("reused_ids", []),
                     "undoable": False,
                     **({"thinking": "".join(thinking_chunks).strip()} if "".join(thinking_chunks).strip() else {})},
                )
                self.sse_send("graph_patch", {
                    "goal_id": new_goal_id, "batch_id": batch_id, "op_type": "create_goal",
                    "added_nodes": report.get("added_nodes", []),
                    "reused_ids": report.get("reused_ids", []),
                    "added_edges": report.get("added_edges", []),
                    "graph": result["graph"], "stats": stats,
                })
                self.sse_send("done", {
                    "goal_id": new_goal_id, "focus_node_id": "",
                    "user_message": new_user, "assistant_message": new_assistant,
                    "fallback_actions": fallback_actions, "switched_to_goal_id": new_goal_id,
                })
            except ClientDisconnectedError:
                return
            except ProviderError as exc:
                self.sse_send("error", {"message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                self.sse_send("error", {"message": f"{type(exc).__name__}: {exc}"})
            return

        # 扩散：围绕节点写图并返回回执
        if intent == "expand_node":
            if active_id == GLOBAL_SCOPE:
                self.sse_send("error", {"message": "请先新建或选择一个学习目标，再补充知识点"})
                return
            node_id = target_node_id or focus_id
            if not node_id or node_id not in by_id:
                self.sse_send("error", {"message": "没有选中要补充的知识点"})
                return
            node = by_id[node_id]
            if not node.get("_in_goal"):
                self.server.engine.attach_node_to_goal_step(active_id, node_id)
                graph = self.server.engine.goal_graph(active_id)
                by_id = {item["id"]: item for item in graph.get("nodes", [])}
                node = by_id.get(node_id, node)
            context = self.server.engine.node_context(active_id, node_id)
            if not context:
                self.sse_send("error", {"message": "无法读取这个知识点的内容"})
                return
            operator = clean_str((explicit or {}).get("operator") or route.get("operator")) or "why"
            if operator not in ("why", "how", "alt_fail", "custom"):
                operator = "why"
            instruction = clean_str((explicit or {}).get("instruction")) or message
            self._auto_learning(active_id, node_id)
            user_msg = self.server.db.add_goal_message(
                active_id, "user", message, node_id,
                {"intent": intent, "route_label": route_payload["label"], "operator": operator},
            )
            self.sse_stage("parse", f"正在查看「{node.get('name')}」的相关内容…")
            thinking_chunks: list[str] = []
            try:
                payload = provider.expand_node(
                    node=context["node"], goal=goal, context=context,
                    operator=operator, instruction=instruction, count=3,
                    catalog=prompts.catalog_text(catalog),
                    background=(goal or {}).get("user_background", ""),
                    prereq_status=self._prereq_status_text(context),
                    note=(self.server.db.get_note(active_id, node_id) or {}).get("content_md", ""),
                    on_delta=lambda text: sse_emit(self, "delta", {"text": text}),
                    on_stage=lambda step, msg: sse_stage_or_abort(self, step, msg),
                    on_thinking=lambda text: (thinking_chunks.append(text), sse_emit(self, "thinking", {"text": text})),
                )
                sse_stage_or_abort(self, "validate", "正在检查补充内容与学习顺序…")
                report = self.server.engine.apply_expansion(active_id, node_id, payload, operator)
                graph = self.server.engine.goal_graph(active_id)
                stats = self.server.engine.goal_stats(self.server.db.get_goal(active_id))
                batch_id = report.get("batch_id", "")
                added = report.get("added_nodes", [])
                answer = (
                    f"## 已围绕「{node.get('name')}」补充相关知识点\n\n"
                    f"- 新增 {len(added)} 个知识点，{len(report.get('reused_ids', []))} 个来自公共知识库\n"
                    + (f"- 新增：{'、'.join(n.get('name', n['id']) for n in added[:8])}\n" if added else "")
                    + "\n如果这不是你想要的方向，可以撤销这次补充。"
                )
                assistant = self.server.db.add_goal_message(
                    active_id, "assistant", answer, node_id,
                    {"intent": intent, "route_label": route_payload["label"],
                     "batch_id": batch_id, "added_nodes": added,
                     "reused_ids": report.get("reused_ids", []), "demo": is_demo,
                     "undoable": True,
                     **({"thinking": "".join(thinking_chunks).strip()} if "".join(thinking_chunks).strip() else {}),
                     "fallback_actions": [
                         {"action": "undo_batch", "label": "↩ 撤销这次补充", "batch_id": batch_id},
                         {"action": "new_goal", "label": "🔀 单独建为一个新目标"},
                     ]},
                )
                self.sse_send("graph_patch", {
                    "goal_id": active_id, "batch_id": batch_id, "op_type": "expand_node",
                    "added_nodes": added, "reused_ids": report.get("reused_ids", []),
                    "added_edges": report.get("added_edges", []), "graph": graph, "stats": stats,
                })
                self.sse_send("done", {
                    "goal_id": active_id, "focus_node_id": node_id,
                    "user_message": user_msg, "assistant_message": assistant,
                    "fallback_actions": [{"action": "undo_batch", "label": "↩ 撤销这次补充", "batch_id": batch_id}],
                })
            except ClientDisconnectedError:
                return
            except ProviderError as exc:
                self.sse_send("error", {"message": str(exc)})
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                self.sse_send("error", {"message": f"{type(exc).__name__}: {exc}"})
            return

        # 定位/聚焦/通用：同一条目标主会话流
        node_id = target_node_id if intent in ("locate_and_chat", "chat_focused") else focus_id
        node = by_id.get(node_id) if node_id else None
        if intent == "locate_and_chat" and not node:
            self.sse_send("error", {"message": "没有定位到知识点"})
            return
        if node_id:
            self._auto_learning(active_id, node_id)
        context = self.server.engine.node_context(active_id, node_id) if node_id else None
        if not context and node:
            context = {"node": node, "goal": goal, "prereq": [], "dependents": [], "rel": []}
        history = self.server.db.list_goal_messages(active_id)
        messages = prompts.workspace_chat_messages(
            message, goal=goal, focus_node=node, context=context,
            history=history, user_background=(goal or {}).get("user_background", ""),
            intent=intent,
        )
        user_msg = self.server.db.add_goal_message(
            active_id, "user", message, node_id or "",
            {"intent": intent, "route_label": route_payload["label"],
             "target_node_id": node_id or "", "highlight_domain": highlight_domain},
        )
        thinking_chunks: list[str] = []
        try:
            sse_stage_or_abort(self, "context", "正在整理相关背景…")
            chunks: list[str] = []
            for text in provider.workspace_chat(
                messages, goal=goal, focus_node=node, context=context,
                user_message=message, intent=intent,
                on_delta=lambda chunk: sse_emit(self, "delta", {"text": chunk}),
                on_thinking=lambda chunk: (thinking_chunks.append(chunk), sse_emit(self, "thinking", {"text": chunk})),
            ):
                chunks.append(text)
            answer = "".join(chunks).strip()
            if not answer:
                raise ProviderError("模型没有返回内容")
            assistant = self.server.db.add_goal_message(
                active_id, "assistant", answer, node_id or "",
                {"intent": intent, "route_label": route_payload["label"],
                 "target_node_id": node_id or "", "highlight_domain": highlight_domain,
                 "demo": is_demo,
                 **({"thinking": "".join(thinking_chunks).strip()} if "".join(thinking_chunks).strip() else {}),
                 "fallback_actions": fallback_actions},
            )
            self.sse_send("done", {
                "goal_id": active_id, "focus_node_id": node_id or "",
                "user_message": user_msg, "assistant_message": assistant,
                "fallback_actions": fallback_actions,
            })
        except ClientDisconnectedError:
            return
        except ProviderError as exc:
            self.sse_send("error", {"message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.sse_send("error", {"message": f"{type(exc).__name__}: {exc}"})

    def _undo_goal_batch(self, goal_id: str) -> None:
        if goal_id == GLOBAL_SCOPE:
            raise ValueError("全库模式不支持撤销目标写操作")
        body = self.read_json()
        batch_id = clean_str(body.get("batch_id")) or None
        result = self.server.engine.undo_batch(goal_id, batch_id)
        if not result:
            raise KeyError("没有可撤销的写操作批次")
        self.send_json(result)

    def _patch_goal(self, goal_id: str) -> None:
        if goal_id == GLOBAL_SCOPE:
            raise ValueError("全库模式不支持编辑目标")
        body = self.read_json()
        goal = self.server.db.get_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        title = body.get("title")
        if "title" in body:
            title = clean_str(title)
            if not title:
                raise ValueError("目标标题不能为空")
        non_goals = body.get("non_goals")
        if non_goals is not None and not isinstance(non_goals, list):
            raise ValueError("non_goals 必须是数组")
        updated = self.server.db.update_goal_meta(
            goal_id, title=title, done=body.get("done"),
            story=body.get("story"), non_goals=non_goals,
        )
        updated["stats"] = self.server.engine.goal_stats(updated)
        self.send_json({"ok": True, "goal": updated})

    def _delete_goal_node(self, goal_id: str, node_id: str) -> None:
        if goal_id == GLOBAL_SCOPE:
            raise ValueError("全库模式不支持移出节点")
        result = self.server.engine.remove_node_from_goal(goal_id, node_id)
        if not result:
            raise KeyError(f"目标或节点不存在：{node_id}")
        self.send_json(result)

    def _patch_goal_node(self, goal_id: str, node_id: str) -> None:
        if goal_id == GLOBAL_SCOPE:
            raise ValueError("全库模式不支持编辑节点")
        body = self.read_json()
        patch = {key: body.get(key) for key in ("name", "summary", "why") if key in body}
        if not patch:
            raise ValueError("至少提供 name / summary / why 之一")
        if "name" in patch:
            patch["name"] = clean_str(patch["name"])
            if not patch["name"]:
                raise ValueError("节点名称不能为空")
        result = self.server.engine.patch_goal_node(goal_id, node_id, patch)
        if not result:
            raise KeyError(f"目标或节点不存在：{node_id}")
        self.send_json(result)

    def _attach_node(self, goal_id: str) -> None:
        if goal_id == GLOBAL_SCOPE:
            raise ValueError("全库模式不支持挂入节点")
        body = self.read_json()
        node_id = clean_str(body.get("node_id"))
        if not node_id:
            raise ValueError("node_id 不能为空")
        result = self.server.engine.attach_node_to_goal_step(goal_id, node_id, clean_str(body.get("step_code")) or None)
        if not result:
            raise KeyError(f"目标或节点不存在：{node_id}")
        self.send_json({"ok": True, **result})

    def _generate_goal(self) -> None:
        body = self.read_json()
        title = clean_str(body.get("title"))
        prompt = clean_str(body.get("prompt"))
        background = clean_str(body.get("user_background"))
        depth = clean_str(body.get("depth")) or "standard"
        if not title:
            raise ValueError("目标标题不能为空")
        if depth not in ("quick", "standard", "deep"):
            depth = "standard"
        reuse_base = bool(body.get("reuse_base", True))

        config, catalog, provider = self._provider_bundle()
        is_demo = provider_name(provider) == "demo"
        self.sse_start()
        try:
            sse_stage_or_abort(self, "parse", "正在理解你的目标与当前基础…")
            sse_emit(self, "meta", {
                "title": title,
                "depth": depth,
                "provider": provider_name(provider),
                "reuse_base": reuse_base,
            })
            payload = provider.generate_goal(
                title=title,
                prompt=prompt,
                user_background=background,
                depth=depth,
                catalog=prompts.catalog_text(catalog),
                on_delta=lambda text: sse_emit(self, "delta", {"text": text}),
                on_stage=lambda step, message: sse_stage_or_abort(self, step, message),
            )
            self.sse_stage("validate", "正在检查学习顺序是否连贯…")
            result = self.server.engine.create_goal_from_payload(
                title, prompt, background, depth, payload
            )
            graph = result["graph"]
            report = result["report"]
            goal = self.server.db.get_goal(result["goal_id"])
            stats = self.server.engine.goal_stats(goal)
            self.server.db.add_goal_message(
                result["goal_id"], "user", prompt or title, "",
                {"intent": "create_goal", "route_label": "新建学习目标", "demo": is_demo},
            )
            self.server.db.add_goal_message(
                result["goal_id"], "assistant",
                (
                    f"## 学习路径已生成\n\n**{title}**\n\n"
                    f"- 共 {stats['node_count']} 个知识点（{stats.get('reused_base_count', 0)} 个来自公共知识库，"
                    f"{stats.get('agent_node_count', 0)} 个为新增）\n"
                    f"- 分为 {len(goal.get('steps') or [])} 个学习阶段\n"
                    f"- 学完后你能做到：{goal.get('done', '')}\n\n"
                    "从「学习路径」里的第一个阶段开始就行；点开任意知识点可以看讲解、提问或记笔记。"
                ),
                "",
                {
                    "intent": "create_goal", "route_label": "学习路径已生成",
                    "added_nodes": report["added_nodes"], "demo": is_demo,
                    "undoable": False, "batch_id": result.get("batch_id", ""),
                },
            )
            summary = {
                "goal_id": result["goal_id"],
                "title": title,
                "story": goal.get("story", ""),
                "done": goal.get("done", ""),
                "steps": goal.get("steps", []),
                "node_count": stats["node_count"],
                "reused_count": len(report["reused_ids"]),
                "added_count": len(report["added_nodes"]),
                "progress_pct": stats["progress_pct"],
            }
            self.sse_send("done", {
                "goal_id": result["goal_id"],
                "batch_id": result.get("batch_id", ""),
                "summary": summary,
                "reused_ids": report["reused_ids"],
                "added_nodes": report["added_nodes"],
                "added_edges": report["added_edges"],
                "validation_warnings": report["warnings"],
                "stats": stats,
                "graph": graph,
            })
        except ClientDisconnectedError:
            return
        except ProviderError as exc:
            self.sse_send("error", {"message": str(exc)})
        except Exception as exc:  # noqa: BLE001 - SSE 已开始，只能用 error 事件
            traceback.print_exc()
            self.sse_send("error", {"message": f"{type(exc).__name__}: {exc}"})

    def _expand_node(self, goal_id: str) -> None:
        body = self.read_json()
        node_id = clean_str(body.get("node_id"))
        operator = clean_str(body.get("operator")) or "why"
        instruction = clean_str(body.get("instruction"))
        try:
            count = max(1, min(8, int(body.get("count", 3))))
        except (TypeError, ValueError):
            count = 3
        if operator not in ("why", "how", "alt_fail", "custom"):
            raise ValueError(f"未知操作：{operator}")
        if not node_id:
            raise ValueError("node_id 不能为空")
        if goal_id == GLOBAL_SCOPE:
            raise ValueError("公共知识库用于浏览与单节点学习；请先新建或选择一个学习目标后再补充知识点")
        goal = self.server.db.get_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        context = self.server.engine.node_context(goal_id, node_id)
        if not context:
            raise KeyError(f"节点不存在：{node_id}")

        _config, catalog, provider = self._provider_bundle()
        self.sse_start()
        try:
            sse_stage_or_abort(self, "parse", f"正在查看「{context['node'].get('name')}」的相关内容…")
            sse_emit(self, "meta", {"goal_id": goal_id, "node_id": node_id, "operator": operator, "count": count})
            payload = provider.expand_node(
                node=context["node"],
                goal=goal,
                context=context,
                operator=operator,
                instruction=instruction,
                count=count,
                catalog=prompts.catalog_text(catalog),
                background=(goal or {}).get("user_background", ""),
                prereq_status=self._prereq_status_text(context),
                note=(self.server.db.get_note(goal_id, node_id) or {}).get("content_md", ""),
                on_delta=lambda text: sse_emit(self, "delta", {"text": text}),
                on_stage=lambda step, message: sse_stage_or_abort(self, step, message),
            )
            self.sse_stage("validate", "正在检查补充内容与学习顺序…")
            report = self.server.engine.apply_expansion(goal_id, node_id, payload, operator)
            graph = self.server.engine.goal_graph(goal_id)
            goal = self.server.db.get_goal(goal_id)
            stats = self.server.engine.goal_stats(goal)
            self.sse_send("done", {
                "goal_id": goal_id,
                "node_id": node_id,
                "operator": operator,
                "batch_id": report.get("batch_id", ""),
                "reused_ids": report["reused_ids"],
                "added_nodes": report["added_nodes"],
                "added_edges": report["added_edges"],
                "validation_warnings": report["warnings"],
                "stats": stats,
                "graph": graph,
            })
        except ClientDisconnectedError:
            return
        except ProviderError as exc:
            self.sse_send("error", {"message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.sse_send("error", {"message": f"{type(exc).__name__}: {exc}"})

    # ---------------------------------------------------------------- nodes
    def _node_state(self, goal_id: str, node_id: str) -> None:
        goal = self._scope_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        graph = self.server.engine.goal_graph(goal_id)
        node = next((n for n in graph["nodes"] if n["id"] == node_id), None)
        if not node:
            raise KeyError(f"节点不存在：{node_id}")
        progress = (
            self.server.db.get_progress(goal_id, node_id)
            or node.get("_progress")
            or self.server.db.default_progress(goal_id, node_id)
        )
        note = self.server.db.get_note(goal_id, node_id) or self.server.db.default_note(goal_id, node_id)
        messages = self.server.db.list_messages(goal_id, node_id)
        self.send_json({
            "goal_id": goal_id,
            "node_id": node_id,
            "node": node,
            "goal": goal,
            "progress": progress,
            "note": note,
            "messages": messages,
        })

    def _node_chat(self, goal_id: str, node_id: str) -> None:
        body = self.read_json()
        message = clean_str(body.get("message"))
        quick_action = clean_str(body.get("quick_action"))
        if not message:
            raise ValueError("提问内容不能为空")
        goal = self._scope_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        context = self.server.engine.node_context(goal_id, node_id)
        if not context:
            raise KeyError(f"节点不存在：{node_id}")

        self._auto_learning(goal_id, node_id)
        history = self.server.db.list_messages(goal_id, node_id)
        progress = (
            self.server.db.get_progress(goal_id, node_id)
            or node.get("_progress")
            or self.server.db.default_progress(goal_id, node_id)
        )
        note = self.server.db.get_note(goal_id, node_id) or self.server.db.default_note(goal_id, node_id)
        messages = prompts.chat_messages(
            context["node"], goal, context, history, message, quick_action,
            note=note.get("content_md", ""), progress=progress,
        )
        user_message = self.server.db.add_message(goal_id, node_id, "user", message)

        _config, catalog, provider = self._provider_bundle()
        self.sse_start()
        thinking_chunks: list[str] = []
        try:
            sse_stage_or_abort(self, "context", "正在整理相关背景…")
            chunks: list[str] = []
            for text in provider.chat(
                messages,
                node=context["node"],
                goal=goal,
                context=context,
                user_message=message,
                quick_action=quick_action,
                on_delta=lambda chunk: sse_emit(self, "delta", {"text": chunk}),
                on_thinking=lambda chunk: (thinking_chunks.append(chunk), sse_emit(self, "thinking", {"text": chunk})),
            ):
                chunks.append(text)
            answer = "".join(chunks).strip()
            if not answer:
                raise ProviderError("模型没有返回内容")
            message_meta = {"thinking": "".join(thinking_chunks).strip()} if "".join(thinking_chunks).strip() else {}
            assistant_message = self.server.db.add_message(goal_id, node_id, "assistant", answer, message_meta)
            self.sse_send("done", {
                "goal_id": goal_id,
                "node_id": node_id,
                "user_message": user_message,
                "assistant_message": assistant_message,
                "messages": self.server.db.list_messages(goal_id, node_id),
            })
        except ClientDisconnectedError:
            return
        except ProviderError as exc:
            self.sse_send("error", {"message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.sse_send("error", {"message": f"{type(exc).__name__}: {exc}"})

    def _update_progress(self, goal_id: str, node_id: str) -> None:
        body = self.read_json()
        goal = self._scope_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        graph = self.server.engine.goal_graph(goal_id)
        if not any(n["id"] == node_id for n in graph["nodes"]):
            raise KeyError(f"节点不存在：{node_id}")
        status = body.get("status")
        if status is not None and status not in PROGRESS_STATUSES:
            raise ValueError(f"非法学习状态：{status}")
        cando_checked = body.get("cando_checked")
        custom_cando = body.get("custom_cando")
        if cando_checked is not None and not isinstance(cando_checked, list):
            raise ValueError("cando_checked 必须是数组")
        if custom_cando is not None and not isinstance(custom_cando, list):
            raise ValueError("custom_cando 必须是数组")
        if status is None and cando_checked:
            current = self.server.db.get_progress(goal_id, node_id) or self.server.db.default_progress(goal_id, node_id)
            if current.get("status") == "unstarted":
                status = "learning"
        progress = self.server.db.upsert_progress(
            goal_id, node_id,
            status=status,
            cando_checked=cando_checked,
            custom_cando=custom_cando,
        )
        # 具体目标同时同步全库视图的掌握状态；全库作用域本身就是 __global__，无需重复写
        if goal_id != GLOBAL_SCOPE:
            self.server.db.upsert_progress(
                GLOBAL_SCOPE, node_id,
                status=progress["status"],
                cando_checked=progress["cando_checked"],
                custom_cando=progress.get("custom_cando", []),
            )
        stats = self._scope_stats(goal_id, goal)
        self.send_json({
            "ok": True,
            "progress": progress,
            "stats": stats,
        })

    def _study_guide(self, goal_id: str, node_id: str) -> None:
        body = self.read_json()
        regenerate = bool(body.get("regenerate", False))
        goal = self._scope_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        context = self.server.engine.node_context(goal_id, node_id)
        if not context:
            raise KeyError(f"节点不存在：{node_id}")
        self._auto_learning(goal_id, node_id)
        progress = (
            self.server.db.get_progress(goal_id, node_id)
            or node.get("_progress")
            or self.server.db.default_progress(goal_id, node_id)
        )
        note = self.server.db.get_note(goal_id, node_id) or self.server.db.default_note(goal_id, node_id)

        self.sse_start()
        try:
            sse_stage_or_abort(self, "context", "正在准备讲解内容…")
            cached = progress.get("study_guide_md", "")
            if cached and not regenerate:
                self.sse_send("cached", {"cached": True})
                self.sse_send("delta", {"text": cached})
                self.sse_send("done", {
                    "goal_id": goal_id, "node_id": node_id,
                    "guide": cached, "cached": True, "progress": progress,
                })
                return
            _config, catalog, provider = self._provider_bundle()
            messages = prompts.study_guide_messages(
                context["node"], goal, progress,
                background=(goal or {}).get("user_background", ""),
                prereq_status=self._prereq_status_text(context),
                note=note.get("content_md", ""),
            )
            chunks: list[str] = []
            for text in provider.study_guide(
                messages,
                node=context["node"],
                goal=goal,
                progress=progress,
                on_delta=lambda chunk: sse_emit(self, "delta", {"text": chunk}),
            ):
                chunks.append(text)
            guide = "".join(chunks).strip()
            if not guide:
                raise ProviderError("模型没有返回学习指南内容")
            progress = self.server.db.upsert_progress(goal_id, node_id, study_guide_md=guide)
            self.sse_send("done", {
                "goal_id": goal_id, "node_id": node_id,
                "guide": guide, "cached": False, "progress": progress,
            })
        except ClientDisconnectedError:
            return
        except ProviderError as exc:
            self.sse_send("error", {"message": str(exc)})
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            self.sse_send("error", {"message": f"{type(exc).__name__}: {exc}"})

    # ----------------------------------------------------------------- notes
    def _save_note(self, goal_id: str, node_id: str) -> None:
        body = self.read_json()
        if not self._scope_goal(goal_id):
            raise KeyError(f"目标不存在：{goal_id}")
        content = body.get("content_md")
        if content is None:
            raise ValueError("content_md 不能为空")
        tags = body.get("tags")
        if tags is not None and not isinstance(tags, list):
            raise ValueError("tags 必须是数组")
        note = self.server.db.upsert_note(goal_id, node_id, str(content), tags)
        if str(content).strip():
            self._auto_learning(goal_id, node_id)
        self.send_json({"ok": True, "note": note})

    def _append_note(self, goal_id: str, node_id: str) -> None:
        body = self.read_json()
        # 摘录可能含多行 Markdown / 代码块：只规范化换行与首尾空行，保留内部空格与缩进
        snippet = str(body.get("snippet_md") or "").replace("\r\n", "\n").replace("\r", "\n").strip("\n")
        if not snippet.strip():
            raise ValueError("snippet_md 不能为空")
        if not self._scope_goal(goal_id):
            raise KeyError(f"目标不存在：{goal_id}")
        note = self.server.db.get_note(goal_id, node_id) or self.server.db.default_note(goal_id, node_id)
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        block = f"### 📌 Agent 摘录 · {stamp}\n\n{snippet}\n"
        content = (note.get("content_md") or "").rstrip()
        content = f"{content}\n\n{block}" if content else block
        saved = self.server.db.upsert_note(goal_id, node_id, content, note.get("tags") or [])
        self._auto_learning(goal_id, node_id)
        if goal_id != GLOBAL_SCOPE:
            self.server.engine.attach_node_to_goal(goal_id, node_id)
        self.send_json({"ok": True, "note": saved, "appended": True})

    # ---------------------------------------------------------------- export
    def _export_markdown(self, goal_id: str) -> None:
        goal = self.server.db.get_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        markdown = self.server.engine.export_markdown(goal_id)
        if markdown is None:
            raise KeyError(f"目标不存在：{goal_id}")
        body = markdown.encode("utf-8")
        ascii_name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"knet-agent-{goal_id}") or "knet-agent"
        filename = f"{ascii_name}.md"
        utf8_name = quote(f"knet-{goal_id}-{goal.get('title', 'goal')}.md")
        self.send_response(200)
        self.send_header("Content-Type", "text/markdown; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Content-Disposition", f"attachment; filename=\"{filename}\"; filename*=UTF-8''{utf8_name}")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    # --------------------------------------------------------------- static
    def _serve_static(self, path: str) -> None:
        web_dir = self.server.web_dir
        relative = path.lstrip("/")
        if relative in ("", "index.html"):
            relative = "index.html"
        elif relative.startswith("app/"):
            relative = relative[len("app/"):]
        candidate = (web_dir / relative).resolve()
        try:
            candidate.relative_to(web_dir)
        except ValueError:
            self.send_error_json(403, "非法路径", "forbidden")
            return
        if candidate.is_dir():
            candidate = candidate / "index.html"
        if not candidate.exists() or not candidate.is_file():
            if relative in ("favicon.ico",):
                self.send_response(204)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_error_json(404, f"资源不存在：/{relative}", "not_found")
            return
        body = candidate.read_bytes()
        content_type = MIME_TYPES.get(candidate.suffix.lower())
        if not content_type:
            content_type = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-cache")
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    db_path: str | Path | None = None,
    config_path: str | Path | None = None,
    root: str | Path | None = None,
    web_dir: str | Path | None = None,
) -> KnetHTTPServer:
    root_path = Path(root).resolve() if root else ROOT
    db_file = Path(db_path) if db_path else Path(os.environ.get("KNET_DB_PATH") or DEFAULT_DB_PATH)
    config_file = Path(config_path) if config_path else Path(os.environ.get("KNET_CONFIG_PATH") or DEFAULT_CONFIG_PATH)
    web_path = Path(web_dir).resolve() if web_dir else (root_path / "web" / "app").resolve()
    db = Database(db_file)
    auto_backup_database(db)
    store = ConfigStore(config_file)
    engine = GraphEngine(root_path, db)
    return KnetHTTPServer((host, int(port)), KnetHandler, db=db, config_store=store, engine=engine, web_dir=web_path)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="knet-agent：Agent 驱动的树网知识学习系统")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db", default=None, help="SQLite 路径（默认 workspace/knet_agent.db）")
    parser.add_argument("--config", default=None, help="Agent 配置路径（默认 workspace/config.json）")
    parser.add_argument("--open", action="store_true", help="启动后自动打开浏览器")
    args = parser.parse_args(argv)
    server = create_server(args.host, args.port, db_path=args.db, config_path=args.config)
    url = f"http://{args.host}:{args.port}"
    print("=" * 64)
    print("  knet · Agent 驱动的树网知识学习系统")
    print(f"  访问地址：{url}")
    print(f"  基座节点：{len(server.engine.catalog())}（data/graph.json，只读）")
    print(f"  数据库：{server.db.path}")
    print(f"  配置：{server.config_store.path}")
    print("  按 Ctrl+C 停止服务")
    print("=" * 64)
    if args.open:
        import webbrowser
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在停止…")
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
