"""knet-agent —— Agent 驱动的树网知识学习系统后端。

纯 Python 3.12 标准库实现：
    db.py             SQLite 持久化
    graph_engine.py   基座图加载、目标叠加层合并、knet 规范化与 DAG 校验
    prompts.py        结构化 Agent Prompt
    agent_provider.py OpenAI / Anthropic / Demo Provider + JSON 容错解析
    app.py            ThreadingHTTPServer + REST + SSE + 静态托管
"""

__all__ = ["db", "graph_engine", "prompts", "agent_provider", "app"]
__version__ = "1.0.0"
