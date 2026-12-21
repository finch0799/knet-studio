# -*- coding: utf-8 -*-
"""knet-agent 自动化回归测试。

运行：
    python -m unittest discover -s tests -v

覆盖：
1. /api/health、/api/config 保存与脱敏、/api/graph；
2. Demo 模式新建目标 SSE（stage/done）、基座复用、新节点入库、目标图返回；
3. why / how / alt_fail / custom 四种扩散 + 自环/环路/层级/ID 规范化/基座去重；
4. 单节点 chat SSE + 历史持久化 + 一键摘录 + progress + study-guide 缓存 + note + 导出；
5. OpenAI / Anthropic SSE 解析与 Markdown 围栏 JSON 容错解析。
"""
from __future__ import annotations

import io
import json
import re
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from server import agent_provider as ap  # noqa: E402
from server import app as app_module  # noqa: E402
from server.agent_provider import (  # noqa: E402
    ConfigStore,
    DemoProvider,
    HttpLLMProvider,
    ProviderError,
    extract_json,
    iter_sse_events,
    parse_anthropic_sse,
    parse_anthropic_sse_events,
    parse_openai_sse,
    parse_openai_sse_events,
)
from server.app import create_server  # noqa: E402
from server.db import Database  # noqa: E402
from server.graph_engine import GraphEngine, ID_RE, normalize_id  # noqa: E402

ID_PATTERN = re.compile(r"^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$")

TEST_KEY = "sk-" + "test" + "-abcdef" + "1234"
TEST_MASK = TEST_KEY[:3] + "*" * 4 + TEST_KEY[-4:]


def assert_dag(testcase: unittest.TestCase, graph: dict) -> None:
    nodes = {node["id"] for node in graph["nodes"]}
    adjacency = defaultdict(list)
    for edge in graph["prereq"]:
        topic = edge["topicId"]
        prereq = edge["prerequisiteId"]
        testcase.assertIn(topic, nodes, f"先修边 topic 不存在：{topic}")
        testcase.assertIn(prereq, nodes, f"先修边 prereq 不存在：{prereq}")
        testcase.assertNotEqual(topic, prereq, "先修图出现自环")
        adjacency[topic].append(prereq)
    colors: dict[str, int] = {}

    def visit(node: str) -> bool:
        colors[node] = 1
        for child in adjacency.get(node, ()):
            if colors.get(child) == 1:
                return True
            if colors.get(child, 0) == 0 and visit(child):
                return True
        colors[node] = 2
        return False

    for node in list(nodes):
        if colors.get(node, 0) == 0:
            testcase.assertFalse(visit(node), "先修图存在环路")


