# 06 · Agent 驱动的树网知识学习系统设计（knet-agent）

> 将静态的 `knet` 知识图谱升级为**接入 Agent 的交互式树网学习系统**：
> 用户提出目标 → Agent 沿反推法往前扩散节点并融入知识网络 → 用户在树/网双视图中探索 → 对任意单个节点进行**提问、学习、记录**。

---

## 1. 设计目标与原则

1. **不破坏现有静态体系**：保留 `src/`、`data/`、`tools/knet.py` 与静态 `web/graph.html` 完整可用，且 `knet.py validate` 持续通过。
2. **基座 + 目标叠加层（Base + Goal Overlay）**：
   - 已有 `data/graph.json`（280 节点、472 先修边、164 关联边、3 锚点）作为**共享基座知识库**；
   - 每个用户目标生成一个独立的 **Goal Workspace**，既能**优先复用基座中已有节点 ID**，又能**按需生长新节点与新边**，天然形成「目标树嵌入知识网络」的树网结构。
3. **结构校验即护栏**：Agent 扩散产生的所有新节点与边，入库前必须经过与 `tools/knet.py` 同源的校验器（去重、防自环、先修 DAG 无环检测、合法 domain/layer/rel_type 规范化），杜绝无序脑图注水。
4. **真 Agent 接入 + 零门槛可运行**：
   - 原生支持 **OpenAI 兼容 API（DeepSeek / OpenAI / Ollama / 任意网关）** 与 **Anthropic 兼容 API**，全链路 SSE 流式响应；
   - 内置 **Demo 启发式模式**（未配置 API Key 时自动可用），可完整演示目标扩散、节点继续扩散、单节点流式问答与学习指南生成，同时便于自动化回归测试。
5. **零重型依赖、开箱即用**：
   - 后端纯 **Python 3.12 标准库**（`http.server.ThreadingHTTPServer` + `sqlite3` + `urllib.request`）；
   - 前端纯原生 **HTML / CSS / ES Modules + Canvas 2D**（复用并升级 `tools/viewer_template.html` 的 Neo4j 风格力导向图 + 可折叠树 + 合并 DAG 树引擎），无需 `npm install` 或打包构建。

---

## 2. 系统架构

```mermaid
flowchart LR
    U["用户浏览器 (web/app)"] <-->|"REST JSON + SSE 流"| S["本地服务 (server/app.py)"]
    S --> GE["图引擎与校验器 (server/graph_engine.py)"]
    S --> AP["Agent Provider (server/agent_provider.py)"]
    S --> DB[("SQLite (workspace/knet_agent.db)")]
    GE -->|"只读加载基座"| BASE[("data/graph.json")]
    AP -->|"OpenAI / Anthropic SSE"| LLM["外部大模型 API"]
    AP -->|"无 Key 降级"| DEMO["内置 Demo Provider"]
```

### 目录结构

```text
knowledgeMap/
├─ docs/
│  └─ 06-Agent树网学习系统设计.md
├─ server/
│  ├─ __init__.py
│  ├─ app.py               # HTTP 服务、静态托管、REST API、SSE 流式接口
│  ├─ db.py                # SQLite 初始化、Goal/节点叠加层/聊天/学习进度/笔记 CRUD
│  ├─ graph_engine.py      # 基座图加载、Goal 叠加层合并、knet 规范化与无环校验
│  ├─ agent_provider.py    # OpenAI 兼容 SSE / Anthropic SSE / Demo Provider + JSON 修复解析
│  └─ prompts.py           # 目标扩散、单节点扩散(WHY/HOW/ALT/FAIL)、单节点提问、学习指南 Prompt
├─ web/
│  ├─ graph.html           # 原静态图谱（保持不动）
│  └─ app/
│     ├─ index.html        # 主界面框架
│     ├─ styles.css        # 延续 knet 视觉语言（暗色/亮色主题）
│     ├─ api.js            # REST + SSE 流式封装
│     ├─ graph_canvas.js   # 树网画布引擎（全景力导向图 + 可折叠树 + 合并 DAG + 掌握度/笔记/AI 徽章）
│     ├─ workbench.js      # 右侧单节点 4-Tab 工作台（概览与扩散 / 提问 / 学习 / 记录）
│     └─ main.js           # 全局状态、目标列表与新建弹窗、Agent 设置弹窗、Markdown 导出
├─ tests/
│  └─ test_server.py       # 后端 API、校验器、SSE、持久化、导出自动化测试
├─ workspace/              # 运行期数据（首次启动自动创建，存放 knet_agent.db 与 config.json）
└─ start_app.ps1           # Windows 一键启动脚本（自动定位本机 Python 3.12）
```

