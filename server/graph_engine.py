#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""图引擎与校验护栏。

职责：
1. 只读加载 `data/graph.json` 作为共享基座（280 节点 / 472 先修边 / 164 关联边 / 3 锚点）；
2. 把某个目标的 Agent 新节点与新边合并成「目标叠加层」，输出前端可直接渲染的树网数据；
3. 对齐 `tools/knet.py` 的枚举与校验规则：
   - ID 规范化；
   - 与基座同 ID / 同名同义自动复用去重；
   - 字段补全与枚举回落；
   - 自环拦截；
   - 先修 DAG 严格无环（冲突边自动降级为 bridges 或丢弃并记录 warning）；
   - 层级单调性检查（L3 依赖 L2 属倒挂，降级/丢弃并 warning）。

本模块只读取 `data/graph.json`，绝不写回，因此 `tools/knet.py validate` 不受影响。
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import threading
import uuid
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable

from .db import Database, GLOBAL_SCOPE

# ---------------------------------------------------------------------------
# 与 tools/knet.py 保持同源的枚举
# ---------------------------------------------------------------------------
DOMAINS = {
    "product": "产品与需求",
    "design": "交互与视觉",
    "frontend": "端上开发",
    "backend": "服务端开发",
    "data": "数据与存储",
    "ai-app": "AI 应用工程",
    "ai-core": "模型与算法",
    "ai-agent": "AI Agent 与 LLM 工程",
    "arch": "架构与系统",
    "ops": "交付与运维",
    "security": "安全与合规",
    "cs": "计算基础",
    "math": "数学基础",
    "craft": "工程素养",
}
DOMAIN_COLOR = {
    "product": "#f59e0b", "design": "#f472b6", "frontend": "#38bdf8",
    "backend": "#22c55e", "data": "#14b8a6", "ai-app": "#a78bfa",
    "ai-core": "#818cf8", "ai-agent": "#06b6d4", "arch": "#eab308", "ops": "#94a3b8",
    "security": "#ef4444", "cs": "#60a5fa", "math": "#c084fc", "craft": "#fb923c",
}
LAYERS = {
    0: "锚点 / 交付物",
    1: "场景 / 组装",
    2: "功能 / 操作",
    3: "机制 / 原理",
    4: "理论 / 不变量",
}
KINDS = {"anchor", "capability", "foundation"}
VOLS = {"stable", "slow", "fast"}
REL_TYPES = {"implements", "alternative", "part-of", "uses", "contrast", "diagnoses", "evolves", "bridges"}
SYMMETRIC = {"alternative", "contrast", "bridges"}
STRENGTHS = {"hard", "soft"}
ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$")
ANCHOR_REF_RE = re.compile(r"^(A\d+|G\d+):(S\d+)$")

DOMAIN_KEYWORDS: dict[str, tuple[str, ...]] = {
    "ai-agent": ("agent", "ai agent", "智能体", "react", "mcp", "tool calling", "工具调用",
                 "多智能体", "multi-agent", "handoff", "委派", "沙箱", "sandbox", "harness",
                 "coding agent", "长期记忆", "短期记忆", "memory", "上下文压缩", "状态机",
                 "hitl", "人工审批", "轨迹评测", "trajectory", "vllm", "llama.cpp", "llm 工程"),
    "ai-app": ("ai", "大模型", "llm", "rag", "提示词", "prompt", "智能", "问答",
               "知识库", "向量", "检索", "embedding", "生成", "模型应用", "客服"),
    "ai-core": ("神经网络", "transformer", "微调", "训练", "推理", "算法", "模型结构", "注意力",
                "梯度", "tokenizer", "量化"),
    "frontend": ("前端", "页面", "小程序", "react", "vue", "css", "浏览器", "交互", "移动端",
                 "canvas", "web", "组件"),
    "backend": ("后端", "服务端", "接口", "api", "并发", "事务", "微服务", "http", "rpc",
                "队列", "鉴权", "限流"),
    "data": ("数据库", "存储", "sql", "索引", "缓存", "redis", "向量库", "数据建模", "分库",
             "迁移", "消息队列", "etl"),
    "arch": ("架构", "系统设计", "高可用", "扩展", "拆分", "领域模型", "技术选型", "分层"),
    "ops": ("部署", "上线", "运维", "ci", "cd", "docker", "k8s", "监控", "告警", "日志",
            "发布", "回滚", "灰度"),
    "security": ("安全", "合规", "隐私", "加密", "鉴权", "越权", "注入", "xss", "csrf",
                 "审计", "脱敏", "风控"),
    "product": ("产品", "需求", "用户", "指标", "竞品", "优先级", "验收", "范围", "商业",
                "增长", "留存"),
    "design": ("设计", "视觉", "交互", "配色", "排版", "用户体验", "原型", "动效", "可用性"),
    "cs": ("计算机", "操作系统", "网络", "tcp", "数据结构", "算法复杂度", "编译", "内存",
           "进程", "线程"),
    "math": ("数学", "概率", "统计", "线性代数", "微积分", "信息论", "假设检验", "贝叶斯"),
    "craft": ("工程", "代码", "测试", "重构", "调试", "文档", "协作", "评审", "排障", "复盘"),
}


def now_stamp() -> str:
    from datetime import datetime
    return datetime.now().strftime("%Y-%m-%dT%H:%M:%S")


def clean_str(value: Any, default: str = "") -> str:
    if value is None:
        return default
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").strip()
    text = re.sub(r"[ \t]+", " ", text)
    return text or default


def normalize_id(raw: Any) -> str:
    """把任意 Agent 产出的 ID 清洗为 knet `^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$`。"""
    s = clean_str(raw).lower()
    s = s.replace("_", "-").replace(" ", "-").replace("/", ".")
    s = re.sub(r"[^a-z0-9.\-]+", "-", s)
    s = re.sub(r"-{2,}", "-", s)
    s = re.sub(r"\.{2,}", ".", s)
    s = re.sub(r"[-.]+$", "", s)
    s = re.sub(r"^[-.]+", "", s)
    if not s:
        return ""
    if not s[0].isalpha():
        s = "n-" + s
    # 逐段清理：保证点/连字符后至少有一个字母数字
    parts = re.split(r"([.\-])", s)
    out = ""
    for part in parts:
        if part in (".", "-"):
            if out and not out.endswith(part):
                out += part
        elif part:
            out += part
    out = out.strip(".-")
    out = re.sub(r"([.\-])[.\-]+", r"\1", out)
    if not out or not ID_RE.match(out):
        out = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
        if not out:
            out = "node"
        if not out[0].isalpha():
            out = "n-" + out
        if not ID_RE.match(out):
            out = "n." + out.replace(".", "-").replace("--", "-")
    return out[:72].strip(".-")


def name_hash(name: str) -> str:
    return hashlib.sha1(name.encode("utf-8")).hexdigest()[:8]


