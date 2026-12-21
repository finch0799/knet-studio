#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SQLite 持久化层：目标、目标叠加层节点/边、学习进度、笔记、对话。

只使用 Python 标准库 sqlite3。每个方法独立开连接（ThreadingHTTPServer 下安全），
连接启用 WAL 与 busy_timeout，足以支撑本地单用户并发读写。
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

DEFAULT_DB_REL = Path("workspace") / "knet_agent.db"
GLOBAL_SCOPE = "__global__"

PROGRESS_STATUSES = ("unstarted", "learning", "mastered", "skipped")

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS goals (
    id                TEXT PRIMARY KEY,
    title             TEXT NOT NULL,
    prompt            TEXT NOT NULL DEFAULT '',
    user_background   TEXT NOT NULL DEFAULT '',
    story             TEXT NOT NULL DEFAULT '',
    done              TEXT NOT NULL DEFAULT '',
    non_goals_json    TEXT NOT NULL DEFAULT '[]',
    steps_json        TEXT NOT NULL DEFAULT '[]',
    root_node_ids_json TEXT NOT NULL DEFAULT '[]',
    created_at        TEXT NOT NULL,
    updated_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS goal_nodes (
    goal_id     TEXT NOT NULL,
    node_id     TEXT NOT NULL,
    data_json   TEXT NOT NULL,
    origin      TEXT NOT NULL DEFAULT 'agent_goal',
    batch_id    TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL,
    PRIMARY KEY (goal_id, node_id)
);

CREATE TABLE IF NOT EXISTS goal_edges (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id           TEXT NOT NULL,
    edge_kind         TEXT NOT NULL,
    from_id           TEXT NOT NULL,
    to_id             TEXT NOT NULL,
    strength_or_type  TEXT NOT NULL,
    reason            TEXT NOT NULL DEFAULT '',
    batch_id          TEXT NOT NULL DEFAULT '',
    created_at        TEXT NOT NULL,
    UNIQUE (goal_id, edge_kind, from_id, to_id, strength_or_type)
);

CREATE TABLE IF NOT EXISTS node_progress (
    goal_id            TEXT NOT NULL,
    node_id            TEXT NOT NULL,
    status             TEXT NOT NULL DEFAULT 'unstarted',
    cando_checked_json TEXT NOT NULL DEFAULT '[]',
    custom_cando_json  TEXT NOT NULL DEFAULT '[]',
    study_guide_md     TEXT NOT NULL DEFAULT '',
    updated_at         TEXT NOT NULL,
    PRIMARY KEY (goal_id, node_id)
);

CREATE TABLE IF NOT EXISTS node_notes (
    goal_id     TEXT NOT NULL,
    node_id     TEXT NOT NULL,
    content_md  TEXT NOT NULL DEFAULT '',
    tags_json   TEXT NOT NULL DEFAULT '[]',
    updated_at  TEXT NOT NULL,
    PRIMARY KEY (goal_id, node_id)
);

CREATE TABLE IF NOT EXISTS node_messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id     TEXT NOT NULL,
    node_id     TEXT NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    meta_json   TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS goal_messages (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    goal_id        TEXT NOT NULL,
    focus_node_id  TEXT NOT NULL DEFAULT '',
    role           TEXT NOT NULL,
    content        TEXT NOT NULL,
    meta_json      TEXT NOT NULL DEFAULT '{}',
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS goal_batches (
    batch_id         TEXT PRIMARY KEY,
    goal_id          TEXT NOT NULL,
    op_type          TEXT NOT NULL,
    source_node_id   TEXT NOT NULL DEFAULT '',
    prev_steps_json  TEXT NOT NULL DEFAULT '[]',
    prev_roots_json  TEXT NOT NULL DEFAULT '[]',
    created_at       TEXT NOT NULL,
    undone           INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_goal_nodes_goal ON goal_nodes(goal_id);
CREATE INDEX IF NOT EXISTS idx_goal_edges_goal ON goal_edges(goal_id);
CREATE INDEX IF NOT EXISTS idx_messages_node ON node_messages(goal_id, node_id, id);
CREATE INDEX IF NOT EXISTS idx_progress_goal ON node_progress(goal_id);
CREATE INDEX IF NOT EXISTS idx_notes_goal ON node_notes(goal_id);
CREATE INDEX IF NOT EXISTS idx_goal_messages_goal ON goal_messages(goal_id, id);
CREATE INDEX IF NOT EXISTS idx_goal_batches_goal ON goal_batches(goal_id, created_at);
"""


def now_iso() -> str:
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def _json_load(raw: Any, fallback: Any) -> Any:
    if raw is None:
        return fallback
    if isinstance(raw, (list, dict)):
        return raw
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return fallback
    return value if isinstance(value, type(fallback)) else fallback


def _json_dump(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _dedupe(items: Iterable[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for item in items:
        if not isinstance(item, str):
            continue
        item = item.strip()
        if item and item not in seen:
            seen.add(item)
            out.append(item)
    return out


class Database:
    """轻量 SQLite 数据访问对象。"""

    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._schema_lock = threading.Lock()
        self._schema_ready = False
        self.init()

    # ------------------------------------------------------------------ infra
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA busy_timeout=15000")
        conn.execute("PRAGMA foreign_keys=OFF")
        return conn

    def init(self) -> None:
        with self._schema_lock:
            if self._schema_ready:
                return
            conn = self._connect()
            try:
                conn.executescript(SCHEMA_SQL)
                # 幂等增量迁移：旧库没有 batch_id 列时补齐，不重建表。
                for table in ("goal_nodes", "goal_edges"):
                    columns = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                    if "batch_id" not in columns:
                        conn.execute(f"ALTER TABLE {table} ADD COLUMN batch_id TEXT NOT NULL DEFAULT ''")
                message_columns = {row["name"] for row in conn.execute("PRAGMA table_info(node_messages)").fetchall()}
                if "meta_json" not in message_columns:
                    conn.execute("ALTER TABLE node_messages ADD COLUMN meta_json TEXT NOT NULL DEFAULT '{}'")
                conn.commit()
            finally:
                conn.close()
            self._schema_ready = True

    # ------------------------------------------------------------------ goals
    def next_goal_id(self) -> str:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT id FROM goals").fetchall()
        finally:
            conn.close()
        biggest = 0
        for row in rows:
            m = re.fullmatch(r"G(\d+)", str(row["id"] or ""))
            if m:
                biggest = max(biggest, int(m.group(1)))
        return f"G{biggest + 1}"

    def create_goal(
        self,
        title: str,
        prompt: str = "",
        user_background: str = "",
        story: str = "",
        done: str = "",
        non_goals: Iterable[str] | None = None,
        steps: Iterable[dict] | None = None,
        root_node_ids: Iterable[str] | None = None,
        goal_id: str | None = None,
    ) -> dict:
        goal_id = goal_id or self.next_goal_id()
        stamp = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO goals
                   (id, title, prompt, user_background, story, done,
                    non_goals_json, steps_json, root_node_ids_json, created_at, updated_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    goal_id,
                    str(title).strip(),
                    str(prompt or ""),
                    str(user_background or ""),
                    str(story or ""),
                    str(done or ""),
                    _json_dump(list(non_goals or [])),
                    _json_dump(list(steps or [])),
                    _json_dump(_dedupe(list(root_node_ids or []))),
                    stamp,
                    stamp,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        return self.get_goal(goal_id)  # type: ignore[return-value]

    def _goal_row_to_dict(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "title": row["title"],
            "prompt": row["prompt"],
            "user_background": row["user_background"],
            "story": row["story"],
            "done": row["done"],
            "non_goals": _json_load(row["non_goals_json"], []),
            "steps": _json_load(row["steps_json"], []),
            "root_node_ids": _json_load(row["root_node_ids_json"], []),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def get_goal(self, goal_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute("SELECT * FROM goals WHERE id = ?", (goal_id,)).fetchone()
        finally:
            conn.close()
        return self._goal_row_to_dict(row) if row else None

    def list_goals(self) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM goals ORDER BY created_at ASC, id ASC").fetchall()
        finally:
            conn.close()
        return [self._goal_row_to_dict(r) for r in rows]

    def update_goal(self, goal_id: str, **fields: Any) -> dict | None:
        allowed = {
            "title", "prompt", "user_background", "story", "done",
            "non_goals", "steps", "root_node_ids",
        }
        column_map = {
            "non_goals": "non_goals_json",
            "steps": "steps_json",
            "root_node_ids": "root_node_ids_json",
        }
        sets: list[str] = []
        params: list[Any] = []
        for key, value in fields.items():
            if key not in allowed:
                continue
            column = column_map.get(key, key)
            if key in ("non_goals", "steps", "root_node_ids"):
                value = _json_dump(list(value or []))
            sets.append(f"{column} = ?")
            params.append(value)
        if not sets:
            return self.get_goal(goal_id)
        sets.append("updated_at = ?")
        params.append(now_iso())
        params.append(goal_id)
        conn = self._connect()
        try:
            conn.execute(f"UPDATE goals SET {', '.join(sets)} WHERE id = ?", params)
            conn.commit()
        finally:
            conn.close()
        return self.get_goal(goal_id)

    def update_goal_meta(
        self,
        goal_id: str,
        title: str | None = None,
        done: str | None = None,
        story: str | None = None,
        non_goals: Iterable[str] | None = None,
    ) -> dict | None:
        fields: dict[str, Any] = {}
        if title is not None:
            fields["title"] = str(title).strip()
        if done is not None:
            fields["done"] = str(done)
        if story is not None:
            fields["story"] = str(story)
        if non_goals is not None:
            fields["non_goals"] = list(non_goals)
        return self.update_goal(goal_id, **fields)

    def delete_goal(self, goal_id: str) -> bool:
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM goals WHERE id = ?", (goal_id,))
            if cur.rowcount == 0:
                conn.rollback()
                return False
            for table in ("goal_nodes", "goal_edges", "node_progress", "node_notes", "node_messages",
                          "goal_messages", "goal_batches"):
                conn.execute(f"DELETE FROM {table} WHERE goal_id = ?", (goal_id,))
            conn.commit()
            return True
        finally:
            conn.close()

    # -------------------------------------------------------------- goal nodes
    def upsert_goal_node(
        self, goal_id: str, node_id: str, data: dict, origin: str = "agent_goal", batch_id: str = ""
    ) -> dict:
        stamp = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO goal_nodes (goal_id, node_id, data_json, origin, batch_id, created_at)
                   VALUES (?,?,?,?,?,?)
                   ON CONFLICT(goal_id, node_id) DO UPDATE SET
                     data_json = excluded.data_json,
                     origin = excluded.origin,
                     batch_id = CASE WHEN excluded.batch_id != '' THEN excluded.batch_id ELSE goal_nodes.batch_id END""",
                (goal_id, node_id, _json_dump(data), origin, batch_id or "", stamp),
            )
            conn.commit()
        finally:
            conn.close()
        return {"goal_id": goal_id, "node_id": node_id, "data": data, "origin": origin, "batch_id": batch_id}

    def update_goal_node(self, goal_id: str, node_id: str, patch: dict) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT data_json FROM goal_nodes WHERE goal_id = ? AND node_id = ?", (goal_id, node_id)
            ).fetchone()
            if not row:
                return None
            data = _json_load(row["data_json"], {})
            for key in ("name", "summary", "why", "title", "aliases"):
                if key in patch and patch[key] is not None:
                    data[key] = patch[key]
            conn.execute(
                "UPDATE goal_nodes SET data_json = ? WHERE goal_id = ? AND node_id = ?",
                (_json_dump(data), goal_id, node_id),
            )
            conn.commit()
        finally:
            conn.close()
        data.setdefault("id", node_id)
        return data

    def remove_goal_node(self, goal_id: str, node_id: str) -> int:
        conn = self._connect()
        try:
            cur = conn.execute(
                "DELETE FROM goal_nodes WHERE goal_id = ? AND node_id = ?", (goal_id, node_id)
            )
            removed = cur.rowcount
            conn.execute(
                "DELETE FROM goal_edges WHERE goal_id = ? AND (from_id = ? OR to_id = ?)",
                (goal_id, node_id, node_id),
            )
            conn.commit()
            return removed
        finally:
            conn.close()

    def list_goal_nodes(self, goal_id: str) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT node_id, data_json, origin, batch_id, created_at FROM goal_nodes WHERE goal_id = ? ORDER BY created_at ASC, node_id ASC",
                (goal_id,),
            ).fetchall()
        finally:
            conn.close()
        out = []
        for row in rows:
            data = _json_load(row["data_json"], {})
            data.setdefault("id", row["node_id"])
            out.append({
                "node_id": row["node_id"],
                "data": data,
                "origin": row["origin"],
                "batch_id": row["batch_id"],
                "created_at": row["created_at"],
            })
        return out

    def count_goal_nodes(self, goal_id: str) -> int:
        conn = self._connect()
        try:
            row = conn.execute("SELECT COUNT(*) AS c FROM goal_nodes WHERE goal_id = ?", (goal_id,)).fetchone()
        finally:
            conn.close()
        return int(row["c"] if row else 0)

    # -------------------------------------------------------------- goal edges
    def add_goal_edge(
        self,
        goal_id: str,
        edge_kind: str,
        from_id: str,
        to_id: str,
        strength_or_type: str,
        reason: str = "",
        batch_id: str = "",
    ) -> bool:
        """插入一条边；重复（唯一约束）返回 False。"""
        conn = self._connect()
        try:
            cur = conn.execute(
                """INSERT OR IGNORE INTO goal_edges
                   (goal_id, edge_kind, from_id, to_id, strength_or_type, reason, batch_id, created_at)
                   VALUES (?,?,?,?,?,?,?,?)""",
                (goal_id, edge_kind, from_id, to_id, strength_or_type, reason or "", batch_id or "", now_iso()),
            )
            if cur.rowcount == 0 and batch_id:
                conn.execute(
                    """UPDATE goal_edges SET batch_id = ?
                       WHERE goal_id = ? AND edge_kind = ? AND from_id = ? AND to_id = ? AND strength_or_type = ?""",
                    (batch_id, goal_id, edge_kind, from_id, to_id, strength_or_type),
                )
            conn.commit()
            return cur.rowcount > 0
        finally:
            conn.close()

    def list_goal_edges(self, goal_id: str) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM goal_edges WHERE goal_id = ? ORDER BY id ASC", (goal_id,)
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    # ---------------------------------------------------------------- progress
    def get_progress(self, goal_id: str, node_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM node_progress WHERE goal_id = ? AND node_id = ?", (goal_id, node_id)
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        return {
            "goal_id": row["goal_id"],
            "node_id": row["node_id"],
            "status": row["status"],
            "cando_checked": _json_load(row["cando_checked_json"], []),
            "custom_cando": _json_load(row["custom_cando_json"], []),
            "study_guide_md": row["study_guide_md"],
            "updated_at": row["updated_at"],
        }

    def default_progress(self, goal_id: str, node_id: str) -> dict:
        return {
            "goal_id": goal_id,
            "node_id": node_id,
            "status": "unstarted",
            "cando_checked": [],
            "custom_cando": [],
            "study_guide_md": "",
            "updated_at": "",
        }

    def upsert_progress(
        self,
        goal_id: str,
        node_id: str,
        status: str | None = None,
        cando_checked: Iterable[Any] | None = None,
        custom_cando: Iterable[Any] | None = None,
        study_guide_md: str | None = None,
    ) -> dict:
        current = self.get_progress(goal_id, node_id) or self.default_progress(goal_id, node_id)
        if status is not None:
            current["status"] = status if status in PROGRESS_STATUSES else current["status"]
        if cando_checked is not None:
            current["cando_checked"] = list(cando_checked)
        if custom_cando is not None:
            current["custom_cando"] = list(custom_cando)
        if study_guide_md is not None:
            current["study_guide_md"] = str(study_guide_md)
        stamp = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO node_progress
                   (goal_id, node_id, status, cando_checked_json, custom_cando_json, study_guide_md, updated_at)
                   VALUES (?,?,?,?,?,?,?)
                   ON CONFLICT(goal_id, node_id) DO UPDATE SET
                     status = excluded.status,
                     cando_checked_json = excluded.cando_checked_json,
                     custom_cando_json = excluded.custom_cando_json,
                     study_guide_md = excluded.study_guide_md,
                     updated_at = excluded.updated_at""",
                (
                    goal_id,
                    node_id,
                    current["status"],
                    _json_dump(current["cando_checked"]),
                    _json_dump(current["custom_cando"]),
                    current["study_guide_md"],
                    stamp,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        current["updated_at"] = stamp
        return current

    def progress_map(self, goal_id: str) -> dict[str, dict]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM node_progress WHERE goal_id = ?", (goal_id,)).fetchall()
        finally:
            conn.close()
        out = {}
        for row in rows:
            out[row["node_id"]] = {
                "goal_id": row["goal_id"],
                "node_id": row["node_id"],
                "status": row["status"],
                "cando_checked": _json_load(row["cando_checked_json"], []),
                "custom_cando": _json_load(row["custom_cando_json"], []),
                "study_guide_md": row["study_guide_md"],
                "updated_at": row["updated_at"],
            }
        return out

    def status_counts(self, goal_id: str) -> dict[str, int]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT status, COUNT(*) AS c FROM node_progress WHERE goal_id = ? GROUP BY status",
                (goal_id,),
            ).fetchall()
        finally:
            conn.close()
        counts = {status: 0 for status in PROGRESS_STATUSES}
        for row in rows:
            counts[row["status"]] = int(row["c"])
        return counts

    # ------------------------------------------------------------------- notes
    def get_note(self, goal_id: str, node_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute(
                "SELECT * FROM node_notes WHERE goal_id = ? AND node_id = ?", (goal_id, node_id)
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        return {
            "goal_id": row["goal_id"],
            "node_id": row["node_id"],
            "content_md": row["content_md"],
            "tags": _json_load(row["tags_json"], []),
            "updated_at": row["updated_at"],
        }

    def default_note(self, goal_id: str, node_id: str) -> dict:
        return {
            "goal_id": goal_id,
            "node_id": node_id,
            "content_md": "",
            "tags": [],
            "updated_at": "",
        }

    def upsert_note(self, goal_id: str, node_id: str, content_md: str, tags: Iterable[Any] | None = None) -> dict:
        current = self.get_note(goal_id, node_id) or self.default_note(goal_id, node_id)
        current["content_md"] = str(content_md or "")
        if tags is not None:
            current["tags"] = _dedupe(str(t) for t in tags)
        stamp = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO node_notes (goal_id, node_id, content_md, tags_json, updated_at)
                   VALUES (?,?,?,?,?)
                   ON CONFLICT(goal_id, node_id) DO UPDATE SET
                     content_md = excluded.content_md,
                     tags_json = excluded.tags_json,
                     updated_at = excluded.updated_at""",
                (goal_id, node_id, current["content_md"], _json_dump(current["tags"]), stamp),
            )
            conn.commit()
        finally:
            conn.close()
        current["updated_at"] = stamp
        return current

    def note_map(self, goal_id: str) -> dict[str, dict]:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT * FROM node_notes WHERE goal_id = ?", (goal_id,)).fetchall()
        finally:
            conn.close()
        return {
            row["node_id"]: {
                "goal_id": row["goal_id"],
                "node_id": row["node_id"],
                "content_md": row["content_md"],
                "tags": _json_load(row["tags_json"], []),
                "updated_at": row["updated_at"],
            }
            for row in rows
        }

    # ---------------------------------------------------------------- messages
    def add_message(self, goal_id: str, node_id: str, role: str, content: str,
                    meta: dict | None = None) -> dict:
        stamp = now_iso()
        meta_json = json.dumps(meta or {}, ensure_ascii=False)
        conn = self._connect()
        try:
            cur = conn.execute(
                """INSERT INTO node_messages (goal_id, node_id, role, content, meta_json, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (goal_id, node_id, role, str(content or ""), meta_json, stamp),
            )
            conn.commit()
            msg_id = cur.lastrowid
        finally:
            conn.close()
        return {
            "id": msg_id,
            "goal_id": goal_id,
            "node_id": node_id,
            "role": role,
            "content": str(content or ""),
            "meta_json": meta_json,
            "created_at": stamp,
        }

    def list_messages(self, goal_id: str, node_id: str) -> list[dict]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT * FROM node_messages WHERE goal_id = ? AND node_id = ? ORDER BY id ASC",
                (goal_id, node_id),
            ).fetchall()
        finally:
            conn.close()
        return [dict(r) for r in rows]

    def clear_messages(self, goal_id: str, node_id: str) -> int:
        conn = self._connect()
        try:
            cur = conn.execute(
                "DELETE FROM node_messages WHERE goal_id = ? AND node_id = ?", (goal_id, node_id)
            )
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def message_counts(self, goal_id: str) -> dict[str, int]:
        conn = self._connect()
        try:
            rows = conn.execute(
                "SELECT node_id, COUNT(*) AS c FROM node_messages WHERE goal_id = ? GROUP BY node_id",
                (goal_id,),
            ).fetchall()
        finally:
            conn.close()
        return {row["node_id"]: int(row["c"]) for row in rows}

    # ---------------------------------------------------------- goal messages
    def _goal_message_row(self, row: sqlite3.Row) -> dict:
        return {
            "id": row["id"],
            "goal_id": row["goal_id"],
            "focus_node_id": row["focus_node_id"],
            "role": row["role"],
            "content": row["content"],
            "meta": _json_load(row["meta_json"], {}),
            "created_at": row["created_at"],
        }

    def add_goal_message(
        self,
        goal_id: str,
        role: str,
        content: str,
        focus_node_id: str = "",
        meta: dict | None = None,
    ) -> dict:
        stamp = now_iso()
        conn = self._connect()
        try:
            cur = conn.execute(
                """INSERT INTO goal_messages (goal_id, focus_node_id, role, content, meta_json, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (goal_id, focus_node_id or "", role, str(content or ""), _json_dump(meta or {}), stamp),
            )
            conn.commit()
            msg_id = cur.lastrowid
        finally:
            conn.close()
        return {
            "id": msg_id,
            "goal_id": goal_id,
            "focus_node_id": focus_node_id or "",
            "role": role,
            "content": str(content or ""),
            "meta": meta or {},
            "created_at": stamp,
        }

    def list_goal_messages(self, goal_id: str, focus_node_id: str | None = None) -> list[dict]:
        conn = self._connect()
        try:
            if focus_node_id:
                rows = conn.execute(
                    """SELECT * FROM goal_messages
                       WHERE goal_id = ? AND (focus_node_id = '' OR focus_node_id = ?)
                       ORDER BY id ASC""",
                    (goal_id, focus_node_id),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM goal_messages WHERE goal_id = ? ORDER BY id ASC", (goal_id,)
                ).fetchall()
        finally:
            conn.close()
        return [self._goal_message_row(row) for row in rows]

    def clear_goal_messages(self, goal_id: str) -> int:
        conn = self._connect()
        try:
            cur = conn.execute("DELETE FROM goal_messages WHERE goal_id = ?", (goal_id,))
            conn.commit()
            return cur.rowcount
        finally:
            conn.close()

    def mark_batch_undone_in_messages(self, goal_id: str, batch_id: str) -> int:
        conn = self._connect()
        try:
            rows = conn.execute("SELECT id, meta_json FROM goal_messages WHERE goal_id = ?", (goal_id,)).fetchall()
            changed = 0
            for row in rows:
                meta = _json_load(row["meta_json"], {})
                if str(meta.get("batch_id") or "") != str(batch_id):
                    continue
                meta["undone"] = True
                conn.execute("UPDATE goal_messages SET meta_json = ? WHERE id = ?", (_json_dump(meta), row["id"]))
                changed += 1
            conn.commit()
            return changed
        finally:
            conn.close()

    # ----------------------------------------------------------- goal batches
    def record_batch(
        self,
        batch_id: str,
        goal_id: str,
        op_type: str,
        source_node_id: str = "",
        prev_steps: Iterable[dict] | None = None,
        prev_roots: Iterable[str] | None = None,
    ) -> dict:
        stamp = now_iso()
        conn = self._connect()
        try:
            conn.execute(
                """INSERT INTO goal_batches
                   (batch_id, goal_id, op_type, source_node_id, prev_steps_json, prev_roots_json, created_at, undone)
                   VALUES (?,?,?,?,?,?,?,0)""",
                (batch_id, goal_id, op_type, source_node_id or "",
                 _json_dump(list(prev_steps or [])), _json_dump(list(prev_roots or [])), stamp),
            )
            conn.commit()
        finally:
            conn.close()
        return {
            "batch_id": batch_id,
            "goal_id": goal_id,
            "op_type": op_type,
            "source_node_id": source_node_id or "",
            "prev_steps": list(prev_steps or []),
            "prev_roots": list(prev_roots or []),
            "created_at": stamp,
            "undone": False,
        }

    def get_latest_batch(self, goal_id: str) -> dict | None:
        conn = self._connect()
        try:
            row = conn.execute(
                """SELECT * FROM goal_batches WHERE goal_id = ? AND undone = 0
                   ORDER BY created_at DESC, rowid DESC LIMIT 1""",
                (goal_id,),
            ).fetchone()
        finally:
            conn.close()
        if not row:
            return None
        return {
            "batch_id": row["batch_id"],
            "goal_id": row["goal_id"],
            "op_type": row["op_type"],
            "source_node_id": row["source_node_id"],
            "prev_steps": _json_load(row["prev_steps_json"], []),
            "prev_roots": _json_load(row["prev_roots_json"], []),
            "created_at": row["created_at"],
            "undone": bool(row["undone"]),
        }

    def undo_batch(self, goal_id: str, batch_id: str | None = None) -> dict | None:
        batch = self.get_latest_batch(goal_id) if not batch_id else None
        if batch_id:
            conn = self._connect()
            try:
                row = conn.execute(
                    "SELECT * FROM goal_batches WHERE goal_id = ? AND batch_id = ?", (goal_id, batch_id)
                ).fetchone()
            finally:
                conn.close()
            if row:
                batch = {
                    "batch_id": row["batch_id"],
                    "goal_id": row["goal_id"],
                    "op_type": row["op_type"],
                    "source_node_id": row["source_node_id"],
                    "prev_steps": _json_load(row["prev_steps_json"], []),
                    "prev_roots": _json_load(row["prev_roots_json"], []),
                    "created_at": row["created_at"],
                    "undone": bool(row["undone"]),
                }
        if not batch or batch.get("undone"):
            return None
        conn = self._connect()
        try:
            nodes = conn.execute(
                "DELETE FROM goal_nodes WHERE goal_id = ? AND batch_id = ?", (goal_id, batch["batch_id"])
            ).rowcount
            edges = conn.execute(
                "DELETE FROM goal_edges WHERE goal_id = ? AND batch_id = ?", (goal_id, batch["batch_id"])
            ).rowcount
            conn.execute(
                """UPDATE goals SET steps_json = ?, root_node_ids_json = ?, updated_at = ?
                   WHERE id = ?""",
                (_json_dump(batch["prev_steps"]), _json_dump(batch["prev_roots"]), now_iso(), goal_id),
            )
            conn.execute(
                "UPDATE goal_batches SET undone = 1 WHERE goal_id = ? AND batch_id = ?",
                (goal_id, batch["batch_id"]),
            )
            conn.commit()
        finally:
            conn.close()
        self.mark_batch_undone_in_messages(goal_id, batch["batch_id"])
        batch["removed_nodes"] = int(nodes)
        batch["removed_edges"] = int(edges)
        batch["undone"] = True
        return batch

    # ---------------------------------------------------------------- backup
    BACKUP_TABLES = (
        "goals",
        "goal_nodes",
        "goal_edges",
        "node_progress",
        "node_notes",
        "node_messages",
        "goal_messages",
        "goal_batches",
    )

    def export_backup(self) -> dict:
        conn = self._connect()
        try:
            tables: dict[str, list[dict]] = {}
            for table in self.BACKUP_TABLES:
                rows = conn.execute(f"SELECT * FROM {table}").fetchall()
                tables[table] = [dict(row) for row in rows]
            return {
                "format": "knet-backup",
                "version": 1,
                "exported_at": now_iso(),
                "tables": tables,
            }
        finally:
            conn.close()

    # merge 模式必须去掉自增主键的表：否则跨库导入会按整数 id 覆盖其它目标下的数据
    MERGE_STRIP_ID_TABLES = ("goal_edges", "node_messages", "goal_messages")
    MESSAGE_DEDUPE_KEYS = {
        "node_messages": ("goal_id", "node_id", "role", "content", "created_at"),
        "goal_messages": ("goal_id", "focus_node_id", "role", "content", "created_at"),
    }
    BACKUP_REQUIRED_COLS: dict[str, tuple[str, ...]] = {
        "goals": ("id", "title", "created_at", "updated_at"),
        "goal_nodes": ("goal_id", "node_id", "data_json", "created_at"),
        "goal_edges": ("goal_id", "edge_kind", "from_id", "to_id", "strength_or_type", "created_at"),
        "node_progress": ("goal_id", "node_id", "updated_at"),
        "node_notes": ("goal_id", "node_id", "updated_at"),
        "node_messages": ("goal_id", "node_id", "role", "content", "created_at"),
        "goal_messages": ("goal_id", "role", "content", "created_at"),
        "goal_batches": ("batch_id", "goal_id", "op_type", "created_at"),
    }
    BACKUP_NONEMPTY_COLS = frozenset({
        "id", "title", "goal_id", "node_id", "batch_id", "op_type",
        "edge_kind", "from_id", "to_id", "strength_or_type", "role",
    })

    def validate_backup(self, payload: Any) -> dict[str, list[dict]]:
        """校验备份 JSON 顶层结构、版本、表结构与必填字段，非法时抛出明确中文 ValueError。"""
        if not isinstance(payload, dict):
            raise ValueError("备份文件格式无效：顶层必须是 JSON 对象")
        if "format" in payload and payload.get("format") != "knet-backup":
            raise ValueError("备份文件格式无效：format 必须为 knet-backup")
        if "version" in payload:
            ver = payload.get("version")
            if isinstance(ver, bool) or ver != 1:
                raise ValueError("不支持的备份文件版本，仅支持 version=1")
        tables_data = payload.get("tables")
        if not isinstance(tables_data, dict):
            raise ValueError("备份文件格式无效：缺少 tables 字段或类型错误")
        known_present = [t for t in self.BACKUP_TABLES if t in tables_data]
        if not known_present:
            raise ValueError("备份文件结构缺失：tables 中不包含任何已知数据表")

        validated: dict[str, list[dict]] = {}
        for table in self.BACKUP_TABLES:
            if table not in tables_data:
                continue
            rows = tables_data[table]
            if not isinstance(rows, list):
                raise ValueError(f"备份数据结构无效：tables.{table} 必须是数组")
            required_cols = self.BACKUP_REQUIRED_COLS.get(table, ())
            for idx, row in enumerate(rows):
                if not isinstance(row, dict):
                    raise ValueError(f"备份数据结构无效：tables.{table}[{idx}] 必须是对象")
                for col in required_cols:
                    val = row.get(col)
                    if val is None or (col in self.BACKUP_NONEMPTY_COLS and isinstance(val, str) and not val.strip()):
                        raise ValueError(f"备份数据缺少必填字段：tables.{table}[{idx}].{col}")
                for key, val in row.items():
                    if val is not None and not isinstance(val, (str, int, float, bool)):
                        raise ValueError(f"备份数据字段类型非法：tables.{table}[{idx}].{key}")
            validated[table] = rows
        return validated

    def import_backup(self, payload: dict, *, mode: str = "merge") -> dict[str, int]:
        if mode not in ("merge", "replace"):
            raise ValueError("无效的导入模式，仅支持 merge 或 replace")
        tables_data = self.validate_backup(payload)
        conn = sqlite3.connect(str(self.path), timeout=15.0, isolation_level=None)
        conn.row_factory = sqlite3.Row
        imported: dict[str, int] = {}
        in_tx = False
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA foreign_keys = OFF")
            valid_cols_map = {
                table: {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}
                for table in self.BACKUP_TABLES
            }
            conn.execute("BEGIN IMMEDIATE")
            in_tx = True
            if mode == "replace":
                # 整库覆盖恢复：先清空全表，再按原主键完整还原（任一步失败则整体回滚）
                for table in reversed(self.BACKUP_TABLES):
                    conn.execute(f"DELETE FROM {table}")
            for table in self.BACKUP_TABLES:
                rows = tables_data.get(table)
                if rows is None:
                    imported[table] = 0
                    continue
                valid_cols = valid_cols_map[table]
                strip_id = mode == "merge" and table in self.MERGE_STRIP_ID_TABLES
                dedupe_keys = self.MESSAGE_DEDUPE_KEYS.get(table) if mode == "merge" else None
                count = 0
                for idx, row in enumerate(rows):
                    cols = [c for c in row.keys() if c in valid_cols]
                    if strip_id:
                        # 安全合并：丢弃跨库自增 id，交给本地 AUTOINCREMENT 重新分配
                        cols = [c for c in cols if c != "id"]
                    if not cols:
                        raise ValueError(f"备份数据结构无效：tables.{table}[{idx}] 无有效字段")
                    if dedupe_keys and all(key in row for key in dedupe_keys):
                        # 同库重复 merge 时按业务键去重，避免消息无限堆叠
                        where = " AND ".join(f"{key} = ?" for key in dedupe_keys)
                        exists = conn.execute(
                            f"SELECT 1 FROM {table} WHERE {where} LIMIT 1",
                            [row[key] for key in dedupe_keys],
                        ).fetchone()
                        if exists:
                            continue
                    placeholders = ",".join("?" for _ in cols)
                    col_sql = ",".join(cols)
                    values = [row[c] for c in cols]
                    verb = "INSERT OR IGNORE" if strip_id else "INSERT OR REPLACE"
                    cur = conn.execute(
                        f"{verb} INTO {table} ({col_sql}) VALUES ({placeholders})",
                        values,
                    )
                    if cur.rowcount > 0:
                        count += 1
                imported[table] = count
            conn.execute("COMMIT")
            in_tx = False
            return imported
        except ValueError:
            if in_tx:
                conn.execute("ROLLBACK")
            raise
        except sqlite3.Error as exc:
            if in_tx:
                conn.execute("ROLLBACK")
            raise ValueError(f"备份数据写入失败，已回滚原有数据：{exc}") from exc
        finally:
            try:
                conn.execute("PRAGMA foreign_keys = ON")
            except sqlite3.Error:
                pass
            conn.close()

    # ------------------------------------------------------------------ misc
    def counts(self) -> dict[str, int]:
        conn = self._connect()
        try:
            out = {}
            for table in ("goals", "goal_nodes", "goal_edges", "node_progress", "node_notes",
                          "node_messages", "goal_messages", "goal_batches"):
                row = conn.execute(f"SELECT COUNT(*) AS c FROM {table}").fetchone()
                out[table] = int(row["c"] if row else 0)
            return out
        finally:
            conn.close()