---

## 3. 数据模型设计（SQLite：`workspace/knet_agent.db`）

### 3.1 `goals`（用户目标 / 树网工作区）
| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | TEXT PK | 如 `G1`、`G2`（自增编号） |
| `title` | TEXT | 用户提出的目标标题（如「上线一个带 RAG 的客服助手」） |
| `prompt` | TEXT | 用户的完整目标描述与约束 |
| `user_background` | TEXT | 用户当前水平/已有背景（可选） |
| `story` | TEXT | Agent 提炼的一句话交付故事 |
| `done` | TEXT | Agent 提炼的可验收判据 |
| `non_goals_json` | TEXT | JSON 数组：明确不做事项 |
| `steps_json` | TEXT | JSON 数组：`[{code:"S0", label:"...", goal:"...", nodes:["id1",...]}]` |
| `root_node_ids_json` | TEXT | JSON 数组：直接挂在目标下的起始节点 ID |
| `created_at` / `updated_at` | TEXT | ISO 时间戳 |

### 3.2 `goal_nodes`（目标内由 Agent 新生成的节点）
| 字段 | 类型 | 说明 |
|---|---|---|
| `goal_id` | TEXT | 所属目标 ID |
| `node_id` | TEXT | 语义 ID（与基座冲突时自动去重复用或加前缀规范化） |
| `data_json` | TEXT | 符合 `knet` Schema 的节点 JSON（`id, name, kind, layer, domain, depth, level, vol, summary, why, cando, anchors, sources, stack, aliases`） |
| `origin` | TEXT | `agent_goal` / `agent_expand` / `manual` |
| `created_at` | TEXT | ISO 时间戳 |
- 主键：`(goal_id, node_id)`。

### 3.3 `goal_edges`（目标内由 Agent 新生成的先修边与关联边）
| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | INTEGER PK | 自增 |
| `goal_id` | TEXT | 所属目标 ID |
| `edge_kind` | TEXT | `prereq` 或 `rel` |
| `from_id` | TEXT | `prereq` 时为 `topicId`；`rel` 时为 `from` |
| `to_id` | TEXT | `prereq` 时为 `prerequisiteId`；`rel` 时为 `to` |
| `strength_or_type` | TEXT | `prereq` 时为 `hard`/`soft`；`rel` 时为 8 种 `REL_TYPES` |
| `reason` | TEXT | 边说明（为什么依赖/关联） |
| `created_at` | TEXT | ISO 时间戳 |
- 唯一约束：`(goal_id, edge_kind, from_id, to_id, strength_or_type)`。

### 3.4 `node_progress`（单节点学习状态与验收勾选）
| 字段 | 类型 | 说明 |
|---|---|---|
| `goal_id` | TEXT | 目标 ID（全库视图使用 `__global__`） |
| `node_id` | TEXT | 节点 ID |
| `status` | TEXT | `unstarted` / `learning` / `mastered` / `skipped` |
| `cando_checked_json` | TEXT | JSON 数组：已勾选的 `cando` 索引或文本 |
| `custom_cando_json` | TEXT | JSON 数组：用户追加的自定义验收项 |
| `study_guide_md` | TEXT | Agent 生成并缓存的结构化学习指南 + 自测题 |
| `updated_at` | TEXT | ISO 时间戳 |
- 主键：`(goal_id, node_id)`。

### 3.5 `node_notes`（单节点学习记录）
| 字段 | 类型 | 说明 |
|---|---|---|
| `goal_id` | TEXT | 目标 ID（全库视图使用 `__global__`） |
| `node_id` | TEXT | 节点 ID |
| `content_md` | TEXT | Markdown 笔记正文 |
| `tags_json` | TEXT | JSON 数组：标签 |
| `updated_at` | TEXT | ISO 时间戳 |
- 主键：`(goal_id, node_id)`。

### 3.6 `node_messages`（单节点提问对话历史）
| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | INTEGER PK | 自增 |
| `goal_id` | TEXT | 目标 ID |
| `node_id` | TEXT | 节点 ID |
| `role` | TEXT | `user` / `assistant` |
| `content` | TEXT | Markdown 内容 |
| `created_at` | TEXT | ISO 时间戳 |

---

## 4. 核心 API 契约

