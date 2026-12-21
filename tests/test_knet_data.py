# -*- coding: utf-8 -*-
"""知识图谱数据完整性、Schema 合规性与编译器校验自动化测试。

运行：
    python -m unittest tests/test_knet_data.py -v
"""
from __future__ import annotations

import json
import re
import shutil
import sys
import tempfile
import unittest
from collections import Counter, defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TOOLS = ROOT / "tools"
if str(TOOLS) not in sys.path:
    sys.path.insert(0, str(TOOLS))

import knet  # noqa: E402


class KnetDataIntegrityTest(unittest.TestCase):
    """全量校验 src/ 源文件、data/*.json 产物、schema 约束与 web/graph.html 同步性。"""

    @classmethod
    def setUpClass(cls):
        cls.graph = knet.build_graph()
        knet.derive(cls.graph)
        cls.schema = json.loads((ROOT / "schema" / "knet.schema.json").read_text(encoding="utf-8"))
        cls.compiled_graph = json.loads((ROOT / "data" / "graph.json").read_text(encoding="utf-8"))

    def test_01_src_validation_zero_errors_and_zero_warnings(self):
        errors = [str(i) for i in self.graph["issues"] if i.level == "error"]
        warns = [str(i) for i in self.graph["issues"] if i.level == "warn"]
        self.assertEqual(errors, [], f"源文件校验存在错误：\n" + "\n".join(errors))
        self.assertEqual(warns, [], f"源文件校验存在警告：\n" + "\n".join(warns))

    def test_02_compiled_artifacts_in_sync_with_src(self):
        mismatches = knet.check_compiled(self.graph)
        self.assertEqual(mismatches, [], f"编译产物与源文件不同步：\n" + "\n".join(mismatches))

    def test_03_graph_structure_dag_monotonic_and_connected(self):
        nodes = self.compiled_graph["nodes"]
        by_id = {n["id"]: n for n in nodes}
        self.assertEqual(len(nodes), len(by_id), "存在重复节点 ID")
        self.assertGreaterEqual(len(nodes), 316)

        # 唯一名称与别名无跨节点冲突
        term_owner: dict[str, str] = {}
        for n in nodes:
            for term in [n["name"], *(n.get("aliases") or [])]:
                key = term.strip().lower()
                self.assertNotIn(
                    key,
                    term_owner,
                    f"名称/别名冲突：{term!r} 同时属于 {term_owner.get(key)} 与 {n['id']}",
                )
                term_owner[key] = n["id"]

        # 先修边：端点存在、无自环、无重复、层级单调、DAG 无环
        seen_prereq = set()
        adj = defaultdict(list)
        for e in self.compiled_graph["prereq"]:
            topic, pre = e["topicId"], e["prerequisiteId"]
            self.assertIn(topic, by_id, f"先修边断链 topicId={topic}")
            self.assertIn(pre, by_id, f"先修边断链 prerequisiteId={pre}")
            self.assertNotEqual(topic, pre, f"先修边自环：{topic}")
            self.assertNotIn((topic, pre), seen_prereq, f"重复先修边：{topic} -> {pre}")
            seen_prereq.add((topic, pre))
            self.assertGreaterEqual(
                by_id[pre]["layer"],
                by_id[topic]["layer"],
                f"层级倒挂：{topic}(L{by_id[topic]['layer']}) -> {pre}(L{by_id[pre]['layer']})",
            )
            adj[topic].append(pre)

        # 三色 DFS 判环
        color: dict[str, int] = {}

        def has_cycle(u: str) -> bool:
            color[u] = 1
            for v in adj.get(u, ()):
                if color.get(v) == 1:
                    return True
                if color.get(v, 0) == 0 and has_cycle(v):
                    return True
            color[u] = 2
            return False

        for nid in by_id:
            if color.get(nid, 0) == 0:
                self.assertFalse(has_cycle(nid), f"先修图存在环路（入口 {nid}）")

        # 关联边：端点存在、无自环、无对称重复、与 node.rel 总数一致
        seen_rel = set()
        for e in self.compiled_graph["rel"]:
            a, b, t = e["from"], e["to"], e["type"]
            self.assertIn(a, by_id, f"关联边断链 from={a}")
            self.assertIn(b, by_id, f"关联边断链 to={b}")
            self.assertNotEqual(a, b, f"关联边自环：{a}")
            self.assertIn(t, knet.REL_TYPES)
            key = (min(a, b), max(a, b), t) if t in knet.SYMMETRIC else (a, b, t)
            self.assertNotIn(key, seen_rel, f"重复关联边：{e}")
            seen_rel.add(key)

        node_rel_total = sum(len(n.get("rel") or []) for n in nodes)
        self.assertEqual(
            node_rel_total,
            len(self.compiled_graph["rel"]),
            "节点内 rel 条数与顶层 rel 边数不一致（可能存在未清理的重复关联边）",
        )

        # 整图单连通分量
        self.assertEqual(self.compiled_graph["stats"]["components"], 1)

    def test_04_schema_contract_and_sources_format(self):
        node_def = self.schema["$defs"]["node"]
        allowed_node_keys = set(node_def["properties"].keys())
        required_node_keys = set(node_def["required"])
        id_re = re.compile(node_def["properties"]["id"]["pattern"])
        anchor_ref_re = re.compile(node_def["properties"]["anchors"]["items"]["pattern"])
        url_re = re.compile(r"^https?://[^\s]+$")

        anchor_steps = set()
        anchor_def = self.schema["$defs"]["anchor"]
        allowed_anchor_keys = set(anchor_def["properties"].keys())
        allowed_step_keys = set(anchor_def["properties"]["steps"]["items"]["properties"].keys())
        for a in self.compiled_graph["anchors"]:
            self.assertTrue(set(a.keys()).issubset(allowed_anchor_keys), f"锚点多余字段：{a['id']}")
            self.assertGreaterEqual(len(a["steps"]), 3)
            for st in a["steps"]:
                self.assertTrue(set(st.keys()).issubset(allowed_step_keys))
                self.assertTrue(st.get("nodes"), f"锚点阶段无节点：{a['id']}:{st['code']}")
                anchor_steps.add(f"{a['id']}:{st['code']}")

        for n in self.compiled_graph["nodes"]:
            keys = set(n.keys())
            self.assertTrue(required_node_keys.issubset(keys), f"节点缺必填字段：{n['id']}")
            self.assertTrue(keys.issubset(allowed_node_keys), f"节点存在 schema 外字段：{n['id']} {keys - allowed_node_keys}")
            self.assertRegex(n["id"], id_re)
            self.assertGreaterEqual(len(n["name"]), 2)
            self.assertGreaterEqual(len(n["summary"]), 8)
            self.assertGreaterEqual(len(n["why"]), 8)
            self.assertIn(n["domain"], knet.DOMAINS)
            self.assertIn(n["kind"], knet.KINDS)
            self.assertIn(n["vol"], knet.VOLS)
            self.assertTrue(1 <= n["depth"] <= 5, f"depth 越界：{n['id']}")
            self.assertTrue(1 <= n["level"] <= 5, f"level 越界：{n['id']}")
            self.assertGreaterEqual(len(n["cando"]), 1)
            for c in n["cando"]:
                self.assertGreaterEqual(len(c), 4, f"cando 过短：{n['id']} -> {c!r}")
            for ref in n.get("anchors") or []:
                self.assertRegex(ref, anchor_ref_re)
                self.assertIn(ref, anchor_steps, f"锚点引用不存在：{n['id']} -> {ref}")
            for src in n.get("sources") or []:
                self.assertGreaterEqual(len(src.get("title", "")), 2)
                self.assertIn(src.get("confidence"), ("exact", "inferred"))
                if src.get("url"):
                    self.assertRegex(src["url"], url_re, f"非法来源 URL：{n['id']} -> {src['url']!r}")
            for st in n.get("stack") or []:
                self.assertTrue(st.get("stack") and st.get("landing"), f"stack 不完整：{n['id']} -> {st}")

    def test_05_ai_agent_domain_completeness_sources_and_cross_links(self):
        nodes = self.compiled_graph["nodes"]
        by_id = {n["id"]: n for n in nodes}
        self.assertIn("ai-agent", knet.DOMAINS)
        self.assertIn("ai-agent", knet.DOMAIN_COLOR)

        ai_agent_nodes = [n for n in nodes if n["domain"] == "ai-agent"]
        self.assertGreaterEqual(len(ai_agent_nodes), 32, "ai-agent 域应至少包含 32 个节点")
        layers = {n["layer"] for n in ai_agent_nodes}
        self.assertEqual(layers, {1, 2, 3, 4}, f"ai-agent 域应完整覆盖 L1~L4，实际：{sorted(layers)}")

        url_re = re.compile(r"^https://[^\s]+$")
        for n in ai_agent_nodes:
            cando = n.get("cando") or []
            self.assertGreaterEqual(len(cando), 4, f"{n['id']} 实操检验点不足 4 条")
            self.assertEqual(len(cando), len(set(cando)), f"{n['id']} 存在重复 cando")
            sources = n.get("sources") or []
            self.assertTrue(sources, f"{n['id']} 缺少权威出处 sources")
            self.assertTrue(
                any(s.get("confidence") == "exact" and url_re.match(s.get("url", "")) for s in sources),
                f"{n['id']} 缺少 https:// exact 权威出处：{sources}",
            )

        # 验证 A4 锚点存在且所有阶段覆盖率 100%
        anchors = {a["id"]: a for a in self.compiled_graph["anchors"]}
        self.assertIn("A4", anchors, "缺少 AI Agent 执行锚点 A4")
        self.assertGreaterEqual(len(anchors["A4"]["steps"]), 6)
        for st in anchors["A4"]["steps"]:
            self.assertTrue(st.get("nodes"), f"A4:{st['code']} 阶段未挂载节点")

        # 验证跨领域先修与关联打通（backend / frontend / cs / data / ops / security）
        ai_ids = {n["id"] for n in ai_agent_nodes}
        prereq_target_domains = {
            by_id[e["prerequisiteId"]]["domain"]
            for e in self.compiled_graph["prereq"]
            if e["topicId"] in ai_ids and by_id[e["prerequisiteId"]]["domain"] != "ai-agent"
        }
        for required_dom in ("backend", "frontend", "cs", "data", "ops", "security"):
            self.assertIn(
                required_dom,
                prereq_target_domains,
                f"ai-agent 域先修边未打通 {required_dom} 域，实际外部域：{sorted(prereq_target_domains)}",
            )

        rel_external_domains = set()
        for e in self.compiled_graph["rel"]:
            a, b = e["from"], e["to"]
            if a in ai_ids and b not in ai_ids:
                rel_external_domains.add(by_id[b]["domain"])
            elif b in ai_ids and a not in ai_ids:
                rel_external_domains.add(by_id[a]["domain"])
        self.assertGreaterEqual(len(rel_external_domains), 6, f"ai-agent 跨域关联域数量过少：{sorted(rel_external_domains)}")

    def test_06_bilingual_readme_links_license_and_consistency(self):
        stats = self.compiled_graph["stats"]
        readme_zh = ROOT / "README.md"
        readme_en = ROOT / "README.en.md"
        self.assertTrue(readme_zh.is_file(), "缺少中文 README.md")
        self.assertTrue(readme_en.is_file(), "缺少英文 README.en.md")

        link_re = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
        conflict_markers = ("<<<<<<<", "=======", ">>>>>>>")

        texts = {
            "README.md": readme_zh.read_text(encoding="utf-8"),
            "README.en.md": readme_en.read_text(encoding="utf-8"),
        }
        for name, text in texts.items():
            for marker in conflict_markers:
                self.assertNotIn(marker, text, f"{name} 包含未解决的 git 冲突标记 {marker}")
            self.assertIn("MITNC-1.0", text, f"{name} 缺少 MITNC-1.0 协议声明")
            self.assertIn("LICENSE", text, f"{name} 缺少 LICENSE 链接")
            self.assertIn("cn-math-taxonomy", text, f"{name} 缺少上游骨架致谢")
            self.assertIn("ai-agent", text, f"{name} 缺少 ai-agent 域说明")
            for num in (
                str(stats["nodes"]),
                str(stats["prereq_edges"]),
                str(stats["rel_edges"]),
                str(stats["anchors"]),
                str(len(stats["by_domain"])),
            ):
                self.assertIn(num, text, f"{name} 缺少最新统计数字 {num}")

            for raw_target in link_re.findall(text):
                target = raw_target.strip().split()[0].strip("<>")
                if not target or target.startswith(("http://", "https://", "mailto:", "#")):
                    continue
                rel_path = target.split("#", 1)[0].split("?", 1)[0]
                if not rel_path:
                    continue
                resolved = (ROOT / rel_path).resolve()
                self.assertTrue(
                    resolved.exists(),
                    f"{name} 中的本地相对链接目标不存在：{raw_target!r} -> {resolved}",
                )

        # 双语 README 顶部互链校验
        self.assertIn("README.en.md", texts["README.md"], "README.md 应链接到 README.en.md")
        self.assertIn("README.md", texts["README.en.md"], "README.en.md 应链接到 README.md")