class ServerLifecycleTest(unittest.TestCase):
    """启动真实 ThreadingHTTPServer，用临时 DB / Config 做集成测试。"""

    @classmethod
    def setUpClass(cls):
        cls.tempdir = Path(tempfile.mkdtemp(prefix="knet-agent-test-"))
        cls.server = create_server(
            "127.0.0.1",
            0,
            db_path=cls.tempdir / "test.db",
            config_path=cls.tempdir / "config.json",
            root=ROOT,
        )
        cls.port = cls.server.server_address[1]
        cls.base_url = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=5)
        shutil.rmtree(cls.tempdir, ignore_errors=True)

    # ------------------------------------------------------------------ HTTP
    def http(self, method: str, path: str, body: dict | None = None, headers: dict | None = None):
        data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        request_headers = dict(headers or {})
        if data is not None and not any(key.lower() == "content-type" for key in request_headers):
            request_headers["Content-Type"] = "application/json"
        request = urllib.request.Request(self.base_url + path, data=data, headers=request_headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
                content_type = response.headers.get("Content-Type", "")
                if "application/json" in content_type:
                    return response.status, response.headers, json.loads(raw.decode("utf-8"))
                return response.status, response.headers, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read()
            try:
                payload = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                payload = {"raw": raw.decode("utf-8", errors="replace")}
            return exc.code, exc.headers, payload

    def sse(self, path: str, body: dict):
        request = urllib.request.Request(
            self.base_url + path,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
            method="POST",
        )
        events = []
        event = "message"
        data_lines: list[str] = []
        with urllib.request.urlopen(request, timeout=60) as response:
            self.assertIn("text/event-stream", response.headers.get("Content-Type", ""))
            for raw in response:
                line = raw.decode("utf-8").rstrip("\r\n")
                if line == "":
                    if data_lines:
                        events.append((event, json.loads("\n".join(data_lines))))
                    event = "message"
                    data_lines = []
                elif line.startswith("event:"):
                    event = line[len("event:"):].strip()
                elif line.startswith("data:"):
                    data_lines.append(line[len("data:"):].lstrip())
        if data_lines:
            events.append((event, json.loads("\n".join(data_lines))))
        return events

    def done_of(self, events):
        done = [data for name, data in events if name == "done"]
        self.assertTrue(done, f"没有收到 done 事件：{[name for name, _ in events]}")
        return done[-1]

    def create_goal(self, title="上线一个带 RAG 的客服助手", depth="standard"):
        events = self.sse("/api/goals/generate", {
            "title": title,
            "prompt": "用公司文档做知识库，回答必须引用来源，2 周内上线，日活 500 以内。",
            "user_background": "会 Python，没做过 RAG。",
            "depth": depth,
            "reuse_base": True,
        })
        done = self.done_of(events)
        self.assertTrue(done["added_nodes"], "Demo 模式应生成新节点")
        return done

    # ------------------------------------------------------------------ 01
    def test_01_health_config_and_graph(self):
        stats_file = json.loads((ROOT / "data" / "stats.json").read_text(encoding="utf-8"))
        status, _, health = self.http("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertTrue(health["ok"])
        self.assertEqual(health["base_nodes"], stats_file["nodes"])
        self.assertGreaterEqual(health["base_nodes"], 316)
        self.assertEqual(health["provider"], "demo")
        self.assertIn("model", health)

        status, _, config = self.http("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertIs(False, config["has_api_key"])
        self.assertEqual(config["provider"], "demo")

        status, _, saved = self.http("PUT", "/api/config", {
            "provider": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "api_key": "sk-test-abcdef1234",
            "model": "deepseek-chat",
            "temperature": 0.3,
        })
        self.assertEqual(status, 200)
        self.assertTrue(saved["has_api_key"])
        self.assertEqual(saved["api_key"], "sk-****1234")
        self.assertNotIn("sk-test-abcdef1234", json.dumps(saved, ensure_ascii=False))

        _, _, config2 = self.http("GET", "/api/config")
        self.assertEqual(config2["api_key"], "sk-****1234")
        self.assertTrue(config2["has_api_key"])
        self.assertEqual(config2["model"], "deepseek-chat")

        # 留空 / 脱敏占位不覆盖原 Key
        _, _, kept = self.http("PUT", "/api/config", {"provider": "openai", "api_key": "sk-****1234"})
        self.assertTrue(kept["has_api_key"])

        # 恢复 Demo，避免后续测试走真实网络
        self.http("PUT", "/api/config", {"provider": "demo", "base_url": "", "model": "", "api_key": ""})
        status, _, tested = self.http("POST", "/api/config/test", {"provider": "demo"})
        self.assertEqual(status, 200)
        self.assertTrue(tested["ok"])
        self.assertEqual(tested["provider"], "demo")

        status, _, graph = self.http("GET", "/api/graph")
        self.assertEqual(status, 200)
        self.assertEqual(len(graph["nodes"]), stats_file["nodes"])
        self.assertEqual(len(graph["prereq"]), stats_file["prereq_edges"])
        self.assertEqual(len(graph["rel"]), stats_file["rel_edges"])
        self.assertEqual(len(graph["anchors"]), stats_file["anchors"])
        self.assertTrue(all(node["_origin"] == "base" for node in graph["nodes"]))
        assert_dag(self, graph)

        status, _, index = self.http("GET", "/")
        self.assertEqual(status, 200)
        self.assertIn(b"knet", index)
        status, _, js = self.http("GET", "/main.js")
        self.assertEqual(status, 200)
        self.assertIn(b"import", js)

    # ------------------------------------------------------------------ 02
    def test_02_goal_generate_and_graph(self):
        events = self.sse("/api/goals/generate", {
            "title": "上线一个带 RAG 的客服助手",
            "prompt": "用公司文档做知识库，回答必须引用来源，2 周内上线，日活 500 以内。",
            "user_background": "会 Python，没做过 RAG。",
            "depth": "standard",
        })
        names = [name for name, _ in events]
        self.assertIn("stage", names)
        self.assertIn("done", names)
        done = self.done_of(events)
        self.assertGreaterEqual(names.count("stage"), 3, "应至少有解析/匹配/校验等阶段事件")

        goal_id = done["goal_id"]
        self.assertRegex(goal_id, r"^G\d+$")
        self.assertTrue(done["reused_ids"], "Demo 模式应复用基座节点")
        self.assertTrue(done["added_nodes"], "应生成新节点")
        self.assertIsInstance(done["validation_warnings"], list)
        self.assertTrue(done["graph"]["goal"]["steps"])
        self.assertGreaterEqual(len(done["graph"]["nodes"]), 316)

        for node in done["added_nodes"]:
            self.assertRegex(node["id"], ID_PATTERN)
            self.assertIn(node["domain"], {
                "product", "design", "frontend", "backend", "data", "ai-app", "ai-core", "ai-agent",
                "arch", "ops", "security", "cs", "math", "craft",
            })
            self.assertIn(node["layer"], (1, 2, 3, 4))
            self.assertGreaterEqual(len(node["summary"]), 8)
            self.assertGreaterEqual(len(node["why"]), 8)
            self.assertGreaterEqual(len(node["cando"]), 1)

        _, _, goals = self.http("GET", "/api/goals")
        self.assertIn(goal_id, [goal["id"] for goal in goals["goals"]])
        listed = next(goal for goal in goals["goals"] if goal["id"] == goal_id)
        self.assertGreaterEqual(listed["stats"]["node_count"], len(done["added_nodes"]))
        self.assertEqual(listed["stats"]["agent_node_count"], len(done["added_nodes"]))

        status, _, goal_graph = self.http("GET", f"/api/goals/{goal_id}/graph")
        self.assertEqual(status, 200)
        self.assertEqual(goal_graph["goal"]["id"], goal_id)
        self.assertTrue(goal_graph["anchors"][0]["id"] == goal_id)
        self.assertEqual(len(goal_graph["anchors"]), 5)
        node_ids = {node["id"] for node in goal_graph["nodes"]}
        for node in done["added_nodes"]:
            self.assertIn(node["id"], node_ids)
            stored = next(item for item in goal_graph["nodes"] if item["id"] == node["id"])
            self.assertEqual(stored["_origin"], "agent")
            self.assertTrue(stored["_in_goal"])
        for reused in done["reused_ids"]:
            self.assertIn(reused, node_ids)
        assert_dag(self, goal_graph)

    # ------------------------------------------------------------------ 03
    def test_03_expand_all_operators(self):
        done = self.create_goal("把单体订单服务拆成可灰度发布的微服务")
        goal_id = done["goal_id"]
        node_id = done["added_nodes"][0]["id"]

        for operator in ("why", "how", "alt_fail"):
            before = len(self.http("GET", f"/api/goals/{goal_id}/graph")[2]["nodes"])
            events = self.sse(f"/api/goals/{goal_id}/expand", {
                "node_id": node_id,
                "operator": operator,
                "count": 3,
            })
            self.assertIn("stage", [name for name, _ in events])
            result = self.done_of(events)
            self.assertEqual(result["operator"], operator)
            self.assertTrue(result["added_nodes"], f"{operator} 应新增节点")
            self.assertTrue(result["added_edges"], f"{operator} 应新增边")
            graph = result["graph"]
            self.assertGreater(len(graph["nodes"]), before)
            for node in result["added_nodes"]:
                self.assertRegex(node["id"], ID_PATTERN)
                self.assertIn(node["id"], {item["id"] for item in graph["nodes"]})
            assert_dag(self, graph)
            # 新节点应被挂到目标步骤中，便于目标树展示
            step_nodes = {nid for step in graph["goal"]["steps"] for nid in step.get("nodes", [])}
            for node in result["added_nodes"]:
                self.assertIn(node["id"], step_nodes)

        events = self.sse(f"/api/goals/{goal_id}/expand", {
            "node_id": node_id,
            "operator": "custom",
            "instruction": "结合 2 周上线约束，补强灰度发布与回滚演练",
            "count": 2,
        })
        custom_done = self.done_of(events)
        self.assertEqual(custom_done["operator"], "custom")
        self.assertTrue(custom_done["added_nodes"])
        self.assertTrue(any("上线" in node["name"] or "回滚" in node["name"] or "灰度" in node["name"]
                            for node in custom_done["added_nodes"]))
        assert_dag(self, custom_done["graph"])

        status, _, error = self.http("POST", f"/api/goals/{goal_id}/expand", {
            "node_id": node_id,
            "operator": "unknown",
        })
        self.assertEqual(status, 400)
        self.assertIn("未知操作", error["error"])

    # ------------------------------------------------------------------ 04
    def test_04_node_chat_note_progress_guide_export(self):
        done = self.create_goal("上线一个 AI 拍照识菜小程序")
        goal_id = done["goal_id"]
        node_id = done["added_nodes"][0]["id"]

        status, _, state = self.http("GET", f"/api/goals/{goal_id}/nodes/{node_id}/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["progress"]["status"], "unstarted")
        self.assertEqual(state["messages"], [])
        self.assertIn("node", state)

        events = self.sse(f"/api/goals/{goal_id}/nodes/{node_id}/chat", {
            "message": "这个节点在真实项目里到底怎么落地？",
            "quick_action": "landing",
        })
        self.assertIn("delta", [name for name, _ in events])
        chat_done = self.done_of(events)
        self.assertTrue(chat_done["user_message"]["content"].strip())
        self.assertTrue(chat_done["assistant_message"]["content"].strip())
        self.assertGreaterEqual(len(chat_done["messages"]), 2)
        streamed = "".join(data.get("text", "") for name, data in events if name == "delta")
        self.assertGreater(len(streamed), 100)

        _, _, state2 = self.http("GET", f"/api/goals/{goal_id}/nodes/{node_id}/state")
        self.assertEqual(len(state2["messages"]), 2)
        self.assertEqual(state2["messages"][0]["role"], "user")
        self.assertEqual(state2["messages"][1]["role"], "assistant")

        status, _, appended = self.http("POST", f"/api/goals/{goal_id}/nodes/{node_id}/note/append", {
            "snippet_md": "摘录：先跑通最小闭环，再谈优化。",
        })
        self.assertEqual(status, 200)
        self.assertIn("摘录：先跑通最小闭环", appended["note"]["content_md"])
        self.assertIn("Agent 摘录", appended["note"]["content_md"])

        status, _, progress = self.http("PUT", f"/api/goals/{goal_id}/nodes/{node_id}/progress", {
            "status": "learning",
            "cando_checked": ["完成一次真实链路演练"],
            "custom_cando": ["补充一条自定义验收"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(progress["progress"]["status"], "learning")
        self.assertGreaterEqual(progress["stats"]["learning_count"], 1)

        events = self.sse(f"/api/goals/{goal_id}/nodes/{node_id}/study-guide", {})
        guide_done = self.done_of(events)
        guide = guide_done["guide"]
        self.assertIn("核心心智模型", guide)
        self.assertIn("最小实战步骤", guide)
        self.assertIn("常见踩坑", guide)
        self.assertIn("自测检验题", guide)
        self.assertFalse(guide_done["cached"])

        events2 = self.sse(f"/api/goals/{goal_id}/nodes/{node_id}/study-guide", {})
        self.assertTrue(any(name == "cached" for name, _ in events2))
        cached_done = self.done_of(events2)
        self.assertTrue(cached_done["cached"])
        self.assertEqual(cached_done["guide"], guide)

        _, _, state3 = self.http("GET", f"/api/goals/{goal_id}/nodes/{node_id}/state")
        self.assertEqual(state3["progress"]["study_guide_md"], guide)

        status, _, note = self.http("PUT", f"/api/goals/{goal_id}/nodes/{node_id}/note", {
            "content_md": "# 我的笔记\n\n- 条目一\n- 条目二",
            "tags": ["RAG", "评估"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(note["note"]["tags"], ["RAG", "评估"])

        status, headers, exported = self.http("GET", f"/api/goals/{goal_id}/export/markdown")
        self.assertEqual(status, 200)
        self.assertIn("attachment", headers.get("Content-Disposition", ""))
        self.assertIn("text/markdown", headers.get("Content-Type", ""))
        markdown = exported.decode("utf-8")
        self.assertIn("我的笔记", markdown)
        self.assertIn("验收清单", markdown)
        self.assertIn("学习中", markdown)
        self.assertIn("条目一", markdown)
        self.assertIn("核心心智模型", markdown)

        status, _, cleared = self.http("DELETE", f"/api/goals/{goal_id}/nodes/{node_id}/chat")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(cleared["cleared"], 2)
        _, _, state4 = self.http("GET", f"/api/goals/{goal_id}/nodes/{node_id}/state")
        self.assertEqual(state4["messages"], [])

    # ------------------------------------------------------------------ 05
    def test_05_validation_guards_and_normalization(self):
        tempdir = Path(tempfile.mkdtemp(prefix="knet-guard-"))
        try:
            db = Database(tempdir / "guard.db")
            engine = GraphEngine(ROOT, db)
            goal = db.create_goal("验证护栏目标", "测试", "", "", "", [], [], [])
            goal_id = goal["id"]

            # ID 规范化
            self.assertEqual(normalize_id("  AI RAG Chunk_Eval!! "), "ai-rag-chunk-eval")
            self.assertEqual(normalize_id("3d.render"), "n-3d.render")
            self.assertEqual(normalize_id("ai..rag"), "ai.rag")
            self.assertEqual(normalize_id("中文名称"), "")
            normalized_node = engine.sanitize_node(
                {"id": "AI RAG Chunk_Eval", "name": "分块评估", "layer": 9, "domain": "bad",
                 "kind": "weird", "vol": "eternal", "summary": "短", "why": "短", "cando": []},
                node_id="ai.rag.chunk-eval",
                goal_title="RAG",
            )
            self.assertEqual(normalized_node["id"], "ai.rag.chunk-eval")
            self.assertIn(normalized_node["layer"], (1, 2, 3, 4))
            self.assertIn(normalized_node["domain"], ap.DOMAINS)
            self.assertIn(normalized_node["kind"], ("capability", "foundation"))
            self.assertIn(normalized_node["vol"], ("stable", "slow", "fast"))
            self.assertGreaterEqual(len(normalized_node["summary"]), 8)
            self.assertGreaterEqual(len(normalized_node["why"]), 8)
            self.assertTrue(normalized_node["cando"])

            payload = {
                "story": "测试故事",
                "done": "测试判据",
                "steps": [{"code": "S0", "label": "阶段", "goal": "产出",
                           "nodes": ["Bad ID!!", "craft.guard.b", "craft.guard.deep"]}],
                "reused_nodes": ["be.http", "p.metric"],
                "new_nodes": [
                    {
                        "id": "Bad ID!!", "name": "A 能力", "kind": "capability", "layer": 2,
                        "domain": "craft", "summary": "这是一个足够长的能力摘要。",
                        "why": "这是一个足够长的原因说明。", "cando": ["完成一个练习"],
                        "prereq": [{"id": "craft.guard.b", "strength": "hard", "reason": "依赖 B"}],
                    },
                    {
                        "id": "craft.guard.b", "name": "B 能力", "kind": "capability", "layer": 2,
                        "domain": "craft", "summary": "这是 B 能力的摘要。", "why": "这是 B 能力的原因。",
                        "cando": ["完成 B 练习"],
                        "prereq": [{"id": "Bad ID!!", "strength": "hard", "reason": "反向依赖形成环"}],
                    },
                    {
                        "id": "craft.guard.deep", "name": "深层机制", "kind": "foundation", "layer": 3,
                        "domain": "craft", "summary": "这是一个足够长的机制摘要。",
                        "why": "这是一个足够长的机制原因。", "cando": ["画出机制图"],
                        "prereq": [{"id": "p.metric", "strength": "hard", "reason": "层级倒挂"}],
                    },
                    {
                        "id": "be.http", "name": "HTTP 接口", "kind": "capability", "layer": 2,
                        "domain": "backend", "summary": "与基座同名，应复用基座节点。",
                        "why": "与基座同名，应复用基座节点。", "cando": ["复用"],
                    },
                    {
                        "id": "craft.guard.self", "name": "自环节点", "kind": "capability", "layer": 2,
                        "domain": "craft", "summary": "这是一个自环节点摘要。", "why": "这是一个自环节点原因。",
                        "cando": ["自环拦截"],
                        "prereq": [{"id": "craft.guard.self", "strength": "hard"}],
                    },
                ],
                "new_edges": [
                    {"edge_kind": "prereq", "from_id": "nope.missing", "to_id": "be.http",
                     "strength_or_type": "hard", "reason": "端点不存在"},
                    {"edge_kind": "rel", "from_id": "craft.guard.deep", "to_id": "craft.guard.deep",
                     "strength_or_type": "bridges", "reason": "自环"},
                ],
            }
            report = engine.apply_payload(goal_id, payload, origin="agent_goal")
            codes = {warning["code"] for warning in report["warnings"]}
            self.assertIn("E07", codes, "应拦截自环先修边")
            self.assertIn("E10", codes, "应拦截/降级环路")
            self.assertIn("E09", codes, "应拦截/降级层级倒挂")
            self.assertIn("E06", codes, "应丢弃不存在端点")
            self.assertIn("E01", codes, "应复用同名基座节点")

            agent_ids = {node["id"] for node in report["added_nodes"]}
            self.assertIn("bad-id", agent_ids)
            self.assertNotIn("be.http", agent_ids)
            self.assertIn("be.http", report["reused_ids"])
            for node_id in agent_ids:
                self.assertRegex(node_id, ID_PATTERN)

            graph = engine.goal_graph(goal_id)
            for edge in graph["prereq"]:
                if edge["topicId"] == "craft.guard.deep":
                    self.assertNotEqual(edge["prerequisiteId"], "p.metric", "层级倒挂边不应作为先修")
            self.assertTrue(any(edge["from_id"] == "craft.guard.deep" and edge["to_id"] == "p.metric"
                                for edge in report["added_edges"] if edge["edge_kind"] == "rel"))
            assert_dag(self, graph)
        finally:
            shutil.rmtree(tempdir, ignore_errors=True)

    # ------------------------------------------------------------------ 06
    def test_06_provider_sse_and_json_parsing(self):
        openai_lines = [
            'data: {"choices":[{"delta":{"content":"你"}}]}\n',
            "\n",
            'data: {"choices":[{"delta":{"content":"好"},"finish_reason":null}]}\n',
            "\n",
            "data: [DONE]\n",
            "\n",
        ]
        self.assertEqual("".join(parse_openai_sse(openai_lines)), "你好")

        anthropic_lines = [
            "event: content_block_delta\n",
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"你"}}\n',
            "\n",
            "event: content_block_delta\n",
            'data: {"type":"content_block_delta","index":0,"delta":{"type":"text_delta","text":"好"}}\n',
            "\n",
            "event: message_stop\n",
            'data: {"type":"message_stop"}\n',
            "\n",
        ]
        self.assertEqual("".join(parse_anthropic_sse(anthropic_lines)), "你好")

        multiline = list(iter_sse_events(["event: custom\n", "data: line1\n", "data: line2\n", "\n"]))
        self.assertEqual(multiline, [("custom", "line1\nline2")])

        with self.assertRaises(ProviderError):
            list(parse_openai_sse([
                'data: {"error":{"message":"bad key"}}\n',
                "\n",
            ]))

        fenced = '这是结果：\n```json\n{"story": "故事", "steps": [{"code": "S0"}],}\n```\n完成。'
        parsed = extract_json(fenced)
        self.assertEqual(parsed["story"], "故事")
        self.assertEqual(parsed["steps"][0]["code"], "S0")

        prefixed = 'Sure, here is the JSON: {"new_nodes": [{"id": "a.b"}], "ok": true}'
        self.assertEqual(extract_json(prefixed)["ok"], True)
        self.assertIsNone(extract_json("完全不是 JSON"))

        self.assertEqual(ConfigStore.mask_key("sk-abcdef1234"), "sk-****1234")
        self.assertEqual(ConfigStore.mask_key("short"), "****rt")

        demo = DemoProvider(engine_catalog())  # type: ignore[name-defined]
        self.assertIsInstance(demo, DemoProvider)
        result = demo.test_connection()
        self.assertTrue(result["ok"])

    # ------------------------------------------------------------------ 07
    def test_07_delete_goal(self):
        done = self.create_goal("待删除目标")
        goal_id = done["goal_id"]
        status, _, deleted = self.http("DELETE", f"/api/goals/{goal_id}")
        self.assertEqual(status, 200)
        self.assertTrue(deleted["ok"])
        status, _, missing = self.http("GET", f"/api/goals/{goal_id}/graph")
        self.assertEqual(status, 404)
        _, _, goals = self.http("GET", "/api/goals")
        self.assertNotIn(goal_id, [goal["id"] for goal in goals["goals"]])
        status, _, missing_delete = self.http("DELETE", f"/api/goals/{goal_id}")
        self.assertEqual(status, 404)

    # ------------------------------------------------------------------ 08
    def test_08_global_scope_workspace(self):
        stats_file = json.loads((ROOT / "data" / "stats.json").read_text(encoding="utf-8"))
        node_id = "be.http"
        status, _, graph = self.http("GET", "/api/goals/__global__/graph")
        self.assertEqual(status, 200)
        self.assertEqual(graph["goal"]["id"], "__global__")
        self.assertEqual(graph["goal"]["title"], "全库知识网")
        self.assertEqual(len(graph["nodes"]), stats_file["nodes"])
        self.assertIn(node_id, {node["id"] for node in graph["nodes"]})

        status, _, state = self.http("GET", f"/api/goals/__global__/nodes/{node_id}/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["goal_id"], "__global__")
        self.assertEqual(state["node"]["id"], node_id)
        self.assertEqual(state["messages"], [])

        events = self.sse(f"/api/goals/__global__/nodes/{node_id}/chat", {
            "message": "在全库视角下，这个节点最值得先掌握什么？",
            "quick_action": "landing",
        })
        chat_done = self.done_of(events)
        self.assertTrue(chat_done["assistant_message"]["content"].strip())
        self.assertIn("全库知识网", chat_done["assistant_message"]["content"])

        status, _, state2 = self.http("GET", f"/api/goals/__global__/nodes/{node_id}/state")
        self.assertEqual(status, 200)
        self.assertEqual(len(state2["messages"]), 2)

        status, _, progress = self.http("PUT", f"/api/goals/__global__/nodes/{node_id}/progress", {
            "status": "learning",
            "cando_checked": ["全库验收项"],
            "custom_cando": ["全库自定义验收项"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(progress["progress"]["goal_id"], "__global__")
        self.assertEqual(progress["progress"]["status"], "learning")
        self.assertGreaterEqual(progress["stats"]["learning_count"], 1)
        self.assertEqual(progress["stats"]["node_count"], stats_file["nodes"])

        status, _, appended = self.http("POST", f"/api/goals/__global__/nodes/{node_id}/note/append", {
            "snippet_md": "全库摘录：这个节点值得纳入目标。",
        })
        self.assertEqual(status, 200)
        self.assertIn("全库摘录", appended["note"]["content_md"])

        status, _, note = self.http("PUT", f"/api/goals/__global__/nodes/{node_id}/note", {
            "content_md": "# 全库笔记\n\n- 记录一个待纳入目标的节点",
            "tags": ["全库"],
        })
        self.assertEqual(status, 200)
        self.assertEqual(note["note"]["tags"], ["全库"])

        events = self.sse(f"/api/goals/__global__/nodes/{node_id}/study-guide", {})
        guide_done = self.done_of(events)
        self.assertIn("核心心智模型", guide_done["guide"])
        events2 = self.sse(f"/api/goals/__global__/nodes/{node_id}/study-guide", {})
        self.assertTrue(self.done_of(events2)["cached"])

        status, _, state3 = self.http("GET", f"/api/goals/__global__/nodes/{node_id}/state")
        self.assertEqual(status, 200)
        self.assertIn("全库笔记", state3["note"]["content_md"])
        self.assertEqual(state3["progress"]["status"], "learning")
        self.assertTrue(state3["progress"]["study_guide_md"])

        _, _, goals = self.http("GET", "/api/goals")
        self.assertNotIn("__global__", [goal["id"] for goal in goals["goals"]])

        status, _, expand_error = self.http("POST", "/api/goals/__global__/expand", {
            "node_id": node_id, "operator": "why",
        })
        self.assertEqual(status, 400)
        self.assertIn("公共知识库", expand_error["error"])

    # ------------------------------------------------------------------ 09
    def test_09_provider_accept_headers_and_expand_repair(self):
        provider = ap.HttpLLMProvider({
            "provider": "openai",
            "api_key": "test-key",
            "base_url": "https://example.invalid/v1",
            "model": "test-model",
            "temperature": 0,
        })
        self.assertEqual(provider._headers(True)["Accept"], "text/event-stream")
        self.assertEqual(provider._headers(False)["Accept"], "application/json")

        captured = {}

        class FakeResponse:
            headers = {"Content-Type": "application/json"}

            def read(self):
                return json.dumps({"choices": [{"message": {"content": "OK"}}]}).encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        def fake_urlopen(request, timeout=None):
            captured["headers"] = {key.lower(): value for key, value in request.header_items()}
            captured["url"] = request.full_url
            captured["body"] = request.data
            return FakeResponse()

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            result = provider.test_connection()
        self.assertTrue(result["ok"], result)
        self.assertEqual(captured["headers"]["accept"], "application/json")
        self.assertEqual(captured["headers"]["authorization"], "Bearer test-key")
        self.assertIn("/v1/chat/completions", captured["url"])

        calls = {"stream": 0, "repair": 0}
        provider.stream_text = lambda messages, max_tokens=4096: (
            calls.__setitem__("stream", calls["stream"] + 1) or iter(["这不是 JSON"])
        )
        provider.complete_text = lambda messages, max_tokens=4096: (
            calls.__setitem__("repair", calls["repair"] + 1)
            or '```json\n{"new_nodes": [], "new_edges": []}\n```'
        )
        data = provider.expand_node(
            node={"id": "craft.demo", "name": "演示节点", "layer": 2, "domain": "craft",
                  "kind": "capability", "vol": "slow", "summary": "这是一个足够长的摘要。",
                  "why": "这是一个足够长的原因。", "cando": ["完成一个练习"]},
            goal={"title": "演示目标", "done": "演示判据", "steps": []},
            context={"prereq": [], "dependents": [], "rel": []},
            operator="why",
            instruction="",
            count=1,
            catalog="",
        )
        self.assertEqual(data["new_nodes"], [])
        self.assertEqual(calls["stream"], 1)
        self.assertEqual(calls["repair"], 1)


    # ------------------------------------------------------------------ 10
    def test_10_workspace_intent_routing_and_message_handoff(self):
        # 模糊目标 -> 3 选 1 澄清 + 跳过选项，不写目标
        events = self.sse("/api/workspace/chat", {
            "message": "我想学 AI", "active_goal_id": "__global__",
        })
        route = next(data for name, data in events if name == "route")
        self.assertEqual(route["intent"], "clarify_goal")
        self.assertEqual(len(route["clarify_options"]), 3)
        self.assertTrue(any(item.get("action") == "skip_clarify" for item in route["fallback_actions"]))
        done = self.done_of(events)
        self.assertEqual(done["goal_id"], "__global__")

        # 同一会话第二次模糊输入 -> 不再追问，直接给通用入门路径
        events = self.sse("/api/workspace/chat", {
            "message": "我想学 AI", "active_goal_id": "__global__",
        })
        route = next(data for name, data in events if name == "route")
        self.assertEqual(route["intent"], "create_goal")
        self.assertTrue(self.done_of(events).get("switched_to_goal_id"))

        # 与已有目标重合 -> 确认，不静默切换
        existing = self.create_goal("上线一个带 RAG 的客服助手")
        events = self.sse("/api/workspace/chat", {
            "message": "我想做一个 RAG 客服助手", "active_goal_id": "__global__",
        })
        route = next(data for name, data in events if name == "route")
        self.assertEqual(route["intent"], "confirm_switch_goal")
        self.assertTrue(route["target_goal_id"].startswith("G"))
        self.assertNotIn("switched_to_goal_id", self.done_of(events))

        # 显式具体目标 -> 建树并把首轮对话写进新目标
        events = self.sse("/api/workspace/chat", {
            "message": "做一个 AI 拍照识菜小程序",
            "active_goal_id": "__global__",
            "explicit_action": {
                "type": "create_goal",
                "title": "AI 拍照识菜小程序",
                "prompt": "拍照识别菜品并给出热量与做法，先支持 50 道菜。",
            },
        })
        done = self.done_of(events)
        self.assertTrue(done.get("switched_to_goal_id"))
        new_goal = done["switched_to_goal_id"]
        patch = next(data for name, data in events if name == "graph_patch")
        self.assertEqual(patch["goal_id"], new_goal)
        self.assertTrue(patch["batch_id"].startswith("b_"))
        status, _, messages = self.http("GET", f"/api/goals/{new_goal}/messages")
        self.assertEqual(status, 200)
        roles = [item["role"] for item in messages["messages"]]
        self.assertIn("user", roles)
        self.assertIn("assistant", roles)
        self.assertTrue(any(item["meta"].get("batch_id") for item in messages["messages"]))

        # 全库命中知识点 -> locate_and_chat，并自动开始学习
        events = self.sse("/api/workspace/chat", {
            "message": "什么是幂等设计？", "active_goal_id": "__global__",
        })
        route = next(data for name, data in events if name == "route")
        self.assertEqual(route["intent"], "locate_and_chat")
        self.assertTrue(route["target_node_id"])
        done = self.done_of(events)
        self.assertEqual(done["focus_node_id"], route["target_node_id"])
        status, _, state = self.http("GET", f"/api/goals/__global__/nodes/{route['target_node_id']}/state")
        self.assertEqual(status, 200)
        self.assertEqual(state["progress"]["status"], "learning")

        # 通用咨询 -> chat_general
        events = self.sse("/api/workspace/chat", {
            "message": "你好，给我一些学习建议", "active_goal_id": "__global__",
        })
        route = next(data for name, data in events if name == "route")
        self.assertEqual(route["intent"], "chat_general")
        self.assertTrue(self.done_of(events)["assistant_message"]["content"])

        # 锁定节点 + 普通提问 -> 0ms chat_focused 前置规则
        graph = self.http("GET", f"/api/goals/{new_goal}/graph")[2]
        focus = next(node for node in graph["nodes"] if node.get("_in_goal"))
        events = self.sse("/api/workspace/chat", {
            "message": "这个怎么理解？",
            "active_goal_id": new_goal,
            "focus_node_id": focus["id"],
        })
        route = next(data for name, data in events if name == "route")
        self.assertEqual(route["intent"], "chat_focused")
        done = self.done_of(events)
        self.assertEqual(done["focus_node_id"], focus["id"])
        status, _, scoped = self.http(
            "GET", f"/api/goals/{new_goal}/messages?focus_node_id={focus['id']}"
        )
        self.assertEqual(status, 200)
        self.assertTrue(scoped["messages"])

    # ------------------------------------------------------------------ 11
    def test_11_batch_undo_edit_delete_attach(self):
        created = self.create_goal("订单服务拆分")
        goal_id = created["goal_id"]
        graph = self.http("GET", f"/api/goals/{goal_id}/graph")[2]
        source = next(node for node in graph["nodes"] if node.get("_in_goal"))
        before = self.http("GET", f"/api/goals/{goal_id}")[2]

        events = self.sse("/api/workspace/chat", {
            "message": "围绕它补先修",
            "active_goal_id": goal_id,
            "focus_node_id": source["id"],
        })
        route = next(data for name, data in events if name == "route")
        self.assertEqual(route["intent"], "expand_node")
        patch = next(data for name, data in events if name == "graph_patch")
        self.assertTrue(patch["batch_id"])
        added_ids = [node["id"] for node in patch["added_nodes"]]
        self.assertTrue(added_ids)
        messages_before = self.http("GET", f"/api/goals/{goal_id}/messages")[2]["messages"]
        self.assertTrue(any(item["meta"].get("batch_id") == patch["batch_id"]
                            for item in messages_before))

        status, _, undone = self.http("POST", f"/api/goals/{goal_id}/undo", {"batch_id": patch["batch_id"]})
        self.assertEqual(status, 200)
        self.assertTrue(undone["ok"])
        after = self.http("GET", f"/api/goals/{goal_id}")[2]
        self.assertEqual(after["steps"], before["steps"])
        after_graph = self.http("GET", f"/api/goals/{goal_id}/graph")[2]
        after_ids = {node["id"] for node in after_graph["nodes"]}
        for nid in added_ids:
            self.assertNotIn(nid, after_ids)
        messages_after = self.http("GET", f"/api/goals/{goal_id}/messages")[2]["messages"]
        self.assertTrue(any(item["meta"].get("batch_id") == patch["batch_id"]
                            and item["meta"].get("undone") for item in messages_after))

        # 挂入外部基座节点
        external = next(node for node in graph["nodes"] if not node.get("_in_goal"))
        status, _, attached = self.http(
            "POST", f"/api/goals/{goal_id}/nodes/attach",
            {"node_id": external["id"], "step_code": (after.get("steps") or [{}])[0].get("code")},
        )
        self.assertEqual(status, 200)
        self.assertTrue(attached["ok"])
        self.assertTrue(any(node["id"] == external["id"] and node.get("_in_goal")
                            for node in attached["graph"]["nodes"]))

        # 编辑目标与节点
        status, _, patched_goal = self.http("PATCH", f"/api/goals/{goal_id}", {
            "title": "订单服务拆分（已验收）", "done": "完成幂等、回滚与压测报告",
        })
        self.assertEqual(status, 200)
        self.assertIn("已验收", patched_goal["goal"]["title"])
        status, _, patched_node = self.http("PATCH", f"/api/goals/{goal_id}/nodes/{external['id']}", {
            "name": "外部节点已编辑", "summary": "这是目标级覆盖摘要。",
        })
        self.assertEqual(status, 200)
        self.assertEqual(patched_node["node"]["name"], "外部节点已编辑")

        # 基座节点移出：只解绑，不删除基座
        status, _, removed = self.http("DELETE", f"/api/goals/{goal_id}/nodes/{external['id']}")
        self.assertEqual(status, 200)
        self.assertEqual(removed["removed"]["kind"], "base")
        self.assertFalse(any(node["id"] == external["id"] and node.get("_in_goal")
                             for node in removed["graph"]["nodes"]))

        # Agent 节点移出：真正删除
        events = self.sse("/api/workspace/chat", {
            "message": "继续拆落地步骤",
            "active_goal_id": goal_id,
            "focus_node_id": source["id"],
            "explicit_action": {"type": "expand_node", "target_node_id": source["id"], "operator": "how"},
        })
        patch = next(data for name, data in events if name == "graph_patch")
        agent_id = patch["added_nodes"][0]["id"]
        status, _, removed_agent = self.http("DELETE", f"/api/goals/{goal_id}/nodes/{agent_id}")
        self.assertEqual(status, 200)
        self.assertEqual(removed_agent["removed"]["kind"], "agent")
        self.assertFalse(any(node["id"] == agent_id for node in removed_agent["graph"]["nodes"]))

    # ------------------------------------------------------------------ 12
    def test_12_stats_recommendation_inheritance_and_auto_learning(self):
        created = self.create_goal("搭建可观测告警闭环")
        goal_id = created["goal_id"]
        graph = self.http("GET", f"/api/goals/{goal_id}/graph")[2]
        in_goal = [node for node in graph["nodes"] if node.get("_in_goal")]
        self.assertTrue(in_goal)
        stats = graph["stats"]
        self.assertTrue(stats["step_stats"])
        self.assertEqual(sum(item["total"] for item in stats["step_stats"]), stats["node_count"])
        self.assertIn(stats["recommended_next_node_id"], [node["id"] for node in in_goal])

        # skipped 不进入有效分母
        target = in_goal[0]
        self.http("PUT", f"/api/goals/{goal_id}/nodes/{target['id']}/progress", {"status": "skipped"})
        self.http("PUT", f"/api/goals/{goal_id}/nodes/{in_goal[1]['id']}/progress", {"status": "mastered"})
        _, _, fresh = self.http("GET", f"/api/goals/{goal_id}")
        expected = round(100.0 * fresh["stats"]["mastered_count"] /
                         max(1, fresh["stats"]["node_count"] - fresh["stats"]["skipped_count"]), 1)
        self.assertEqual(fresh["stats"]["progress_pct"], expected)

        # 首次交互自动 unstarted -> learning
        refreshed = self.http("GET", f"/api/goals/{goal_id}/graph")[2]
        touched_ids = {target["id"], in_goal[1]["id"]}
        untouched = next(node for node in refreshed["nodes"]
                         if node.get("_in_goal") and node["id"] not in touched_ids
                         and (node.get("_progress") or {}).get("status") == "unstarted")
        self.http("PUT", f"/api/goals/{goal_id}/nodes/{untouched['id']}/note", {
            "content_md": "第一次记录，应该自动开始学习。", "tags": ["测试"],
        })
        _, _, state = self.http("GET", f"/api/goals/{goal_id}/nodes/{untouched['id']}/state")
        self.assertEqual(state["progress"]["status"], "learning")

        # __global__ 已掌握 -> 新目标自动继承
        base_node = next(node for node in graph["nodes"] if node.get("_origin") == "base")
        self.http("PUT", f"/api/goals/__global__/nodes/{base_node['id']}/progress", {"status": "mastered"})
        second = self.create_goal("搭建可观测告警闭环")
        second_graph = self.http("GET", f"/api/goals/{second['goal_id']}/graph")[2]
        inherited = next((node for node in second_graph["nodes"]
                          if node["id"] == base_node["id"]), None)
        self.assertIsNotNone(inherited)
        self.assertTrue(inherited.get("_inherited_global") or
                        (inherited.get("_progress") or {}).get("status") == "mastered")

    # ------------------------------------------------------------------ 13
    def test_13_goal_message_filter_and_clear(self):
        created = self.create_goal("完成一次端到端交付")
        goal_id = created["goal_id"]
        graph = self.http("GET", f"/api/goals/{goal_id}/graph")[2]
        focus = next(node for node in graph["nodes"] if node.get("_in_goal"))
        # 通过 workspace 写入带 focus 的消息
        self.sse("/api/workspace/chat", {
            "message": "这个节点怎么用？", "active_goal_id": goal_id, "focus_node_id": focus["id"],
        })
        status, _, all_messages = self.http("GET", f"/api/goals/{goal_id}/messages")
        self.assertEqual(status, 200)
        self.assertTrue(all_messages["messages"])
        status, _, focused = self.http(
            "GET", f"/api/goals/{goal_id}/messages?focus_node_id={focus['id']}"
        )
        self.assertEqual(status, 200)
        self.assertTrue(any(item["focus_node_id"] == focus["id"] for item in focused["messages"]))
        status, _, cleared = self.http("DELETE", f"/api/goals/{goal_id}/messages")
        self.assertEqual(status, 200)
        self.assertTrue(cleared["ok"])
        self.assertEqual(self.http("GET", f"/api/goals/{goal_id}/messages")[2]["messages"], [])

    # ------------------------------------------------------------------ 14
    def test_14_thinking_mode_config_validation_and_persistence(self):
        status, _, public = self.http("GET", "/api/config")
        self.assertEqual(status, 200)
        self.assertIn("thinking_mode", public)
        self.assertIn("auto", public["thinking_modes"])
        status, _, saved = self.http("PUT", "/api/config", {
            "provider": "demo", "base_url": "", "model": "", "thinking_mode": "high",
        })
        self.assertEqual(status, 200)
        self.assertEqual(saved["thinking_mode"], "high")
        self.assertEqual(self.http("GET", "/api/config")[2]["thinking_mode"], "high")
        status, _, health = self.http("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(health["thinking_mode"], "high")
        status, _, error = self.http("PUT", "/api/config", {"thinking_mode": "ultra"})
        self.assertEqual(status, 400, error)
        # 非法值不落盘
        self.assertEqual(self.http("GET", "/api/config")[2]["thinking_mode"], "high")
        self.http("PUT", "/api/config", {"thinking_mode": "auto"})

    # ------------------------------------------------------------------ 15
    def test_15_openai_and_anthropic_thinking_stream_parsers(self):
        openai_lines = [
            'data: {"choices":[{"delta":{"reasoning_content":"先拆目标"}}]}\n'.encode(),
            "\n".encode(),
            'data: {"choices":[{"delta":{"content":"答案"}}]}\n'.encode(),
            "\n".encode(),
            b"data: [DONE]\n\n",
        ]
        self.assertEqual(
            list(parse_openai_sse_events(openai_lines)),
            [("thinking", "先拆目标"), ("text", "答案")],
        )
        anthropic_lines = [
            b'event: content_block_delta\n',
            'data: {"type":"content_block_delta","delta":{"type":"thinking_delta","thinking":"先检索基座"}}\n'.encode("utf-8"),
            b'\n',
            b'event: content_block_delta\n',
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"正文"}}\n'.encode("utf-8"),
            b'\n',
        ]
        self.assertEqual(
            list(parse_anthropic_sse_events(anthropic_lines)),
            [("thinking", "先检索基座"), ("text", "正文")],
        )
        self.assertEqual(list(parse_openai_sse(openai_lines)), ["答案"])
        self.assertEqual(list(parse_anthropic_sse(anthropic_lines)), ["正文"])

    # ------------------------------------------------------------------ 16
    def test_16_http_provider_graceful_thinking_fallback(self):
        class FakeResponse:
            def __init__(self, lines):
                self.lines = lines
                self.headers = {"Content-Type": "text/event-stream"}

            def __iter__(self):
                return iter(self.lines)

            def close(self):
                pass

        for provider, expected_param in (("openai", "reasoning_effort"), ("anthropic", "thinking")):
            bodies = []

            def fake_open(request, timeout=90):
                bodies.append(json.loads(request.data.decode("utf-8")))
                if len(bodies) == 1:
                    raise urllib.error.HTTPError(
                        request.full_url, 400, "unsupported", {},
                        io.BytesIO(b'{"error":"unsupported reasoning"}'),
                    )
                if provider == "anthropic":
                    return FakeResponse([
                        b'event: content_block_delta\n',
                        'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"兼容成功"}}\n\n'.encode("utf-8"),
                    ])
                return FakeResponse([
                    'data: {"choices":[{"delta":{"content":"兼容成功"}}]}\n\n'.encode("utf-8"),
                ])

            with self.subTest(provider=provider):
                with mock.patch.object(ap.urllib.request, "urlopen", side_effect=fake_open):
                    instance = HttpLLMProvider({
                        "provider": provider, "base_url": "https://gateway.example/v1",
                        "api_key": "sk-test", "model": "test-model", "thinking_mode": "high",
                    })
                    text = "".join(instance.stream_text([{"role": "user", "content": "hi"}]))
                self.assertEqual(text, "兼容成功")
                self.assertEqual(len(bodies), 2)
                self.assertIn(expected_param, bodies[0])
                self.assertNotIn(expected_param, bodies[1])

    # ------------------------------------------------------------------ 17
    def test_17_demo_thinking_stream_and_persistence(self):
        self.http("PUT", "/api/config", {"provider": "demo", "thinking_mode": "high"})
        try:
            graph = self.http("GET", "/api/goals/__global__/graph")[2]
            node = next(item for item in graph["nodes"] if not item.get("_is_anchor"))
            events = self.sse("/api/workspace/chat", {
                "message": "这个知识点到底怎么理解？",
                "active_goal_id": "__global__",
                "focus_node_id": node["id"],
            })
            thinking_events = [data.get("text", "") for name, data in events if name == "thinking"]
            self.assertTrue(thinking_events, [name for name, _ in events])
            self.assertTrue("".join(thinking_events).strip())
            done = self.done_of(events)
            meta = done["assistant_message"].get("meta") or {}
            self.assertEqual(meta.get("thinking"), "".join(thinking_events).strip())
            # off 模式不再输出思考事件
            self.http("PUT", "/api/config", {"thinking_mode": "off"})
            events_off = self.sse("/api/workspace/chat", {
                "message": "再讲一遍", "active_goal_id": "__global__", "focus_node_id": node["id"],
            })
            self.assertFalse([data for name, data in events_off if name == "thinking"])
        finally:
            self.http("PUT", "/api/config", {"thinking_mode": "auto"})

    # ------------------------------------------------------------------ 18
    def test_18_backup_export_and_import(self):
        done = self.create_goal("备份恢复验证目标")
        goal_id = done["goal_id"]
        self.http("PUT", f"/api/goals/{goal_id}/nodes/be.http/note", {
            "content_md": "备份笔记内容", "tags": ["backup"],
        })
        status, _, snapshot = self.http("GET", "/api/backup/export")
        self.assertEqual(status, 200)
        self.assertEqual(snapshot["format"], "knet-backup")
        self.assertTrue(any(g["id"] == goal_id for g in snapshot["tables"]["goals"]))

        # 删除该目标后再导入恢复
        self.assertEqual(self.http("DELETE", f"/api/goals/{goal_id}")[0], 200)
        self.assertEqual(self.http("GET", f"/api/goals/{goal_id}/graph")[0], 404)

        status, _, res = self.http("POST", "/api/backup/import", {"backup": snapshot, "mode": "merge"})
        self.assertEqual(status, 200)
        self.assertTrue(res["ok"])
        self.assertEqual(self.http("GET", f"/api/goals/{goal_id}/graph")[0], 200)
        state = self.http("GET", f"/api/goals/{goal_id}/nodes/be.http/state")[2]
        self.assertEqual(state["note"]["content_md"], "备份笔记内容")

    # ------------------------------------------------------------------ 19
    def test_19_append_note_preserves_code_indentation(self):
        done = self.create_goal("摘录缩进测试目标")
        goal_id = done["goal_id"]
        snippet = (
            "```python\n"
            "def check(value):\n"
            "    if value > 1:\n"
            "        return value * 2\n"
            "    return value\n"
            "```"
        )
        status, _, res = self.http(
            "POST", f"/api/goals/{goal_id}/nodes/be.http/note/append", {"snippet_md": snippet},
        )
        self.assertEqual(status, 200)
        self.assertTrue(res["appended"])
        content = res["note"]["content_md"]
        self.assertIn("def check(value):", content)
        self.assertIn("\n    if value > 1:", content)
        self.assertIn("\n        return value * 2", content)
        self.assertNotIn("if value > 1: return", content, "多行代码缩进不应被压扁成单空格")

    # ------------------------------------------------------------------ 20
    def test_20_demo_goal_stream_has_no_mojibake(self):
        events = self.sse("/api/goals/generate", {
            "title": "流式乱码回归目标",
            "prompt": "验证 Demo 流式输出中的基座复用提示为正常中文。",
            "user_background": "会 Python。",
            "depth": "quick",
            "reuse_base": True,
        })
        stream = "".join(data.get("text", "") for name, data in events if name == "delta")
        self.assertIn("匹配到", stream)
        self.assertIn("个基座节点", stream)
        for broken in ("鍖", "鍒", "厤", "\ufffd"):
            self.assertNotIn(broken, stream)

    # ------------------------------------------------------------------ 21
    def test_21_sources_url_whitelist_blocks_javascript(self):
        tempdir = Path(tempfile.mkdtemp(prefix="knet-sources-"))
        try:
            db = Database(tempdir / "sources.db")
            engine = GraphEngine(ROOT, db)
            node = engine.sanitize_node(
                {
                    "id": "craft.source.guard",
                    "name": "来源链接安全校验",
                    "kind": "capability",
                    "layer": 2,
                    "domain": "craft",
                    "summary": "这是一个足够长的摘要，用于通过字段补全与长度校验。",
                    "why": "这是一个足够长的原因说明，用于通过字段补全与长度校验。",
                    "cando": ["构造一条恶意链接并验证被拦截"],
                    "sources": [
                        {"title": "javascript 伪协议", "url": "javascript:alert(1)", "confidence": "exact"},
                        {"title": "data 伪协议", "url": "data:text/html,<script>x</script>", "confidence": "inferred"},
                        {"title": "大写 HTTPS 链接", "url": "HTTPS://example.com/ok", "confidence": "exact"},
                        {"title": "普通 http 链接", "url": "http://example.com/ok", "confidence": "exact"},
                    ],
                },
                node_id="craft.source.guard",
                goal_title="安全回归目标",
            )
            urls = [item.get("url") for item in node["sources"] if item.get("url")]
            self.assertEqual(urls, ["HTTPS://example.com/ok", "http://example.com/ok"])
            titles = [item["title"] for item in node["sources"]]
            self.assertIn("javascript 伪协议", titles, "非法 URL 应降级为纯文本标题而不是整条丢弃")
            self.assertIn("data 伪协议", titles)
        finally:
            shutil.rmtree(tempdir, ignore_errors=True)

    # ------------------------------------------------------------------ 22
    def test_22_backup_merge_does_not_overwrite_cross_goal_ids(self):
        tempdir = Path(tempfile.mkdtemp(prefix="knet-backup-merge-"))
        try:
            local = Database(tempdir / "local.db")
            local.create_goal("本地目标", goal_id="G1")
            local.add_message("G1", "be.http", "user", "本地 G1 用户消息")
            local.add_message("G1", "be.http", "assistant", "本地 G1 助手消息")
            local.add_goal_message("G1", "user", "本地 G1 会话消息")
            local.add_goal_edge("G1", "prereq", "be.http", "p.metric", "hard", "本地边")

            remote = Database(tempdir / "remote.db")
            remote.create_goal("远端目标", goal_id="G7")
            remote.add_message("G7", "be.http", "user", "远端 G7 用户消息")
            remote.add_goal_message("G7", "user", "远端 G7 会话消息")
            remote.add_goal_edge("G7", "prereq", "craft.test", "be.http", "hard", "远端边")
            snapshot = remote.export_backup()

            # 跨库 id 必然从 1 开始：merge 不得按 id 覆盖本地 G1 的消息/边
            local.import_backup(snapshot, mode="merge")
            local_g1_messages = local.list_messages("G1", "be.http")
            self.assertEqual([m["content"] for m in local_g1_messages],
                             ["本地 G1 用户消息", "本地 G1 助手消息"])
            g7_messages = local.list_messages("G7", "be.http")
            self.assertEqual([m["content"] for m in g7_messages], ["远端 G7 用户消息"])
            self.assertNotIn(g7_messages[0]["id"], [m["id"] for m in local_g1_messages])
            self.assertEqual([m["content"] for m in local.list_goal_messages("G1")],
                             ["本地 G1 会话消息"])
            self.assertEqual([m["content"] for m in local.list_goal_messages("G7")],
                             ["远端 G7 会话消息"])
            g1_edges = local.list_goal_edges("G1")
            g7_edges = local.list_goal_edges("G7")
            self.assertEqual([e["from_id"] for e in g1_edges], ["be.http"])
            self.assertEqual([e["from_id"] for e in g7_edges], ["craft.test"])
            self.assertNotEqual(g7_edges[0]["id"], g1_edges[0]["id"])

            # 同库重复 merge：按业务键去重，消息不堆叠、边不重复
            local.import_backup(snapshot, mode="merge")
            self.assertEqual(len(local.list_messages("G7", "be.http")), 1)
            self.assertEqual(len(local.list_goal_messages("G7")), 1)
            self.assertEqual(len(local.list_goal_edges("G7")), 1)

            # replace：清空全库后按原主键完整恢复
            local.import_backup(snapshot, mode="replace")
            self.assertIsNone(local.get_goal("G1"))
            self.assertEqual([g["id"] for g in local.list_goals()], ["G7"])
            self.assertEqual(local.list_messages("G7", "be.http")[0]["id"], 1)
            self.assertEqual(local.list_goal_messages("G7")[0]["id"], 1)
            self.assertEqual(local.list_goal_edges("G7")[0]["id"], 1)
            self.assertEqual(local.list_messages("G1", "be.http"), [])
        finally:
            shutil.rmtree(tempdir, ignore_errors=True)

    # ------------------------------------------------------------------ 23
    @unittest.skipUnless(sys.platform == "win32", "仅 Windows 需要验证 SO_EXCLUSIVEADDRUSE 端口避让")
    def test_23_find_free_port_avoids_busy_knet_server(self):
        from desktop.scripts import boot_desktop

        tempdir = Path(tempfile.mkdtemp(prefix="knet-port-"))
        busy = create_server(
            "127.0.0.1", 0,
            db_path=tempdir / "busy.db",
            config_path=tempdir / "busy.json",
            root=ROOT,
        )
        busy_port = busy.server_address[1]
        thread = threading.Thread(target=busy.serve_forever, daemon=True)
        thread.start()
        try:
            free_port = boot_desktop.find_free_port("127.0.0.1", busy_port, 35)
            self.assertNotEqual(free_port, busy_port, "已被监听的端口不能被判定为空闲")
            self.assertGreater(free_port, busy_port, "应顺延到下一个可用端口")
            probe = create_server(
                "127.0.0.1", free_port,
                db_path=tempdir / "probe.db",
                config_path=tempdir / "probe.json",
                root=ROOT,
            )
            probe.server_close()
        finally:
            busy.shutdown()
            busy.server_close()
            thread.join(timeout=5)
            shutil.rmtree(tempdir, ignore_errors=True)

    # ------------------------------------------------------------------ 24
    def test_24_sse_disconnect_aborts_persisted_assistant(self):
        tempdir = Path(tempfile.mkdtemp(prefix="knet-sse-drop-"))
        server = create_server(
            "127.0.0.1", 0,
            db_path=tempdir / "drop.db",
            config_path=tempdir / "drop.json",
            root=ROOT,
        )
        port = server.server_address[1]
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        goal = server.db.create_goal("SSE 断连中止测试", "断连测试", "", "", "", [], [], [])
        goal_id = goal["id"]

        def dropping_send(_handler, event, _data):
            # 模拟前端点「■ 停止」：路由/阶段事件正常，正文 delta 一写就失败
            return event not in ("delta", "thinking")

        try:
            with mock.patch.object(app_module.KnetHandler, "sse_send", dropping_send):
                request = urllib.request.Request(
                    f"http://127.0.0.1:{port}/api/workspace/chat",
                    data=json.dumps({"message": "梳理一下这个目标下一步该做什么"}, ensure_ascii=False).encode("utf-8"),
                    headers={"Content-Type": "application/json", "Accept": "text/event-stream"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=30) as response:
                    while response.read(4096):
                        pass
            messages = server.db.list_goal_messages(goal_id)
            self.assertFalse(
                [m for m in messages if m["role"] == "assistant"],
                "客户端断连后不应把未完成的助手回复写入数据库",
            )
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            shutil.rmtree(tempdir, ignore_errors=True)

    # ------------------------------------------------------------------ 25
    def test_25_beginner_goal_clear_key_and_example_route(self):
        demo = DemoProvider(engine_catalog())
        route = demo.route_intent(
            message="我想学编程，但是什么都不懂",
            active_goal=None, focus_node=None, goals=[], catalog="",
        )
        self.assertEqual(route["intent"], "clarify_goal")
        self.assertEqual(len(route["clarify_options"]), 3)
        self.assertTrue(any("零基础" in item.get("title", "") for item in route["clarify_options"]))

        events = self.sse("/api/goals/generate", {
            "title": "零基础做第一个网页",
            "prompt": "从完全零基础开始，学会做一个能展示自我介绍的小网页，并发布到网上。",
            "user_background": "完全零基础，没写过代码。",
            "depth": "standard",
        })
        done = self.done_of(events)
        goal_id = done["goal_id"]
        names = " ".join(node.get("name", "") for node in done["added_nodes"])
        self.assertIn("HTML", names)
        self.assertIn("个人介绍页", names)
        self.assertIn("个人介绍网页", done["graph"]["goal"]["done"])
        self.assertFalse(any("监控告警" in (node.get("summary") or "") for node in done["added_nodes"]))
        # 弹窗生成后，目标对话里应有一条生成结果说明
        status, _, messages = self.http("GET", f"/api/goals/{goal_id}/messages")
        self.assertEqual(status, 200)
        self.assertTrue(any(item["role"] == "assistant" for item in messages["messages"]))

        # 配置页显式清除 Key
        self.http("PUT", "/api/config", {
            "provider": "openai",
            "base_url": "https://example.invalid/v1",
            "api_key": "sk-test-should-clear-0001",
            "model": "demo-model",
        })
        saved = self.http("GET", "/api/config")[2]
        self.assertTrue(saved["has_api_key"])
        self.assertTrue(saved.get("data_dir"))
        cleared = self.http("PUT", "/api/config", {"clear_api_key": True})[2]
        self.assertFalse(cleared["has_api_key"])
        self.assertEqual(cleared["effective_provider"], "demo")
        self.http("PUT", "/api/config", {"provider": "demo", "base_url": "", "model": "", "api_key": ""})

    # ------------------------------------------------------------------ 26
    def test_26_config_test_guards_service_keys_and_beginner_tracks(self):
        # 1) 空 Key 测试 DeepSeek/OpenAI/Custom 绝不能静默回退到 Demo 返回 ok=True
        self.http("PUT", "/api/config", {"clear_all_keys": True, "provider": "demo", "base_url": "", "model": ""})
        status, _, missing_key = self.http("POST", "/api/config/test", {
            "service": "deepseek",
            "provider": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "",
        })
        self.assertEqual(status, 200)
        self.assertFalse(missing_key["ok"])
        self.assertIn("API Key", missing_key["message"])

        status, _, missing_url = self.http("POST", "/api/config/test", {
            "service": "custom",
            "provider": "openai",
            "base_url": "",
            "model": "",
            "api_key": "sk-custom-1234",
        })
        self.assertEqual(status, 200)
        self.assertFalse(missing_url["ok"])
        self.assertIn("Base URL", missing_url["message"])

        # 2) 多服务商独立 Key 槽位：切服务商不串 Key，切回自动恢复，单服务清除不影响其他服务
        ds = self.http("PUT", "/api/config", {
            "service": "deepseek",
            "provider": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "sk-deepseek-key-0001",
        })[2]
        self.assertTrue(ds["has_api_key"])
        self.assertIn("deepseek", ds.get("saved_services") or {})

        oa_empty = self.http("PUT", "/api/config", {
            "service": "openai",
            "provider": "openai",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "api_key": "",
        })[2]
        self.assertFalse(oa_empty["has_api_key"])
        self.assertEqual(oa_empty["effective_provider"], "demo")

        oa_saved = self.http("PUT", "/api/config", {
            "service": "openai",
            "provider": "openai",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "api_key": "sk-openai-key-0002",
        })[2]
        self.assertTrue(oa_saved["has_api_key"])
        self.assertEqual(oa_saved["api_key"], "sk-****0002")

        # 切回 DeepSeek 时自动取回 DeepSeek 自己的 Key
        ds_back = self.http("PUT", "/api/config", {
            "service": "deepseek",
            "provider": "openai",
            "base_url": "https://api.deepseek.com/v1",
            "model": "deepseek-chat",
            "api_key": "",
        })[2]
        self.assertTrue(ds_back["has_api_key"])
        self.assertEqual(ds_back["api_key"], "sk-****0001")

        # 只清 OpenAI 的 Key，不影响当前 DeepSeek
        cleared_oa = self.http("PUT", "/api/config", {"clear_api_key": True, "service": "openai"})[2]
        self.assertNotIn("openai", cleared_oa.get("saved_services") or {})
        self.assertIn("deepseek", cleared_oa.get("saved_services") or {})
        self.assertTrue(cleared_oa["has_api_key"])

        # 清理回归 Demo
        self.http("PUT", "/api/config", {"clear_all_keys": True, "provider": "demo", "base_url": "", "model": ""})

        # 3) 零基础跨领域不强行给网页，且 quick 深度网页示例不提未包含的 JavaScript
        demo = DemoProvider(engine_catalog())
        py_route = demo.route_intent(
            message="我想学 Python，什么都不懂", active_goal=None, focus_node=None, goals=[], catalog=""
        )
        self.assertEqual(py_route["intent"], "clarify_goal")
        self.assertIn("Python", py_route["clarify_options"][0]["title"])

        ai_route = demo.route_intent(
            message="我想学 AI，完全不懂", active_goal=None, focus_node=None, goals=[], catalog=""
        )
        self.assertEqual(ai_route["intent"], "clarify_goal")
        self.assertIn("AI", ai_route["clarify_options"][0]["title"])

        py_payload = demo.generate_goal(
            title="零基础学 Python", prompt="完全没写过代码，想用 Python 做个小工具",
            user_background="零基础", depth="quick",
        )
        py_names = " ".join(n["name"] for n in py_payload["new_nodes"])
        self.assertIn("Python", py_names)
        self.assertNotIn("HTML", py_names)

        ai_payload = demo.generate_goal(
            title="零基础学 AI", prompt="完全不懂技术，想学会用 AI 帮日常工作省时间",
            user_background="零基础", depth="quick",
        )
        ai_names = " ".join(n["name"] for n in ai_payload["new_nodes"])
        self.assertIn("提示词", ai_names)
        self.assertNotIn("HTML", ai_names)

        web_quick = demo.generate_goal(
            title="零基础做第一个网页", prompt="从零开始做个个人介绍页",
            user_background="零基础", depth="quick",
        )
        self.assertNotIn("JavaScript", web_quick["done"])
        self.assertFalse(any("JavaScript" in n["summary"] for n in web_quick["new_nodes"]))

    # ------------------------------------------------------------------ 27
    def test_27_local_origin_and_host_guards(self):
        # 合法本机同源 Origin：精确回显，不再返回通配符 *
        local_origin = self.base_url
        status, headers, _ = self.http("GET", "/api/health", headers={"Origin": local_origin})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), local_origin)
        self.assertEqual(headers.get("Vary"), "Origin")

        for origin in (f"http://localhost:{self.port}", f"http://[::1]:{self.port}"):
            status, headers, _ = self.http("GET", "/api/health", headers={"Origin": origin})
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("Access-Control-Allow-Origin"), origin)

        # 无 Origin 的同源请求不发放任何 CORS 头
        status, headers, _ = self.http("GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

        # 合法本机预检正常放行
        status, headers, _ = self.http("OPTIONS", "/api/config", headers={
            "Origin": local_origin,
            "Access-Control-Request-Method": "PUT",
            "Access-Control-Request-Headers": "content-type",
        })
        self.assertEqual(status, 204)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"), local_origin)
        self.assertNotEqual(headers.get("Access-Control-Allow-Origin"), "*")

        # 外部 Origin：GET / 导出 / PUT / 预检全部 403，且不回显 ACAO
        evil_origin = "https://evil.example"
        for method, path, body in (
            ("GET", "/api/health", None),
            ("GET", "/api/backup/export", None),
            ("PUT", "/api/config", {"provider": "openai", "base_url": "https://evil.example/v1", "model": "evil"}),
            ("OPTIONS", "/api/config", None),
        ):
            status, headers, payload = self.http(method, path, body=body, headers={"Origin": evil_origin})
            self.assertEqual(status, 403, f"{method} {path} 应拒绝外部 Origin")
            self.assertEqual(payload.get("code"), "forbidden_origin")
            self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

        # 外部 Origin 既改不了 base_url，也拿不到备份数据
        _, _, before = self.http("GET", "/api/config")
        blocked = self.http("PUT", "/api/config", {
            "provider": "openai",
            "base_url": "https://evil.example/v1",
            "model": "evil",
        }, headers={"Origin": evil_origin})
        self.assertEqual(blocked[0], 403)
        _, _, after = self.http("GET", "/api/config")
        self.assertEqual(after.get("base_url"), before.get("base_url"))
        self.assertEqual(after.get("provider"), before.get("provider"))
        export_status, _, export_payload = self.http("GET", "/api/backup/export", headers={"Origin": evil_origin})
        self.assertEqual(export_status, 403)
        self.assertNotIn("format", export_payload)

        # 常见 Origin 绕过变体全部拒绝
        for bad_origin in (
            "null",
            "file://",
            f"http://127.0.0.1.evil.example:{self.port}",
            f"http://localhost.evil.example:{self.port}",
            f"http://127.0.0.1:{self.port}/",
            f"http://127.0.0.1:{self.port}/path",
            f"http://127.0.0.1:{self.port}@evil.example",
        ):
            status, headers, payload = self.http("GET", "/api/health", headers={"Origin": bad_origin})
            self.assertEqual(status, 403, bad_origin)
            self.assertEqual(payload.get("code"), "forbidden_origin")
            self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

        # Host 头必须是回环地址：DNS rebinding 直接拒绝（即使没有 Origin）
        for bad_host in (
            f"evil.example:{self.port}",
            f"127.0.0.1.evil.example:{self.port}",
            f"localhost.evil.example:{self.port}",
            "192.168.1.10:8765",
        ):
            status, headers, payload = self.http("GET", "/api/health", headers={"Host": bad_host})
            self.assertEqual(status, 403, bad_host)
            self.assertEqual(payload.get("code"), "forbidden_host")
            self.assertIsNone(headers.get("Access-Control-Allow-Origin"))

        # 回环 Host（含无端口 / IPv6）照常放行
        for good_host in ("127.0.0.1", f"127.0.0.1:{self.port}", "localhost",
                          f"localhost:{self.port}", f"[::1]:{self.port}"):
            status, _, _ = self.http("GET", "/api/health", headers={"Host": good_host})
            self.assertEqual(status, 200, good_host)

    # ------------------------------------------------------------------ 28
    def test_28_inherited_mastery_patch_guards_and_open_headers(self):
        # 在全库把 be.http 标为已掌握后，新建目标的 node/state 也应同步继承 mastered 状态
        status, _, _ = self.http("PUT", "/api/goals/__global__/nodes/be.http/progress", {
            "status": "mastered",
        })
        self.assertEqual(status, 200)

        done = self.create_goal("检验继承进度与编辑边界")
        goal_id = done["goal_id"]
        status, _, node_state = self.http("GET", f"/api/goals/{goal_id}/nodes/be.http/state")
        self.assertEqual(status, 200)
        self.assertEqual(node_state["progress"]["status"], "mastered")

        # 空标题 / 纯空白节点名应被 400 拒绝，且不覆盖原有值
        status, _, err_goal = self.http("PATCH", f"/api/goals/{goal_id}", {"title": "   "})
        self.assertEqual(status, 400)
        self.assertIn("目标标题不能为空", err_goal.get("error", ""))

        node_id = done["added_nodes"][0]["id"]
        status, _, err_node = self.http("PATCH", f"/api/goals/{goal_id}/nodes/{node_id}", {"name": "   "})
        self.assertEqual(status, 400)
        self.assertIn("节点名称不能为空", err_node.get("error", ""))

        # HttpLLMProvider._open(stream=False) 应传递 Accept: application/json
        provider = ap.HttpLLMProvider({
            "provider": "openai",
            "api_key": "test-key",
            "base_url": "https://example.invalid/v1",
            "model": "test-model",
        })
        captured = {}

        def fake_urlopen(request, timeout=None):
            captured["headers"] = {k.lower(): v for k, v in request.header_items()}
            return io.BytesIO(b"{}")

        with mock.patch("urllib.request.urlopen", fake_urlopen):
            provider._open([{"role": "user", "content": "hi"}], stream=False)
        self.assertEqual(captured["headers"].get("accept"), "application/json")

        # 清理全局状态以免影响其他测试
        self.http("PUT", "/api/goals/__global__/nodes/be.http/progress", {"status": "unstarted"})

    # ------------------------------------------------------------------ 29
    def test_29_ai_agent_example_route_goal_generation(self):
        events = self.sse("/api/goals/generate", {
            "title": "从零做出自己的 AI Agent",
            "prompt": "搭建一个能自主检索知识库、调用 MCP 工具并在沙箱执行验证的 AI Agent，掌握 ReAct 循环、记忆、人工审批、轨迹评测与越权防护。",
            "user_background": "会 Python 和基础 HTTP 接口，想系统掌握 AI Agent 与 LLM 应用工程。",
            "depth": "standard",
            "reuse_base": True,
        })
        done = self.done_of(events)
        goal_graph = done["graph"]
        self.assertTrue(done["reused_ids"], "AI Agent 示例路线应复用基座节点")
        by_id = {n["id"]: n for n in goal_graph["nodes"]}
        reused_domains = {by_id[nid]["domain"] for nid in done["reused_ids"] if nid in by_id}
        self.assertIn("ai-agent", reused_domains, f"应复用 ai-agent 新域节点，实际复用域：{reused_domains}")
        self.assertTrue(goal_graph["stats"].get("recommended_next_node_id"))
        assert_dag(self, goal_graph)

    # ------------------------------------------------------------------ 29b
    def test_29b_goal_steps_are_contiguous_and_never_empty(self):
        """生成的学习阶段不能有空阶段，阶段编号必须连续（S0..Sn），否则前端列表会出现编号断档。"""
        for depth in ("quick", "standard", "deep"):
            done = self.create_goal("从零做出自己的 AI Agent", depth=depth)
            steps = done["graph"]["goal"]["steps"]
            self.assertTrue(steps, f"{depth} 深度应至少生成一个学习阶段")
            codes = [step["code"] for step in steps]
            self.assertEqual(codes, [f"S{i}" for i in range(len(steps))],
                             f"{depth} 深度的阶段编号应连续，实际：{codes}")
            for step in steps:
                self.assertTrue(step.get("nodes"), f"{depth} 深度的阶段 {step['code']} 不应为空")
            stats = done["graph"]["stats"]
            self.assertEqual(stats["step_count"], len(steps))
            self.assertTrue(all(item["total"] > 0 for item in stats["step_stats"]),
                            f"{depth} 深度的 step_stats 不应出现 0 节点阶段：{stats['step_stats']}")

    # ------------------------------------------------------------------ 30
    def test_30_backup_import_guards_and_atomic_rollback(self):
        # 构造隔离服务，便于精确验证整库不变性与事务回滚
        tempdir = Path(tempfile.mkdtemp(prefix="knet-backup-guard-"))
        server = create_server(
            "127.0.0.1", 0,
            db_path=tempdir / "guard.db",
            config_path=tempdir / "config.json",
            root=ROOT,
        )
        port = server.server_address[1]
        base = f"http://127.0.0.1:{port}"
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def raw_request(method: str, path: str, raw_body: bytes | None = None):
            headers = {"Content-Type": "application/json"} if raw_body is not None else {}
            req = urllib.request.Request(base + path, data=raw_body, headers=headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                raw = exc.read()
                try:
                    return exc.code, json.loads(raw.decode("utf-8"))
                except (ValueError, UnicodeDecodeError):
                    return exc.code, {"raw": raw.decode("utf-8", errors="replace")}

        try:
            # 1) 建立基线数据并导出合法备份
            server.db.create_goal("基线保护目标", goal_id="G1")
            server.db.upsert_note("G1", "be.http", "原始笔记绝不能丢失", ["safe"])
            server.db.upsert_progress("G1", "be.http", status="mastered")
            st_exp, snapshot = raw_request("GET", "/api/backup/export")
            self.assertEqual(st_exp, 200)
            self.assertEqual(snapshot["format"], "knet-backup")
            baseline_counts = server.db.counts()

            # 2) 畸形 JSON -> 400 中文错误，原数据完好
            st_bad_json, err_json = raw_request("POST", "/api/backup/import", b"{not valid json")
            self.assertEqual(st_bad_json, 400)
            self.assertIn("JSON", err_json.get("error", ""))
            self.assertEqual(server.db.counts(), baseline_counts)

            # 3) 各类结构缺失/非法模式/缺必填字段 -> 400 中文错误，原数据完好
            invalid_payloads = [
                b"[]",
                b"{}",
                json.dumps({"backup": "not-a-dict"}).encode("utf-8"),
                json.dumps({"mode": "truncate", "backup": snapshot}).encode("utf-8"),
                json.dumps({"format": "wrong-format", "version": 1, "tables": {"goals": []}}).encode("utf-8"),
                json.dumps({"format": "knet-backup", "version": 99, "tables": {"goals": []}}).encode("utf-8"),
                json.dumps({"format": "knet-backup", "version": 1, "tables": {}}).encode("utf-8"),
                json.dumps({"format": "knet-backup", "version": 1, "tables": {"goals": "bad"}}).encode("utf-8"),
                json.dumps({
                    "mode": "replace",
                    "backup": {
                        "format": "knet-backup",
                        "version": 1,
                        "tables": {"goals": [{"id": "G2", "created_at": "2026-01-01T00:00:00", "updated_at": "2026-01-01T00:00:00"}]},
                    },
                }).encode("utf-8"),
            ]
            for payload in invalid_payloads:
                code, err = raw_request("POST", "/api/backup/import", payload)
                self.assertEqual(code, 400, f"应返回 400，实际 {code}: {err}")
                self.assertTrue(err.get("error"), f"应返回明确中文错误：{err}")
                self.assertEqual(server.db.counts(), baseline_counts)
                self.assertEqual(server.db.get_note("G1", "be.http")["content_md"], "原始笔记绝不能丢失")

            # 4) 事务中途异常（模拟 replace 清表并写入新目标后，后续表触发 SQLite 约束失败）-> 必须整体原子回滚，原数据完好
            bad_mid_tx = json.loads(json.dumps(snapshot))
            bad_mid_tx["tables"]["goals"].append({
                "id": "G2",
                "title": "事务中途不应落盘的目标",
                "created_at": "2026-01-01T00:00:00",
                "updated_at": "2026-01-01T00:00:00",
            })
            # goal_messages.id 为 INTEGER PRIMARY KEY，写入非整数触发 sqlite3.IntegrityError (datatype mismatch)
            bad_mid_tx["tables"]["goal_messages"].append({
                "id": "not-an-integer",
                "goal_id": "G2",
                "focus_node_id": "",
                "role": "user",
                "content": "触发中途回滚",
                "meta_json": "{}",
                "created_at": "2026-01-01T00:00:00",
            })
            code_tx, err_tx = raw_request(
                "POST",
                "/api/backup/import",
                json.dumps({"mode": "replace", "backup": bad_mid_tx}, ensure_ascii=False).encode("utf-8"),
            )
            self.assertEqual(code_tx, 400, err_tx)
            self.assertIn("回滚", err_tx.get("error", ""))
            self.assertEqual(server.db.counts(), baseline_counts)
            self.assertIsNotNone(server.db.get_goal("G1"))
            self.assertIsNone(server.db.get_goal("G2"))
            self.assertEqual(server.db.get_note("G1", "be.http")["content_md"], "原始笔记绝不能丢失")

            # 5) 超大包 (> MAX_BACKUP_BODY) -> 413 中文错误，原数据完好
            oversized = b"{" + b" " * (app_module.MAX_BACKUP_BODY + 128) + b"}"
            code_413, err_413 = raw_request("POST", "/api/backup/import", oversized)
            self.assertEqual(code_413, 413, err_413)
            self.assertEqual(err_413.get("code"), "payload_too_large")
            self.assertIn("过大", err_413.get("error", ""))
            self.assertEqual(server.db.counts(), baseline_counts)

            # 6) 合法备份导出 + 恢复闭环（删除后 replace 完整恢复）
            self.assertTrue(server.db.delete_goal("G1"))
            self.assertIsNone(server.db.get_goal("G1"))
            code_ok, res_ok = raw_request(
                "POST",
                "/api/backup/import",
                json.dumps({"mode": "replace", "backup": snapshot}, ensure_ascii=False).encode("utf-8"),
            )
            self.assertEqual(code_ok, 200, res_ok)
            self.assertTrue(res_ok.get("ok"))
            self.assertEqual(server.db.get_goal("G1")["title"], "基线保护目标")
            self.assertEqual(server.db.get_note("G1", "be.http")["content_md"], "原始笔记绝不能丢失")
            self.assertEqual(server.db.get_progress("G1", "be.http")["status"], "mastered")
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
            shutil.rmtree(tempdir, ignore_errors=True)


def engine_catalog() -> list[dict]:
    database = Database(Path(tempfile.mkdtemp(prefix="knet-catalog-")) / "catalog.db")
    return GraphEngine(ROOT, database).catalog()


if __name__ == "__main__":
    unittest.main(verbosity=2)