### 4.1 配置与健康检查
- `GET /api/health` → `{ok: true, base_nodes: 280, provider: "demo"|"openai"|"anthropic", model: "..."}`
- `GET /api/config` → 返回当前 Agent 配置（`api_key` 脱敏为 `sk-****1234` 形式 + `has_api_key: bool`）
- `PUT /api/config` → 更新 `{provider, base_url, api_key, model, temperature}` 并保存到 `workspace/config.json`（若 `api_key` 为空或脱敏占位则保留原 Key）
- `POST /api/config/test` → 测试连通性，返回 `{ok, latency_ms, message}`

### 4.2 图谱与目标工作区
- `GET /api/graph` → 返回基础全库图（包含 `__global__` 下的用户掌握度/笔记摘要）
- `GET /api/goals` → 返回所有目标列表，附带统计（`node_count`, `agent_node_count`, `mastered_count`, `learning_count`, `note_count`）
- `GET /api/goals/{goal_id}/graph` → 返回**合并后的目标树网数据**：
  - `goal`（含 `steps`、`story`、`done`、`non_goals`）
  - `nodes`（基座节点 + 目标新节点，标注 `_origin: "base"|"agent"`、`_in_goal: true|false`、`_progress`、`_has_note`、`_msg_count`）
  - `prereq`、`rel`（合并去重后的双图边，标注 `_origin`）
  - `anchors`（将本目标作为 `G{n}` 锚点放在首位，同时保留基座锚点）
  - `stats`（目标节点数、复用基座节点数、新增节点数、掌握进度）
- `DELETE /api/goals/{goal_id}` → 删除目标及其关联数据

### 4.3 Agent 扩散接口（SSE 流式 `text/event-stream`）
- `POST /api/goals/generate`
  - 请求：`{title, prompt, user_background?, depth?: "quick"|"standard"|"deep", reuse_base?: true}`
  - SSE 事件流：
    - `event: stage` → `{step, message}`（如「解析目标边界」「匹配基座 280 节点」「生成阶段与能力节点」「执行 knet 无环校验」）
    - `event: delta` → `{text}`（可选流式思考/进度预览）
    - `event: done` → `{goal_id, summary, reused_ids, added_nodes, added_edges, validation_warnings, graph}`
    - `event: error` → `{message}`
- `POST /api/goals/{goal_id}/expand`
  - 请求：`{node_id, operator: "why"|"how"|"alt_fail"|"custom", instruction?, count?: 3}`
    - `why`：往前扩散前置依赖（学会/做到它之前必须先掌握什么？向更深层 L2→L3→L4 扩散）
    - `how`：向落地步骤/子能力拆解（具体要拆成哪些可执行节点？）
    - `alt_fail`：横向成网（替代方案 `alternative`、易混对照 `contrast`、故障排障 `diagnoses`）
    - `custom`：按用户自定义指令围绕该节点扩散
  - SSE 事件流：`stage` → `delta` → `done`（返回新增/复用节点与边、校验报告、更新后的 `graph`）

### 4.4 单节点：提问 · 学习 · 记录
- `GET /api/goals/{goal_id}/nodes/{node_id}/state`
  - 一次拉取该节点的 `{progress, note, messages}`
- `POST /api/goals/{goal_id}/nodes/{node_id}/chat`（SSE 流式）
  - 请求：`{message, quick_action?}`
  - 自动注入上下文：当前 Goal 目标与完成判据、当前节点定义/why/cando、上游目标节点、直接先修与横向关联、用户当前笔记与掌握状态。
  - SSE 事件：`delta` `{text}` → `done` `{user_message, assistant_message}`
- `DELETE /api/goals/{goal_id}/nodes/{node_id}/chat` → 清空该节点对话历史
- `PUT /api/goals/{goal_id}/nodes/{node_id}/progress`
  - 请求：`{status?, cando_checked?, custom_cando?}` → 返回更新后的 `progress` 与目标进度统计
- `POST /api/goals/{goal_id}/nodes/{node_id}/study-guide`（SSE 流式）
  - 让 Agent 基于当前目标与节点生成结构化学习卡（核心心智模型、最小实战步骤、常见踩坑、自测检验题），流式输出并缓存到 `node_progress.study_guide_md`
- `PUT /api/goals/{goal_id}/nodes/{node_id}/note`
  - 请求：`{content_md, tags?}` → 保存并返回 `note`
- `POST /api/goals/{goal_id}/nodes/{node_id}/note/append`
  - 请求：`{snippet_md}` → 一键把 Agent 回答摘录追加到该节点笔记中
