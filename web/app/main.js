/**
 * main.js —— knet-agent 主应用：目标切换、新建目标流式弹窗、Agent 设置、
 * 视图/范围切换、搜索、主题、Markdown 导出与全局状态协调。
 */

import { api, ApiError, escapeHtml } from "./api.js";
import { GraphCanvas } from "./graph_canvas.js";
import { Workbench } from "./workbench.js";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

const state = {
  goals: [],
  activeGoalId: null,
  goal: null,
  graph: null,
  baseGraph: null,
  health: null,
  config: null,
  view: "tree",
  scope: "goal",
  treeDepthPref: 1,
  theme: localStorage.getItem("knet.theme") || "dark",
  newDepth: "standard",
  goalStreaming: false,
  goalRefreshTimer: null,
  searchResults: [],
  searchIndex: 0,
};

let canvas = null;
let workbench = null;

const EXAMPLES = {
  rag: {
    title: "上线一个带 RAG 的客服助手",
    prompt: "用公司产品文档和 FAQ 做知识库，回答必须引用来源，不能编造；先支持网页端，2 周内上线，日活 500 以内。",
    background: "会 Python 和基础后端，没做过 RAG，需要从检索、分块、评估一路补齐。",
    depth: "standard",
  },
  mp: {
    title: "上线一个 AI 拍照识菜小程序",
    prompt: "用户拍照上传菜品图片，识别菜名并给出热量与做法；需要登录、上传、AI 调用、结果页、分享与审核上线。",
    background: "会前端，不熟小程序云开发与内容安全。",
    depth: "standard",
  },
  split: {
    title: "把单体订单服务拆成可灰度发布的微服务",
    prompt: "现有单体包含订单、库存、支付，先拆订单服务；要求双写迁移、灰度发布、可回滚，P95 延迟不退化。",
    background: "有后端经验，做过数据库迁移，没主导过服务拆分。",
    depth: "deep",
  },
};

// ===========================================================================
// Boot
// ===========================================================================
async function boot() {
  initCanvas();
  bindCanvasInteractions();
  initWorkbench();
  if (new URLSearchParams(location.search).has("debug")) {
    window.__knetDebug = { get canvas() { return canvas; }, get workbench() { return workbench; }, get state() { return state; } };
  }
  bindTopbar();
  bindStage();
  bindSearch();
  bindTreebar();
  bindSettingsModal();
  bindEditModals();
  applyTheme(state.theme);
  window.addEventListener("resize", () => canvas.resize());

  const [healthResult, configResult, goalsResult, graphResult] = await Promise.allSettled([
    api.getHealth(),
    api.getConfig(),
    api.getGoals(),
    api.getGraph(),
  ]);
  if (healthResult.status === "fulfilled") state.health = healthResult.value;
  if (configResult.status === "fulfilled") {
    state.config = configResult.value;
    workbench.setThinkingMode(state.config.thinking_mode || "auto");
  }
  else notify("读取 Agent 配置失败：" + configResult.reason.message, "error");
  if (goalsResult.status === "fulfilled") state.goals = goalsResult.value.goals || [];
  else notify("读取目标列表失败：" + goalsResult.reason.message, "error");
  if (graphResult.status === "fulfilled") state.baseGraph = graphResult.value;

  renderGoalSelect();
  renderAgentStatus();
  if (state.goals.length) {
    const stored = localStorage.getItem("knet.activeGoal");
    const goal = state.goals.find(item => item.id === stored) || state.goals[state.goals.length - 1];
    try {
      await loadGoal(goal.id);
    } catch (error) {
      notify(error.message, "error");
      await loadBaseGraph();
    }
  } else {
    await loadBaseGraph();
  }
}

function initCanvas() {
  canvas = new GraphCanvas($("#c"), {
    tipElement: $("#tip"),
    onSelect: (id) => {
      workbench.setNode(id, state.graph);
      refreshNodeDock(id);
    },
    onAnchor: (anchor) => {
      if (!anchor) return;
      hideNodeDock();
      const isGoal = state.goal && anchor.id === state.goal.id;
      state.view = "tree";
      canvas.openTree("ANCHOR:" + anchor.id, isGoal ? { smartInitial: true } : { depth: 1 });
      updateViewButtons();
      scheduleCanvasResize(true);
    },
    onChange: (viewState) => updateFromCanvas(viewState),
    onLeafExpand: (id) => {
      workbench.setNode(id, state.graph);
      workbench.expandNode("why");
    },
    onNotice: (message, kind) => notify(message, kind || "warn"),
  });
}

// ===========================================================================
// Canvas floating dock + context menu
// ===========================================================================
const STATUS_TEXT = { unstarted: "未学", learning: "在学", mastered: "已会", skipped: "跳过" };

function nodeFor(id) {
  return (state.graph && state.graph.nodes || []).find(node => node.id === id) || null;
}

function refreshNodeDock(id = canvas?.state?.sel) {
  const dock = $("#node-dock");
  if (!dock) return;
  if (!id || String(id).startsWith("ANCHOR:") || !canvas) {
    hideNodeDock();
    return;
  }
  if (canvas.state.mode === "tree") {
    const item = canvas.treeItemFor(id);
    if (!item || item.isStep) {
      hideNodeDock();
      return;
    }
  }
  const node = nodeFor(id);
  if (!node) {
    hideNodeDock();
    return;
  }
  const graphMode = canvas.state.mode !== "tree";
  const treeItem = canvas.treeItemFor(id);
  const atRoot = canvas.isTreeRoot(id);
  const actions = graphMode
    ? `<button data-dock-action="tree">🌳 展开学习树</button>
       ${state.goal && !state.goal.isGlobal
         ? '<button data-dock-action="why">✨ 补前置</button>'
         : '<button data-dock-action="plan">🎯 规划路线</button>'}`
    : `${atRoot ? "" : '<button data-dock-action="tree">🔍 只看此节点树</button>'}
       ${treeItem && treeItem.hasChildren ? `<button data-dock-action="branch">${treeItem.collapsed ? "📂 展开" : "📂 收起"}分支</button>` : ""}`;
  dock.innerHTML = `<span class="dock-name" title="${escapeHtml(node.name)}">${escapeHtml(node.name)}</span>
    ${actions}
    <button class="dock-close" data-dock-action="close" title="收起">✕</button>`;
  dock.classList.add("show");
  dock.dataset.nodeId = id;
}

function hideNodeDock() {
  $("#node-dock")?.classList.remove("show");
}

function openNodeTree(id) {
  if (!id) return;
  state.view = "tree";
  canvas.openTree(id, { depth: 3, smartInitial: false });
  workbench.setNode(id, state.graph);
  updateViewButtons();
  scheduleCanvasResize(true);
  hideNodeDock();
}

function applyTreeDepth(depth) {
  state.treeDepthPref = Number(depth) || 1;
  $$(".depth-btns [data-depth]").forEach(item => {
    item.classList.toggle("active", Number(item.dataset.depth) === state.treeDepthPref);
  });
  canvas.setTreeExpandDepth(state.treeDepthPref);
}

async function quickSetStatus(nodeId, status) {
  if (!nodeId || !state.goal) return;
  const scope = state.activeGoalId || "__global__";
  try {
    const response = await api.updateProgress(scope, nodeId, { status });
    const node = nodeFor(nodeId);
    if (node) node._progress = response.progress;
    canvas.refreshProgress(nodeId, response.progress);
    if (workbench && workbench.nodeId === nodeId) {
      workbench.progress = response.progress;
      workbench._updateStatusPills();
    }
    if (state.goal.stats && response.stats) {
      state.goal.stats = response.stats;
      state.graph.stats = response.stats;
      const listed = state.goals.find(item => item.id === state.activeGoalId);
      if (listed) listed.stats = response.stats;
      updateTopStats();
      updateFromCanvas(canvas.getViewState());
      renderGoalSelect();
    }
    notify(`已标记为「${STATUS_TEXT[status] || status}」`, "success");
  } catch (error) {
    notify(error.message, "error");
  }
}

function closeContextMenu() {
  const menu = $("#ctx-menu");
  menu?.classList.remove("open");
  if (menu) menu.innerHTML = "";
}

function contextHeader(title, subtitle) {
  return `<div class="ctx-head"><b>${escapeHtml(title)}</b>${subtitle ? `<small>${escapeHtml(subtitle)}</small>` : ""}</div>`;
}

function contextButton(action, label, attrs = "", extra = "") {
  return `<button data-ctx-action="${action}" ${attrs} class="${extra}">${label}</button>`;
}

