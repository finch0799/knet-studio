#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
knet —— 执行锚点反推式知识网络：编译器 + 校验器 + 文档生成器

用法:
    python tools/knet.py build      # 解析 src/ → 校验 → 生成 data/ web/graph.html docs/04
    python tools/knet.py validate   # 只校验，不写文件
    python tools/knet.py check      # 校验源文件 + 检查已编译产物（data/*.json、web/graph.html）是否同步
    python tools/knet.py stats      # 打印统计

源格式（src/nodes/*.knet）:
    ### fe.mp.login | 小程序登录
    kind=capability layer=2 domain=frontend depth=3 level=2 vol=slow
    summary=...
    why=...
    cando=...; ...
    prereq=sec.oauth2(hard); fe.mp.runtime(soft)
    rel=implements->sec.session-token; alternative->fe.web.sso
    source=微信开放文档|https://developers.weixin.qq.com/...|exact
    anchor=A1:S3
    stack=微信云开发:wx.cloud.callFunction; 自建:code2session

约定：值内不要出现 ASCII 分号 ;（它是列表分隔符），中文分号可以。
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter, defaultdict, deque
from datetime import datetime
from pathlib import Path

try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "src"
DATA = ROOT / "data"
DOCS = ROOT / "docs"
WEB = ROOT / "web"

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
ID_RE = re.compile(r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$")
ANCHOR_REF_RE = re.compile(r"^(A\d+):(S\d+)$")
STEP_CODE_RE = re.compile(r"^S\d+$")
URL_RE = re.compile(r"^https?://[^\s]+$")
STRENGTHS = {"hard", "soft"}


class Issue:
    __slots__ = ("level", "code", "where", "msg")

    def __init__(self, level, code, where, msg):
        self.level, self.code, self.where, self.msg = level, code, where, msg

    def __str__(self):
        return f"[{self.level.upper()}] {self.code} {self.where}: {self.msg}"


class Node(dict):
    pass


# --------------------------------------------------------------------------- parse

def read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig")


def parse_kv(line: str):
    m = re.match(r"^([a-z_]+)\s*=\s*(.*)$", line)
    if not m:
        return None, None
    return m.group(1), m.group(2).strip()


ALIASES = {
    "k": "kind", "l": "layer", "dp": "depth", "lv": "level", "v": "vol",
    "s": "summary", "w": "why", "c": "cando", "p": "prereq", "r": "rel",
    "src": "source", "a": "anchor", "st": "stack",
}


def split_list(value: str):
    return [x.strip() for x in value.split(";") if x.strip()]


SPLIT_KEYS = ["kind", "layer", "domain", "depth", "level", "vol", "summary", "why",
              "cando", "prereq", "rel", "source", "src", "anchor", "stack",
              "aliases", "status", "root"]
KEY_RE = "|".join(sorted((re.escape(k) for k in SPLIT_KEYS), key=len, reverse=True))


def split_pairs(line: str):
    """同一行允许写多个 key=value，只在已知字段名前的空白处切分。"""
    return [p.strip() for p in re.split(r"\s+(?=(?:" + KEY_RE + r")=)", line) if p.strip()]


def parse_prereq(value: str):
    out = []
    for item in split_list(value):
        m = re.match(r"^([a-z][a-z0-9.\-]*)(?:\s*\((\w+)\))?$", item)
        if not m:
            raise ValueError(f"无法解析 prereq 项：{item!r}")
        strength = (m.group(2) or "hard").lower()
        out.append({"id": m.group(1), "strength": strength})
    return out


def parse_rel(value: str):
    out = []
    for item in split_list(value):
        m = re.match(r"^([a-z\-]+)\s*->\s*([a-z][a-z0-9.\-]*)$", item)
        if not m:
            raise ValueError(f"无法解析 rel 项：{item!r}（形如 uses->db.redis）")
        out.append({"type": m.group(1), "to": m.group(2)})
    return out


def parse_source(value: str):
    out = []
    for item in split_list(value):
        parts = [p.strip() for p in item.split("|")]
        title = parts[0]
        url = parts[1] if len(parts) > 1 else ""
        conf = parts[2] if len(parts) > 2 else "inferred"
        if conf not in {"exact", "inferred"}:
            raise ValueError(f"source confidence 只能是 exact/inferred：{conf!r}")
        src = {"title": title, "confidence": conf}
        if url:
            src["url"] = url
        out.append(src)
    return out


def parse_anchor_refs(value: str):
    out = []
    for item in split_list(value):
        if not ANCHOR_REF_RE.match(item):
            raise ValueError(f"anchor 引用应形如 A1:S3，得到 {item!r}")
        out.append(item)
    return out


def parse_stack(value: str):
    out = []
    for item in split_list(value):
        if ":" in item:
            name, landing = item.split(":", 1)
        else:
            name, landing = item, ""
        out.append({"stack": name.strip(), "landing": landing.strip()})
    return out


def parse_node_file(path: Path, issues):
    nodes = []
    cur = None
    line_no = 0
    for raw in read_text(path).splitlines():
        line_no += 1
        line = raw.strip()
        if not line:
            continue
        if line.startswith("###"):
            m = re.match(r"^###\s+([a-z][a-z0-9.\-]*)\s*\|\s*(.+)$", line)
            if not m:
                issues.append(Issue("error", "P01", f"{path.name}:{line_no}", f"节标题无法解析：{line}"))
                cur = None
                continue
            if cur:
                nodes.append(cur)
            cur = {"id": m.group(1), "name": m.group(2).strip(), "_where": f"{path.name}:{line_no}"}
            continue
        if line.startswith("#"):
            continue
        if cur is None:
            continue
        for part in split_pairs(line):
            key, value = parse_kv(part)
            if key is None:
                issues.append(Issue("error", "P02", f"{path.name}:{line_no}", f"无法解析的片段：{part}"))
                continue
            key = ALIASES.get(key, key)
            key = {"source": "sources", "anchor": "anchors"}.get(key, key)
            if key in cur:
                issues.append(Issue("error", "P11", f"{path.name}:{line_no}", f"字段 {key} 重复定义（会覆盖前值）"))
            try:
                if key in ("kind", "domain", "status", "root"):
                    cur[key] = value
                elif key == "aliases":
                    cur[key] = split_list(value)
                elif key in ("layer", "depth", "level"):
                    cur[key] = int(value)
                elif key in ("vol", "summary", "why"):
                    cur[key] = value
                elif key == "cando":
                    cur[key] = split_list(value)
                elif key == "prereq":
                    cur[key] = parse_prereq(value)
                elif key == "rel":
                    cur[key] = parse_rel(value)
                elif key == "sources":
                    cur[key] = parse_source(value)
                elif key == "anchors":
                    cur[key] = parse_anchor_refs(value)
                elif key == "stack":
                    cur[key] = parse_stack(value)
                else:
                    issues.append(Issue("error", "P03", f"{path.name}:{line_no}", f"未知字段 {key}"))
            except ValueError as e:
                issues.append(Issue("error", "P04", f"{path.name}:{line_no}", str(e)))
    if cur:
        nodes.append(cur)
    return nodes


def parse_edge_file(path: Path, issues):
    """关联边文件：每行 `from | type | to` 或 `from type to`。"""
    out = []
    line_no = 0
    for raw in read_text(path).splitlines():
        line_no += 1
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        parts = [x.strip() for x in line.split("|")] if "|" in line else line.split()
        if len(parts) != 3:
            issues.append(Issue("error", "P10", f"{path.name}:{line_no}", f"关联边需三段：{line}"))
            continue
        out.append((parts[0], parts[1], parts[2], f"{path.name}:{line_no}"))
    return out


def parse_anchor_file(path: Path, issues):
    anchors = []
    cur = None
    line_no = 0
    for raw in read_text(path).splitlines():
        line = raw.strip()
        line_no += 1
        if not line:
            continue
        if line.startswith("###"):
            m = re.match(r"^###\s+(A\d+)\s*\|\s*(.+)$", line)
            if not m:
                issues.append(Issue("error", "P05", f"{path.name}:{line_no}", f"锚点标题无法解析：{line}"))
                cur = None
                continue
            if cur:
                anchors.append(cur)
            cur = {"id": m.group(1), "name": m.group(2).strip(), "steps": [], "_where": f"{path.name}:{line_no}"}
            continue
        if line.startswith("#") or cur is None:
            continue
        key, value = parse_kv(line)
        if key is None:
            issues.append(Issue("error", "P06", f"{path.name}:{line_no}", f"无法解析的行：{line}"))
            continue
        if key == "steps":
            if cur["steps"]:
                issues.append(Issue("error", "P07", f"{path.name}:{line_no}", "steps 重复定义"))
            for item in split_list(value):
                if "|" not in item:
                    issues.append(Issue("error", "P08", f"{path.name}:{line_no}", f"step 需形如 S0|立项，得到 {item!r}"))
                    continue
                code, label = item.split("|", 1)
                cur["steps"].append({"code": code.strip(), "label": label.strip()})
        elif key in ("story", "done"):
            cur[key] = value
        elif key == "non_goals":
            cur[key] = split_list(value)
        else:
            issues.append(Issue("error", "P09", f"{path.name}:{line_no}", f"未知字段 {key}"))
    if cur:
        anchors.append(cur)
    return anchors


# --------------------------------------------------------------------------- graph

def build_graph(src_dir: Path | None = None):
    src_root = Path(src_dir) if src_dir is not None else SRC
    issues = []
    nodes = []
    anchors = []
    nodes_dir = src_root / "nodes"
    anchors_dir = src_root / "anchors"
    edges_dir = src_root / "edges"
    if nodes_dir.exists():
        for path in sorted(nodes_dir.glob("*.knet")):
            nodes.extend(parse_node_file(path, issues))
    if anchors_dir.exists():
        for path in sorted(anchors_dir.glob("*.knet")):
            anchors.extend(parse_anchor_file(path, issues))

    node_ids = [n["id"] for n in nodes]
    dup = [k for k, v in Counter(node_ids).items() if v > 1]
    for d in dup:
        issues.append(Issue("error", "E01", "nodes", f"重复 id：{d}"))

    by_id = {}
    for n in nodes:
        if n["id"] in by_id:
            continue
        by_id[n["id"]] = n

    if edges_dir.exists():
        for path in sorted(edges_dir.glob("*.knet")):
            for a, t, b, where in parse_edge_file(path, issues):
                if t not in REL_TYPES:
                    issues.append(Issue("error", "E13", where, f"关联边类型非法：{t}"))
                    continue
                if a not in by_id or b not in by_id:
                    issues.append(Issue("error", "E13", where, f"关联边端点不存在：{a} -> {b}"))
                    continue
                by_id[a].setdefault("rel", []).append({"type": t, "to": b})

    anchor_ids_seen = set()
    anchor_steps = {}
    for a in anchors:
        awhere = a.get("_where", a["id"])
        if a["id"] in anchor_ids_seen:
            issues.append(Issue("error", "E16", awhere, f"重复锚点 id：{a['id']}"))
        anchor_ids_seen.add(a["id"])
        for req in ("name", "story", "done"):
            if not str(a.get(req, "")).strip():
                issues.append(Issue("error", "E16", awhere, f"锚点缺少必填字段：{req}"))
        if len(a["steps"]) < 3:
            issues.append(Issue("error", "E17", awhere, f"锚点至少需要 3 个阶段，当前仅 {len(a['steps'])} 个"))
        seen_step_codes = set()
        for s in a["steps"]:
            if not STEP_CODE_RE.match(s["code"]):
                issues.append(Issue("error", "E16", awhere, f"阶段编号非法：{s['code']!r}"))
            if not s["label"]:
                issues.append(Issue("error", "E16", awhere, f"阶段 {s['code']} 缺少标题"))
            if s["code"] in seen_step_codes:
                issues.append(Issue("error", "E16", awhere, f"阶段编号重复：{a['id']}:{s['code']}"))
            seen_step_codes.add(s["code"])
            anchor_steps[f"{a['id']}:{s['code']}"] = s

    for n in nodes:
        where = n.get("_where", n["id"])
        for f in ("domain", "kind", "layer"):
            if f not in n:
                issues.append(Issue("error", "E05", where, f"缺少坐标字段 {f}（检查该节第二行）"))
        n.setdefault("domain", "")
        n.setdefault("kind", "capability")
        n.setdefault("layer", -1)
        n.setdefault("status", "draft")
        n.setdefault("depth", 3)
        n.setdefault("level", 2)
        n.setdefault("vol", "slow")
        n.setdefault("aliases", [])
        n.setdefault("prereq", [])
        n.setdefault("rel", [])
        n.setdefault("anchors", [])
        n.setdefault("sources", [])
        n.setdefault("stack", [])
        n.setdefault("cando", [])
        n.setdefault("summary", "")
        n.setdefault("why", "")

        if not ID_RE.match(n["id"]):
            issues.append(Issue("error", "E02", where, f"id 不合规范：{n['id']}"))
        if n["kind"] not in KINDS:
            issues.append(Issue("error", "E03", where, f"kind 非法：{n['kind']}"))
        if n["domain"] not in DOMAINS:
            issues.append(Issue("error", "E03", where, f"domain 非法：{n['domain']}"))
        if n["layer"] not in LAYERS:
            issues.append(Issue("error", "E03", where, f"layer 非法：{n['layer']}"))
        if n["vol"] not in VOLS:
            issues.append(Issue("error", "E03", where, f"vol 非法：{n['vol']}"))
        if not (isinstance(n["depth"], int) and 1 <= n["depth"] <= 5):
            issues.append(Issue("error", "E03", where, f"depth 必须在 1..5 之间：{n['depth']!r}"))
        if not (isinstance(n["level"], int) and 1 <= n["level"] <= 5):
            issues.append(Issue("error", "E03", where, f"level 必须在 1..5 之间：{n['level']!r}"))
        if n["kind"] == "anchor" and n["layer"] != 0:
            issues.append(Issue("error", "E04", where, "kind=anchor 必须 layer=0"))
        if n["kind"] == "capability" and n["layer"] not in (1, 2):
            issues.append(Issue("error", "E04", where, "kind=capability 必须 layer 1 或 2"))
        if n["kind"] == "foundation" and n["layer"] not in (3, 4):
            issues.append(Issue("error", "E04", where, "kind=foundation 必须 layer 3 或 4"))
        for f in ("name", "summary", "why"):
            if not str(n.get(f, "")).strip():
                issues.append(Issue("error", "E05", where, f"必填字段为空：{f}"))
        if len(str(n.get("name", "")).strip()) < 2:
            issues.append(Issue("error", "E05", where, f"name 太短：{n['name']!r}"))
        if len(n["summary"]) < 8:
            issues.append(Issue("error", "E05", where, f"summary 太短：{n['summary']!r}"))
        if len(n["why"]) < 8:
            issues.append(Issue("error", "E05", where, f"why 太短：{n['why']!r}"))
        if n["kind"] != "anchor" and not n["cando"]:
            issues.append(Issue("error", "E20", where, "capability/foundation 必须有 cando（可验收动作）"))
        for item in n["cando"]:
            if len(item) < 4:
                issues.append(Issue("error", "E20", where, f"cando 条目过短（<4 字）：{item!r}"))
        for field in ("cando", "anchors", "aliases"):
            vals = n[field]
            if len(vals) != len(set(vals)):
                dups = sorted(k for k, v in Counter(vals).items() if v > 1)
                issues.append(Issue("error", "E21", where, f"{field} 存在重复项：{dups}"))
        for src in n["sources"]:
            if len(src.get("title", "").strip()) < 2:
                issues.append(Issue("error", "E22", where, f"source 标题过短：{src!r}"))
            url = src.get("url", "")
            if url and not URL_RE.match(url):
                issues.append(Issue("error", "E22", where, f"source URL 非法（须 http(s):// 且无空格）：{url!r}"))
        for st in n["stack"]:
            if not st.get("stack") or not st.get("landing"):
                issues.append(Issue("error", "E23", where, f"stack 项缺少技术栈名或落点：{st!r}"))
        if n["layer"] >= 3 and not n["sources"]:
            issues.append(Issue("warn", "E19", where, "机制/理论节点缺 source"))
        if n["layer"] >= 4 and not n["sources"]:
            issues.append(Issue("error", "E19", where, "理论节点必须给 source"))
        if n["layer"] <= 2 and not n["anchors"]:
            issues.append(Issue("warn", "E18", where, "未挂任何执行锚点（offchain）"))

    # edges
    prereq_pairs = set()
    rel_pairs = set()
    for n in nodes:
        where = n.get("_where", n["id"])
        for p in n["prereq"]:
            pid = p["id"]
            if pid == n["id"]:
                issues.append(Issue("error", "E07", where, "先修指向自身"))
                continue
            if pid not in by_id:
                issues.append(Issue("error", "E06", where, f"先修目标不存在：{pid}"))
                continue
            if p["strength"] not in STRENGTHS:
                issues.append(Issue("error", "E06", where, f"strength 非法：{p['strength']}"))
            if (n["id"], pid) in prereq_pairs:
                issues.append(Issue("error", "E08", where, f"重复先修边：{n['id']} -> {pid}"))
            prereq_pairs.add((n["id"], pid))
            if by_id[pid]["layer"] < n["layer"]:
                issues.append(Issue("error", "E09", where,
                                    f"层级倒挂：{n['id']}(L{n['layer']}) 依赖更上层的 {pid}(L{by_id[pid]['layer']})"))
        for r in n["rel"]:
            if r["type"] not in REL_TYPES:
                issues.append(Issue("error", "E13", where, f"rel 类型非法：{r['type']}"))
                continue
            if r["to"] == n["id"]:
                issues.append(Issue("error", "E14", where, "rel 指向自身"))
                continue
            if r["to"] not in by_id:
                issues.append(Issue("error", "E13", where, f"rel 目标不存在：{r['to']}"))
                continue
            key = (min(n["id"], r["to"]), max(n["id"], r["to"]), r["type"]) if r["type"] in SYMMETRIC else (n["id"], r["to"], r["type"])
            if key in rel_pairs:
                issues.append(Issue("error", "E15", where, f"重复关联边：{n['id']} -{r['type']}-> {r['to']}"))
                continue
            rel_pairs.add(key)
        for ref in n["anchors"]:
            if ref not in anchor_steps:
                issues.append(Issue("error", "E16", where, f"锚点引用不存在：{ref}"))

    # cycles
    cyc = find_cycle(by_id)
    if cyc:
        issues.append(Issue("error", "E10", "graph", "先修图存在环路：" + " -> ".join(cyc)))

    # roots / isolation
    dependents = defaultdict(list)
    for (a, b) in prereq_pairs:
        dependents[b].append(a)
    for n in nodes:
        has_pre = bool(n["prereq"])
        has_dep = bool(dependents.get(n["id"]))
        if not has_pre and not has_dep and not n["rel"] and not n.get("root"):
            issues.append(Issue("error", "E12", "graph", f"孤立节点：{n['id']}"))
        if not has_pre and not n.get("root"):
            issues.append(Issue("error", "E11", n["id"], "没有先修边，也没有 root 说明"))

    # anchors coverage
    for a in anchors:
        for s in a["steps"]:
            s["nodes"] = sorted(n["id"] for n in nodes if f"{a['id']}:{s['code']}" in n["anchors"])
            if not s["nodes"]:
                issues.append(Issue("warn", "E17", f"{a['id']}:{s['code']}", f"阶段「{s['label']}」没有节点"))

    return {
        "nodes": nodes,
        "by_id": by_id,
        "anchors": anchors,
        "prereq": prereq_pairs,
        "rel_pairs": rel_pairs,
        "dependents": dependents,
        "issues": issues,
    }


def find_cycle(by_id):
    WHITE, GREY, BLACK = 0, 1, 2
    color = {k: WHITE for k in by_id}
    for start in by_id:
        if color[start] != WHITE:
            continue
        stack = [(start, iter(by_id[start]["prereq"]))]
        path = [start]
        color[start] = GREY
        while stack:
            node, it = stack[-1]
            nxt = next(it, None)
            if nxt is None:
                color[node] = BLACK
                stack.pop()
                path.pop()
                continue
            pid = nxt["id"]
            if pid not in by_id:
                continue
            if color[pid] == GREY:
                return path[path.index(pid):] + [pid]
            if color[pid] == WHITE:
                color[pid] = GREY
                stack.append((pid, iter(by_id[pid]["prereq"])))
                path.append(pid)
    return None


# --------------------------------------------------------------------------- compute

def derive(g):
    by_id = g["by_id"]
    dependents = g["dependents"]
    rel_deg = Counter()
    for (a, b, _t) in g["rel_pairs"]:
        rel_deg[a] += 1
        rel_deg[b] += 1

    for n in g["nodes"]:
        n["layer_name"] = LAYERS.get(n["layer"], "?")
        n["domain_name"] = DOMAINS.get(n["domain"], "?")
        n["deg_in"] = len(dependents.get(n["id"], []))
        n["deg_out"] = len([p for p in n["prereq"] if p["id"] in by_id])
        n["rel_deg"] = rel_deg.get(n["id"], 0)
        n["hub"] = round(n["deg_in"] * 1.0 + n["rel_deg"] * 0.5, 2)

    # anchored reachability: BFS over prereq from nodes directly attached to anchors
    seeds = [n["id"] for n in g["nodes"] if n["anchors"]]
    seen = set(seeds)
    dq = deque(seeds)
    while dq:
        cur = dq.popleft()
        for p in by_id[cur]["prereq"]:
            if p["id"] in by_id and p["id"] not in seen:
                seen.add(p["id"])
                dq.append(p["id"])
    g["anchored"] = seen

    # longest chain
    order, indeg = topo(by_id)
    dist, parent = {}, {}
    for tid in order:
        dist[tid] = 1
        parent[tid] = None
    for tid in order:
        for dep in dependents.get(tid, []):
            if dist[tid] + 1 > dist.get(dep, 0):
                dist[dep] = dist[tid] + 1
                parent[dep] = tid
    if dist:
        end = max(dist, key=lambda k: dist[k])
        chain = []
        cur = end
        while cur:
            chain.append(cur)
            cur = parent.get(cur)
        chain.reverse()
        g["longest"] = chain
    else:
        g["longest"] = []

    # components over union graph
    uf = {n["id"]: n["id"] for n in g["nodes"]}

    def find(x):
        while uf[x] != x:
            uf[x] = uf[uf[x]]
            x = uf[x]
        return x

    def union(a, b):
        ra, rb = find(a), find(b)
        if ra != rb:
            uf[ra] = rb

    for (a, b) in g["prereq"]:
        union(a, b)
    for (a, b, _t) in g["rel_pairs"]:
        union(a, b)
    comps = defaultdict(list)
    for n in g["nodes"]:
        comps[find(n["id"])].append(n["id"])
    g["components"] = sorted(comps.values(), key=len, reverse=True)

    # stats
    g["stats"] = {
        "nodes": len(g["nodes"]),
        "prereq_edges": len(g["prereq"]),
        "rel_edges": len(g["rel_pairs"]),
        "hard": sum(1 for n in g["nodes"] for p in n["prereq"] if p["strength"] == "hard"),
        "soft": sum(1 for n in g["nodes"] for p in n["prereq"] if p["strength"] == "soft"),
        "anchors": len(g["anchors"]),
        "by_layer": dict(Counter(n["layer"] for n in g["nodes"])),
        "by_kind": dict(Counter(n["kind"] for n in g["nodes"])),
        "by_domain": dict(Counter(n["domain"] for n in g["nodes"])),
        "by_vol": dict(Counter(n["vol"] for n in g["nodes"])),
        "by_status": dict(Counter(n["status"] for n in g["nodes"])),
        "anchored_nodes": len(g["anchored"]),
        "anchored_share": round(len(g["anchored"]) / max(1, len(g["nodes"])), 3),
        "components": len(g["components"]),
        "largest_component": len(g["components"][0]) if g["components"] else 0,
        "avg_prereq": round(sum(n["deg_out"] for n in g["nodes"]) / max(1, len(g["nodes"])), 2),
        "longest_chain": len(g["longest"]),
        "roots": sorted(n["id"] for n in g["nodes"] if not n["prereq"]),
        "offchain": sorted(n["id"] for n in g["nodes"] if not n["anchors"]),
    }
    return g


def topo(by_id):
    indeg = {k: 0 for k in by_id}
    children = defaultdict(list)
    for n in by_id.values():
        for p in n["prereq"]:
            if p["id"] in by_id:
                indeg[n["id"]] += 1
                children[p["id"]].append(n["id"])
    dq = deque([k for k, v in indeg.items() if v == 0])
    order = []
    while dq:
        cur = dq.popleft()
        order.append(cur)
        for ch in children[cur]:
            indeg[ch] -= 1
            if indeg[ch] == 0:
                dq.append(ch)
    return order, indeg


# --------------------------------------------------------------------------- emit

def clean(n):
    out = {k: v for k, v in n.items() if not k.startswith("_")}
    for k in ("prereq", "rel", "anchors", "sources", "stack", "cando", "aliases"):
        out.setdefault(k, [])
    return out


def emit(g):
    DATA.mkdir(exist_ok=True)
    nodes = sorted((clean(n) for n in g["nodes"]), key=lambda x: x["id"])
    prereq = []
    for (a, b) in sorted(g["prereq"]):
        e = {"topicId": a, "prerequisiteId": b, "strength": strength_of(g, a, b)}
        why = reason_of(g, a, b)
        if why:
            e["reason"] = why
        prereq.append(e)
    rel = []
    for (a, b, t) in sorted(g["rel_pairs"]):
        rel.append({"from": a, "to": b, "type": t, "symmetric": t in SYMMETRIC})
    anchors = []
    for a in g["anchors"]:
        anchors.append({k: v for k, v in a.items() if not k.startswith("_")})
    graph = {
        "schema": "knet/v1",
        "generated_at": datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
        "stats": g["stats"],
        "anchors": anchors,
        "nodes": nodes,
        "prereq": prereq,
        "rel": rel,
    }
    (DATA / "nodes.json").write_text(json.dumps(nodes, ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA / "edges.json").write_text(json.dumps({"prereq": prereq, "rel": rel}, ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA / "anchors.json").write_text(json.dumps(anchors, ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA / "stats.json").write_text(json.dumps(g["stats"], ensure_ascii=False, indent=1), encoding="utf-8")
    (DATA / "graph.json").write_text(json.dumps(graph, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    write_viewer(graph)
    write_overview(g)
    return graph


def strength_of(g, a, b):
    for p in g["by_id"][a]["prereq"]:
        if p["id"] == b:
            return p["strength"]
    return "hard"


def reason_of(g, a, b):
    for p in g["by_id"][a]["prereq"]:
        if p["id"] == b and p.get("reason"):
            return p["reason"]
    return ""


def write_viewer(graph):
    tpl_path = ROOT / "tools" / "viewer_template.html"
    if not tpl_path.exists():
        return
    payload = json.dumps(graph, ensure_ascii=False, separators=(",", ":"))
    html = tpl_path.read_text(encoding="utf-8").replace("/*__GRAPH__*/", payload)
    WEB.mkdir(exist_ok=True)
    (WEB / "graph.html").write_text(html, encoding="utf-8")