- `GET /api/goals/{goal_id}/export/markdown`
  - 导出当前目标树结构、每个节点掌握状态、`cando` 完成情况与用户笔记为单个结构化 Markdown 文件（`Content-Disposition: attachment`）

---

## 5. 前端交互与视觉设计（`web/app/`）

1. **顶部栏（Topbar）**：
   - 品牌 `knet · Agent 知识树网` + 当前工作区统计
   - **目标切换器下拉框**（切换「我的目标树」或「全库 280 节点」+ 进度徽章）+ 醒目的 **「＋ 新建目标」** 主按钮
   - 视图切换：`🌳 目标树`（目标默认态）/ `✦ 树网全景`（支持「仅看当前目标子网」与「融入全库知识网」切换）
   - 全局搜索 `/`、主题切换（暗色/亮色）、**「⚙ Agent 设置」**（状态指示灯：绿色=已配置真实模型 / 琥珀色=Demo 模式）、**「↓ 导出笔记」**
2. **画布视觉增强（基于 `viewer_template.html` 引擎升级）**：
   - 保留所有已有流畅交互：缩放/拖拽/固定、平滑 Hover Spotlight、回溯树折叠/展开、合并共用(DAG)、双向路径追踪、两点寻路；
   - **新增树网与学习状态可视化**：
     - 节点外圈/徽章呈现学习进度：`已掌握`（翠绿描边+✓）、`学习中`（天蓝脉冲环）、`未开始`（默认）、`跳过`（低透明度）；
     - 节点角标显示 `✨`（Agent 新扩散节点）、`📝`（有笔记）、`💬`（有提问记录）；
     - 目标根（L0 金色节点）显示整体进度百分比（如 `35%`）；
     - 树视图下每个节点卡片底部/右侧支持快捷触发 **「✨ 扩散」**，或点击节点立即在右侧工作台操作。
3. **右侧单节点 4-Tab 工作台（`workbench.js`，宽 440px，可收起）**：
   - 头部固定区：节点名称、语义 ID、L 层/域/时效/来源（基座/Agent）徽章 + **学习状态快速切换胶囊**（未开始/学习中/已掌握/跳过）
   - **Tab 1 · 概览 & 扩散**：
     - 「✨ Agent 往前扩散」卡片：3 个一键算子按钮（`往前追问先修 WHY` / `拆解落地步骤 HOW` / `横向对比与排障 ALT/FAIL`）+ 自定义扩散输入框 + 实时流式进度条；
     - 原有节点信息：`是什么`、`为什么在这条链上`、`最深学习链`、`直接先修`、`可解锁`、`横向关联`、`技术栈落点`、`来源`。
   - **Tab 2 · 提问（Agent 导师）**：
     - 快捷提问胶囊（`通俗讲懂`、`忽略会踩什么坑`、`结合目标怎么落地`、`出一道实操题`）；
     - 流式 Markdown 对话列表（支持标题/列表/行内代码/代码块安全渲染，防 XSS）；
     - 每条 Agent 回复下方提供 **「📌 存入笔记」**（一键追加并提示成功）和 **「🌿 以此继续扩散节点」**；
     - 底部输入框（Enter 发送，Shift+Enter 换行）+ 清空会话按钮。
   - **Tab 3 · 学习**：
     - 交互式 `cando` 验收勾选清单（勾选后实时同步保存并更新画布进度）+ 添加自定义验收项；
     - **「✨ 生成结构化学习指南与自测题」**按钮（流式生成并持久缓存，支持重新生成）；
     - **「下一步建议学习」**：自动计算该节点未掌握的直接先修节点，点击直接跳转学习。
   - **Tab 4 · 记录（Markdown 笔记）**：
     - 编辑 / 预览切换 + 标签输入 + 自动保存状态指示（`已保存 HH:MM:SS`）；
     - 展示所有从「提问」一键摘录过来的内容，可自由整理。
4. **新建目标弹窗（Goal Creation Modal）**：
   - 目标标题 + 目标详细说明 + 当前背景/已会技能（可选）+ 扩散深度选择（快速骨架 / 标准链路 / 深度拆解）+ 预设示例模板一键填入；
   - 提交后展示**实时 SSE 扩散进度面板**（显示当前阶段、复用了哪些基座节点、新生成了哪些节点），完成后自动切换到新目标的 `🌳 目标树` 视图并适配居中。