function openContextMenu(event, target) {
  const menu = $("#ctx-menu");
  if (!menu) return;
  const isGraph = canvas.state.mode !== "tree";
  let html = "";
  if (target.kind === "node" && target.node) {
    const node = target.node;
    const domain = node.domain_name || node.domain || "";
    const status = (node._progress && node._progress.status) || "unstarted";
    const inTarget = state.goal && !state.goal.isGlobal;
    const external = inTarget && node._in_goal === false;
    html += contextHeader(node.name, `${domain}${node.layer != null ? ` · L${node.layer}` : ""}`);
    html += contextButton("study", "📖 学懂它", `data-node-id="${escapeHtml(node.id)}"`);
    html += contextButton("ask", "💬 问 AI：用大白话讲懂", `data-node-id="${escapeHtml(node.id)}"`);
    html += contextButton("note", "📝 记笔记", `data-node-id="${escapeHtml(node.id)}"`);
    html += '<div class="ctx-sep"></div>';
    html += contextButton("tree", "🌳 以它为起点展开学习树", `data-node-id="${escapeHtml(node.id)}"`);
    if (inTarget) {
      html += contextButton("why", "⬅ 补前置基础", `data-node-id="${escapeHtml(node.id)}"`);
      html += contextButton("how", "➡ 拆实操步骤", `data-node-id="${escapeHtml(node.id)}"`);
    } else {
      html += contextButton("plan", "🎯 以它规划学习路线", `data-node-id="${escapeHtml(node.id)}"`);
    }
    if (isGraph) html += contextButton("path", "📍 两点寻路（选终点看路径）", `data-node-id="${escapeHtml(node.id)}"`);
    if (external) html += contextButton("attach", "＋ 加入当前目标", `data-node-id="${escapeHtml(node.id)}"`);
    html += '<div class="ctx-sep"></div><div class="ctx-tags">';
    html += Object.entries(STATUS_TEXT).map(([key, label]) =>
      `<button data-ctx-status="${key}" data-node-id="${escapeHtml(node.id)}" class="${key === status ? "active" : ""}">${label}</button>`).join("");
    html += "</div>";
    if (inTarget && node._in_goal) {
      html += '<div class="ctx-sep"></div>';
      html += contextButton("edit", "✎ 编辑节点", `data-node-id="${escapeHtml(node.id)}"`);
      html += contextButton("remove", "🗑 移出当前目标", `data-node-id="${escapeHtml(node.id)}"`, "danger");
    }
  } else if (target.kind === "stage" && target.item) {
    const item = target.item;
    html += contextHeader(item.label || "学习阶段", "学习阶段");
    html += contextButton("stage-toggle", "📂 展开 / 收起此阶段", `data-stage-key="${escapeHtml(item.key)}"`);
    html += contextButton("stage-focus", "🎯 聚焦本阶段第一个未学节点", `data-stage-key="${escapeHtml(item.key)}"`);
    html += contextButton("stage-ask", "💬 问 AI：这一阶段怎么学最省力？", `data-stage-key="${escapeHtml(item.key)}"`);
  } else {
    html += contextHeader(isGraph ? "知识全景" : "学习路线", "画布操作");
    html += contextButton("center", "⌖ 居中适配视图");
    if (isGraph) {
      html += contextButton("switch-tree", "🕸 切换为学习路线");
      html += contextButton("toggle-rel", "✨ 显示/隐藏横向关联线");
      if (canvas.hasPinned()) html += contextButton("unpin", "↺ 恢复自动排布");
    } else {
      html += contextButton("depth-1", "📁 仅看阶段");
      html += contextButton("depth-2", "📂 展开节点");
      html += contextButton("depth-99", "🌳 全部展开");
      if (state.goal && !state.goal.isGlobal && !canvas.isTreeRoot("ANCHOR:" + state.goal.id)) {
        html += contextButton("home", "🏠 回到目标主树");
      }
    }
    html += '<div class="ctx-sep"></div>';
    html += contextButton("theme", document.body.classList.contains("light") ? "☾ 切换暗色外观" : "☀ 切换亮色外观");
  }
  menu.innerHTML = html;
  menu.classList.add("open");
  const rect = menu.getBoundingClientRect();
  let x = event.clientX;
  let y = event.clientY;
  if (x + rect.width > window.innerWidth - 8) x = window.innerWidth - rect.width - 8;
  if (y + rect.height > window.innerHeight - 8) y = window.innerHeight - rect.height - 8;
  menu.style.left = `${Math.max(8, x)}px`;
  menu.style.top = `${Math.max(8, y)}px`;
}

async function focusWorkbench(nodeId, tab) {
  if (!nodeId) return;
  if (workbench.nodeId === nodeId) workbench.setTab(tab);
  else await workbench.setNode(nodeId, state.graph, { tab });
}

async function handleContextAction(action, button) {
  const nodeId = button.dataset.nodeId || "";
  const node = nodeFor(nodeId);
  if (action === "study") await focusWorkbench(nodeId, "study");
  else if (action === "note") await focusWorkbench(nodeId, "note");
  else if (action === "ask") {
    await focusWorkbench(nodeId, "chat");
    if (node) workbench._sendWorkspace(`请用大白话讲懂「${node.name}」，我完全是新手。`);
  } else if (action === "tree") openNodeTree(nodeId);
  else if (action === "why") {
    await focusWorkbench(nodeId, "chat");
    workbench.expandNode("why");
  } else if (action === "how") {
    await focusWorkbench(nodeId, "chat");
    workbench.expandNode("how");
  } else if (action === "plan" && node) {
    workbench.createGoal(`学习并落地「${node.name}」`, `围绕「${node.name}」建立一条可验收的学习路线。`);
  } else if (action === "path") {
    canvas.selectNode(nodeId, { center: false });
    canvas.startPathFrom(nodeId);
    updateFromCanvas(canvas.getViewState());
  } else if (action === "attach" && node) attachNodeToGoal(node);
  else if (action === "edit" && node) openNodeEdit(node);
  else if (action === "remove" && node) removeNodeFromGoal(node);
  else if (action === "stage-toggle") {
    canvas.toggleBranchByKey(button.dataset.stageKey);
  } else if (action === "stage-focus") {
    const item = canvas.treeLayout.items.find(candidate => candidate.key === button.dataset.stageKey);
    const ids = (item && item.step && item.step.nodes) || [];
    const first = ids.find(id => {
      const candidate = nodeFor(id);
      return candidate && (candidate._progress || {}).status !== "mastered";
    }) || ids[0];
    if (first) navigateToNode(first);
    else notify("这个阶段还没有节点", "warn");
  } else if (action === "stage-ask") {
    const item = canvas.treeLayout.items.find(candidate => candidate.key === button.dataset.stageKey);
    const ids = (item && item.step && item.step.nodes) || [];
    const first = ids[0];
    if (first) {
      await focusWorkbench(first, "chat");
      workbench._sendWorkspace(`「${item.label}」这一阶段怎么学最省力？请按先后顺序给我一条最短路径。`);
    }
  } else if (action === "center") canvas.fitCurrent(true);
  else if (action === "switch-tree") {
    state.view = "tree";
    const anchorId = (state.graph && state.graph.anchors && state.graph.anchors[0] && state.graph.anchors[0].id)
      || (state.goal && state.goal.id) || "A1";
    canvas.openTree("ANCHOR:" + anchorId, { smartInitial: true });
    updateViewButtons();
    scheduleCanvasResize(true);
  } else if (action === "toggle-rel") canvas.toggleEdge("rel");
  else if (action === "unpin") canvas.unpinAll();
  else if (action.startsWith("depth-")) applyTreeDepth(Number(action.split("-")[1]));
  else if (action === "home" && state.goal && !state.goal.isGlobal) {
    state.view = "tree";
    canvas.openTree("ANCHOR:" + state.goal.id, { smartInitial: true });
    updateViewButtons();
    scheduleCanvasResize(true);
  } else if (action === "theme") applyTheme(document.body.classList.contains("light") ? "dark" : "light");
}

function bindCanvasInteractions() {
  const cv = $("#c");
  $("#node-dock")?.addEventListener("click", event => {
    const button = event.target.closest("[data-dock-action]");
    if (!button) return;
    event.stopPropagation();
    const action = button.dataset.dockAction;
    const id = $("#node-dock").dataset.nodeId;
    if (action === "close") hideNodeDock();
    else if (action === "tree") openNodeTree(id);
    else if (action === "why") workbench.expandNode("why");
    else if (action === "branch") {
      const item = canvas.treeItemFor(id);
      if (item) {
        canvas.toggleBranchByKey(item.key);
        refreshNodeDock(id);
      }
    } else if (action === "plan") {
      const node = nodeFor(id);
      if (node) workbench.createGoal(`学习并落地「${node.name}」`, `围绕「${node.name}」建立一条可验收的学习路线。`);
    }
  });
  cv?.addEventListener("contextmenu", event => {
    event.preventDefault();
    event.stopPropagation();
    const point = canvas.mousePos(event);
    openContextMenu(event, canvas.hitTarget(point.x, point.y));
  });
  $("#ctx-menu")?.addEventListener("click", event => {
    event.stopPropagation();
    const status = event.target.closest("[data-ctx-status]");
    if (status) {
      closeContextMenu();
      quickSetStatus(status.dataset.nodeId, status.dataset.ctxStatus);
      return;
    }
    const button = event.target.closest("[data-ctx-action]");
    if (!button) return;
    closeContextMenu();
    handleContextAction(button.dataset.ctxAction, button).catch(error => notify(error.message, "error"));
  });
  document.addEventListener("click", event => {
    if (!event.target.closest("#ctx-menu")) closeContextMenu();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape") closeContextMenu();
  });
  cv?.addEventListener("wheel", closeContextMenu, { passive: true });
  cv?.addEventListener("mousedown", event => {
    if (event.button === 0) closeContextMenu();
  });
  window.addEventListener("resize", closeContextMenu);
}

