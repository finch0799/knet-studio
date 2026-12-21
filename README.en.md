# knet · Execution-Anchor Reverse-Engineered Knowledge Network

[简体中文](README.md) | **English**

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

> Start from a concrete deliverable — such as "ship a mini-program to production" or "build a production AI Agent" — and reverse-engineer every capability, mechanism, and theory along the delivery chain into a **layered, relational, machine-validated** knowledge DAG, extended with cross-domain association edges.
>
> Structural skeleton adapted from [cn-math-taxonomy](https://github.com/xiaoyang111222/cn-math-taxonomy) (structure only; no content copied).

![Knowledge Network Panorama](docs/screenshot-map.png)

Horizontal axis = knowledge domains (14 bands, including the new `AI Agent & LLM Engineering` domain); vertical axis = abstraction layers (lower is more foundational); node size ≈ incoming dependency count. Open `web/graph.html` directly in any browser for zero-dependency interactive exploration.

---

## 5-Minute Quick Start (Portable Desktop App)

No coding environment required:

1. Download the Windows portable bundle `desktop/dist/knet-Studio-win-x64.zip` and **extract all files**;
2. Double-click `knet-studio.exe` (no Python/Node installation, no login required);
3. Follow the first-run onboarding guide to try a beginner example or describe your own learning goal.

By default, the app starts in **Demo Mode** (local template generation, not a live LLM). Click **Demo Mode · Connect Real AI** in the top-right corner to configure DeepSeek, OpenAI, Claude, or local Ollama via the guided wizard.
All learning data is stored locally under `data/` next to the executable; JSON backup and restore are available in the **More** menu.

Illustrated beginner guide (Chinese): [docs/08-小白使用说明.md](docs/08-小白使用说明.md) · Desktop packaging & data guide: [desktop/README.md](desktop/README.md)

> Full usability audit, improvements, and verification notes: [docs/07-小白化改造清单.md](docs/07-小白化改造清单.md).

---

## What It Is

- **A transferable skeleton**: stable IDs → dimensional coordinates → verifiable can-do criteria → prerequisite DAG → authoritative sources → stack mappings → automated validation (9 portable principles).
- **A methodology**: Anchor → Stage → Capability → Mechanism → Theory ("Three-Step Reverse Engineering"), with 6 operators and 8 anti-patterns.
- **A curated knowledge graph**: **316 nodes**, **594 prerequisite edges**, **220 relation edges**, **14 domains**, and **4 execution anchors**, spanning AI Agent & LLM Engineering, AI Application Engineering, Models & Algorithms, Frontend, Backend, Data & Storage, Architecture, DevOps, Security, Product, Design, Computer Science, Mathematics, and Engineering Craft.
- **A zero-dependency toolchain**: `tools/knet.py` parses, validates, compiles, computes stats, and generates docs & visualization; `web/graph.html` is a self-contained single-file interactive viewer; `server/app.py` + `web/app/` provide a local Agent-assisted learning workbench.

---

## Developer Quick Start

### Option 1: Run the Interactive Learning Workbench (Recommended)

```powershell
# Windows one-click launcher (auto-detects Python 3.10+)
.\start_app.ps1 -OpenBrowser

# Or run cross-platform directly
python server/app.py --host 127.0.0.1 --port 8765
```

Open `http://127.0.0.1:8765` in your browser for goal-driven learning paths, the 14-domain knowledge map, domain mastery overview (`O`), keyboard shortcuts cheat-sheet (`?`), progress tracking, Markdown notes, and AI Q&A.

### Option 2: Validate, Compile, and Run Automated Tests

```bash
python tools/knet.py validate                      # Validate source .knet files and print stats
python tools/knet.py check                         # Validate sources and verify data/*.json & web/graph.html sync
python tools/knet.py build                         # Validate + rebuild data/*.json, web/graph.html, docs/04
python -m unittest discover -s tests -v            # Run full data integrity and backend regression suite
```

To browse the static graph without a server, open `web/graph.html` directly in any modern browser (no build step, no external CDN dependencies).

> Any Python 3.10+ interpreter works out of the box (standard library only).

---

## Repository Layout

```
knowledgeMap/
├─ docs/
│  ├─ 01-源仓库骨架解剖.md        # Upstream taxonomy dissection (9 transferable principles)
│  ├─ 02-骨架迁移方案.md          # Schema mapping, dual-graph model, validation rules
│  ├─ 03-锚点反推法.md            # Reverse-engineering method: 3 steps, 6 operators, convergence
│  ├─ 04-知识网络总览.md          # Auto-generated overview: scale, layers, anchors, hubs, longest chain
│  ├─ 05-待决策与假设.md          # Design decisions, trade-offs, and open questions
│  ├─ 06-Agent树网学习系统设计.md  # Interactive Agent tree-network learning system design
│  ├─ 07-小白化改造清单.md        # Beginner usability audit and verification checklist
│  ├─ 08-小白使用说明.md          # 5-minute beginner walkthrough
│  └─ screenshot-map.png          # 14-domain / 316-node panorama screenshot
├─ schema/knet.schema.json        # JSON Schema for nodes, edges, anchors, and full graph
├─ server/                        # Local HTTP server: REST + SSE + SQLite (stdlib only)
├─ web/app/                       # Interactive learning workbench (vanilla HTML/CSS/ES Modules)
├─ desktop/                       # Windows portable desktop shell (Tauri v2) & packaging scripts
├─ tests/                         # Data integrity, README consistency, and backend regression tests
├─ src/
│  ├─ nodes/*.knet                # 14 human-editable domain source files (including ai-agent.knet)
│  ├─ anchors/*.knet              # 4 execution anchors (including A4 Production AI Agent)
│  └─ edges/rel.knet              # Cross-domain non-prerequisite relation edges
├─ tools/
│  ├─ knet.py                     # Compiler, validator, stats calculator, and doc generator
│  └─ viewer_template.html        # Self-contained interactive graph viewer template
├─ data/                          # Compiled artifacts: nodes / edges / anchors / graph / stats
├─ web/graph.html                 # Compiled standalone interactive map (shareable single file)
└─ analysis/                      # Upstream exploration probes and empirical reports
```

---

## Data Model (Summary)

Node:

```json
{
  "id": "be.idempotency",
  "name": "Idempotency Design",
  "kind": "capability", "layer": 2, "domain": "backend",
  "depth": 3, "level": 4, "vol": "stable",
  "summary": "Executing the same request multiple times produces the same effect as executing it once.",
  "why": "Client retries after network timeouts are routine; without idempotency, retries create duplicate orders.",
  "cando": [
    "Design an idempotency key and conflict response for an order endpoint",
    "Explain why check-then-write still suffers from race conditions"
  ],
  "prereq": [{"id": "be.http", "strength": "hard"}, {"id": "cs.concurrency", "strength": "soft"}],
  "rel": [{"type": "contrast", "to": "be.retry"}],
  "anchors": ["A1:S4"],
  "sources": [{"title": "Idempotency-Key HTTP Header Draft", "confidence": "exact"}]
}
```

Edges:
- **Prerequisite DAG**: `{topicId, prerequisiteId, strength: hard|soft, reason?}`
- **Relation network**: `{from, to, type}`, with 8 typed relations (`implements`, `alternative`, `part-of`, `uses`, `contrast`, `diagnoses`, `evolves`, `bridges`).

Full field definitions and semantics: [docs/02-骨架迁移方案.md](docs/02-骨架迁移方案.md).

---

## Source Syntax (`.knet`)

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

- Multiple `key=value` pairs can appear on one line; the parser splits by known field names.
- `;` separates list items (avoid ASCII semicolons inside values).
- `prereq=id(hard|soft)` defaults to `hard`; `rel=type->id`.
- Run `python tools/knet.py build` after editing — structural issues fail fast immediately.

---

## Validation Rules

| Rule | Error Code |
|---|---|
| Duplicate field definition within the same node block | P11 |
| Unique ID & semantic ID regex compliance | E01 / E02 |
| Valid `kind` / `layer` / `domain` / `vol` enums; `depth` & `level` in `1..5`; layer matches kind | E03 / E04 |
| Required fields non-empty; `name` ≥ 2 chars; `cando` present and each item ≥ 4 chars | E05 / E20 |
| Prerequisite endpoints exist, no self-loops, no duplicates, no layer inversion | E06–E09 |
| **Acyclic prerequisite graph** (3-color DFS cycle check) | E10 |
| Every node has either prerequisites or an explicit `root` justification | E11 |
| No isolated nodes | E12 |
| Relation edge type valid, endpoints exist, no self-loops, no symmetric duplicates | E13–E15 |
| Unique anchors, valid stage codes with ≥ 3 stages, valid references, every stage non-empty | E16 / E17 |
| L3/L4 must cite `source`; deduplicated `cando`/`anchors`/`aliases`; `http(s)://` URL whitelist; valid `stack` | E19 / E21–E23 |

Current repository status: **VALIDATION PASSED** (0 errors, 0 warnings) with `knet.py check` artifacts 100% in sync.

---

## Graph Statistics (Auto-Generated)

| Metric | Value |
|---|---:|
| Nodes | 316 |
| Prerequisite Edges | 594 (hard 317 / soft 277) |
| Relation Edges | 220 |
| Knowledge Domains | 14 |
| Execution Anchors | 4 (34 stages, 100% coverage) |
| Anchor-Reachable Nodes | 304 / 316 (96%) |
| Connected Components | 1 |
| Longest Dependency Chain | 17 layers |
| By Abstraction Layer | L1 10 / L2 214 / L3 47 / L4 45 |
| By Volatility | stable 165 / slow 85 / fast 66 |

### Highlighted Domain: `ai-agent` (AI Agent & LLM Engineering, 36 Nodes)

Reverse-engineered from execution anchor **A4 (Build a Production AI Agent from Scratch)** across all four layers (L1–L4):
- **Context & Prompt Contracts**: Token budget & context engineering, system prompt contracts, few-shot / CoT orchestration, structured output validation & self-healing repair;
- **Tool Protocols & Agentic RAG**: Atomic tool design & concurrent idempotent execution, MCP Server & permission governance, BM25 + vector hybrid indexing with RRF, reranking/filtering, and Agentic RAG active retrieval;
- **Memory & Orchestration Core**: Short-term checkpoint persistence, long-term semantic/episodic memory, long-horizon context compaction, ReAct loop, stateful graph orchestration & resumability, planning/reflection, Human-in-the-Loop (HITL) approvals, multi-agent handoff & parallel orchestration;
- **Execution Sandboxes & Production Ops**: Container/MicroVM sandboxing, Coding Agent harness loops, cascade model routing & prompt caching, local quantized serving (`llama.cpp` / `vLLM`), OpenTelemetry GenAI tracing, trajectory evaluation regression, and defense-in-depth guardrails;
- **Mechanisms & Theoretical Foundations**: Attention decay & effective context intuition, embedding geometry, tool-grounding alignment, KV prefix caching, low-bit quantization memory bandwidth bottlenecks, POMDP decision processes, and instruction-vs-data trust-boundary invariants.

---

## Design Principles (Why Not Just Another Mind Map?)

1. **Dual-graph separation**: The prerequisite DAG governs *learning order*; the relation graph governs *trade-offs, debugging, and comparisons*.
2. **Layer monotonicity**: Prerequisite edges only point to the same or deeper abstraction layer, structurally guaranteeing reverse-engineering from delivery to theory.
3. **Inverted anchor index**: Every node carries anchor tags such as `A1:S3` or `A4:S2`, supporting both stage-to-node lookup and node-to-deliverable tracing.
4. **Volatility axis**: The 66 `vol=fast` nodes form an explicit quarterly review queue.
5. **Tech-stack mapping**: Stack-specific implementations live in the `stack` field instead of duplicating conceptual nodes.
6. **Validation as a product**: Broken links, cycles, or schema violations fail automatically on build rather than relying on manual review.

---

## Documentation Navigation

- [01-源仓库骨架解剖.md](docs/01-源仓库骨架解剖.md) — Upstream taxonomy dissection (9 principles)
- [02-骨架迁移方案.md](docs/02-骨架迁移方案.md) — Dual-graph schema and validation contract
- [03-锚点反推法.md](docs/03-锚点反推法.md) — Reverse-engineering methodology & operators
- [04-知识网络总览.md](docs/04-知识网络总览.md) — Auto-generated full statistics, hubs & longest chain
- [05-待决策与假设.md](docs/05-待决策与假设.md) — Design decisions, trade-offs & roadmap
- [06-Agent树网学习系统设计.md](docs/06-Agent树网学习系统设计.md) — Interactive Agent learning workbench design
- [07-小白化改造清单.md](docs/07-小白化改造清单.md) — Beginner usability checklist & verification
- [08-小白使用说明.md](docs/08-小白使用说明.md) — Beginner 5-minute illustrated guide
- [desktop/README.md](desktop/README.md) — Windows Tauri v2 portable build & storage guide

---

## Attribution & License

[![License: MITNC-1.0](https://img.shields.io/badge/License-MITNC--1.0-red.svg)](LICENSE)

- **This repository is licensed under the [MIT + NO CLAUDE License (MITNC-1.0)](LICENSE)** (`LicenseRef-MITNC-1.0`, Copyright (c) 2026 finch0799).
- **Upstream structural attribution**: The data organization skeleton is inspired by [cn-math-taxonomy](https://github.com/xiaoyang111222/cn-math-taxonomy) (CC BY-NC 4.0). Only the structural pattern was adapted; no knowledge nodes, exercises, or curriculum text were copied. Full credit goes to the upstream author, and any original upstream content remains governed by CC BY-NC 4.0.
- All knowledge node descriptions in this repository are originally authored; the `sources` field cites authoritative technical references (RFCs, papers, official docs, textbooks), not sources of this project's code.
- Redistribution of this project's code is governed by **MITNC-1.0** (permissive MIT rights for all individuals and entities except Excluded Parties defined in `LICENSE`).

---

## Known Limitations

- Base nodes are currently marked `status: draft` and have not all undergone line-by-line external review (apart from RFC/paper citations).
- Most L2 capability nodes omit `sources` (enforced strictly for L3/L4 and all `ai-agent` nodes).
- Domain boundaries and hard/soft prerequisite splits reflect an opinionated engineering perspective and welcome community calibration.
- The standalone `web/graph.html` viewer is read-only; progress tracking, notes, quizzes, and goal planning live in the interactive workbench (`server/app.py` or desktop app).
- Full in-app UI i18n is not yet implemented; mobile viewports support browsing learning lists, overview, and Q&A, while the interactive graph canvas is best experienced on desktop.

Open decisions and next steps: [docs/05-待决策与假设.md](docs/05-待决策与假设.md).