5. **Agent 配置弹窗（Settings Modal）**：
   - Provider 选择：`Demo 离线体验模式` / `OpenAI 兼容（DeepSeek / OpenAI / Ollama 等）` / `Anthropic 兼容`；
   - 快捷预设一键填 Base URL（如 DeepSeek `https://api.deepseek.com/v1`、OpenAI `https://api.openai.com/v1`、Ollama `http://localhost:11434/v1`）；
   - Base URL、API Key（密码框，留空不覆盖已有 Key）、Model 名称、测试连接按钮。

---

## 6. Agent 结构化扩散协议与校验护栏

Agent 生成/扩散节点时，要求返回严格 JSON（若返回 Markdown 包裹则由后端自动提取并容错解析）：

```json
{
  "story": "一句话交付故事（仅新建目标时）",
  "done": "可验收完成判据（仅新建目标时）",
  "non_goals": ["不做项1", "不做项2"],
  "steps": [
    {"code": "S0", "label": "阶段名", "goal": "阶段产出", "nodes": ["be.http", "custom.rag-eval"]}
  ],
  "reused_nodes": ["be.http", "db.vector"],
  "new_nodes": [
    {
      "id": "ai.rag.chunk-eval",
      "name": "分块质量评估",
      "kind": "capability",
      "layer": 2,
      "domain": "ai-app",
      "depth": 3,
      "level": 3,
      "vol": "fast",
      "summary": "评估文档切片粒度对召回率与上下文噪声的影响。",
      "why": "分块过碎会丢失语义，过大则稀释检索精度并拉高延迟。",
      "cando": ["用 20 条真实问答对比 3 种分块大小的 Recall@5", "定位并修复跨段落被切断的召回失败案例"],
      "prereq": [{"id": "db.vector", "strength": "hard", "reason": "需理解向量相似度检索机制"}],
      "rel": [{"type": "diagnoses", "to": "ai.rag"}]
    }
  ],
  "new_edges": [
    {"edge_kind": "prereq", "from_id": "ai.rag.chunk-eval", "to_id": "db.vector", "strength_or_type": "hard", "reason": "..."}
  ]
}
```

### 后端入库校验与自动修复（`server/graph_engine.py`）
1. **ID 规范化**：不合 `^[a-z][a-z0-9]*(?:[.-][a-z0-9]+)*$` 的 ID 自动清洗；若与基座节点同 ID 或同名同义则自动复用基座节点，避免重复造点；
2. **字段补全与枚举校验**：`domain`、`layer`、`kind`、`vol` 不合法时规范回落并记录 warning；保证 `summary`/`why`/`cando` 非空；
3. **无自环与先修 DAG 无环检查**：每条新增 `prereq` 边逐条试插并做可达性检测，若会形成环路则自动降级为 `rel` (`bridges`) 或丢弃并记录 warning，**严格保证先修图永远是 DAG**；
4. **层级单调性检查**：若 `prereq` 出现层级倒挂（L3 依赖 L2），自动调整方向或降级为 `rel` 并记录 warning。

---

## 7. 验收标准

1. **静态兼容**：原有 `python tools/knet.py validate` 保持 `VALIDATION PASSED`（0 error）。
2. **后端自动化测试**：`tests/test_server.py` 全部通过，覆盖：
   - 健康检查、配置保存与脱敏、图谱加载；
   - Demo 模式下 `POST /api/goals/generate`（SSE 完整流式事件 + 复用基座节点 + 新建节点入库）；
   - `POST /api/goals/{id}/expand`（`why` / `how` / `alt_fail` / `custom` 节点扩散 + DAG 防环校验）；
   - 单节点流式提问 (`chat`) + 对话持久化 + 一键摘录到笔记 (`note/append`)；
   - 学习进度更新 (`progress`) + 学习指南流式生成与缓存 (`study-guide`)；
   - 笔记保存与读取 (`note`) + Markdown 全量导出 (`export/markdown`)；
   - OpenAI/Anthropic SSE 解析单元测试（模拟流式响应，无需真实 API Key）。
3. **端到端交互与视觉验收**：
   - 本地启动 `server/app.py` 后访问 `http://127.0.0.1:8765/` 无任何 JS Console 报错与 404；
   - 页面可完成：新建目标 → 观察流式扩散 → 在树视图与全景网视图间无缝切换 → 点击任意节点 → 发起继续扩散 → 进行提问并一键存笔记 → 勾选 `cando` 并标记已掌握（画布实时显示掌握徽章与进度更新）→ 编辑并预览笔记 → 导出 Markdown。