function initWorkbench() {
  workbench = new Workbench($("#workbench"), {
    onClose: () => {
      workbench.setCollapsed(true);
      updatePanelButton();
      scheduleCanvasResize();
    },
    onNavigate: (id) => navigateToNode(id),
    onProgress: (nodeId, progress, stats) => {
      canvas.refreshProgress(nodeId, progress);
      const node = state.graph && state.graph.nodes.find(item => item.id === nodeId);
      if (node) node._progress = progress;
      if (state.goal && stats) {
        state.goal.stats = stats;
        const listed = state.goals.find(item => item.id === state.activeGoalId);
        if (listed) listed.stats = stats;
        if (state.graph) state.graph.stats = stats;
        updateTopStats();
        updateFromCanvas(canvas.getViewState());
        renderGoalSelect();
        workbench.updateGraph(state.graph);
        scheduleGoalRefresh();
      }
    },
    onGraphRefresh: (graph, meta) => handleGraphRefresh(graph, meta),
    onWorkspaceGraph: (goalId, graph, meta) => applyWorkspaceGraph(goalId, graph, meta),
    onGoalCreated: async (goalId) => {
      await refreshGoals();
      await loadGoal(goalId);
    },
    onNavigateGoal: async (goalId) => {
      if (!goalId) return;
      if (goalId === "__global__") await loadBaseGraph();
      else await loadGoal(goalId);
    },
    onHighlightDomain: (domain) => {
      if (domain) canvas.highlightDomain(domain);
    },
    onFocusRoot: (node) => {
      if (!node) return;
      state.view = "tree";
      canvas.openTree(node.id, { depth: 2 });
      workbench.setNode(node.id, state.graph);
      updateViewButtons();
      scheduleCanvasResize(true);
    },
    onEditGoal: (goal) => openGoalEdit(goal),
    onDeleteGoal: () => deleteCurrentGoal(),
    onEditNode: (node) => openNodeEdit(node),
    onRemoveNode: (node) => removeNodeFromGoal(node),
    onAttachNode: (node) => attachNodeToGoal(node),
    onCreateGoalFromNode: (node) => {
      if (!node) return;
      workbench.createGoal(
        `学习并落地「${node.name}」`,
        `从${node._origin === "agent" ? "当前目标节点" : "全库节点"} ${node.id}（${node.name}）出发，补全它在真实项目中的先修、落地步骤与验收标准。`,
      );
    },
    onFlags: (nodeId, flags) => {
      canvas.refreshFlags(nodeId, flags);
      const node = state.graph && state.graph.nodes.find(item => item.id === nodeId);
      if (node) {
        if (flags._has_note != null) node._has_note = flags._has_note;
        if (flags._msg_count != null) node._msg_count = flags._msg_count;
      }
      scheduleGoalRefresh();
    },
    onThinkingChange: (config) => {
      if (config) state.config = config;
      renderAgentStatus();
    },
    notify: (message, kind) => notify(message, kind),
  });
  bindWorkbenchResizer();
  updatePanelButton();
}

function bindWorkbenchResizer() {
  const resizer = $("#wb-resizer");
  const panel = $("#workbench");
  const work = $("#work");
  if (!resizer || !panel || !work) return;
  const clamp = (w) => Math.max(320, Math.min(760, Math.round(w)));
  let width = 400;
  // 宽度统一记录在 #work 的 --wb-w 上：面板、收起把手与折叠态共用同一变量
  const applyWidth = (value) => {
    width = clamp(value);
    work.style.setProperty("--wb-w", `${width}px`);
    // 清掉旧版本遗留的内联宽度，避免它覆盖 --wb-w 导致拖拽锁死
    if (panel.style.width) panel.style.width = "";
  };
  const saved = Number(localStorage.getItem("knet.wbWidth"));
  if (saved >= 320 && saved <= 760) applyWidth(saved);
  resizer.addEventListener("mousedown", event => {
    if (workbench && workbench.collapsed) return;
    event.preventDefault();
    resizer.classList.add("dragging");
    document.body.classList.add("wb-resizing");
    const onMove = (e) => {
      applyWidth(window.innerWidth - e.clientX);
      if (canvas) canvas.resize();
    };
    const onUp = () => {
      resizer.classList.remove("dragging");
      document.body.classList.remove("wb-resizing");
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
      if (width >= 320 && width <= 760) localStorage.setItem("knet.wbWidth", String(width));
      if (canvas) canvas.resize();
    };
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
  });
}

// ===========================================================================
// Graph loading
// ===========================================================================
async function loadGoal(goalId) {
  const graph = await api.getGoalGraph(goalId);
  state.graph = graph;
  state.goal = graph.goal;
  if (state.goal && graph.stats) state.goal.stats = graph.stats;
  state.activeGoalId = goalId;
  state.view = "tree";
  state.scope = "goal";
  localStorage.setItem("knet.activeGoal", goalId);
  workbench.setGoal(graph.goal, graph);
  workbench.setNode(null, graph);
  workbench.setCollapsed(false);
  updatePanelButton();
  canvas.clearAll();
  canvas.setGraphData(graph, { initial: true, fit: false });
  canvas.setDomains([...new Set(graph.nodes.map(node => node.domain).filter(Boolean))]);
  canvas.openTree("ANCHOR:" + goalId, { smartInitial: true });
  canvas.setScope("goal");
  renderGoalSelect();
  renderGraphBar();
  updateTopStats();
  updateViewButtons();
  updateScopeButtons();
  scheduleCanvasResize(true);
  updateFromCanvas(canvas.getViewState());
}

function globalGoal(graph = null) {
  const stats = graph && graph.stats ? graph.stats : {};
  return {
    id: "__global__",
    title: "全库知识网",
    isGlobal: true,
    prompt: "浏览并学习共享基座中的 280 个知识节点",
    story: "以全库 280 节点作为共享知识基座，先建立全局认知，再把单个节点挂到自己的目标树上。",
    done: "能解释所选节点的核心机制、先修与可验收动作，并决定是否把它纳入一个具体目标。",
    non_goals: [
      "全库模式不直接扩散新节点，扩散请先创建或选择一个目标",
      "不把全库浏览记录冒充成某个目标的完成进度",
    ],
    steps: [],
    root_node_ids: [],
    stats,
  };
}

async function loadBaseGraph() {
  if (!state.baseGraph) state.baseGraph = await api.getGraph();
  state.graph = state.baseGraph;
  state.goal = globalGoal(state.graph);
  state.activeGoalId = null;
  localStorage.removeItem("knet.activeGoal");
  workbench.setGoal(state.goal, state.graph);
  workbench.setNode(null, state.graph);
  workbench.setCollapsed(false);
  updatePanelButton();
  canvas.setGraphData(state.graph, { initial: true, fit: false });
  canvas.setDomains([...new Set(state.graph.nodes.map(node => node.domain).filter(Boolean))]);
  canvas.clearAll();
  state.view = "graph";
  state.scope = "all";
  canvas.setMode("graph");
  canvas.setScope("all");
  canvas.fit();
  renderGoalSelect();
  renderGraphBar();
  updateTopStats();
  updateViewButtons();
  updateScopeButtons();
  scheduleCanvasResize(true);
}

async function handleGraphRefresh(graph, meta) {
  if (!graph) return;
  state.graph = graph;
  state.goal = graph.goal;
  if (state.goal && graph.stats) state.goal.stats = graph.stats;
  canvas.setGraphData(graph, { initial: false, fit: false });
  workbench.updateGraph(graph);
  updateTopStats();
  renderGraphBar();
  renderGoalSelect();
  const added = (meta && meta.added_nodes) || [];
  if (added.length) {
    if (canvas.state.mode === "graph") {
      canvas.focusNode(added[0].id, { select: false });
    } else {
      canvas.fitCurrent(true);
    }
  } else {
    canvas.fitCurrent(true);
  }
  scheduleGoalRefresh();
}

function applyWorkspaceGraph(goalId, graph, meta = {}) {
  if (!graph) return;
  if (goalId && goalId !== state.activeGoalId && goalId !== "__global__") {
    loadGoal(goalId).catch(error => notify(error.message, "error"));
    return;
  }
  state.graph = graph;
  state.goal = graph.goal || state.goal;
  if (state.goal && graph.stats) state.goal.stats = graph.stats;
  if ((meta.added_edges || []).some(edge => edge.edge_kind === "rel")) {
    canvas.state.showRel = true;
  }
  canvas.setGraphData(graph, { initial: false, fit: false });
  workbench.updateGraph(graph);
  updateTopStats();
  renderGraphBar();
  renderGoalSelect();
  if ((meta.added_nodes || []).length) {
    if (canvas.state.mode === "graph") canvas.focusNode(meta.added_nodes[0].id, { select: false });
    else canvas.fitCurrent(true);
  }
  scheduleGoalRefresh();
}

function scheduleGoalRefresh() {
  if (state.goalRefreshTimer) clearTimeout(state.goalRefreshTimer);
  state.goalRefreshTimer = setTimeout(async () => {
    state.goalRefreshTimer = null;
    try {
      const response = await api.getGoals();
      state.goals = response.goals || state.goals;
      renderGoalSelect();
    } catch {
      // 静默：不打断当前交互
    }
  }, 650);
}