class GraphEngine:
    """基座图 + 目标叠加层的读取、校验与合并。"""

    def __init__(self, root: str | Path, db: Database):
        self.root = Path(root).resolve()
        self.db = db
        self._base_path = self.root / "data" / "graph.json"
        self._lock = threading.RLock()
        self._base: dict | None = None
        self._base_by_id: dict[str, dict] = {}
        self._base_by_name: dict[str, str] = {}
        self._base_prereq_pairs: set[tuple[str, str]] = set()
        self._base_rel_keys: set[tuple[str, str, str]] = set()

    # ------------------------------------------------------------------ base
    def _load_base(self) -> dict:
        with self._lock:
            if self._base is not None:
                return self._base
            if not self._base_path.exists():
                raise FileNotFoundError(f"基座图不存在：{self._base_path}")
            with self._base_path.open("r", encoding="utf-8") as fh:
                base = json.load(fh)
            base.setdefault("nodes", [])
            base.setdefault("prereq", [])
            base.setdefault("rel", [])
            base.setdefault("anchors", [])
            base.setdefault("stats", {})
            self._base = base
            self._base_by_id = {n["id"]: n for n in base["nodes"]}
            by_name: dict[str, str] = {}
            for node in base["nodes"]:
                by_name.setdefault(clean_str(node.get("name")).lower(), node["id"])
                for alias in node.get("aliases") or []:
                    by_name.setdefault(clean_str(alias).lower(), node["id"])
            self._base_by_name = by_name
            for edge in base["prereq"]:
                self._base_prereq_pairs.add((edge.get("topicId"), edge.get("prerequisiteId")))
            for edge in base["rel"]:
                self._base_rel_keys.add(self._rel_key(edge.get("from"), edge.get("to"), edge.get("type")))
            return base

    @property
    def base(self) -> dict:
        return self._load_base()

    def base_by_id(self, node_id: str) -> dict | None:
        self._load_base()
        return self._base_by_id.get(node_id)

    def catalog(self) -> list[dict]:
        """给 Prompt / Demo Provider 使用的紧凑基座目录。"""
        self._load_base()
        return [
            {
                "id": n["id"],
                "name": n.get("name", ""),
                "domain": n.get("domain", ""),
                "layer": n.get("layer", 2),
                "summary": n.get("summary", ""),
                "why": n.get("why", ""),
                "cando": list(n.get("cando") or []),
                "prereq": [p.get("id") for p in (n.get("prereq") or [])],
                "rel": list(n.get("rel") or []),
                "anchors": list(n.get("anchors") or []),
                "hub": n.get("hub", 0),
                "vol": n.get("vol", "slow"),
                "kind": n.get("kind", "capability"),
                "stack": list(n.get("stack") or []),
                "sources": list(n.get("sources") or []),
            }
            for n in self.base["nodes"]
        ]

    def base_payload(self) -> dict:
        """`GET /api/graph`：全库图 + `__global__` 掌握度 / 笔记摘要。"""
        base = self.base
        progress = self.db.progress_map(GLOBAL_SCOPE)
        notes = self.db.note_map(GLOBAL_SCOPE)
        messages = self.db.message_counts(GLOBAL_SCOPE)
        nodes = []
        for raw in base["nodes"]:
            node = copy.deepcopy(raw)
            node["_origin"] = "base"
            node["_in_goal"] = False
            node["_goal_context"] = False
            node["_progress"] = progress.get(node["id"]) or self.db.default_progress(GLOBAL_SCOPE, node["id"])
            node["_has_note"] = bool((notes.get(node["id"]) or {}).get("content_md"))
            node["_msg_count"] = messages.get(node["id"], 0)
            nodes.append(node)
        stats = copy.deepcopy(base.get("stats", {}))
        statuses = [node["_progress"].get("status", "unstarted") for node in nodes]
        stats.update({
            "node_count": len(nodes),
            "reused_base_count": len(nodes),
            "agent_node_count": 0,
            "mastered_count": statuses.count("mastered"),
            "learning_count": statuses.count("learning"),
            "skipped_count": statuses.count("skipped"),
            "unstarted_count": statuses.count("unstarted"),
            "note_count": sum(1 for note in notes.values() if note.get("content_md")),
            "progress_pct": self.progress_pct(
                statuses.count("mastered"), statuses.count("skipped"), len(nodes)
            ),
            "step_count": 0,
            "step_stats": [],
            "recommended_next_node_id": None,
            "recommended_next_nodes": [],
        })
        return {
            "schema": base.get("schema", "knet/v1"),
            "generated_at": base.get("generated_at", ""),
            "nodes": nodes,
            "prereq": copy.deepcopy(base["prereq"]),
            "rel": copy.deepcopy(base["rel"]),
            "anchors": copy.deepcopy(base["anchors"]),
            "stats": stats,
            "scope": GLOBAL_SCOPE,
            "goal": None,
        }

    def global_goal(self) -> dict:
        """全库模式的虚拟目标，用于工作台上下文与 `__global__` 作用域读写。"""
        total = len(self.base.get("nodes") or [])
        return {
            "id": GLOBAL_SCOPE,
            "title": "全库知识网",
            "prompt": f"浏览并学习共享基座中的 {total} 个知识节点",
            "user_background": "",
            "story": f"以全库 {total} 节点作为共享知识基座，先建立全局认知，再把单个节点挂到自己的目标树上。",
            "done": "能解释所选节点的核心机制、先修与可验收动作，并决定是否把它纳入一个具体目标。",
            "non_goals": [
                "公共知识库不直接补充新知识点，请先新建或选择一个学习目标",
                "不把全库浏览记录冒充成某个目标的完成进度",
            ],
            "steps": [],
            "root_node_ids": [],
            "created_at": "",
            "updated_at": "",
        }

    def global_stats(self) -> dict:
        return self.base_payload()["stats"]

    # ------------------------------------------------------------------ goals
    def _goal_node_ids(self, goal: dict) -> list[str]:
        ids: list[str] = []
        seen: set[str] = set()
        for step in goal.get("steps") or []:
            for nid in step.get("nodes") or []:
                if isinstance(nid, str) and nid not in seen:
                    seen.add(nid)
                    ids.append(nid)
        for nid in goal.get("root_node_ids") or []:
            if isinstance(nid, str) and nid not in seen:
                seen.add(nid)
                ids.append(nid)
        for rec in self.db.list_goal_nodes(goal["id"]):
            if rec["node_id"] not in seen:
                seen.add(rec["node_id"])
                ids.append(rec["node_id"])
        return ids

    @staticmethod
    def progress_pct(mastered: int, skipped: int, total: int) -> float:
        if total > 0 and skipped == total:
            return 100.0
        effective_total = max(1, total - skipped)
        return round(100.0 * mastered / effective_total, 1)

    def _goal_status_map(
        self,
        goal_id: str,
        ids: Iterable[str],
        *,
        progress: dict[str, dict] | None = None,
        global_progress: dict[str, dict] | None = None,
    ) -> tuple[dict[str, str], dict[str, bool]]:
        progress = progress if progress is not None else self.db.progress_map(goal_id)
        global_progress = global_progress if global_progress is not None else self.db.progress_map(GLOBAL_SCOPE)
        statuses: dict[str, str] = {}
        inherited: dict[str, bool] = {}
        for nid in ids:
            own = progress.get(nid)
            if own:
                statuses[nid] = own.get("status", "unstarted")
                inherited[nid] = False
            elif (global_progress.get(nid) or {}).get("status") == "mastered":
                statuses[nid] = "mastered"
                inherited[nid] = True
            else:
                statuses[nid] = "unstarted"
                inherited[nid] = False
        return statuses, inherited

    def _goal_prereq_map(self, goal_id: str, ids: set[str]) -> dict[str, set[str]]:
        self._load_base()
        prereq_map: dict[str, set[str]] = defaultdict(set)
        for edge in self.base.get("prereq") or []:
            topic, pre = edge.get("topicId"), edge.get("prerequisiteId")
            if topic in ids and pre in ids and edge.get("strength", "hard") == "hard":
                prereq_map[topic].add(pre)
        for edge in self.db.list_goal_edges(goal_id):
            if (edge["edge_kind"] == "prereq" and edge.get("strength_or_type") == "hard"
                    and edge["from_id"] in ids and edge["to_id"] in ids):
                prereq_map[edge["from_id"]].add(edge["to_id"])
        return prereq_map

    def _recommend_next(
        self,
        goal: dict,
        ids: list[str],
        statuses: dict[str, str],
        prereq_map: dict[str, set[str]],
        *,
        goal_nodes_list: list[dict] | None = None,
    ) -> tuple[str | None, list[str], list[dict]]:
        id_set = set(ids)
        node_map: dict[str, dict] = {}
        for nid in ids:
            node_map[nid] = self._base_by_id.get(nid) or {}
        recs = goal_nodes_list if goal_nodes_list is not None else self.db.list_goal_nodes(goal["id"])
        for rec in recs:
            node_map[rec["node_id"]] = rec["data"]
        dependents: dict[str, int] = defaultdict(int)
        for topic, pres in prereq_map.items():
            for pre in pres:
                dependents[pre] += 1

        steps = goal.get("steps") or []
        candidate_steps: list[list[str]] = []
        for step in steps:
            step_ids = [nid for nid in (step.get("nodes") or []) if nid in id_set]
            if any(statuses.get(nid) in ("unstarted", "learning") for nid in step_ids):
                candidate_steps.append(step_ids)
                break
        candidates: list[str] = []
        for step_ids in candidate_steps:
            candidates = [nid for nid in step_ids if statuses.get(nid) in ("unstarted", "learning")]
        if not candidates:
            candidates = [nid for nid in ids if statuses.get(nid) in ("unstarted", "learning")]
        ready = [
            nid for nid in candidates
            if all(statuses.get(pre) in ("mastered", "skipped") for pre in prereq_map.get(nid, set()))
        ]
        pool = ready or candidates

        def sort_key(nid: str) -> tuple:
            layer = int((node_map.get(nid) or {}).get("layer") or 0)
            return (
                0 if statuses.get(nid) == "learning" else 1,
                -layer,
                -dependents.get(nid, 0),
                ids.index(nid) if nid in ids else 9999,
                nid,
            )

        ordered = sorted(pool, key=sort_key)[:3]
        details = [{
            "id": nid,
            "name": (node_map.get(nid) or {}).get("name", nid),
            "layer": int((node_map.get(nid) or {}).get("layer") or 0),
            "status": statuses.get(nid, "unstarted"),
            "ready": nid in ready,
        } for nid in ordered]
        return (ordered[0] if ordered else None), ordered, details

    def goal_stats(
        self,
        goal: dict,
        node_ids: Iterable[str] | None = None,
        prereq_edges: list[dict] | None = None,
        *,
        progress: dict[str, dict] | None = None,
        global_progress: dict[str, dict] | None = None,
        notes: dict[str, dict] | None = None,
        goal_nodes_list: list[dict] | None = None,
    ) -> dict:
        self._load_base()
        ids = list(node_ids) if node_ids is not None else self._goal_node_ids(goal)
        id_set = set(ids)
        base_ids = set(self._base_by_id)
        statuses_map, inherited = self._goal_status_map(
            goal["id"], ids, progress=progress, global_progress=global_progress
        )
        statuses = [statuses_map[nid] for nid in ids]
        agent_count = len(goal_nodes_list) if goal_nodes_list is not None else self.db.count_goal_nodes(goal["id"])
        mastered = statuses.count("mastered")
        skipped = statuses.count("skipped")
        if prereq_edges is not None:
            prereq_map: dict[str, set[str]] = defaultdict(set)
            for edge in prereq_edges:
                topic, pre = edge.get("topicId"), edge.get("prerequisiteId")
                if topic in id_set and pre in id_set and edge.get("strength", "hard") == "hard":
                    prereq_map[topic].add(pre)
        else:
            prereq_map = self._goal_prereq_map(goal["id"], id_set)
        recommended, recommended_nodes, recommended_details = self._recommend_next(
            goal, ids, statuses_map, prereq_map, goal_nodes_list=goal_nodes_list
        )
        notes_map = notes if notes is not None else self.db.note_map(goal["id"])
        step_stats = []
        for index, step in enumerate(goal.get("steps") or []):
            step_ids = [nid for nid in (step.get("nodes") or []) if nid in id_set]
            counts = {key: sum(1 for nid in step_ids if statuses_map.get(nid) == key)
                      for key in ("mastered", "learning", "skipped", "unstarted")}
            step_stats.append({
                "code": step.get("code", f"S{index}"),
                "label": step.get("label", ""),
                "total": len(step_ids),
                "mastered": counts["mastered"],
                "learning": counts["learning"],
                "skipped": counts["skipped"],
                "unstarted": counts["unstarted"],
                "pct": self.progress_pct(counts["mastered"], counts["skipped"], len(step_ids)),
            })
        return {
            "goal_id": goal["id"],
            "node_count": len(ids),
            "reused_base_count": len(id_set & base_ids),
            "agent_node_count": agent_count,
            "mastered_count": mastered,
            "learning_count": statuses.count("learning"),
            "skipped_count": skipped,
            "unstarted_count": statuses.count("unstarted"),
            "note_count": sum(1 for n in notes_map.values() if n.get("content_md")),
            "progress_pct": self.progress_pct(mastered, skipped, len(ids)),
            "step_count": len(goal.get("steps") or []),
            "step_stats": step_stats,
            "recommended_next_node_id": recommended,
            "recommended_next_nodes": recommended_nodes,
            "recommended_next_details": recommended_details,
            "inherited_global_count": sum(1 for value in inherited.values() if value),
        }

    def goal_graph(self, goal_id: str) -> dict | None:
        """合并基座 + 目标叠加层，返回前端渲染所需完整树网。"""
        if goal_id == GLOBAL_SCOPE:
            payload = self.base_payload()
            payload["goal"] = self.global_goal()
            return payload
        goal = self.db.get_goal(goal_id)
        if not goal:
            return None
        self._load_base()
        base = self.base
        progress = self.db.progress_map(goal_id)
        global_progress = self.db.progress_map(GLOBAL_SCOPE)
        notes = self.db.note_map(goal_id)
        messages = self.db.message_counts(goal_id)
        goal_nodes_list = self.db.list_goal_nodes(goal_id)
        goal_edges_list = self.db.list_goal_edges(goal_id)
        goal_ids: list[str] = []
        seen_goal_ids: set[str] = set()
        for step in goal.get("steps") or []:
            for nid in step.get("nodes") or []:
                if isinstance(nid, str) and nid not in seen_goal_ids:
                    seen_goal_ids.add(nid)
                    goal_ids.append(nid)
        for nid in goal.get("root_node_ids") or []:
            if isinstance(nid, str) and nid not in seen_goal_ids:
                seen_goal_ids.add(nid)
                goal_ids.append(nid)
        for rec in goal_nodes_list:
            if rec["node_id"] not in seen_goal_ids:
                seen_goal_ids.add(rec["node_id"])
                goal_ids.append(rec["node_id"])
        goal_set = set(goal_ids)

        def effective_progress(nid: str) -> tuple[dict, bool]:
            own = progress.get(nid)
            if own:
                return own, False
            inherited = global_progress.get(nid)
            if inherited and inherited.get("status") == "mastered":
                item = copy.deepcopy(inherited)
                item["goal_id"] = goal_id
                return item, True
            return self.db.default_progress(goal_id, nid), False

        # 先计算目标直接节点的「一跳上下文」，用于「仅看目标子网」时保留必要桥接
        context_set: set[str] = set()
        for edge in base["prereq"]:
            if edge.get("topicId") in goal_set and edge.get("prerequisiteId") in self._base_by_id:
                context_set.add(edge["prerequisiteId"])
        for edge in base["rel"]:
            if edge.get("from") in goal_set and edge.get("to") in self._base_by_id:
                context_set.add(edge["to"])
            if edge.get("to") in goal_set and edge.get("from") in self._base_by_id:
                context_set.add(edge["from"])
        for edge in goal_edges_list:
            if edge["edge_kind"] not in ("prereq", "rel"):
                continue
            if edge["from_id"] in goal_set and edge["to_id"] in self._base_by_id:
                context_set.add(edge["to_id"])
            if edge["to_id"] in goal_set and edge["from_id"] in self._base_by_id:
                context_set.add(edge["from_id"])
        context_set -= goal_set

        nodes: list[dict] = []
        base_nodes_by_id: dict[str, dict] = {}
        for raw in base["nodes"]:
            node = copy.deepcopy(raw)
            node["_origin"] = "base"
            node["_in_goal"] = node["id"] in goal_set
            node["_goal_context"] = node["id"] in context_set
            node["_progress"], inherited = effective_progress(node["id"])
            node["_inherited_global"] = inherited
            node["_has_note"] = bool((notes.get(node["id"]) or {}).get("content_md"))
            node["_msg_count"] = messages.get(node["id"], 0)
            nodes.append(node)
            base_nodes_by_id[node["id"]] = node

        agent_nodes: dict[str, dict] = {}
        for rec in goal_nodes_list:
            node = copy.deepcopy(rec["data"])
            node["id"] = rec["node_id"]
            node.setdefault("name", rec["node_id"])
            node.setdefault("kind", "capability")
            node.setdefault("layer", 2)
            node.setdefault("domain", "craft")
            node.setdefault("depth", 3)
            node.setdefault("level", 2)
            node.setdefault("vol", "slow")
            node.setdefault("summary", "")
            node.setdefault("why", "")
            node.setdefault("cando", [])
            node.setdefault("prereq", [])
            node.setdefault("rel", [])
            node.setdefault("anchors", [])
            node.setdefault("sources", [])
            node.setdefault("stack", [])
            node.setdefault("aliases", [])
            node.setdefault("status", "draft")
            node["layer_name"] = LAYERS.get(node.get("layer"), "")
            node["domain_name"] = DOMAINS.get(node.get("domain"), node.get("domain", ""))
            node["_origin"] = "agent"
            node["_in_goal"] = True
            node["_goal_context"] = False
            node["_progress"], inherited = effective_progress(node["id"])
            node["_inherited_global"] = inherited
            node["_has_note"] = bool((notes.get(node["id"]) or {}).get("content_md"))
            node["_msg_count"] = messages.get(node["id"], 0)
            node["_agent_origin"] = rec.get("origin", "agent_expand")
            if node["id"] in base_nodes_by_id:
                target = base_nodes_by_id[node["id"]]
                for key in ("name", "summary", "why", "cando", "stack", "sources", "aliases", "domain", "domain_name"):
                    if rec["data"].get(key) not in (None, "", []):
                        target[key] = copy.deepcopy(rec["data"][key])
                target["_override"] = True
                target["_agent_origin"] = rec.get("origin", "base_override")
                target["_progress"], target["_inherited_global"] = effective_progress(node["id"])
            else:
                nodes.append(node)
            agent_nodes[node["id"]] = node

        all_by_id = {n["id"]: n for n in nodes}
        prereq: list[dict] = []
        prereq_seen: set[tuple[str, str]] = set()
        rel: list[dict] = []
        rel_seen: set[tuple[str, str, str]] = set()

        def add_prereq(edge: dict, origin: str) -> None:
            a, b = edge.get("topicId"), edge.get("prerequisiteId")
            if not a or not b or a not in all_by_id or b not in all_by_id or a == b:
                return
            if (a, b) in prereq_seen:
                return
            prereq_seen.add((a, b))
            item = {
                "topicId": a,
                "prerequisiteId": b,
                "strength": edge.get("strength", "hard") if edge.get("strength") in STRENGTHS else "hard",
                "_origin": origin,
            }
            if edge.get("reason"):
                item["reason"] = edge["reason"]
            prereq.append(item)

        def add_rel(edge: dict, origin: str) -> None:
            a, b, t = edge.get("from"), edge.get("to"), edge.get("type")
            if not a or not b or a not in all_by_id or b not in all_by_id or a == b:
                return
            if t not in REL_TYPES:
                t = "bridges"
            key = self._rel_key(a, b, t)
            if key in rel_seen:
                return
            rel_seen.add(key)
            rel.append({"from": a, "to": b, "type": t, "symmetric": t in SYMMETRIC, "_origin": origin})

        for edge in base["prereq"]:
            add_prereq(edge, "base")
        for edge in base["rel"]:
            add_rel(edge, "base")
        for edge in goal_edges_list:
            if edge["edge_kind"] == "prereq":
                add_prereq(
                    {
                        "topicId": edge["from_id"],
                        "prerequisiteId": edge["to_id"],
                        "strength": edge["strength_or_type"],
                        "reason": edge.get("reason", ""),
                    },
                    "agent",
                )
            elif edge["edge_kind"] == "rel":
                add_rel(
                    {"from": edge["from_id"], "to": edge["to_id"], "type": edge["strength_or_type"]},
                    "agent",
                )

        stats = self.goal_stats(
            goal,
            goal_ids,
            prereq_edges=prereq,
            progress=progress,
            global_progress=global_progress,
            notes=notes,
            goal_nodes_list=goal_nodes_list,
        )
        # 为 Agent 新节点补齐度数，使画布半径/枢纽排序与基座一致
        in_degree: dict[str, int] = defaultdict(int)
        out_degree: dict[str, int] = defaultdict(int)
        rel_degree: dict[str, int] = defaultdict(int)
        for edge in prereq:
            out_degree[edge["topicId"]] += 1
            in_degree[edge["prerequisiteId"]] += 1
        for edge in rel:
            rel_degree[edge["from"]] += 1
            if edge["to"] != edge["from"]:
                rel_degree[edge["to"]] += 1
        for node in nodes:
            node["deg_in"] = in_degree.get(node["id"], 0)
            node["deg_out"] = out_degree.get(node["id"], 0)
            node["rel_deg"] = rel_degree.get(node["id"], 0)
            node["hub"] = round(node["deg_in"] * 1.0 + node["rel_deg"] * 0.5, 2)
        stats.update({
            "nodes": len(nodes),
            "prereq_edges": len(prereq),
            "rel_edges": len(rel),
            "anchors": len(base["anchors"]) + 1,
        })

        goal_anchor = {
            "id": goal["id"],
            "name": goal.get("title", goal["id"]),
            "story": goal.get("story", ""),
            "done": goal.get("done", ""),
            "non_goals": list(goal.get("non_goals") or []),
            "steps": [
                {
                    "code": step.get("code", f"S{i}"),
                    "label": step.get("label", ""),
                    "goal": step.get("goal", ""),
                    "nodes": [nid for nid in (step.get("nodes") or []) if nid in all_by_id],
                }
                for i, step in enumerate(goal.get("steps") or [])
            ],
        }

        return {
            "schema": base.get("schema", "knet/v1"),
            "generated_at": base.get("generated_at", ""),
            "scope": goal_id,
            "goal": goal,
            "nodes": nodes,
            "prereq": prereq,
            "rel": rel,
            "anchors": [goal_anchor] + copy.deepcopy(base["anchors"]),
            "stats": stats,
        }

    # ------------------------------------------------------------------ context
    def node_context(self, goal_id: str, node_id: str) -> dict | None:
        graph = self.goal_graph(goal_id)
        if not graph:
            return None
        by_id = {n["id"]: n for n in graph["nodes"]}
        node = by_id.get(node_id)
        if not node:
            return None
        prereq = [e for e in graph["prereq"] if e["topicId"] == node_id]
        dependents = [e for e in graph["prereq"] if e["prerequisiteId"] == node_id]
        rels = []
        for edge in graph["rel"]:
            if edge["from"] == node_id:
                rels.append({"type": edge["type"], "to": edge["to"], "direction": "out",
                             "other": by_id.get(edge["to"], {"id": edge["to"], "name": edge["to"]})})
            elif edge["to"] == node_id:
                rels.append({"type": edge["type"], "to": edge["from"], "direction": "in",
                             "other": by_id.get(edge["from"], {"id": edge["from"], "name": edge["from"]})})
        return {
            "goal": graph["goal"],
            "node": node,
            "prereq": [
                {
                    "id": e["prerequisiteId"],
                    "strength": e.get("strength", "hard"),
                    "reason": e.get("reason", ""),
                    "node": by_id.get(e["prerequisiteId"]),
                }
                for e in prereq
            ],
            "dependents": [
                {
                    "id": e["topicId"],
                    "strength": e.get("strength", "hard"),
                    "node": by_id.get(e["topicId"]),
                }
                for e in dependents
            ],
            "rel": rels,
            "graph": graph,
        }

    # ------------------------------------------------------------- normalizing
    def infer_domain(self, text: str) -> str:
        text = (text or "").lower()
        scores = {domain: 0 for domain in DOMAINS}
        for domain, keywords in DOMAIN_KEYWORDS.items():
            for kw in keywords:
                if kw and kw.lower() in text:
                    scores[domain] += 2 if len(kw) >= 3 else 1
        best = max(scores, key=lambda d: (scores[d], -list(DOMAINS).index(d)))
        return best if scores[best] > 0 else "craft"

    def _node_id_for(self, raw_id: Any, name: str, domain: str) -> str:
        raw = clean_str(raw_id)
        if raw and re.search(r"[A-Za-z]", raw):
            candidate = normalize_id(raw)
            if candidate:
                return candidate
        return f"{domain}.agent-{name_hash(name or raw or 'node')}"

    def sanitize_node(
        self,
        raw: dict,
        *,
        node_id: str,
        goal_title: str = "",
        warnings: list[dict] | None = None,
    ) -> dict:
        warnings = warnings if warnings is not None else []
        raw = dict(raw or {})
        name = clean_str(raw.get("name")) or node_id
        text = " ".join([
            name,
            clean_str(raw.get("summary")),
            clean_str(raw.get("why")),
            clean_str(goal_title),
            " ".join(clean_str(c) for c in (raw.get("cando") or []) if isinstance(c, str)),
        ])

        domain = clean_str(raw.get("domain")).lower()
        if domain not in DOMAINS:
            inferred = self.infer_domain(text)
            if domain:
                warnings.append({"code": "E03", "where": node_id, "msg": f"domain 非法（{domain}），回落为 {inferred}"})
            domain = inferred

        try:
            layer = int(raw.get("layer", 2))
        except (TypeError, ValueError):
            layer = 2
        if layer not in LAYERS:
            warnings.append({"code": "E03", "where": node_id, "msg": f"layer 非法（{raw.get('layer')!r}），回落为 2"})
            layer = 2
        if layer == 0:
            layer = 2
            warnings.append({"code": "E04", "where": node_id, "msg": "Agent 新节点不允许 L0 锚点，已回落为 L2"})

        kind = clean_str(raw.get("kind")).lower()
        if kind not in KINDS or kind == "anchor":
            kind = "foundation" if layer >= 3 else "capability"
        if kind == "capability" and layer not in (1, 2):
            warnings.append({"code": "E04", "where": node_id, "msg": f"capability 必须 L1/L2，已把 L{layer} 调整为 L2"})
            layer = 2
        if kind == "foundation" and layer not in (3, 4):
            warnings.append({"code": "E04", "where": node_id, "msg": f"foundation 必须 L3/L4，已把 L{layer} 调整为 L3"})
            layer = 3

        def clamp_int(value: Any, low: int, high: int, default: int) -> int:
            try:
                ivalue = int(value)
            except (TypeError, ValueError):
                return default
            return max(low, min(high, ivalue))

        depth = clamp_int(raw.get("depth"), 1, 5, 3)
        level = clamp_int(raw.get("level"), 1, 5, 2)
        vol = clean_str(raw.get("vol")).lower()
        if vol not in VOLS:
            if vol:
                warnings.append({"code": "E03", "where": node_id, "msg": f"vol 非法（{vol}），回落为 slow"})
            vol = "slow"

        summary = clean_str(raw.get("summary"))
        if len(summary) < 8:
            summary = f"{name}：理解它的核心概念、适用边界，以及在当前目标链路中承担的作用。"
            warnings.append({"code": "E05", "where": node_id, "msg": "summary 过短，已自动补全"})
        why = clean_str(raw.get("why"))
        if len(why) < 8:
            why = f"缺少「{name}」会导致后续环节失去必要支撑，目标难以稳定交付。"
            warnings.append({"code": "E05", "where": node_id, "msg": "why 过短，已自动补全"})

        cando: list[str] = []
        for item in raw.get("cando") or []:
            text_item = clean_str(item)
            if len(text_item) >= 4:
                cando.append(text_item)
        if not cando:
            cando = [
                f"能用自己的话解释「{name}」的核心机制与适用边界",
                f"在当前目标中完成一个可验收的小练习，证明已掌握「{name}」",
            ]
            warnings.append({"code": "E20", "where": node_id, "msg": "cando 为空，已自动补全"})

        aliases = [clean_str(a) for a in (raw.get("aliases") or []) if clean_str(a)]
        anchors = [clean_str(a) for a in (raw.get("anchors") or []) if ANCHOR_REF_RE.match(clean_str(a))]
        sources: list[dict] = []
        for src in raw.get("sources") or []:
            if not isinstance(src, dict):
                continue
            title = clean_str(src.get("title"))
            if len(title) < 2:
                continue
            item = {"title": title, "confidence": src.get("confidence") if src.get("confidence") in ("exact", "inferred") else "inferred"}
            src_url = clean_str(src.get("url"))
            # 只保留 http/https 链接，拦截 javascript: / data: 等可执行协议（防 XSS）
            if re.match(r"^https?://", src_url, re.IGNORECASE):
                item["url"] = src_url
            if clean_str(src.get("note")):
                item["note"] = clean_str(src.get("note"))
            sources.append(item)
        if layer >= 3 and not sources:
            sources.append({
                "title": "knet-agent 结构化推断",
                "confidence": "inferred",
                "note": "由 Agent 扩散生成，建议人工补充权威来源后复核",
            })

        stack: list[dict] = []
        for item in raw.get("stack") or []:
            if not isinstance(item, dict):
                continue
            sname = clean_str(item.get("stack"))
            landing = clean_str(item.get("landing"))
            if sname and landing:
                stack.append({"stack": sname, "landing": landing})

        return {
            "id": node_id,
            "name": name,
            "kind": kind,
            "layer": layer,
            "domain": domain,
            "depth": depth,
            "level": level,
            "vol": vol,
            "summary": summary,
            "why": why,
            "cando": cando,
            "aliases": aliases,
            "prereq": [],
            "rel": [],
            "anchors": anchors,
            "sources": sources,
            "stack": stack,
            "status": "draft",
        }

    # ---------------------------------------------------------------- payloads
    @staticmethod
    def _rel_key(a: Any, b: Any, rel_type: Any) -> tuple[str, str, str]:
        a, b, rel_type = str(a), str(b), str(rel_type)
        if rel_type in SYMMETRIC:
            return (min(a, b), max(a, b), rel_type)
        return (a, b, rel_type)

    def apply_payload(
        self,
        goal_id: str,
        payload: dict,
        *,
        origin: str = "agent_goal",
        source_node: str | None = None,
        operator: str | None = None,
        batch_id: str = "",
    ) -> dict:
        """把 Agent 产出的结构化 JSON 校验、规范化并写入目标叠加层。

        返回：
            reused_ids, added_nodes, added_edges, warnings, id_map,
            steps, root_node_ids, story, done, non_goals
        """
        self._load_base()
        goal = self.db.get_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        goal_title = goal.get("title", "")
        warnings: list[dict] = []

        existing_goal_recs = self.db.list_goal_nodes(goal_id)
        existing_goal_nodes = {rec["node_id"]: rec["data"] for rec in existing_goal_recs}
        all_nodes: dict[str, dict] = {}
        for node in self.base["nodes"]:
            all_nodes[node["id"]] = node
        for nid, data in existing_goal_nodes.items():
            all_nodes[nid] = data

        used_ids = set(all_nodes)
        reused_ids: list[str] = []
        added: list[dict] = []
        id_map: dict[str, str] = {}

        def remember(raw_id: Any, final_id: str) -> None:
            raw = clean_str(raw_id)
            if raw:
                id_map[raw] = final_id
                id_map[normalize_id(raw)] = final_id
            id_map[final_id] = final_id

        def unique_id(candidate: str) -> str:
            if candidate not in used_ids:
                used_ids.add(candidate)
                return candidate
            index = 2
            while f"{candidate}-{index}" in used_ids:
                index += 1
            final = f"{candidate}-{index}"
            used_ids.add(final)
            return final

        for index, raw in enumerate(payload.get("new_nodes") or []):
            if not isinstance(raw, dict):
                continue
            name = clean_str(raw.get("name"))
            raw_id = raw.get("id")
            domain = clean_str(raw.get("domain")).lower()
            if domain not in DOMAINS:
                domain = self.infer_domain(" ".join([name, clean_str(raw.get("summary")), goal_title]))
            candidate = self._node_id_for(raw_id, name, domain)

            # 1) 与基座同 ID / 同名同义 → 复用基座
            base_hit = self._base_by_id.get(candidate)
            if not base_hit and name:
                alias_id = self._base_by_name.get(name.lower())
                if alias_id:
                    base_hit = self._base_by_id.get(alias_id)
            if base_hit:
                reused_ids.append(base_hit["id"])
                remember(raw_id, base_hit["id"])
                remember(name, base_hit["id"])
                warnings.append({
                    "code": "E01",
                    "where": base_hit["id"],
                    "msg": f"Agent 产出节点「{name or raw_id}」与基座同义，已复用基座节点，不重复造点",
                })
                continue

            # 2) 与目标内已有节点同 ID → 复用
            if candidate in existing_goal_nodes:
                reused_ids.append(candidate)
                remember(raw_id, candidate)
                remember(name, candidate)
                continue

            # 3) 全库唯一 ID
            final_id = unique_id(candidate)
            data = self.sanitize_node(raw, node_id=final_id, goal_title=goal_title, warnings=warnings)
            all_nodes[final_id] = data
            existing_goal_nodes[final_id] = data
            added.append(data)
            remember(raw_id, final_id)
            remember(name, final_id)

        # ---- 收集候选边 ----
        new_ids = {n["id"] for n in added}

        def resolve_endpoint(raw: Any) -> str | None:
            text = clean_str(raw)
            if not text:
                return None
            if text in id_map:
                return id_map[text]
            normalized = normalize_id(text)
            if normalized in id_map:
                return id_map[normalized]
            if text in all_nodes:
                return text
            if normalized in all_nodes:
                return normalized
            return None

        candidate_edges: list[dict] = []
        for raw in payload.get("new_nodes") or []:
            if not isinstance(raw, dict):
                continue
            raw_id = raw.get("id")
            node_id = resolve_endpoint(raw_id) or resolve_endpoint(raw.get("name"))
            if not node_id or node_id not in new_ids:
                continue
            for p in raw.get("prereq") or []:
                if not isinstance(p, dict):
                    continue
                target = resolve_endpoint(p.get("id"))
                strength = clean_str(p.get("strength")).lower()
                if strength not in STRENGTHS:
                    strength = "hard"
                candidate_edges.append({
                    "edge_kind": "prereq",
                    "from_id": node_id,
                    "to_id": target,
                    "strength_or_type": strength,
                    "reason": clean_str(p.get("reason")),
                })
            for r in raw.get("rel") or []:
                if not isinstance(r, dict):
                    continue
                rel_type = clean_str(r.get("type")).lower()
                if rel_type not in REL_TYPES:
                    warnings.append({"code": "E13", "where": node_id, "msg": f"rel 类型非法（{rel_type}），忽略"})
                    continue
                candidate_edges.append({
                    "edge_kind": "rel",
                    "from_id": node_id,
                    "to_id": resolve_endpoint(r.get("to")),
                    "strength_or_type": rel_type,
                    "reason": clean_str(r.get("reason")),
                })
        for raw in payload.get("new_edges") or []:
            if not isinstance(raw, dict):
                continue
            kind = clean_str(raw.get("edge_kind")).lower()
            if kind not in ("prereq", "rel"):
                continue
            value = clean_str(raw.get("strength_or_type") or raw.get("strength") or raw.get("type")).lower()
            if kind == "prereq" and value not in STRENGTHS:
                value = "hard"
            if kind == "rel" and value not in REL_TYPES:
                warnings.append({"code": "E13", "where": "new_edges", "msg": f"rel 类型非法（{value}），忽略"})
                continue
            candidate_edges.append({
                "edge_kind": kind,
                "from_id": resolve_endpoint(raw.get("from_id") or raw.get("from")),
                "to_id": resolve_endpoint(raw.get("to_id") or raw.get("to")),
                "strength_or_type": value,
                "reason": clean_str(raw.get("reason")),
            })

        accepted_edges = self._validate_edges(
            goal_id, candidate_edges, all_nodes, new_ids, warnings
        )

        # ---- 持久化节点与边 ----
        for node in added:
            self.db.upsert_goal_node(goal_id, node["id"], node, origin=origin, batch_id=batch_id)
        for edge in accepted_edges:
            if edge["edge_kind"] == "prereq":
                self.db.add_goal_edge(
                    goal_id, "prereq", edge["from_id"], edge["to_id"],
                    edge["strength_or_type"], edge.get("reason", ""), batch_id=batch_id,
                )
            else:
                self.db.add_goal_edge(
                    goal_id, "rel", edge["from_id"], edge["to_id"],
                    edge["strength_or_type"], edge.get("reason", ""), batch_id=batch_id,
                )

        # 把通过校验的边回填进节点 data_json，保证节点自身也符合 knet schema 语义
        for node in added:
            node["prereq"] = [
                {"id": e["to_id"], "strength": e["strength_or_type"], "reason": e.get("reason", "")}
                for e in accepted_edges
                if e["edge_kind"] == "prereq" and e["from_id"] == node["id"]
            ]
            for item in node["prereq"]:
                if not item.get("reason"):
                    item.pop("reason", None)
            node["rel"] = [
                {"type": e["strength_or_type"], "to": e["to_id"]}
                for e in accepted_edges
                if e["edge_kind"] == "rel" and e["from_id"] == node["id"]
            ]
            if not node["prereq"] and not node.get("root"):
                node["root"] = "Agent 扩散产生的起始节点：在当前目标范围内暂无更底层先修。"
            self.db.upsert_goal_node(goal_id, node["id"], node, origin=origin, batch_id=batch_id)

        # ---- 步骤映射 ----
        steps = self._normalize_steps(payload.get("steps"), id_map, all_nodes)
        if steps:
            self._attach_unplaced_nodes(steps, [n["id"] for n in added])
        # 统计复用基座：既包括 Agent 明确声明的 reused_nodes，也包括 steps 中引用的基座 ID
        reused_final: list[str] = list(reused_ids)
        for raw in payload.get("reused_nodes") or []:
            text = clean_str(raw)
            base_node = self._base_by_id.get(text) or self._base_by_id.get(normalize_id(text))
            if base_node:
                reused_final.append(base_node["id"])
        for step in steps:
            for nid in step.get("nodes") or []:
                if nid in self._base_by_id:
                    reused_final.append(nid)
        root_ids = []
        for raw in payload.get("root_node_ids") or []:
            rid = resolve_endpoint(raw)
            if rid:
                root_ids.append(rid)
        if not root_ids and steps:
            root_ids = list(steps[0].get("nodes") or [])[:4]
        if not root_ids:
            root_ids = [n["id"] for n in added[:3]]

        return {
            "goal_id": goal_id,
            "reused_ids": list(dict.fromkeys(reused_final)),
            "added_nodes": added,
            "added_node_ids": [n["id"] for n in added],
            "added_edges": accepted_edges,
            "warnings": warnings,
            "id_map": id_map,
            "steps": steps,
            "root_node_ids": list(dict.fromkeys(root_ids)),
            "story": clean_str(payload.get("story")),
            "done": clean_str(payload.get("done")),
            "non_goals": [clean_str(x) for x in (payload.get("non_goals") or []) if clean_str(x)],
            "operator": operator,
            "source_node": source_node,
            "batch_id": batch_id,
        }

    def _validate_edges(
        self,
        goal_id: str,
        candidate_edges: list[dict],
        all_nodes: dict[str, dict],
        new_ids: set[str],
        warnings: list[dict],
    ) -> list[dict]:
        """逐条试插：自环 / 端点 / 枚举 / 层级 / 无环。"""
        self._load_base()
        prereq_pairs: set[tuple[str, str]] = set(self._base_prereq_pairs)
        rel_keys: set[tuple[str, str, str]] = set(self._base_rel_keys)
        release_adj: dict[str, set[str]] = defaultdict(set)  # prereq -> 依赖它的 topic（解锁方向）
        depends_adj: dict[str, set[str]] = defaultdict(set)  # topic -> 它的 prereq

        for edge in self.base["prereq"]:
            a, b = edge.get("topicId"), edge.get("prerequisiteId")
            if a and b:
                depends_adj[a].add(b)
                release_adj[b].add(a)
        for edge in self.db.list_goal_edges(goal_id):
            if edge["edge_kind"] == "prereq":
                prereq_pairs.add((edge["from_id"], edge["to_id"]))
                depends_adj[edge["from_id"]].add(edge["to_id"])
                release_adj[edge["to_id"]].add(edge["from_id"])
            else:
                rel_keys.add(self._rel_key(edge["from_id"], edge["to_id"], edge["strength_or_type"]))

        def creates_cycle(topic: str, prereq: str) -> bool:
            # 先修边语义：topic 依赖 prereq。若 prereq 沿依赖方向已经能到达 topic，
            # 再加 topic→prereq 必成环。
            stack = [prereq]
            seen: set[str] = set()
            while stack:
                cur = stack.pop()
                if cur == topic:
                    return True
                if cur in seen:
                    continue
                seen.add(cur)
                stack.extend(depends_adj.get(cur, ()))
            return False

        def add_prereq(topic: str, prereq: str, strength: str, reason: str) -> dict | None:
            if topic == prereq:
                warnings.append({"code": "E07", "where": topic, "msg": "先修边指向自身，已拦截"})
                return None
            if topic not in all_nodes or prereq not in all_nodes:
                warnings.append({"code": "E06", "where": topic, "msg": f"先修端点不存在：{topic} -> {prereq}，已丢弃"})
                return None
            if strength not in STRENGTHS:
                strength = "hard"
            if (topic, prereq) in prereq_pairs:
                warnings.append({"code": "E08", "where": topic, "msg": f"重复先修边 {topic} -> {prereq}，已去重"})
                return None
            topic_layer = int(all_nodes[topic].get("layer", 2))
            prereq_layer = int(all_nodes[prereq].get("layer", 2))
            if prereq_layer < topic_layer:
                warnings.append({
                    "code": "E09",
                    "where": topic,
                    "msg": f"层级倒挂：{topic}(L{topic_layer}) 依赖 {prereq}(L{prereq_layer})，先修边降级为 bridges 关联",
                })
                return add_rel(topic, prereq, "bridges", "层级倒挂自动降级")
            if creates_cycle(topic, prereq):
                warnings.append({
                    "code": "E10",
                    "where": topic,
                    "msg": f"先修边 {topic} -> {prereq} 会形成环路，已自动降级为 bridges 关联（先修图保持 DAG）",
                })
                return add_rel(topic, prereq, "bridges", "环路冲突自动降级")
            prereq_pairs.add((topic, prereq))
            depends_adj[topic].add(prereq)
            release_adj[prereq].add(topic)
            return {
                "edge_kind": "prereq",
                "from_id": topic,
                "to_id": prereq,
                "strength_or_type": strength,
                "reason": reason,
            }

        def add_rel(a: str, b: str, rel_type: str, reason: str) -> dict | None:
            if a == b:
                warnings.append({"code": "E14", "where": a, "msg": "关联边指向自身，已拦截"})
                return None
            if a not in all_nodes or b not in all_nodes:
                warnings.append({"code": "E13", "where": a, "msg": f"关联端点不存在：{a} -> {b}，已丢弃"})
                return None
            if rel_type not in REL_TYPES:
                warnings.append({"code": "E13", "where": a, "msg": f"关联类型非法（{rel_type}），回落为 bridges"})
                rel_type = "bridges"
            key = self._rel_key(a, b, rel_type)
            if key in rel_keys:
                return None
            rel_keys.add(key)
            return {
                "edge_kind": "rel",
                "from_id": a,
                "to_id": b,
                "strength_or_type": rel_type,
                "reason": reason,
            }

        accepted: list[dict] = []
        for edge in candidate_edges:
            kind = edge["edge_kind"]
            a, b = edge.get("from_id"), edge.get("to_id")
            if not a or not b:
                warnings.append({"code": "E06", "where": "edge", "msg": "边端点缺失，已丢弃"})
                continue
            if kind == "prereq":
                result = add_prereq(a, b, edge.get("strength_or_type", "hard"), edge.get("reason", ""))
                if result:
                    accepted.append(result)
            else:
                result = add_rel(a, b, edge.get("strength_or_type", "bridges"), edge.get("reason", ""))
                if result:
                    accepted.append(result)
        return accepted

    def _normalize_steps(
        self,
        raw_steps: Any,
        id_map: dict[str, str],
        all_nodes: dict[str, dict],
    ) -> list[dict]:
        steps: list[dict] = []
        if not isinstance(raw_steps, list):
            return steps

        def resolve(raw: Any) -> str | None:
            text = clean_str(raw)
            if text in id_map:
                return id_map[text]
            normalized = normalize_id(text)
            if normalized in id_map:
                return id_map[normalized]
            if text in all_nodes:
                return text
            if normalized in all_nodes:
                return normalized
            return None

        for index, raw in enumerate(raw_steps):
            if not isinstance(raw, dict):
                continue
            code = clean_str(raw.get("code")) or f"S{index}"
            if not re.fullmatch(r"S\d+", code):
                code = f"S{index}"
            label = clean_str(raw.get("label")) or f"阶段 {index + 1}"
            goal = clean_str(raw.get("goal"))
            nodes: list[str] = []
            for nid in raw.get("nodes") or []:
                final = resolve(nid)
                if final and final not in nodes:
                    nodes.append(final)
            steps.append({"code": code, "label": label, "goal": goal, "nodes": nodes})
        return self._drop_empty_steps(steps)

    @staticmethod
    def _drop_empty_steps(steps: list[dict]) -> list[dict]:
        """丢掉没有任何节点的空阶段，并把剩余阶段重编号为连续的 S0..Sn。

        Agent 生成的阶段计划会按深度裁剪节点，某些阶段（例如「基础准备」在标准深度下）
        可能一个节点都分不到。这些空阶段既不渲染、又会让阶段编号出现 S0→S2 的断档，
        因此统一在落库前剔除并重排编号。
        """
        kept = [step for step in steps if step.get("nodes")]
        for index, step in enumerate(kept):
            step["code"] = f"S{index}"
        return kept

    @staticmethod
    def _attach_unplaced_nodes(steps: list[dict], node_ids: Iterable[str]) -> None:
        placed = {nid for step in steps for nid in (step.get("nodes") or [])}
        unplaced = [nid for nid in node_ids if nid not in placed]
        if not unplaced or not steps:
            return
        target = steps[-1]
        for nid in unplaced:
            if nid not in target.setdefault("nodes", []):
                target["nodes"].append(nid)

    def create_goal_from_payload(
        self,
        title: str,
        prompt: str,
        user_background: str,
        depth: str,
        payload: dict,
    ) -> dict:
        goal = self.db.create_goal(
            title=title,
            prompt=prompt,
            user_background=user_background,
            story=clean_str(payload.get("story")),
            done=clean_str(payload.get("done")),
            non_goals=payload.get("non_goals") or [],
            steps=[],
            root_node_ids=[],
        )
        batch_id = f"b_{uuid.uuid4().hex[:8]}"
        self.db.record_batch(batch_id, goal["id"], "create_goal", prev_steps=[], prev_roots=[])
        report = self.apply_payload(goal["id"], payload, origin="agent_goal", batch_id=batch_id)
        steps = report["steps"] or self._fallback_steps(report, depth)
        self._attach_unplaced_nodes(steps, report["added_node_ids"])
        self.db.update_goal(
            goal["id"],
            story=report["story"] or self._default_story(title, prompt),
            done=report["done"] or self._default_done(title),
            non_goals=report["non_goals"],
            steps=steps,
            root_node_ids=report["root_node_ids"],
        )
        report["batch_id"] = batch_id
        return {"goal_id": goal["id"], "batch_id": batch_id, "report": report, "graph": self.goal_graph(goal["id"])}

    def apply_expansion(
        self,
        goal_id: str,
        node_id: str,
        payload: dict,
        operator: str,
    ) -> dict:
        goal = self.db.get_goal(goal_id)
        if not goal:
            raise KeyError(f"目标不存在：{goal_id}")
        prev_steps = copy.deepcopy(goal.get("steps") or [])
        prev_roots = list(goal.get("root_node_ids") or [])
        batch_id = f"b_{uuid.uuid4().hex[:8]}"
        self.db.record_batch(
            batch_id, goal_id, "expand_node", source_node_id=node_id,
            prev_steps=prev_steps, prev_roots=prev_roots,
        )
        report = self.apply_payload(
            goal_id, payload, origin="agent_expand", source_node=node_id,
            operator=operator, batch_id=batch_id,
        )
        if report["added_node_ids"]:
            steps = copy.deepcopy(goal.get("steps") or [])
            if not steps:
                steps = [{
                    "code": "S0",
                    "label": "Agent 扩散",
                    "goal": "",
                    "nodes": [node_id] if self.base_by_id(node_id) else [],
                }]
            target_step = None
            for step in steps:
                if node_id in (step.get("nodes") or []):
                    target_step = step
                    break
            if target_step is None:
                target_step = steps[-1]
                if node_id not in target_step.setdefault("nodes", []):
                    target_step["nodes"].append(node_id)
            for nid in report["added_node_ids"]:
                if nid not in target_step.setdefault("nodes", []):
                    target_step["nodes"].append(nid)
            self.db.update_goal(goal_id, steps=steps)
        report["batch_id"] = batch_id
        return report

    def attach_node_to_goal(self, goal_id: str, node_id: str) -> dict | None:
        """把节点挂到目标首个步骤（用于手动 / 一键摘录场景）。"""
        return self.attach_node_to_goal_step(goal_id, node_id)

    def attach_node_to_goal_step(self, goal_id: str, node_id: str, step_code: str | None = None) -> dict | None:
        """把基座/已有节点挂入指定阶段；返回最新 graph/stats。"""
        goal = self.db.get_goal(goal_id)
        if not goal:
            return None
        self._load_base()
        exists = node_id in self._base_by_id or any(
            rec["node_id"] == node_id for rec in self.db.list_goal_nodes(goal_id)
        )
        if not exists:
            return None
        steps = copy.deepcopy(goal.get("steps") or [])
        if not steps:
            steps = [{"code": "S0", "label": "目标节点", "goal": "", "nodes": []}]
        target = None
        if step_code:
            target = next((step for step in steps if str(step.get("code")) == str(step_code)), None)
        target = target or steps[0]
        if node_id not in target.setdefault("nodes", []):
            target["nodes"].append(node_id)
        roots = list(goal.get("root_node_ids") or [])
        if not roots:
            roots = [node_id]
        self.db.update_goal(goal_id, steps=steps, root_node_ids=roots)
        graph = self.goal_graph(goal_id)
        return {"goal_id": goal_id, "graph": graph, "stats": graph.get("stats", {}) if graph else {}}

    def remove_node_from_goal(self, goal_id: str, node_id: str) -> dict | None:
        """移出节点：Agent 节点删除，基座节点仅解绑阶段/根/边。"""
        goal = self.db.get_goal(goal_id)
        if not goal:
            return None
        self._load_base()
        agent_rec = next((rec for rec in self.db.list_goal_nodes(goal_id) if rec["node_id"] == node_id), None)
        is_base = node_id in self._base_by_id
        steps = copy.deepcopy(goal.get("steps") or [])
        for step in steps:
            if node_id in (step.get("nodes") or []):
                step["nodes"] = [nid for nid in step["nodes"] if nid != node_id]
        roots = [nid for nid in (goal.get("root_node_ids") or []) if nid != node_id]
        self.db.update_goal(goal_id, steps=steps, root_node_ids=roots)
        self.db.remove_goal_node(goal_id, node_id)
        graph = self.goal_graph(goal_id)
        return {
            "ok": True,
            "removed": {
                "node_id": node_id,
                "kind": "base" if is_base else "agent",
                "agent_record": bool(agent_rec),
            },
            "graph": graph,
            "stats": graph.get("stats", {}) if graph else {},
        }

    def patch_goal_node(self, goal_id: str, node_id: str, patch: dict) -> dict | None:
        """编辑节点展示字段；基座节点以目标级覆盖层保存，不改 data/。"""
        goal = self.db.get_goal(goal_id)
        if not goal:
            return None
        self._load_base()
        data = None
        if node_id in self._base_by_id:
            data = copy.deepcopy(self._base_by_id[node_id])
            rec = next((item for item in self.db.list_goal_nodes(goal_id) if item["node_id"] == node_id), None)
            if rec:
                data.update(rec["data"])
            for key in ("name", "summary", "why"):
                if key in patch and patch[key] is not None:
                    data[key] = str(patch[key])
            self.db.upsert_goal_node(goal_id, node_id, data, origin="base_override")
        else:
            data = self.db.update_goal_node(goal_id, node_id, patch)
        if not data:
            return None
        graph = self.goal_graph(goal_id)
        return {"ok": True, "node": data, "graph": graph}

    def undo_batch(self, goal_id: str, batch_id: str | None = None) -> dict | None:
        if not self.db.get_goal(goal_id):
            return None
        result = self.db.undo_batch(goal_id, batch_id)
        if not result:
            return None
        graph = self.goal_graph(goal_id)
        return {
            "ok": True,
            "undone_batch_id": result["batch_id"],
            "removed_nodes": result.get("removed_nodes", 0),
            "removed_edges": result.get("removed_edges", 0),
            "graph": graph,
            "stats": graph.get("stats", {}) if graph else {},
        }

    @staticmethod
    def _fallback_steps(report: dict, depth: str) -> list[dict]:
        labels = [
            ("S0", "目标与边界", "明确交付范围与验收判据"),
            ("S1", "基础准备", "补齐底层机制与理论先修"),
            ("S2", "核心实现", "完成核心能力与关键链路"),
            ("S3", "集成联调", "打通端到端数据流与异常路径"),
            ("S4", "验收上线", "完成测试、监控与发布"),
        ]
        if depth == "quick":
            labels = labels[:3]
        node_ids = report["reused_ids"] + report["added_node_ids"]
        steps = []
        for index, (code, label, goal) in enumerate(labels):
            steps.append({"code": code, "label": label, "goal": goal, "nodes": []})
        for index, nid in enumerate(node_ids):
            steps[index % len(steps)]["nodes"].append(nid)
        return GraphEngine._drop_empty_steps(steps)

    @staticmethod
    def _default_story(title: str, prompt: str) -> str:
        return f"围绕「{title}」完成一条可验收的学习与落地链路：{prompt or title}"

    @staticmethod
    def _default_done(title: str) -> str:
        return f"能独立交付「{title}」的核心产物，并通过目标节点中的全部 cando 验收项。"

    # ------------------------------------------------------------------ export
    def export_markdown(self, goal_id: str) -> str | None:
        graph = self.goal_graph(goal_id)
        if not graph:
            return None
        goal = graph["goal"]
        stats = graph["stats"]
        by_id = {n["id"]: n for n in graph["nodes"]}
        notes_by_node = self.db.note_map(goal_id)
        in_goal = {n["id"] for n in graph["nodes"] if n.get("_in_goal")}
        status_zh = {
            "unstarted": "未开始",
            "learning": "学习中",
            "mastered": "已掌握",
            "skipped": "已跳过",
        }
        lines: list[str] = []
        add = lines.append
        add(f"# {goal.get('title', goal_id)}")
        add("")
        add(f"> knet-agent 学习记录 · 目标 `{goal_id}` · 导出时间 {now_stamp()}")
        add("")
        add(f"- **整体进度**：{stats['mastered_count']}/{stats['node_count']} 已掌握（{stats['progress_pct']}%）")
        add(f"- **节点构成**：复用基座 {stats['reused_base_count']} · Agent 新增 {stats['agent_node_count']}")
        add(f"- **笔记数量**：{stats['note_count']}")
        add("")
        if goal.get("story"):
            add("## 目标故事")
            add("")
            add(goal["story"])
            add("")
        if goal.get("done"):
            add("## 完成判据")
            add("")
            add(goal["done"])
            add("")
        if goal.get("non_goals"):
            add("## 明确不做")
            add("")
            for item in goal["non_goals"]:
                add(f"- {item}")
            add("")
        add("## 阶段与节点")
        add("")
        for step in goal.get("steps") or []:
            step_nodes = [nid for nid in (step.get("nodes") or []) if nid in by_id]
            add(f"### {step.get('code', '')} · {step.get('label', '')}")
            if step.get("goal"):
                add("")
                add(f"> {step['goal']}")
            add("")
            if not step_nodes:
                add("_(本阶段暂无节点)_")
                add("")
                continue
            for nid in step_nodes:
                node = by_id[nid]
                progress = node.get("_progress") or {}
                status = status_zh.get(progress.get("status", "unstarted"), "未开始")
                origin = "Agent 新增" if node.get("_origin") == "agent" else "基座复用"
                add(f"#### [{status}] {node.get('name', nid)}")
                add("")
                add(f"- `{nid}` · L{node.get('layer', '?')} · {DOMAINS.get(node.get('domain'), node.get('domain'))} · {origin}")
                if node.get("summary"):
                    add(f"- **是什么**：{node['summary']}")
                if node.get("why"):
                    add(f"- **为什么**：{node['why']}")
                cando = node.get("cando") or []
                checked = set(progress.get("cando_checked") or [])
                custom = progress.get("custom_cando") or []
                if cando or custom:
                    add("- **验收清单**：")
                    for index, item in enumerate(cando):
                        mark = "x" if (index in checked or item in checked) else " "
                        add(f"  - [{mark}] {item}")
                    for item in custom:
                        mark = "x" if item in checked else " "
                        add(f"  - [{mark}] {item}（自定义）")
                note = notes_by_node.get(nid)
                if note and note.get("content_md"):
                    add("- **学习笔记**：")
                    add("")
                    for line in note["content_md"].splitlines():
                        add(f"  {line}")
                    add("")
                if progress.get("study_guide_md"):
                    add("- **学习指南**：")
                    add("")
                    for line in progress["study_guide_md"].splitlines():
                        add(f"  {line}")
                    add("")
                add("")
        return "\n".join(lines).rstrip() + "\n"
