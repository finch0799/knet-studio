# knet · 执行锚点反推式知识网络

**简体中文** | [English](README.en.md)

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

> 从「做一个小程序上线」这样的交付物出发，反推链路上的技术，长成一棵**有层次、有关系、可校验**的知识树，再通过关联边扩展成网络。
>
> 骨架移植自 [cn-math-taxonomy](https://github.com/xiaoyang111222/cn-math-taxonomy)（只借结构，未复制其内容）。

![知识网络全景](docs/screenshot-map.png)

横轴＝域（14 条知识带，含全新 `AI Agent 与 LLM 工程` 域），纵轴＝层（越往下越基础），点大小≈被依赖数。浏览器打开 `web/graph.html` 可交互。

## 给普通用户：5 分钟上手

不懂技术也能用：

1. 拿到桌面包 `desktop/dist/knet-Studio-win-x64.zip`，**全部解压缩**；
2. 双击文件夹里的 `knet-studio.exe`（无需安装 Python / Node，不需要登录）；
3. 跟着第一次打开的新手引导，选「零基础先看示例」或写下自己的目标。

程序默认是**示例模式**（本地模板生成，不是真 AI）；右上角点「示例模式 · 接入真 AI」可按向导接入 DeepSeek 等真实模型。
全部学习数据只保存在程序目录的 `data/` 下，备份/恢复入口在「更多」菜单。

图文操作说明：[docs/08-小白使用说明.md](docs/08-小白使用说明.md)　·　桌面打包与数据说明：[desktop/README.md](desktop/README.md)

> 小白化改造的完整问题清单、做法与验证记录见 [docs/07-小白化改造清单.md](docs/07-小白化改造清单.md)。

---

## 它是什么

- **一套骨架**：稳定 ID → 维度坐标 → 可验收描述 → 先修 DAG → 权威来源 → 变体映射 → 校验，共 9 条可迁移原则。
- **一套方法**：锚点 → 阶段 → 功能节点 → 机制 → 理论的「反推三步法」，含 6 个算子和 8 条反模式。
- **一个实例**：316 个节点、594 条先修边、220 条关联边、4 个执行锚点，覆盖 AI Agent 与 LLM 工程、AI 应用、模型算法、端、云、数据、架构、安全、产品、设计、工程素养。
- **一套工具**：`knet.py` 负责解析、校验、统计、生成文档与可视化；`web/graph.html` 是零依赖的单文件图。

---

## 快速开始

### 方式一：运行交互式学习应用（推荐开发者）

```powershell
# Windows 一键启动（自动查找 Python 3.10+）
.\start_app.ps1 -OpenBrowser

# 或跨平台直接运行
python server/app.py --host 127.0.0.1 --port 8765
```

浏览器打开 `http://127.0.0.1:8765` 即可使用学习路径、知识地图、进度追踪、学习笔记与 AI 提问。

### 方式二：校验、编译数据与自动化测试

```bash
python tools/knet.py validate                      # 只校验源文件，打印错误与统计
python tools/knet.py check                         # 校验源文件并核对 data/*.json、web/graph.html 同步
python tools/knet.py build                         # 校验 + 生成 data/*.json、web/graph.html、docs/04
python -m unittest discover -s tests -v            # 运行数据完整性与后端全量回归测试
```

如需单独查看零依赖静态图谱，可直接用浏览器打开 `web/graph.html`（无需服务器、无外部依赖）。

> 任选一个 Python 3.10+ 解释器执行即可；DSH 环境里也可以直接用它的 runtime Python。

---

## 目录

```
knowledgeMap/
├─ docs/
│  ├─ 01-源仓库骨架解剖.md      # 实测 4,412 点 / 7,068 边 / 1,158 课标，拆出 9 条原则
│  ├─ 02-骨架迁移方案.md        # 字段映射、双图模型、目标元模型、校验规则对照
│  ├─ 03-锚点反推法.md          # 方法：三步法 / 6 算子 / 粒度 / 收敛 / 操作规程
│  ├─ 04-知识网络总览.md        # 自动生成：规模、分层、锚点覆盖、枢纽、最长链
│  ├─ 05-待决策与假设.md        # 我替你做的 8 个决定 + 5 个岔路 + 风险
│  ├─ 06-Agent树网学习系统设计.md # 交互式学习系统设计
│  ├─ 07-小白化改造清单.md      # 小白可用性问题清单、做法与验证
│  ├─ 08-小白使用说明.md        # 给普通用户的 5 分钟上手说明
│  └─ screenshot-map.png
├─ schema/knet.schema.json      # 元模型 JSON Schema（节点/边/锚点/整图）
├─ server/                      # 本地 HTTP 服务：REST + SSE + SQLite
├─ web/app/                     # Agent 学习界面（原生 HTML/CSS/ES Modules）
├─ desktop/                     # Windows 便携桌面版（Tauri v2）与打包脚本
├─ tests/                       # 后端自动化回归测试
├─ src/
│  ├─ nodes/*.knet              # 14 个域的人类可编辑源文件（含 ai-agent.knet）
│  ├─ anchors/*.knet            # 4 个执行锚点的交付链（含 A4 生产级 AI Agent）
│  └─ edges/rel.knet            # 跨域关联边
├─ tools/
│  ├─ knet.py                   # 编译器 + 校验器 + 文档生成器
│  └─ viewer_template.html      # 可视化模板
├─ data/                        # 编译产物：nodes / edges / anchors / graph / stats
├─ web/graph.html               # 可视化（自包含，可直接分享）
└─ analysis/                    # 源仓库探针脚本与实测报告
```

---

## 数据模型（简版）

节点：

```json
{
  "id": "be.idempotency",
  "name": "幂等设计",
  "kind": "capability", "layer": 2, "domain": "backend",
  "depth": 3, "level": 4, "vol": "stable",
  "summary": "同一请求执行多次与一次效果相同。",
  "why": "网络超时后客户端重试是常态，不幂等就会重复下单。",
  "cando": ["为下单接口设计幂等键与冲突返回", "说明为什么先查再写仍有并发漏洞"],
  "prereq": [{"id": "be.http", "strength": "hard"}, {"id": "cs.concurrency", "strength": "soft"}],
  "rel": [{"type": "contrast", "to": "be.retry"}],
  "anchors": ["A1:S4"],
  "sources": [{"title": "……", "confidence": "inferred"}]
}
```

边：先修 `{topicId, prerequisiteId, strength: hard|soft, reason?}`；关联 `{from, to, type}`，8 种类型
（`implements / alternative / part-of / uses / contrast / diagnoses / evolves / bridges`）。

完整字段与语义见 [02-骨架迁移方案](docs/02-骨架迁移方案.md)。

---

## 源文件格式（`.knet`）

```
### be.idempotency | 幂等设计
kind=capability layer=2 domain=backend depth=3 level=4 vol=stable
summary=同一请求执行多次与一次效果相同。
why=网络超时后客户端重试是常态，不幂等就会重复下单。
cando=为下单接口设计幂等键与冲突返回; 说明为什么先查再写仍有并发漏洞
prereq=be.http(hard); cs.concurrency(soft)
rel=contrast->be.retry
anchor=A1:S4
source=Idempotency-Key 规范|https://datatracker.ietf.org/doc/draft-ietf-httpapi-idempotency-key-header/|exact
```

- 一行可写多个 `key=value`，工具按已知字段名切分；
- `;` 分隔列表项（因此值里不要用 ASCII 分号）；
- `prereq=id(hard|soft)`，缺省 hard；`rel=type->id`；
- 编辑后跑 `build`，结构问题会立刻报错。

---

## 校验规则

| 规则 | 错误码 |
|---|---|
| 同一节点块字段重复定义拦截 | P11 |
| id 唯一、语义 ID 正则 | E01 / E02 |
| kind / layer / domain / vol 枚举合法、`depth`/`level` 范围 `1..5` 且层级与 kind 匹配 | E03 / E04 |
| 必填字段非空、`name` ≥ 2 字、`cando` 存在且每条 ≥ 4 字 | E05 / E20 |
| 先修边两端存在、无自环、无重复、无层级倒挂 | E06–E09 |
| **先修图无环**（DFS 三色） | E10 |
| 每个节点有先修或有 `root` 说明 | E11 |
| 无孤立节点 | E12 |
| 关联边类型合法、端点存在、无自环、无对称重复 | E13–E15 |
| 锚点唯一、阶段编号合法且 ≥ 3 阶段、引用存在、每阶段有节点 | E16 / E17 |
| L3/L4 必须有 source；`cando`/`anchors`/`aliases` 去重；source URL 仅允许 `http(s)://`；stack 字段完整 | E19 / E21–E23 |

本仓当前：**VALIDATION PASSED**（0 error，0 warning）且 `knet.py check` 产物完全同步。

---

## 统计（自动生成）

| 指标 | 值 |
|---|---:|
| 节点 | 316 |
| 先修边 | 594（hard 317 / soft 277） |
| 关联边 | 220 |
| 执行锚点 | 4（34 个阶段，覆盖率 100%） |
| 锚点可达 | 304 / 316（96%） |
| 连通分量 | 1 |
| 最长链 | 17 层 |
| 分层 | L1 10 / L2 214 / L3 47 / L4 45 |
| 时效 | stable 165 / slow 85 / fast 66 |

### 新增核心域：`ai-agent`（AI Agent 与 LLM 工程，36 节点）

围绕执行锚点 **A4（从零构建生产级 AI Agent）** 反推构建，完整覆盖 L1~L4：
- **上下文与提示契约**：Token 预算与上下文工程、系统提示词契约、Few-Shot/思维链、结构化输出校验与自愈修复；
- **工具协议与 Agentic RAG**：原子工具设计与并发幂等调度、MCP Server 与权限治理、BM25+向量混合索引与 RRF、重排过滤、Agentic RAG 主动检索；
- **记忆与编排内核**：短期检查点持久化、长期语义/情景记忆、长程上下文压缩接力、ReAct 循环、状态机与断点续跑、任务规划反思、人在回路审批（HITL）、多 Agent 委派与并行编排；
- **执行沙箱与生产运维**：容器/MicroVM 沙箱隔离、Coding Agent 工具链闭环、模型路由与 Prompt Caching、llama.cpp/vLLM 本地量化部署、OpenTelemetry GenAI 追踪、轨迹评测回归与纵深安全护栏；
- **机制与理论基石**：注意力衰减直觉、嵌入空间几何、工具调用对齐、前缀 KV 缓存、低比特量化带宽瓶颈、POMDP 决策过程与指令—数据信任边界不变量。

---

## 设计要点（为什么不是一张普通脑图）

1. **双图**：先修 DAG 负责「学什么」，关联图负责「选什么、怎么排障、和什么对照」。
2. **层级单调**：先修边只能指向同层或更深层，从结构上保证「从交付反推理论」。
3. **锚点倒排**：每个节点标 `A1:S3`，可以按交付阶段反查节点，也可以按节点反查服务对象。
4. **时效轴**：`vol=fast` 的 66 个节点就是季度复审队列。
5. **技术栈映射**：同一节点在不同栈里的落点，用 `stack` 字段表达，不复制节点。
6. **校验即产品**：改坏结构会立刻失败，不依赖人肉 review。

---

## 来源与许可

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

- **本项目代码采用 [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)**（`LicenseRef-MITNC-1.0`，Copyright (c) 2026 finch0799）。
- 结构思路参考：[cn-math-taxonomy](https://github.com/xiaoyang111222/cn-math-taxonomy)（CC BY-NC 4.0）。本项目**只借鉴其数据组织方式**，未复制其知识点、题目或课标文本；对上游作者致以署名与感谢，上游原创内容仍受 CC BY-NC 4.0 约束。
- 本仓节点内容为原创整理；`sources` 字段标注的是**该技术概念的权威出处**（RFC、论文、官方文档、经典教材），不是本项目的来源。
- 对外分发本项目代码请遵循 **MITNC-1.0**（对除 Anthropic 外的所有个人与实体保留 MIT 宽松权限）；如另行再分发上游内容，请遵守其 **CC BY-NC 4.0**。

---

## 已知限制

- 全部基座节点 `status: draft`，未做逐条外部核验（RFC/论文类除外）。
- L2 能力节点大多没有 `sources`（只对 L3/L4 强制）。
- 分类与软硬判定带有个人视角，需要你抽查校准。
- 纯静态图谱 `web/graph.html` 不含学习进度与练习功能；学习进度、笔记、自测题与目标规划请在交互式应用（`server/app.py` 或桌面版）中使用。
- 尚未做多语言（i18n）；移动端可浏览清单与提问面板，但图谱画布仍推荐桌面端体验。

决策与下一步见 [05-待决策与假设](docs/05-待决策与假设.md)。