// ===========================================================================
// Topbar & navigation
// ===========================================================================
function bindTopbar() {
  $("#btn-home")?.addEventListener("click", () => {
    if (state.goal && !state.goal.isGlobal) {
      state.view = "tree";
      canvas.openTree("ANCHOR:" + state.goal.id, { smartInitial: true });
      workbench.setNode(null, state.graph);
      updateViewButtons();
      scheduleCanvasResize(true);
    } else {
      state.view = "graph";
      canvas.setMode("graph");
      canvas.fit();
      workbench.setNode(null, state.graph);
      updateViewButtons();
      scheduleCanvasResize(true);
    }
  });
  $("#btn-view-tree")?.addEventListener("click", () => {
    state.view = "tree";
    if (state.goal && !state.goal.isGlobal) {
      canvas.openTree("ANCHOR:" + state.goal.id, { smartInitial: true });
    } else {
      const anchor = (state.graph && state.graph.anchors || []).find(item => item.id === "A1")
        || (state.graph && state.graph.anchors || [])[0];
      if (anchor) canvas.openTree("ANCHOR:" + anchor.id, { depth: 1 });
    }
    workbench.setNode(null, state.graph);
    updateViewButtons();
    scheduleCanvasResize(true);
  });
  $("#btn-view-graph")?.addEventListener("click", () => {
    state.view = "graph";
    canvas.setMode("graph");
    canvas.fit();
    workbench.setNode(null, state.graph);
    updateViewButtons();
    scheduleCanvasResize(true);
  });
  $("#workspace-btn")?.addEventListener("click", event => {
    event.stopPropagation();
    const menu = $("#workspace-menu");
    const open = menu.classList.contains("open");
    closeAllPopovers();
    menu.classList.toggle("open", !open);
    $("#workspace-btn").setAttribute("aria-expanded", String(!open));
  });
  $("#btn-delete-goal")?.addEventListener("click", () => {
    closeAllPopovers();
    deleteCurrentGoal();
  });
  $("#btn-theme")?.addEventListener("click", () => {
    applyTheme(state.theme === "light" ? "dark" : "light");
    closeAllPopovers();
  });
  $("#btn-edit-goal")?.addEventListener("click", () => {
    closeAllPopovers();
    if (!state.goal || state.goal.isGlobal) {
      notify("先选择一个具体目标再编辑", "warn");
      return;
    }
    openGoalEdit(state.goal);
  });
  $("#model-pill")?.addEventListener("click", () => {
    closeAllPopovers();
    openSettings();
  });
  $("#btn-export")?.addEventListener("click", () => {
    closeAllPopovers();
    exportMarkdown();
  });
  $("#btn-backup-export")?.addEventListener("click", () => {
    closeAllPopovers();
    exportBackup();
  });
  $("#btn-backup-import")?.addEventListener("click", () => {
    closeAllPopovers();
    const input = $("#backup-file-input");
    if (input) { input.value = ""; input.click(); }
  });
  $("#backup-file-input")?.addEventListener("change", event => {
    const file = event.target.files && event.target.files[0];
    if (file) importBackupFile(file);
  });
  $("#wb-handle")?.addEventListener("click", () => {
    workbench.toggleCollapsed();
    updatePanelButton();
    scheduleCanvasResize();
  });
  $("#btn-more")?.addEventListener("click", event => {
    event.stopPropagation();
    const menu = $("#more-menu");
    const open = menu.classList.contains("open");
    closeAllPopovers();
    if (!open) menu.classList.add("open");
  });
  $("#graph-filter-btn")?.addEventListener("click", event => {
    event.stopPropagation();
    const pop = $("#graph-filter-pop");
    const open = pop.classList.contains("open");
    closeAllPopovers();
    if (!open) pop.classList.add("open");
  });
  $("#tb-filter-btn")?.addEventListener("click", event => {
    event.stopPropagation();
    const pop = $("#tree-filter-pop");
    const open = pop.classList.contains("open");
    closeAllPopovers();
    if (!open) pop.classList.add("open");
  });
  $("#legend-toggle")?.addEventListener("click", event => {
    event.stopPropagation();
    const legend = $("#legend");
    const open = legend.classList.contains("open");
    closeAllPopovers();
    legend.classList.toggle("open", !open);
  });
  $$("#scope-switch [data-scope]").forEach(button => {
    button.addEventListener("click", () => {
      state.scope = button.dataset.scope;
      canvas.setScope(state.scope);
      updateScopeButtons();
    });
  });
  document.addEventListener("click", event => {
    if (!event.target.isConnected) return;
    if (!event.target.closest(".popover, .menu-wrap, #legend")) closeAllPopovers();
  });
}

function closeAllPopovers() {
  $$(".popover.open").forEach(popover => popover.classList.remove("open"));
  $("#legend")?.classList.remove("open");
  $("#workspace-btn")?.setAttribute("aria-expanded", "false");
}

function navigateToNode(id) {
  if (!id || !canvas) return;
  if (canvas.state.mode === "tree") {
    canvas.openTree(id, { depth: 2 });
  } else {
    canvas.selectNode(id, { center: true });
  }
  showEmpty(false);
  ensureWorkbenchOpen();
  workbench.setNode(id, state.graph);
}

function ensureWorkbenchOpen() {
  if (!workbench || !workbench.collapsed) return;
  workbench.setCollapsed(false);
  updatePanelButton();
  scheduleCanvasResize(true);
}

async function deleteCurrentGoal() {
  if (!state.activeGoalId) {
    notify("当前没有可删除的目标", "warn");
    return;
  }
  const goal = state.goals.find(item => item.id === state.activeGoalId);
  if (!window.confirm(`确定删除目标「${goal ? goal.title : state.activeGoalId}」及其节点、进度、笔记与对话吗？此操作不可恢复。`)) return;
  try {
    await api.deleteGoal(state.activeGoalId);
    state.goals = state.goals.filter(item => item.id !== state.activeGoalId);
    state.activeGoalId = null;
    state.goal = null;
    notify("目标已删除", "success");
    if (state.goals.length) {
      await loadGoal(state.goals[state.goals.length - 1].id);
    } else {
      await loadBaseGraph();
      showEmpty(true);
    }
  } catch (error) {
    notify(error.message, "error");
  }
}

function updateViewButtons() {
  $("#btn-view-tree")?.classList.toggle("active", state.view === "tree");
  $("#btn-view-graph")?.classList.toggle("active", state.view === "graph");
  $("#scope-switch")?.classList.toggle("hidden", !(state.view === "graph" && state.goal && !state.goal.isGlobal));
  updateScopeButtons();
}

function updateScopeButtons() {
  $$("#scope-switch [data-scope]").forEach(button => {
    button.classList.toggle("active", button.dataset.scope === state.scope);
  });
}

function updatePanelButton() {
  const handle = $("#wb-handle");
  if (handle) {
    handle.textContent = workbench && workbench.collapsed ? "‹" : "›";
    handle.title = workbench && workbench.collapsed ? "展开右侧 Agent 对话" : "收起右侧 Agent 对话";
  }
  $("#work")?.classList.toggle("wb-collapsed", !!workbench?.collapsed);
}

function scheduleCanvasResize(fit = false) {
  setTimeout(() => {
    canvas.resize();
    if (fit) canvas.fitCurrent(false);
  }, 220);
}

function updateTopStats() {
  const element = $("#top-stats");
  if (!element) return;
  if (state.goal && state.goal.isGlobal) {
    const stats = state.goal.stats || (state.graph && state.graph.stats) || {};
    const total = stats.node_count || (state.graph ? state.graph.nodes.length : 280);
    element.textContent = `全库 ${total} 节点 · 已掌握 ${stats.mastered_count || 0}/${total} (${Math.round(stats.progress_pct || 0)}%)`;
  } else if (state.goal) {
    const stats = state.goal.stats || (state.graph && state.graph.stats) || {};
    element.textContent = `${stats.node_count || 0} 节点 · 已掌握 ${stats.mastered_count || 0}/${stats.node_count || 0} (${Math.round(stats.progress_pct || 0)}%)`;
  } else if (state.graph) {
    const stats = state.graph.stats || {};
    element.textContent = `${stats.nodes || state.graph.nodes.length} 节点 · ${stats.prereq_edges || 0} 先修 · ${stats.rel_edges || 0} 关联`;
  }
}