class KnetValidatorNegativeTest(unittest.TestCase):
    """负向合成用例：确保 knet.py 校验器能秒级拦住各类坏数据。"""

    def _run_synthetic(self, nodes_text: str, edges_text: str = "", anchors_text: str = "") -> set[str]:
        tmp = Path(tempfile.mkdtemp(prefix="knet-val-"))
        try:
            (tmp / "nodes").mkdir()
            (tmp / "edges").mkdir()
            (tmp / "anchors").mkdir()
            (tmp / "nodes" / "sample.knet").write_text(nodes_text, encoding="utf-8")
            if edges_text:
                (tmp / "edges" / "rel.knet").write_text(edges_text, encoding="utf-8")
            (tmp / "anchors" / "a1.knet").write_text(
                anchors_text or (
                    "### A1 | 测试锚点\n"
                    "story=做一个测试交付物用于校验。\n"
                    "done=交付物可通过全部验收。\n"
                    "steps=S0|准备; S1|实现; S2|验收\n"
                ),
                encoding="utf-8",
            )
            g = knet.build_graph(tmp)
            return {iss.code for iss in g["issues"] if iss.level == "error"}
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_detects_broken_link_cycle_layer_inversion_and_bad_fields(self):
        bad_nodes = """
### cs.root | 基础概念
kind=foundation layer=4 domain=cs depth=6 level=0 vol=stable
summary=这是一个用于测试校验器的基础理论节点摘要。
why=这是用来支撑上层能力的底层理论基础说明。
cando=短; 说明基础理论的边界条件
root=最底层理论节点
source=合法标题|javascript:alert(1)|exact
stack=Python:

### be.alpha | 节点甲
kind=capability layer=2 domain=backend depth=2 level=2 vol=stable
summary=这是一个用于测试环路与重复字段的节点摘要。
summary=重复的 summary 字段会覆盖前值
why=用于验证环路检测和重复字段拦截功能是否生效。
cando=完成节点甲的演示验收; 完成节点甲的演示验收
prereq=be.beta(hard); ghost.missing(hard)
rel=alternative->be.beta
anchor=A1:S0

### be.beta | 节点乙
kind=capability layer=2 domain=backend depth=2 level=2 vol=stable
summary=这是一个与节点甲互相依赖形成环路的测试节点。
why=用于验证三色 DFS 环路检测和对称边去重拦截。
cando=完成节点乙的演示验收
prereq=be.alpha(hard)
anchor=A1:S1

### cs.invert | 层级倒挂机制
kind=foundation layer=3 domain=cs depth=3 level=3 vol=stable
summary=这是一个故意依赖 L2 节点的 L3 机制测试节点。
why=用于验证层级单调性校验能否发现倒挂依赖边。
cando=画出层级单调性的反例图
prereq=be.alpha(hard)
source=有效来源|https://example.com/spec|exact
"""
        bad_edges = "be.beta | alternative | be.alpha\n"
        codes = self._run_synthetic(bad_nodes, bad_edges)
        for expected in ("P11", "E03", "E06", "E09", "E10", "E15", "E20", "E21", "E22", "E23"):
            self.assertIn(expected, codes, f"校验器未检出错误码 {expected}，实际检出：{sorted(codes)}")


if __name__ == "__main__":
    unittest.main()