def write_overview(g):
    s = g["stats"]
    by_id = g["by_id"]
    lines = []
    A = lines.append
    A("# 知识网络总览（自动生成）")
    A("")
    A(f"> 由 `tools/knet.py build` 于 {datetime.now().strftime('%Y-%m-%d %H:%M')} 生成，勿手改。")
    A("")
    A("## 一、规模")
    A("")
    A("| 指标 | 值 |")
    A("|---|---:|")
    A(f"| 节点 | {s['nodes']} |")
    A(f"| 先修边（DAG） | {s['prereq_edges']}（hard {s['hard']} / soft {s['soft']}） |")
    A(f"| 关联边（网络） | {s['rel_edges']} |")
    A(f"| 执行锚点 | {s['anchors']} |")
    A(f"| 锚点可达节点 | {s['anchored_nodes']}（{s['anchored_share']:.0%}） |")
    A(f"| 连通分量 | {s['components']}（最大 {s['largest_component']}） |")
    A(f"| 最长学习链 | {s['longest_chain']} 层 |")
    A(f"| 平均先修数 | {s['avg_prereq']} |")
    A("")
    A("## 二、按层")
    A("")
    A("| 层 | 含义 | 节点 |")
    A("|---|---|---:|")
    for l in (1, 2, 3, 4):
        A(f"| L{l} | {LAYERS[l]} | {s['by_layer'].get(l, 0)} |")
    A("")
    A("## 三、按域")
    A("")
    A("| 域 | 名称 | 节点 | 占比 |")
    A("|---|---|---:|---:|")
    for d, c in sorted(s["by_domain"].items(), key=lambda x: -x[1]):
        A(f"| `{d}` | {DOMAINS[d]} | {c} | {c / max(1, s['nodes']):.0%} |")
    A("")
    A("## 四、锚点覆盖")
    A("")
    for a in g["anchors"]:
        A(f"### {a['id']} {a['name']}")
        A("")
        A(f"- 用户故事：{a.get('story', '')}")
        A(f"- 完成判据：{a.get('done', '')}")
        if a.get("non_goals"):
            A(f"- 不做：{'；'.join(a['non_goals'])}")
        A("")
        A("| 阶段 | 内容 | 节点数 | 主要节点 |")
        A("|---|---|---:|---|")
        for st in a["steps"]:
            ns = st.get("nodes", [])
            show = "、".join(f"`{x}`" for x in ns[:5]) + ("…" if len(ns) > 5 else "")
            A(f"| {st['code']} | {st['label']} | {len(ns)} | {show} |")
        A("")
    A("## 五、枢纽节点 Top 20")
    A("")
    A("| 节点 | 名称 | 层 | 被依赖 | 关联 | hub |")
    A("|---|---|---|---:|---:|---:|")
    for n in sorted(g["nodes"], key=lambda x: -x["hub"])[:20]:
        A(f"| `{n['id']}` | {n['name']} | L{n['layer']} | {n['deg_in']} | {n['rel_deg']} | {n['hub']} |")
    A("")
    A("## 六、最长学习链")
    A("")
    A("从理论到交付的最长依赖链（用来检查反推链是否断）：")
    A("")
    chain = g["longest"]
    A(" → ".join(f"`{c}`" for c in chain))
    A("")
    A("| # | 节点 | 层 | 名称 |")
    A("|---|---|---|---|")
    for i, c in enumerate(chain, 1):
        n = by_id[c]
        A(f"| {i} | `{c}` | L{n['layer']} | {n['name']} |")
    A("")
    A("## 七、时效分布")
    A("")
    A("| 时效 | 含义 | 节点 |")
    A("|---|---|---:|")
    meaning = {"stable": "5 年以上不过时", "slow": "2–5 年", "fast": "2 年内会变"}
    for v in ("stable", "slow", "fast"):
        A(f"| {v} | {meaning[v]} | {s['by_vol'].get(v, 0)} |")
    A("")
    fast = [n for n in g["nodes"] if n["vol"] == "fast"]
    if fast:
        A("快变节点（每年应复审一次）：")
        A("")
        A("、".join(f"`{n['id']}`" for n in sorted(fast, key=lambda x: x["id"])))
        A("")
    A("## 八、连通性与孤岛")
    A("")
    A(f"共 {s['components']} 个连通分量。")
    A("")
    for i, comp in enumerate(g["components"][:5]):
        if len(comp) == 1:
            continue
        A(f"- 分量 {i + 1}：{len(comp)} 个节点，入口 `{comp[0]}`")
    singles = [c[0] for c in g["components"] if len(c) == 1]
    if singles:
        A(f"- 孤立节点：{'、'.join(f'`{x}`' for x in singles)}")
    A("")
    A("## 九、待补")
    A("")
    gaps = [(f"{a['id']}:{st['code']}", st["label"]) for a in g["anchors"] for st in a["steps"] if not st.get("nodes")]
    if gaps:
        A("未覆盖的锚点阶段：")
        A("")
        for k, v in gaps:
            A(f"- `{k}` {v}")
        A("")
    else:
        A("所有锚点阶段都有节点覆盖。")
    A("")
    off = s["offchain"]
    if off:
        A(f"未挂锚点的节点（{len(off)} 个，多为纯理论或待归类）：")
        A("")
        A("、".join(f"`{x}`" for x in off[:60]) + ("…" if len(off) > 60 else ""))
        A("")
    A("## 十、根节点")
    A("")
    for r in s["roots"]:
        n = by_id[r]
        A(f"- `{r}` {n['name']}：{n.get('root', '')}")
    A("")
    (DOCS / "04-知识网络总览.md").write_text("\n".join(lines), encoding="utf-8")