function renderGoalSelect() {
  const menu = $("#workspace-menu");
  const label = $("#workspace-label");
  const button = $("#workspace-btn");
  if (!menu || !label || !button) return;
  const currentId = state.activeGoalId || "";
  const current = state.goals.find(goal => goal.id === currentId);
  let shortTitle = current ? String(current.title || "当前目标") : "";
  if (shortTitle.length > 18) shortTitle = shortTitle.slice(0, 17) + "…";
  const pct = current ? Math.round((current.stats || {}).progress_pct || 0) : 0;
  label.textContent = current ? `🎯 ${shortTitle} · ${pct}%` : "🗺 探索知识库";
  button.title = current ? `当前学习计划：${current.title} · ${pct}%` : "浏览公共知识库，或切换学习计划";
  const wasOpen = menu.classList.contains("open");
  const goalRows = state.goals.map(goal => {
    const stats = goal.stats || {};
    const title = String(goal.title || "未命名目标");
    return `
      <button class="workspace-item ${goal.id === currentId ? "active" : ""}" data-workspace-id="${goal.id}">
        <span class="ws-icon">🎯</span>
        <span class="ws-copy"><b>${escapeHtml(title.length > 28 ? title.slice(0, 27) + "…" : title)}</b><small>${Math.round(stats.progress_pct || 0)}% 已完成 · ${stats.node_count || 0} 个知识点</small></span>
        ${goal.id === currentId ? '<span class="ws-check">✓</span>' : ""}
      </button>`;
  }).join("");
  menu.innerHTML = `
    <div class="workspace-section-title">我的学习计划</div>
    ${goalRows || '<div class="workspace-empty">还没有学习计划——在右侧直接告诉 AI 你想做什么，就会自动出现在这里。</div>'}
    <div class="pop-sep"></div>
    <div class="workspace-section-title">公共知识库</div>
    <button class="workspace-item ${currentId ? "" : "active"}" data-workspace-id="">
      <span class="ws-icon">✨</span>
      <span class="ws-copy"><b>全部 ${state.baseGraph ? state.baseGraph.nodes.length : 280} 个基础知识</b><small>可自由浏览、搜索与提问</small></span>
      ${currentId ? "" : '<span class="ws-check">✓</span>'}
    </button>`;
  menu.classList.toggle("open", wasOpen);
  menu.querySelectorAll("[data-workspace-id]").forEach(item => {
    item.addEventListener("click", async () => {
      const id = item.dataset.workspaceId;
      menu.classList.remove("open");
      button.setAttribute("aria-expanded", "false");
      try {
        if (!id) await loadBaseGraph();
        else if (id !== state.activeGoalId) await loadGoal(id);
      } catch (error) {
        notify(error.message, "error");
      }
    });
  });
  const hasGoal = !!currentId;
  $("#btn-delete-goal") && ($("#btn-delete-goal").disabled = !hasGoal);
  $("#btn-edit-goal") && ($("#btn-edit-goal").disabled = !hasGoal);
  $("#btn-export") && ($("#btn-export").disabled = !hasGoal);
}

function renderAgentStatus() {
  const dot = $("#agent-dot");
  if (!dot) return;
  const effective = (state.config && state.config.effective_provider)
    || (state.health && state.health.provider) || "demo";
  dot.classList.toggle("live", effective !== "demo");
  const label = $("#model-label");
  const model = (state.config && state.config.model) || (state.health && state.health.model) || "";
  if (label) {
    label.textContent = effective === "demo"
      ? "演示模式 · 接入大模型"
      : `${model || effective} 已连接`;
  }
  const button = $("#model-pill");
  if (button) {
    const thinking = (state.config && state.config.thinking_mode)
      || (state.health && state.health.thinking_mode) || "auto";
    const thinkingLabel = { off: "关闭", auto: "自动", low: "轻度", medium: "标准", high: "深度" }[thinking] || thinking;
    const base = effective === "demo"
      ? "当前为 Demo 离线模式，点击配置真实模型"
      : `已连接 ${effective}${model ? " · " + model : ""}，点击修改配置`;
    button.title = `${base} · 思考模式：${thinkingLabel}`;
  }
}

function showEmpty() {
  // P0 已移除盖住画布的空态遮罩；零目标时画布直接展示全库星图。
}

// ===========================================================================
// Canvas view state -> UI
// ===========================================================================
function updateFromCanvas(viewState) {
  if (!viewState) return;
  const previousMode = state.view;
  state.view = viewState.mode;
  updateViewButtons();
  const graphbar = $("#graphbar");
  if (graphbar) graphbar.classList.toggle("hidden", viewState.mode !== "graph");
  $("#scope-switch")?.classList.toggle("hidden", !(viewState.mode === "graph" && state.goal && !state.goal.isGlobal));
  $("#z-unpin").style.display = canvas.hasPinned() ? "grid" : "none";
  const pathBanner = $("#path-banner");
  if (viewState.pathPickFrom) {
    const node = state.graph && state.graph.nodes.find(item => item.id === viewState.pathPickFrom);
    $("#path-msg").innerHTML = `两点寻路起点：<b>${escapeHtml(node ? node.name : viewState.pathPickFrom)}</b> → 请点击图上终点节点`;
    pathBanner.classList.add("show");
    $("#c").classList.add("crosshair");
  } else {
    pathBanner.classList.remove("show");
    $("#c").classList.remove("crosshair");
  }
  const treebar = $("#treebar");
  treebar.classList.toggle("show", viewState.mode === "tree");
  if (viewState.mode === "tree") {
    let rootLabel = viewState.treeRoot || "";
    let rootMeta = `${viewState.treeUnique} 点 · ${viewState.treeDepth} 层`;
    if (rootLabel.startsWith("ANCHOR:")) {
      const anchorId = rootLabel.slice(7);
      const anchor = (state.graph && state.graph.anchors || []).find(item => item.id === anchorId);
      const goal = state.goal && !state.goal.isGlobal && state.goal.id === anchorId ? state.goal : null;
      if (goal) {
        const stats = goal.stats || {};
        const skipped = stats.skipped_count ? ` · 跳过 ${stats.skipped_count}` : "";
        rootLabel = goal.title || "当前目标";
        rootMeta = `已掌握 ${stats.mastered_count || 0}/${stats.node_count || 0} (${Math.round(stats.progress_pct || 0)}%)${skipped}`;
      } else {
        rootLabel = anchor ? `${anchor.id} · ${String(anchor.name).split("（")[0]}` : anchorId;
      }
      const realGoal = !!(state.goal && !state.goal.isGlobal);
      const atGoalRoot = realGoal && anchorId === state.goal.id;
      $("#tb-home").style.display = realGoal && !atGoalRoot ? "inline-flex" : "none";
    } else {
      const node = state.graph && state.graph.nodes.find(item => item.id === rootLabel);
      if (node) rootLabel = node.name;
      $("#tb-home").style.display = state.goal && !state.goal.isGlobal ? "inline-flex" : "none";
    }
    $("#tb-root-title").textContent = rootLabel;
    $("#tb-root-meta").textContent = rootMeta;
    $("#tb-back").style.display = viewState.treeHistory.length ? "inline-flex" : "none";
    $("#tb-dir-back").classList.toggle("active", viewState.treeDir === "back");
    $("#tb-dir-fwd").classList.toggle("active", viewState.treeDir === "fwd");
    $("#tb-style-tree").classList.toggle("active", viewState.treeStyle === "tree");
    $("#tb-style-dag").classList.toggle("active", viewState.treeStyle === "dag");
    $(".depth-btns").style.display = viewState.treeStyle === "tree" ? "flex" : "none";
    $$(".depth-btns [data-depth]").forEach(button => {
      button.classList.toggle("active", Number(button.dataset.depth) === (state.treeDepthPref || 1));
    });
    $("#tb-hard").classList.toggle("active", viewState.hardOnly);
    $("#tb-hard").textContent = viewState.hardOnly ? "☑ 只看必学前置" : "☐ 只看必学前置";
  }
  const guide = $("#canvas-guide");
  const showGuide = !viewState.sel && (viewState.mode === "tree" || !state.goal || state.goal.isGlobal);
  if (guide) {
    guide.textContent = viewState.mode === "tree"
      ? "单击知识点查看 · 双击展开分支 · 右键更多操作"
      : "单击知识点查看 · 双击展开学习树 · 右键更多操作";
    guide.classList.toggle("hide", !showGuide);
  }
  if (previousMode !== viewState.mode) scheduleCanvasResize(true);
  if (viewState.sel && !String(viewState.sel).startsWith("ANCHOR:")) refreshNodeDock(viewState.sel);
  else if (!viewState.sel) hideNodeDock();
}

function applyTheme(theme) {
  state.theme = theme === "light" ? "light" : "dark";
  document.body.classList.toggle("light", state.theme === "light");
  localStorage.setItem("knet.theme", state.theme);
  const button = $("#btn-theme");
  if (button) button.textContent = state.theme === "light" ? "☾ 切换暗色模式" : "☀ 切换亮色模式";
  if (canvas) canvas.setTheme(state.theme === "light");
}

// ===========================================================================
// Stage controls
// ===========================================================================
function bindStage() {
  $("#zoomctl #z-in")?.addEventListener("click", () => canvas.zoomIn());
  $("#zoomctl #z-out")?.addEventListener("click", () => canvas.zoomOut());
  $("#zoomctl #z-fit")?.addEventListener("click", () => canvas.fit());
  $("#zoomctl #z-unpin")?.addEventListener("click", () => {
    canvas.unpinAll();
    $("#z-unpin").style.display = "none";
  });
  $("#path-cancel")?.addEventListener("click", () => {
    canvas.state.pathPickFrom = null;
    updateFromCanvas(canvas.getViewState());
    canvas.requestDraw();
  });
  window.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      if ($("#goal-edit-modal")?.classList.contains("open")) closeGoalEdit();
      else if ($("#node-edit-modal")?.classList.contains("open")) closeNodeEdit();
      else if ($("#settings-modal")?.classList.contains("open")) closeSettings();
      else if ($(".popover.open") || $("#legend")?.classList.contains("open")) closeAllPopovers();
      else if (workbench && workbench.chatQuickOpen) workbench.closeTransient();
      else if ($("#search-drop")?.style.display === "block") hideSearch();
    }
  });
}

function bindTreebar() {
  $("#tb-back")?.addEventListener("click", () => canvas.treeBack());
  $("#tb-home")?.addEventListener("click", () => {
    if (!state.goal || state.goal.isGlobal) return;
    state.view = "tree";
    canvas.openTree("ANCHOR:" + state.goal.id, { smartInitial: true });
    updateViewButtons();
    scheduleCanvasResize(true);
  });
  $("#tb-dir-back")?.addEventListener("click", () => { canvas.setTreeDir("back"); closeAllPopovers(); });
  $("#tb-dir-fwd")?.addEventListener("click", () => { canvas.setTreeDir("fwd"); closeAllPopovers(); });
  $("#tb-style-tree")?.addEventListener("click", () => { canvas.setTreeStyle("tree"); closeAllPopovers(); });
  $("#tb-style-dag")?.addEventListener("click", () => { canvas.setTreeStyle("dag"); closeAllPopovers(); });
  $$(".depth-btns [data-depth]").forEach(button => {
    button.addEventListener("click", () => {
      state.treeDepthPref = Number(button.dataset.depth);
      $$(".depth-btns [data-depth]").forEach(item => item.classList.toggle("active", item === button));
      canvas.setTreeExpandDepth(Number(button.dataset.depth));
    });
  });
  $("#tb-hard")?.addEventListener("click", () => { canvas.toggleHardOnly(); closeAllPopovers(); });
  $("#tb-to-graph")?.addEventListener("click", () => {
    closeAllPopovers();
    const viewState = canvas.getViewState();
    state.view = "graph";
    canvas.setMode("graph");
    if (viewState.treeRoot && !viewState.treeRoot.startsWith("ANCHOR:")) {
      canvas.selectNode(viewState.treeRoot, { center: true });
    } else if (viewState.treeRoot) {
      canvas.selectNode(viewState.treeRoot, { center: true });
    }
    canvas.fit();
    workbench.setNode(null, state.graph);
    updateViewButtons();
    scheduleCanvasResize(true);
  });
}

// ===========================================================================
// Graph context bar / filters
// ===========================================================================
const DOMAIN_COLOR = {
  product: "#f59e0b", design: "#f472b6", frontend: "#38bdf8", backend: "#22c55e",
  data: "#14b8a6", "ai-app": "#a78bfa", "ai-core": "#818cf8", arch: "#eab308",
  ops: "#94a3b8", security: "#ef4444", cs: "#60a5fa", math: "#c084fc", craft: "#fb923c",
};

function renderGraphBar() {
  const bar = $("#graphbar");
  const pop = $("#graph-filter-pop");
  if (!bar || !pop || !state.graph) return;
  const scope = $("#scope-switch");
  scope?.classList.toggle("hidden", !(state.goal && !state.goal.isGlobal));
  const nodes = state.graph.nodes || [];
  const domainNames = {};
  const counts = {};
  for (const node of nodes) {
    if (!node.domain) continue;
    counts[node.domain] = (counts[node.domain] || 0) + 1;
    if (node.domain_name) domainNames[node.domain] = node.domain_name;
  }
  const activeDomains = canvas.state.domains;
  const domains = Object.keys(counts).sort();
  const edgePills = [
    { id: "hard", label: "硬先修", color: "var(--hard)", on: canvas.state.showHard },
    { id: "soft", label: "软先修", color: "var(--soft)", on: canvas.state.showSoft },
    { id: "rel", label: "横向关联", color: "var(--rel)", on: canvas.state.showRel },
    { id: "anchor", label: "锚点", color: "var(--gold)", on: canvas.state.showAnchors },
  ];
  let customCount = edgePills.filter(pill => {
    const defaults = { hard: true, soft: true, rel: false, anchor: true };
    return pill.on !== defaults[pill.id];
  }).length + domains.filter(domain => !activeDomains.has(domain)).length;
  const badge = $("#graph-filter-badge");
  if (badge) {
    badge.textContent = String(customCount);
    badge.classList.toggle("show", customCount > 0);
  }
  pop.innerHTML = `
    <div class="filter-section-title">边类型</div>
    <div class="filter-grid">
      ${edgePills.map(pill => `
        <span class="l-pill ${pill.on ? "on" : "off"}" data-edge="${pill.id}" style="color:${pill.color}">
          <span class="dot" style="background:${pill.color}"></span>${pill.label}
        </span>`).join("")}
    </div>
    <div class="filter-section-title">知识域（Shift+单击 只看该域）</div>
    <div class="filter-grid">
      <span class="l-pill" data-domain-all style="color:var(--accent)">全部域</span>
      ${domains.map(domain => `
        <span class="l-pill ${activeDomains.has(domain) ? "on" : "off"}" data-domain="${domain}" style="color:${DOMAIN_COLOR[domain] || "#94a3b8"}">
          <span class="dot" style="background:${DOMAIN_COLOR[domain] || "#94a3b8"}"></span>
          ${escapeHtml(domainNames[domain] || domain)}<em>${counts[domain]}</em>
        </span>`).join("")}
    </div>`;
  pop.querySelectorAll("[data-edge]").forEach(element => {
    element.addEventListener("click", () => {
      canvas.toggleEdge(element.dataset.edge);
      renderGraphBar();
    });
  });
  pop.querySelector("[data-domain-all]")?.addEventListener("click", () => {
    canvas.setDomains(domains);
    renderGraphBar();
  });
  pop.querySelectorAll("[data-domain]").forEach(element => {
    element.addEventListener("click", event => {
      const domain = element.dataset.domain;
      let selected;
      if (event.shiftKey) {
        selected = new Set([domain]);
      } else {
        selected = new Set(canvas.state.domains);
        if (selected.has(domain)) selected.delete(domain);
        else selected.add(domain);
        if (!selected.size) selected = new Set(domains);
      }
      canvas.setDomains(selected);
      renderGraphBar();
    });
  });
}

// ===========================================================================
// Search
// ===========================================================================
function bindSearch() {
  const input = $("#q");
  const drop = $("#search-drop");
  if (!input || !drop) return;
  input.addEventListener("input", () => renderSearch(input.value));
  input.addEventListener("focus", () => { if (input.value.trim()) renderSearch(input.value); });
  input.addEventListener("keydown", event => {
    if (drop.style.display !== "block" || !state.searchResults.length) {
      if (event.key === "Escape") hideSearch();
      return;
    }
    if (event.key === "ArrowDown") {
      event.preventDefault();
      state.searchIndex = (state.searchIndex + 1) % state.searchResults.length;
      highlightSearch();
    } else if (event.key === "ArrowUp") {
      event.preventDefault();
      state.searchIndex = (state.searchIndex - 1 + state.searchResults.length) % state.searchResults.length;
      highlightSearch();
    } else if (event.key === "Enter") {
      event.preventDefault();
      chooseSearch(state.searchResults[state.searchIndex]);
    } else if (event.key === "Escape") {
      hideSearch();
      input.blur();
    }
  });
  document.addEventListener("click", event => {
    if (!event.target.closest(".search-wrap")) hideSearch();
  });
  window.addEventListener("keydown", event => {
    if (event.key === "/" && document.activeElement !== input && !event.target.closest("input, textarea")) {
      event.preventDefault();
      input.focus();
    }
  });
}

function renderSearch(query) {
  const drop = $("#search-drop");
  const value = String(query || "").trim();
  if (!value) { hideSearch(); return; }
  state.searchResults = canvas.search(value, 14);
  state.searchIndex = 0;
  if (!state.searchResults.length) {
    drop.innerHTML = '<div class="s-empty">无匹配节点</div>';
  } else {
    drop.innerHTML = state.searchResults.map((node, index) => `
      <div class="s-item ${index === 0 ? "act" : ""}" data-id="${escapeHtml(node.id)}">
        <span class="s-dot" style="background:${DOMAIN_COLOR[node.domain] || "#60a5fa"}"></span>
        <div class="s-main">
          <div class="s-name">${escapeHtml(node.name)}</div>
          <div class="s-meta">${escapeHtml(node.id)} · L${node.layer} · ${escapeHtml(node.domain_name || node.domain)}</div>
        </div>
      </div>`).join("");
    drop.querySelectorAll("[data-id]").forEach(element => {
      element.addEventListener("click", () => {
        const node = state.searchResults.find(item => item.id === element.dataset.id);
        chooseSearch(node);
      });
    });
  }
  drop.style.display = "block";
}

function highlightSearch() {
  $$("#search-drop .s-item").forEach((element, index) => {
    element.classList.toggle("act", index === state.searchIndex);
  });
}

function chooseSearch(node) {
  if (!node) return;
  hideSearch();
  const input = $("#q");
  if (input) { input.value = ""; input.blur(); }
  showEmpty(false);
  if (canvas.state.mode === "tree") canvas.openTree(node.id, { depth: 3 });
  else canvas.selectNode(node.id, { center: true });
  ensureWorkbenchOpen();
  workbench.setNode(node.id, state.graph);
}

function hideSearch() {
  const drop = $("#search-drop");
  if (drop) drop.style.display = "none";
}