# --------------------------------------------------------------------------- cli

def report(g):
    issues = g["issues"]
    errors = [i for i in issues if i.level == "error"]
    warns = [i for i in issues if i.level == "warn"]
    seen = set()
    for i in issues:
        if i.code in ("E17", "E18") and i.level == "warn":
            pass
    for i in errors[:80]:
        print(i)
    if len(errors) > 80:
        print(f"... 另有 {len(errors) - 80} 条错误")
    count = Counter(i.code for i in warns)
    if warns:
        print(f"[warn] 共 {len(warns)} 条：" + ", ".join(f"{k}×{v}" for k, v in count.most_common()))
        for i in warns[:15]:
            print("  " + str(i))
    s = g["stats"]
    print()
    print(f"节点 {s['nodes']}  先修边 {s['prereq_edges']}  关联边 {s['rel_edges']}  锚点 {s['anchors']}")
    print(f"层分布 {s['by_layer']}")
    print(f"锚点可达 {s['anchored_nodes']}/{s['nodes']} ({s['anchored_share']:.0%})  连通分量 {s['components']}  最长链 {s['longest_chain']}")
    print("VALIDATION " + ("PASSED" if not errors else f"FAILED ({len(errors)} errors)"))
    return not errors


def check_compiled(g) -> list[str]:
    """校验 data/*.json 与 web/graph.html 是否与当前 src/ 同步。"""
    mismatches = []
    expected_nodes = sorted((clean(n) for n in g["nodes"]), key=lambda x: x["id"])
    expected_prereq = []
    for (a, b) in sorted(g["prereq"]):
        e = {"topicId": a, "prerequisiteId": b, "strength": strength_of(g, a, b)}
        why = reason_of(g, a, b)
        if why:
            e["reason"] = why
        expected_prereq.append(e)
    expected_rel = [
        {"from": a, "to": b, "type": t, "symmetric": t in SYMMETRIC}
        for (a, b, t) in sorted(g["rel_pairs"])
    ]
    expected_anchors = [{k: v for k, v in a.items() if not k.startswith("_")} for a in g["anchors"]]
    expected_stats = json.loads(json.dumps(g["stats"], ensure_ascii=False))

    def load_json(path: Path):
        if not path.exists():
            mismatches.append(f"缺少产物文件：{path.relative_to(ROOT)}")
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    nodes_j = load_json(DATA / "nodes.json")
    edges_j = load_json(DATA / "edges.json")
    anchors_j = load_json(DATA / "anchors.json")
    stats_j = load_json(DATA / "stats.json")
    graph_j = load_json(DATA / "graph.json")

    if nodes_j is not None and nodes_j != expected_nodes:
        mismatches.append("data/nodes.json 与 src/ 不同步，请运行 python tools/knet.py build")
    if edges_j is not None and (edges_j.get("prereq") != expected_prereq or edges_j.get("rel") != expected_rel):
        mismatches.append("data/edges.json 与 src/ 不同步，请运行 python tools/knet.py build")
    if anchors_j is not None and anchors_j != expected_anchors:
        mismatches.append("data/anchors.json 与 src/ 不同步，请运行 python tools/knet.py build")
    if stats_j is not None and stats_j != expected_stats:
        mismatches.append("data/stats.json 与 src/ 不同步，请运行 python tools/knet.py build")
    if graph_j is not None:
        if (graph_j.get("nodes") != expected_nodes
                or graph_j.get("prereq") != expected_prereq
                or graph_j.get("rel") != expected_rel
                or graph_j.get("anchors") != expected_anchors
                or graph_j.get("stats") != expected_stats):
            mismatches.append("data/graph.json 与 src/ 不同步，请运行 python tools/knet.py build")
        tpl_path = ROOT / "tools" / "viewer_template.html"
        html_path = WEB / "graph.html"
        if tpl_path.exists() and html_path.exists():
            payload = json.dumps(graph_j, ensure_ascii=False, separators=(",", ":"))
            expected_html = tpl_path.read_text(encoding="utf-8").replace("/*__GRAPH__*/", payload)
            if html_path.read_text(encoding="utf-8") != expected_html:
                mismatches.append("web/graph.html 与模板或 data/graph.json 不同步，请运行 python tools/knet.py build")
    return mismatches


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "build"
    g = build_graph()
    derive(g)
    ok = report(g)
    if cmd == "validate":
        return 0 if ok else 1
    if cmd == "check":
        if not ok:
            return 1
        mismatches = check_compiled(g)
        if mismatches:
            for m in mismatches:
                print(f"[ERROR] SYNC {m}")
            print("CHECK FAILED (compiled artifacts out of sync)")
            return 1
        print("CHECK PASSED (src and compiled artifacts in sync)")
        return 0
    if cmd in ("build", "stats"):
        if cmd == "build":
            if not ok:
                print("存在错误，未写出产物。修完再跑。")
                return 1
            emit(g)
            print("已写出 data/*.json, web/graph.html, docs/04-知识网络总览.md")
        return 0 if ok else 1
    print("用法: python tools/knet.py [build|validate|check|stats]")
    return 2


if __name__ == "__main__":
    sys.exit(main())