// ===========================================================================
// Goal creation modal
// ===========================================================================
function bindGoalModal() {
  $("#goal-close")?.addEventListener("click", () => { if (!state.goalStreaming) closeGoalModal(); });
  $("#goal-cancel")?.addEventListener("click", () => { if (!state.goalStreaming) closeGoalModal(); });
  $("#goal-submit")?.addEventListener("click", submitGoal);
  $("#goal-modal")?.addEventListener("click", event => {
    if (event.target.id === "goal-modal" && !state.goalStreaming) closeGoalModal();
  });
  $$(".goal-examples [data-example]").forEach(button => {
    button.addEventListener("click", () => {
      const example = EXAMPLES[button.dataset.example];
      if (!example) return;
      $("#goal-title").value = example.title;
      $("#goal-prompt").value = example.prompt;
      $("#goal-background").value = example.background;
      setGoalDepth(example.depth || "standard");
    });
  });
  $$("#goal-depth [data-depth]").forEach(button => {
    button.addEventListener("click", () => setGoalDepth(button.dataset.depth));
  });
}

function setGoalDepth(depth) {
  state.newDepth = depth;
  $$("#goal-depth [data-depth]").forEach(button => {
    button.classList.toggle("active", button.dataset.depth === depth);
  });
}

function openGoalModal(prefill = null) {
  if (state.goalStreaming) return;
  $("#goal-title").value = (prefill && prefill.title) || "";
  $("#goal-prompt").value = (prefill && prefill.prompt) || "";
  $("#goal-background").value = (prefill && prefill.background) || "";
  setGoalDepth((prefill && prefill.depth) || "standard");
  $("#goal-progress-panel").classList.remove("show");
  $("#goal-stage-list").innerHTML = "";
  $("#goal-delta-preview").textContent = "";
  $("#goal-progress-bar").style.width = "8%";
  $("#goal-advanced").open = false;
  const genDetails = $("#goal-progress-panel .gen-details");
  if (genDetails) genDetails.open = false;
  $("#goal-error").textContent = "";
  $("#goal-submit").disabled = false;
  $("#goal-submit").textContent = "✨ 开始扩散";
  $("#goal-modal").classList.add("open");
  setTimeout(() => $("#goal-title")?.focus(), 60);
}

function closeGoalModal() {
  if (state.goalStreaming) return;
  $("#goal-modal").classList.remove("open");
}

function goalStage(message) {
  const list = $("#goal-stage-list");
  list.querySelectorAll(".stage-item.pending").forEach(item => {
    item.classList.remove("pending");
    item.classList.add("done");
    const dot = item.querySelector(".stage-dot");
    if (dot) dot.textContent = "✓";
  });
  const item = document.createElement("div");
  item.className = "stage-item pending";
  item.innerHTML = '<span class="stage-dot">◌</span><span></span>';
  item.querySelector("span:last-child").textContent = message;
  list.appendChild(item);
  list.scrollTop = list.scrollHeight;
  const count = list.querySelectorAll(".stage-item").length;
  const bar = $("#goal-progress-bar");
  if (bar) bar.style.width = `${Math.min(92, 10 + count * 16)}%`;
}

async function submitGoal() {
  if (state.goalStreaming) return;
  const title = $("#goal-title").value.trim();
  const prompt = $("#goal-prompt").value.trim();
  const background = $("#goal-background").value.trim();
  if (!title) {
    $("#goal-error").textContent = "请填写目标标题";
    $("#goal-title").focus();
    return;
  }
  state.goalStreaming = true;
  $("#goal-error").textContent = "";
  $("#goal-submit").disabled = true;
  $("#goal-submit").textContent = "扩散中…";
  $("#goal-progress-panel").classList.add("show");
  $("#goal-stage-list").innerHTML = "";
  $("#goal-delta-preview").textContent = "";
  $("#goal-progress-bar").style.width = "8%";
  $("#goal-progress-title").textContent = "正在解析目标…";
  goalStage("提交目标边界与扩散深度…");
  try {
    const done = await api.streamGenerateGoal({
      title,
      prompt,
      user_background: background,
      depth: state.newDepth,
      reuse_base: true,
    }, {
      onMeta: meta => {
        $("#goal-progress-title").textContent = `使用 ${meta.provider} 扩散 · ${meta.depth}`;
      },
      onStage: data => {
        if (data && data.message) goalStage(data.message);
        $("#goal-progress-title").textContent = (data && data.message) || "扩散中…";
      },
      onDelta: text => {
        const delta = $("#goal-delta-preview");
        delta.textContent = (delta.textContent + text).slice(-1800);
        delta.scrollTop = delta.scrollHeight;
      },
      onError: error => {
        $("#goal-error").textContent = error.message;
      },
    });
    if (!done) throw new Error("扩散未返回完成事件");
    $$("#goal-stage-list .stage-item.pending").forEach(item => {
      item.classList.remove("pending");
      item.classList.add("done");
      const dot = item.querySelector(".stage-dot");
      if (dot) dot.textContent = "✓";
    });
    goalStage("完成：目标树网已入库并渲染。");
    $("#goal-progress-bar").style.width = "100%";
    state.goalStreaming = false;
    $("#goal-modal").classList.remove("open");
    const summary = done.summary || {};
    await refreshGoals();
    await loadGoal(done.goal_id);
    notify(`目标 ${done.goal_id} 已生成：${summary.node_count || 0} 节点（复用 ${summary.reused_count || 0} / 新增 ${summary.added_count || 0}）`, "success");
  } catch (error) {
    if (error.name === "AbortError") return;
    state.goalStreaming = false;
    $("#goal-error").textContent = error.message || String(error);
    $("#goal-submit").disabled = false;
    $("#goal-submit").textContent = "✨ 重新扩散";
    $("#goal-progress-title").textContent = "扩散失败，可修改后重试";
    notify(error.message, "error");
  }
}

async function refreshGoals() {
  const response = await api.getGoals();
  state.goals = response.goals || [];
  renderGoalSelect();
}

// ===========================================================================
// Goal / node edit
// ===========================================================================
let editingNode = null;

function bindEditModals() {
  $("#goal-edit-close")?.addEventListener("click", closeGoalEdit);
  $("#goal-edit-cancel")?.addEventListener("click", closeGoalEdit);
  $("#goal-edit-modal")?.addEventListener("click", event => {
    if (event.target.id === "goal-edit-modal") closeGoalEdit();
  });
  $("#goal-edit-save")?.addEventListener("click", saveGoalEdit);
  $("#node-edit-close")?.addEventListener("click", closeNodeEdit);
  $("#node-edit-cancel")?.addEventListener("click", closeNodeEdit);
  $("#node-edit-modal")?.addEventListener("click", event => {
    if (event.target.id === "node-edit-modal") closeNodeEdit();
  });
  $("#node-edit-save")?.addEventListener("click", saveNodeEdit);
}

function openGoalEdit(goal) {
  if (!goal || goal.isGlobal) return;
  $("#edit-goal-title").value = goal.title || "";
  $("#edit-goal-done").value = goal.done || "";
  $("#edit-goal-story").value = goal.story || "";
  $("#edit-goal-non-goals").value = (goal.non_goals || []).join("\n");
  $("#edit-goal-error").textContent = "";
  $("#goal-edit-modal").classList.add("open");
}

function closeGoalEdit() {
  $("#goal-edit-modal")?.classList.remove("open");
}

async function saveGoalEdit() {
  if (!state.activeGoalId) return;
  const title = $("#edit-goal-title").value.trim();
  if (!title) {
    $("#edit-goal-error").textContent = "目标标题不能为空";
    return;
  }
  try {
    const result = await api.patchGoal(state.activeGoalId, {
      title,
      done: $("#edit-goal-done").value.trim(),
      story: $("#edit-goal-story").value.trim(),
      non_goals: $("#edit-goal-non-goals").value.split(/\r?\n/).map(item => item.trim()).filter(Boolean),
    });
    closeGoalEdit();
    state.goal = result.goal;
    workbench.setGoal(result.goal, state.graph);
    await refreshGoals();
    await loadGoal(state.activeGoalId);
    notify("目标信息已保存", "success");
  } catch (error) {
    $("#edit-goal-error").textContent = error.message;
  }
}

function openNodeEdit(node) {
  if (!node) return;
  editingNode = node;
  $("#edit-node-name").value = node.name || "";
  $("#edit-node-summary").value = node.summary || "";
  $("#edit-node-why").value = node.why || "";
  $("#node-edit-error").textContent = "";
  $("#node-edit-modal").classList.add("open");
}

function closeNodeEdit() {
  $("#node-edit-modal")?.classList.remove("open");
  editingNode = null;
}

async function saveNodeEdit() {
  if (!editingNode || !state.activeGoalId) return;
  const name = $("#edit-node-name").value.trim();
  if (!name) {
    $("#node-edit-error").textContent = "节点名称不能为空";
    return;
  }
  try {
    const result = await api.patchGoalNode(state.activeGoalId, editingNode.id, {
      name,
      summary: $("#edit-node-summary").value.trim(),
      why: $("#edit-node-why").value.trim(),
    });
    closeNodeEdit();
    applyWorkspaceGraph(state.activeGoalId, result.graph, {});
    workbench.setNode(editingNode.id, result.graph);
    notify("节点信息已保存", "success");
  } catch (error) {
    $("#node-edit-error").textContent = error.message;
  }
}

async function removeNodeFromGoal(node) {
  if (!node || !state.activeGoalId) return;
  if (!window.confirm(`确定把「${node.name}」移出当前目标吗？基座节点只会解绑，不会删除全库数据。`)) return;
  try {
    const result = await api.deleteGoalNode(state.activeGoalId, node.id);
    applyWorkspaceGraph(state.activeGoalId, result.graph, {});
    workbench.setNode(null, result.graph);
    notify("节点已移出目标", "success");
  } catch (error) {
    notify(error.message, "error");
  }
}

async function attachNodeToGoal(node) {
  if (!node || !state.activeGoalId) {
    notify("请先选择一个具体目标", "warn");
    return;
  }
  try {
    const result = await api.attachNode(state.activeGoalId, node.id);
    applyWorkspaceGraph(state.activeGoalId, result.graph, {});
    workbench.setNode(node.id, result.graph);
    notify("节点已加入当前目标", "success");
  } catch (error) {
    notify(error.message, "error");
  }
}

// ===========================================================================
// Settings modal
// ===========================================================================
const PRESETS = {
  deepseek: { provider: "openai", base_url: "https://api.deepseek.com/v1", model: "deepseek-chat" },
  openai: { provider: "openai", base_url: "https://api.openai.com/v1", model: "gpt-4o-mini" },
  ollama: { provider: "openai", base_url: "http://localhost:11434/v1", model: "qwen2.5:7b" },
  anthropic: { provider: "anthropic", base_url: "https://api.anthropic.com", model: "claude-3-5-sonnet-latest" },
};

function bindSettingsModal() {
  $("#settings-close")?.addEventListener("click", closeSettings);
  $("#settings-cancel")?.addEventListener("click", closeSettings);
  $("#settings-modal")?.addEventListener("click", event => {
    if (event.target.id === "settings-modal") closeSettings();
  });
  $$(".preset-row [data-preset]").forEach(button => {
    button.addEventListener("click", () => {
      const preset = PRESETS[button.dataset.preset];
      if (!preset) return;
      $("#cfg-provider").value = preset.provider;
      $("#cfg-base-url").value = preset.base_url;
      $("#cfg-model").value = preset.model;
      $("#cfg-test-result").textContent = "";
      $("#cfg-test-result").className = "test-result";
    });
  });
  $("#cfg-temperature")?.addEventListener("input", event => {
    $("#cfg-temp-value").textContent = Number(event.target.value).toFixed(1);
  });
  $$("#cfg-thinking [data-thinking]").forEach(button => {
    button.addEventListener("click", () => {
      $$("#cfg-thinking [data-thinking]").forEach(item => item.classList.toggle("active", item === button));
    });
  });
  $("#cfg-provider")?.addEventListener("change", () => {
    const provider = $("#cfg-provider").value;
    if (provider === "demo") {
      $("#cfg-base-url").value = "";
      $("#cfg-model").value = "";
    }
  });
  $("#cfg-test")?.addEventListener("click", testConnection);
  $("#settings-save")?.addEventListener("click", saveSettings);
}

async function openSettings() {
  try {
    state.config = await api.getConfig();
  } catch (error) {
    notify(error.message, "error");
  }
  const config = state.config || {};
  $("#cfg-provider").value = config.provider || "demo";
  $("#cfg-base-url").value = config.base_url || "";
  $("#cfg-model").value = config.model || "";
  $("#cfg-temperature").value = config.temperature != null ? config.temperature : 0.4;
  $("#cfg-temp-value").textContent = Number(config.temperature != null ? config.temperature : 0.4).toFixed(1);
  const thinkingMode = config.thinking_mode || "auto";
  $$("#cfg-thinking [data-thinking]").forEach(button => {
    button.classList.toggle("active", button.dataset.thinking === thinkingMode);
  });
  $("#cfg-api-key").value = "";
  $("#cfg-api-key").placeholder = config.has_api_key
    ? `已保存 ${config.api_key || "Key"}（留空不覆盖）`
    : "sk-...（仅保存在本地）";
  $("#cfg-key-hint").textContent = config.has_api_key
    ? `当前 Key：${config.api_key} · 界面永远脱敏显示，留空不覆盖。`
    : "Key 只保存在本地 workspace/config.json，界面永远脱敏显示。";
  $("#cfg-test-result").textContent = "";
  $("#cfg-test-result").className = "test-result";
  $("#cfg-error").textContent = "";
  $("#settings-modal").classList.add("open");
}

function closeSettings() {
  $("#settings-modal").classList.remove("open");
}

function settingsPayload() {
  return {
    provider: $("#cfg-provider").value,
    base_url: $("#cfg-base-url").value.trim(),
    api_key: $("#cfg-api-key").value.trim(),
    model: $("#cfg-model").value.trim(),
    temperature: Number($("#cfg-temperature").value || 0.4),
    thinking_mode: $("#cfg-thinking .active")?.dataset.thinking || "auto",
  };
}

async function testConnection() {
  const button = $("#cfg-test");
  const result = $("#cfg-test-result");
  button.disabled = true;
  result.className = "test-result";
  result.textContent = "正在测试连接…";
  try {
    const response = await api.testConfig(settingsPayload());
    result.className = "test-result " + (response.ok ? "ok" : "fail");
    result.textContent = `${response.ok ? "✓" : "✕"} ${response.message}${response.latency_ms != null ? ` · ${response.latency_ms}ms` : ""} · ${response.provider || ""}`;
    if (response.ok && response.provider && response.provider !== "demo") {
      notify("连接成功，可保存设置", "success");
    }
  } catch (error) {
    result.className = "test-result fail";
    result.textContent = "✕ " + error.message;
  } finally {
    button.disabled = false;
  }
}

async function saveSettings() {
  const button = $("#settings-save");
  button.disabled = true;
  try {
    state.config = await api.saveConfig(settingsPayload());
    workbench.setThinkingMode(state.config.thinking_mode || "auto");
    renderAgentStatus();
    closeSettings();
    notify(state.config.effective_provider === "demo"
      ? "已保存。当前为 Demo 离线模式（无 Key 或 Provider=demo）"
      : `已保存，Agent 使用 ${state.config.effective_provider} · ${state.config.model || ""}`, "success");
    if (state.health) {
      api.getHealth().then(health => { state.health = health; renderAgentStatus(); }).catch(() => {});
    }
  } catch (error) {
    $("#cfg-error").textContent = error.message;
    notify(error.message, "error");
  } finally {
    button.disabled = false;
  }
}

// ===========================================================================
// Export / toast
// ===========================================================================
function exportMarkdown() {
  if (!state.activeGoalId) {
    notify("先选择一个目标再导出", "warn");
    return;
  }
  const link = document.createElement("a");
  link.href = api.exportUrl(state.activeGoalId);
  link.download = `knet-${state.activeGoalId}.md`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  notify("已开始下载 Markdown 学习记录", "success");
}

function exportBackup() {
  const link = document.createElement("a");
  link.href = api.backupExportUrl();
  link.download = `knet-backup-${new Date().toISOString().slice(0, 10)}.json`;
  document.body.appendChild(link);
  link.click();
  link.remove();
  notify("已开始下载完整学习备份 (.json)", "success");
}

async function importBackupFile(file) {
  try {
    const text = await file.text();
    const snapshot = JSON.parse(text);
    if (!snapshot || typeof snapshot !== "object" || !snapshot.tables) {
      throw new Error("不是有效的 knet 备份文件（缺少 tables 字段）");
    }
    const goalCount = Array.isArray(snapshot.tables.goals) ? snapshot.tables.goals.length : 0;
    const noteCount = Array.isArray(snapshot.tables.node_notes) ? snapshot.tables.node_notes.length : 0;
    // 默认安全合并；取消后进入整库覆盖恢复选择，保持极简的双确认流程
    const merge = window.confirm(
      `即将合并导入备份（含 ${goalCount} 个目标、${noteCount} 条笔记）：按目标安全合并、跳过重复消息，本地其它数据保留。\n\n` +
      `点「确定」= 合并导入 (merge)\n点「取消」= 选择整库覆盖恢复 (replace)`,
    );
    let mode = "merge";
    if (!merge) {
      const replace = window.confirm(
        "整库覆盖恢复 (replace)：将清空本地全部目标、节点、笔记、对话与批次，再用备份完整替换。\n\n确定继续吗？",
      );
      if (!replace) return;
      mode = "replace";
    }
    await api.importBackup(snapshot, mode);
    // 备份可能改变全库图谱与进度：强制失效缓存，避免切回全库态时复用旧数据
    state.baseGraph = null;
    await refreshGoals();
    if (state.goals.length) {
      await loadGoal(state.goals[state.goals.length - 1].id);
    } else {
      await loadBaseGraph();
    }
    notify(mode === "replace" ? "整库覆盖恢复完成！" : "备份合并导入完成！", "success");
  } catch (error) {
    notify(`导入失败：${error.message}`, "error");
  }
}

function notify(message, kind = "info") {
  const stack = $("#toast-stack");
  if (!stack) return;
  const toast = document.createElement("div");
  toast.className = `toast ${kind}`;
  toast.textContent = String(message || "");
  stack.appendChild(toast);
  setTimeout(() => {
    toast.style.opacity = "0";
    toast.style.transition = "opacity .25s";
    setTimeout(() => toast.remove(), 260);
  }, 3200);
}

// ===========================================================================
// Start
// ===========================================================================
boot().catch(error => {
  console.error(error);
  notify(`初始化失败：${error.message || error}`, "error");
});
