/**
 * main.js —— knet-agent 主应用：目标切换、新建目标流式弹窗、Agent 设置、
 * 视图/范围切换、搜索、主题、Markdown 导出与全局状态协调。
 */

import { api, ApiError, escapeHtml } from "./api.js";
import { GraphCanvas } from "./graph_canvas.js";
import { Workbench } from "./workbench.js";

const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

function storageGet(key, fallback = null) {
  try {
    const val = localStorage.getItem(key);
    return val == null ? fallback : val;
  } catch {
    return fallback;
  }
}

function storageSet(key, value) {
  try {
    localStorage.setItem(key, String(value));
  } catch {
    // 隐私模式或受限环境忽略存储失败
  }
}

function storageRemove(key) {
  try {
    localStorage.removeItem(key);
  } catch {
    // ignore
  }
}

const savedTreeView = storageGet("knet.treeView");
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
  treeView: ["list", "canvas"].includes(savedTreeView) ? savedTreeView : "list",
  theme: storageGet("knet.theme", "dark") || "dark",
  newDepth: "standard",
  settingsService: "deepseek",
  demo: true,
  goalStreaming: false,
  goalRefreshTimer: null,
  searchTimer: null,
  searchResults: [],
  searchIndex: 0,
};

let canvas = null;
let workbench = null;

const EXAMPLES = {
  web: {
    title: "零基础做第一个网页",
    prompt: "从完全零基础开始，学会做一个能展示自我介绍的小网页，并发布到网上。",
    background: "完全零基础，没写过代码。",
    depth: "quick",
  },
  agent: {
    title: "从零做出自己的 AI Agent",
    prompt: "搭建一个能自主检索知识库、调用 MCP 工具并在沙箱执行验证的 AI Agent，涵盖 ReAct 循环、状态机编排、短期/长期记忆、人工审批、轨迹评测与越权防护。",
    background: "会 Python 和基础 HTTP 接口，想系统掌握 AI Agent 与 LLM 应用工程。",
    depth: "standard",
  },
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

const BEGINNER_EXAMPLE = {
  title: "零基础做第一个网页",
  prompt: "从完全零基础开始，学会做一个能展示自我介绍的小网页，并发布到网上。",
  background: "完全零基础，没写过代码。",
  depth: "quick",
  steps: [
    {
      code: "S0", label: "认识网页", goal: "先能打开一个自己写的网页",
      items: [
        { name: "认识文件、文件夹和路径", summary: "网页就是一个文件。先学会在电脑上找到它、新建它，并用浏览器打开它。" },
        { name: "HTML：网页的骨架", summary: "HTML 用标签告诉浏览器：哪里是标题，哪里是段落，哪里是图片。" },
      ],
    },
    {
      code: "S1", label: "让网页好看", goal: "给网页加上颜色和排版",
      items: [
        { name: "CSS：把网页变好看", summary: "CSS 负责颜色、大小和排版。HTML 管「有什么」，CSS 管「长什么样」。" },
      ],
    },
    {
      code: "S2", label: "做出小作品", goal: "用 HTML 和 CSS 做成一个个人介绍页",
      items: [
        { name: "做出你的第一个个人介绍页", summary: "把学到的 HTML 和 CSS 合起来，做一个只属于你的个人介绍小网页。" },
      ],
    },
    {
      code: "S3", label: "发布到网上", goal: "得到一个能分享的网址",
      items: [
        { name: "把网页发布到网上", summary: "把本地文件变成别人点开链接就能看到的网页，你的作品就真的上线了。" },
      ],
    },
  ],
};

const AI_SERVICES = {
  deepseek: {
    label: "DeepSeek",
    provider: "openai",
    base_url: "https://api.deepseek.com/v1",
    model: "deepseek-chat",
    link: "https://platform.deepseek.com/api_keys",
    linkLabel: "打开 DeepSeek 控制台（创建 API Key）",
    title: "3 步接入 DeepSeek（新手推荐）",
    steps: [
      "先打开 <a href=\"https://platform.deepseek.com/api_keys\" target=\"_blank\" rel=\"noopener\">platform.deepseek.com</a>，注册并登录（可用手机号注册）。",
      "在左侧找到「API Keys」→「创建 API Key」，复制那串以 <code>sk-</code> 开头的字符。",
      "回到这里，把 Key 粘贴到下面，然后点「测试并保存」。",
    ],
    cost: "按使用量付费，学习用途一次通常只要几分钱；具体价格以官网为准。",
    needsKey: true,
  },
  openai: {
    label: "OpenAI",
    provider: "openai",
    base_url: "https://api.openai.com/v1",
    model: "gpt-4o-mini",
    link: "https://platform.openai.com/api-keys",
    linkLabel: "打开 OpenAI 控制台（创建 API Key）",
    title: "接入 OpenAI",
    steps: [
      "打开 <a href=\"https://platform.openai.com/api-keys\" target=\"_blank\" rel=\"noopener\">platform.openai.com</a> 并登录。",
      "点「Create new secret key」，复制生成的 Key。",
      "把 Key 粘贴到下面，点「测试并保存」。",
    ],
    cost: "按使用量付费；需要海外网络与支付方式。",
    needsKey: true,
  },
  anthropic: {
    label: "Claude",
    provider: "anthropic",
    base_url: "https://api.anthropic.com",
    model: "claude-3-5-sonnet-latest",
    link: "https://console.anthropic.com/settings/keys",
    linkLabel: "打开 Anthropic 控制台（创建 API Key）",
    title: "接入 Claude（Anthropic）",
    steps: [
      "打开 <a href=\"https://console.anthropic.com/settings/keys\" target=\"_blank\" rel=\"noopener\">console.anthropic.com</a> 并登录。",
      "点「Create Key」，复制生成的 Key。",
      "把 Key 粘贴到下面，点「测试并保存」。",
    ],
    cost: "按使用量付费；需要海外网络与支付方式。",
    needsKey: true,
  },
  ollama: {
    label: "本地 Ollama",
    provider: "openai",
    base_url: "http://localhost:11434/v1",
    model: "qwen2.5:7b",
    link: "https://ollama.com/download",
    linkLabel: "打开 Ollama 下载页",
    title: "在电脑上运行本地模型",
    steps: [
      "先安装 Ollama（<a href=\"https://ollama.com/download\" target=\"_blank\" rel=\"noopener\">ollama.com/download</a>）。",
      "安装后打开命令行，运行 <code>ollama pull qwen2.5:7b</code> 下载模型。",
      "回到这里点「测试并保存」；如果连不上，说明 Ollama 还没启动。",
    ],
    cost: "本地运行不收费，但会占用电脑内存和磁盘，首次下载需要一些时间。",
    needsKey: false,
  },
  custom: {
    label: "其他兼容服务",
    provider: "openai",
    base_url: "",
    model: "",
    link: "",
    linkLabel: "",
    title: "使用你自己的接口",
    steps: [
      "展开下面的「高级设置」，填入接口地址和模型名称。",
      "如果服务商给了 Key，把 Key 粘贴到下面。",
      "点「测试并保存」。",
    ],
    cost: "请确认接口地址可访问、Key 有效；不熟悉的参数保持默认即可。",
    needsKey: true,
  },
  demo: {
    label: "示例模式",
    provider: "demo",
    base_url: "",
    model: "",
    link: "",
    linkLabel: "",
    title: "先用示例模式体验",
    steps: [
      "不用配置任何东西，点下面「测试并保存」即可。",
      "示例模式的内容由本地模板生成，<b>不是真 AI 回答</b>；适合先熟悉界面。",
      "想让它真正按你的情况生成学习路径时，再回来选一个 AI 服务。",
    ],
    cost: "",
    needsKey: false,
  },
};

const ONBOARDING_SLIDES = [
  {
    title: "这是一张「从目标出发」的学习地图",
    sub: "不用先学完所有基础，只要说清你想学什么或想做成什么。",
    html: `
      <div class="ob-visual">
        <div class="ob-chip">🎯 说一个目标</div><span class="ob-arrow">→</span>
        <div class="ob-chip">🧭 得到学习路径</div><span class="ob-arrow">→</span>
        <div class="ob-chip accent">📖 点开第一个知识点</div>
      </div>
      <p>knet 会把一个大目标拆成<strong>按顺序学的小知识点</strong>，每个知识点都告诉你：是什么、为什么重要、学会的标准是什么。</p>
      <p>你可以只看自己的学习路径，也可以随时点「知识地图」浏览全部内容。</p>`,
  },
  {
    title: "怎么用：三步就够",
    sub: "所有复杂设置都可以先不管。",
    html: `
      <ol class="ob-list">
        <li><b>点「＋ 新建目标」</b>，用大白话写下你想学什么、想做成什么。<span>不知道写什么？点示例也行。</span></li>
        <li><b>看「学习路径」</b>，按阶段从上到下学；旁边「清单 / 图解」可以切换看法。<span>推荐新手用清单。</span></li>
        <li><b>点开一个知识点</b>，在右侧看「学懂它」；不懂就切到「提问」，学会就标「已会」。</li>
      </ol>
      <p class="ob-note">右上角的「示例模式」表示现在没有接入真 AI，内容由本地模板生成；想接入真 AI 时点右上角的模型按钮。</p>`,
  },
  {
    title: "选一个开始方式",
    sub: "之后随时可以从右上角「更多 → 新手引导」再看一遍。",
    html: `
      <div class="ob-start-grid">
        <button type="button" class="ob-start-card" data-ob-action="example-web">
          <b>我是零基础，先看示例</b>
          <small>「零基础做第一个网页」：认识 HTML、CSS，做出并发布一个小网页。</small>
        </button>
        <button type="button" class="ob-start-card" data-ob-action="new">
          <b>我有自己的目标</b>
          <small>用一句话写下你想学什么或想做成什么，我来拆成学习路径。</small>
        </button>
      </div>
      <button type="button" class="ob-browse" data-ob-action="browse">先自己逛逛学习地图 →</button>`,
  },
];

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
  bindGoalModal();
  bindEditModals();
  bindOnboarding();
  bindMobileNotice();
  bindDataLocationModal();
  bindOverviewModal();
  bindShortcutsModal();
  bindRouteList();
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
  else notify("读取 AI 配置失败：" + configResult.reason.message, "error");
  if (goalsResult.status === "fulfilled") state.goals = goalsResult.value.goals || [];
  else notify("读取目标列表失败：" + goalsResult.reason.message, "error");
  if (graphResult.status === "fulfilled") state.baseGraph = graphResult.value;

  renderGoalSelect();
  renderAgentStatus();
  if (state.goals.length) {
    const stored = storageGet("knet.activeGoal");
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
  applyTreeViewMode();
  maybeShowOnboarding();
  maybeShowMobileNotice();
}

function initCanvas() {
  canvas = new GraphCanvas($("#c"), {
    tipElement: $("#tip"),
    onSelect: (id) => {
      state.selectedNodeId = id || null;
      workbench.setNode(id, state.graph);
      refreshNodeDock(id);
      syncRouteListActive();
    },
    onAnchor: (anchor) => {
      if (!anchor) return;
      hideNodeDock();
      const isGoal = state.goal && anchor.id === state.goal.id;
      state.view = "tree";
      canvas.openTree("ANCHOR:" + anchor.id, isGoal ? { smartInitial: true } : { depth: 1 });
      updateViewButtons();
      applyTreeViewMode();
      scheduleCanvasResize(true);
    },
    onExampleClick: () => {
      openGoalModal(EXAMPLES.web);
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
  if (!id) return null;
  if (canvas && canvas.byId && canvas.byId[id]) return canvas.byId[id];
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
         ? '<button data-dock-action="why">✨ 补充先学内容</button>'
         : '<button data-dock-action="plan">🎯 以此新建目标</button>'}`
    : `${atRoot ? "" : '<button data-dock-action="tree">🔍 只看这个知识点</button>'}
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
      renderRouteList();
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
    html += contextHeader(node.name, `${domain}`);
    html += contextButton("study", "📖 学懂它", `data-node-id="${escapeHtml(node.id)}"`);
    html += contextButton("ask", "💬 让助手用大白话讲讲", `data-node-id="${escapeHtml(node.id)}"`);
    html += contextButton("note", "📝 记笔记", `data-node-id="${escapeHtml(node.id)}"`);
    html += '<div class="ctx-sep"></div>';
    html += contextButton("tree", "🌳 以它为起点展开学习树", `data-node-id="${escapeHtml(node.id)}"`);
    if (inTarget) {
      html += contextButton("why", "⬅ 补充要先学的", `data-node-id="${escapeHtml(node.id)}"`);
      html += contextButton("how", "➡ 拆成具体步骤", `data-node-id="${escapeHtml(node.id)}"`);
    } else {
      html += contextButton("plan", "🎯 以此新建学习目标", `data-node-id="${escapeHtml(node.id)}"`);
    }
    if (isGraph) html += contextButton("path", "📍 找两个知识点的连接", `data-node-id="${escapeHtml(node.id)}"`);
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
    html += contextButton("stage-focus", "🎯 学这个阶段的第一个未学知识点", `data-stage-key="${escapeHtml(item.key)}"`);
    html += contextButton("stage-ask", "💬 问问这一阶段怎么学最省力", `data-stage-key="${escapeHtml(item.key)}"`);
  } else {
    html += contextHeader(isGraph ? "知识地图" : "学习路径", "画布操作");
    html += contextButton("center", "⌖ 居中适配视图");
    if (isGraph) {
      html += contextButton("switch-tree", "🕸 切换为学习路径");
      html += contextButton("toggle-rel", "✨ 显示/隐藏横向关联线");
      if (canvas.hasPinned()) html += contextButton("unpin", "↺ 恢复自动排布");
    } else {
      html += contextButton("depth-1", "📁 只看阶段");
      html += contextButton("depth-2", "📂 展开知识点");
      html += contextButton("depth-99", "🌳 全部展开");
      if (state.goal && !state.goal.isGlobal && !canvas.isTreeRoot("ANCHOR:" + state.goal.id)) {
        html += contextButton("home", "🏠 回到目标主路径");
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
    workbench.createGoal(`学会「${node.name}」`, `围绕「${node.name}」生成一条从零开始的学习路径。`);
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
    applyTreeViewMode();
    scheduleCanvasResize(true);
  } else if (action === "toggle-rel") canvas.toggleEdge("rel");
  else if (action === "unpin") canvas.unpinAll();
  else if (action.startsWith("depth-")) applyTreeDepth(Number(action.split("-")[1]));
  else if (action === "home" && state.goal && !state.goal.isGlobal) {
    state.view = "tree";
    canvas.openTree("ANCHOR:" + state.goal.id, { smartInitial: true });
    updateViewButtons();
    applyTreeViewMode();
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
      if (node) workbench.createGoal(`学会「${node.name}」`, `围绕「${node.name}」生成一条从零开始的学习路径。`);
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
        renderRouteList();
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
        `学会「${node.name}」`,
        `围绕知识点「${node.name}」生成一条从零开始的学习路径，包含先学什么和动手练习。`,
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
    onOpenSettings: () => openSettings(),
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
  const saved = Number(storageGet("knet.wbWidth"));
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
      if (width >= 320 && width <= 760) storageSet("knet.wbWidth", String(width));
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
  state.selectedNodeId = null;
  state.view = "tree";
  state.scope = "goal";
  storageSet("knet.activeGoal", goalId);
  workbench.setGoal(graph.goal, graph);
  workbench.setNode(null, graph);
  workbench.setCollapsed(window.innerWidth <= 920);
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
  applyTreeViewMode();
  renderRouteList();
}

function globalGoal(graph = null) {
  const stats = graph && graph.stats ? graph.stats : {};
  const total = stats.nodes || (graph && graph.nodes ? graph.nodes.length : 316);
  return {
    id: "__global__",
    title: "全库知识网",
    isGlobal: true,
    prompt: `浏览并学习共享基座中的 ${total} 个知识节点`,
    story: `以全库 ${total} 节点作为共享知识基座，先建立全局认知，再把单个节点挂到自己的目标树上。`,
    done: "能用自己的话说清所选知识点是什么、为什么重要、要先学什么，以及接下来怎么练。",
    non_goals: [
      "公共知识库不直接补充新知识点，需要先新建或选择一个学习目标",
      "不把全库浏览记录冒充成某个目标的完成进度",
    ],
    steps: [],
    root_node_ids: [],
    stats,
  };
}

function exampleAnchorData() {
  return {
    id: "web",
    name: BEGINNER_EXAMPLE.title,
    isExample: true,
    steps: BEGINNER_EXAMPLE.steps.map(step => ({
      code: step.code,
      label: step.label,
      goal: step.goal,
      nodes: [],
      items: step.items.map((item, idx) => ({
        id: `example.web.${step.code.toLowerCase()}.${idx}`,
        name: item.name,
        summary: item.summary,
        domain: "frontend",
      })),
    })),
  };
}

async function loadBaseGraph(options = {}) {
  if (!state.baseGraph) state.baseGraph = await api.getGraph();
  state.graph = state.baseGraph;
  state.goal = globalGoal(state.graph);
  state.activeGoalId = null;
  state.selectedNodeId = null;
  storageRemove("knet.activeGoal");
  workbench.setGoal(state.goal, state.graph);
  workbench.setNode(null, state.graph);
  workbench.setCollapsed(window.innerWidth <= 920);
  updatePanelButton();
  canvas.setGraphData(state.graph, { initial: true, fit: false });
  canvas.setExampleAnchor(exampleAnchorData());
  canvas.setDomains([...new Set(state.graph.nodes.map(node => node.domain).filter(Boolean))]);
  canvas.clearAll();
  const initialView = options.view === "graph" ? "graph" : "tree";
  state.view = initialView;
  state.scope = "all";
  canvas.setScope("all");
  if (initialView === "tree") {
    canvas.openTree("EXAMPLE:web", { depth: 2, keepHistory: false });
  } else {
    canvas.setMode("graph");
    canvas.fit();
  }
  renderGoalSelect();
  renderGraphBar();
  updateTopStats();
  updateViewButtons();
  updateScopeButtons();
  scheduleCanvasResize(true);
  applyTreeViewMode();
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
  renderRouteList();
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
  renderRouteList();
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
      applyTreeViewMode();
      renderRouteList();
      scheduleCanvasResize(true);
    } else {
      state.view = "graph";
      canvas.setMode("graph");
      canvas.fit();
      workbench.setNode(null, state.graph);
      updateViewButtons();
      applyTreeViewMode();
      scheduleCanvasResize(true);
    }
  });
  $("#btn-view-tree")?.addEventListener("click", () => {
    state.view = "tree";
    if (state.goal && !state.goal.isGlobal) {
      canvas.openTree("ANCHOR:" + state.goal.id, { smartInitial: true });
    } else {
      canvas.setExampleAnchor(exampleAnchorData());
      canvas.openTree("EXAMPLE:web", { depth: 2, keepHistory: false });
    }
    state.selectedNodeId = null;
    workbench.setNode(null, state.graph);
    updateViewButtons();
    applyTreeViewMode();
    renderRouteList();
    scheduleCanvasResize(true);
  });
  $("#btn-view-graph")?.addEventListener("click", () => {
    state.view = "graph";
    canvas.setMode("graph");
    canvas.fit();
    workbench.setNode(null, state.graph);
    updateViewButtons();
    applyTreeViewMode();
    scheduleCanvasResize(true);
  });
  $("#btn-new-goal")?.addEventListener("click", () => {
    closeAllPopovers();
    openGoalModal();
  });
  $("#btn-onboarding")?.addEventListener("click", () => {
    closeAllPopovers();
    openOnboarding();
  });
  $("#btn-overview")?.addEventListener("click", () => {
    closeAllPopovers();
    openOverviewModal();
  });
  $("#btn-menu-overview")?.addEventListener("click", () => {
    closeAllPopovers();
    openOverviewModal();
  });
  $("#btn-shortcuts")?.addEventListener("click", () => {
    closeAllPopovers();
    openShortcutsModal();
  });
  $("#btn-data-location")?.addEventListener("click", () => {
    closeAllPopovers();
    showDataLocation();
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

function navigateToNode(id, options = {}) {
  if (!id || !canvas) return;
  state.selectedNodeId = id;
  const inListMode = state.view === "tree" && state.treeView === "list";
  if (inListMode) {
    syncRouteListActive();
    const card = $(`#route-list [data-route-node="${CSS.escape(id)}"]`);
    if (card) {
      card.scrollIntoView({ behavior: "smooth", block: "nearest" });
    } else if (options.revealCanvas !== false) {
      // 目标清单里没有该节点（如跨库搜索的公共知识点）：自动切到图解树展示其依赖脉络
      state.treeView = "canvas";
      applyTreeViewMode();
      canvas.openTree(id, { depth: 3 });
      scheduleCanvasResize(true);
    }
  } else if (canvas.state.mode === "tree") {
    canvas.openTree(id, { depth: options.depth || 2 });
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
    handle.title = workbench && workbench.collapsed ? "展开右侧学习助手" : "收起右侧学习助手";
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
    const total = stats.node_count || (state.graph ? state.graph.nodes.length : 316);
    element.textContent = `全库 ${total} 节点 · 已掌握 ${stats.mastered_count || 0}/${total} (${Math.round(stats.progress_pct || 0)}%)`;
  } else if (state.goal) {
    const stats = state.goal.stats || (state.graph && state.graph.stats) || {};
    element.textContent = `${stats.node_count || 0} 节点 · 已掌握 ${stats.mastered_count || 0}/${stats.node_count || 0} (${Math.round(stats.progress_pct || 0)}%)`;
  } else if (state.graph) {
    const stats = state.graph.stats || {};
    element.textContent = `${stats.nodes || state.graph.nodes.length} 个知识点 · ${stats.prereq_edges || 0} 条先学关系 · ${stats.rel_edges || 0} 条相关关系`;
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
  label.textContent = current ? `🎯 ${shortTitle} · ${pct}%` : "📚 选择学习目标";
  button.title = current ? `当前学习目标：${current.title} · ${pct}%` : "切换学习目标，或浏览公共知识库";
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
    <div class="workspace-section-title">我的学习目标</div>
    ${goalRows || '<div class="workspace-empty">还没有学习目标。点上面的「＋ 新建目标」，或在右侧直接说你想学什么。</div>'}
    <div class="pop-sep"></div>
    <div class="workspace-section-title">公共知识库</div>
    <button class="workspace-item ${currentId ? "" : "active"}" data-workspace-id="">
      <span class="ws-icon">✨</span>
      <span class="ws-copy"><b>全部 ${state.baseGraph ? state.baseGraph.nodes.length : 316} 个基础知识</b><small>可自由浏览、搜索与提问</small></span>
      ${currentId ? "" : '<span class="ws-check">✓</span>'}
    </button>
    <div class="pop-sep"></div>
    <button class="workspace-item" data-workspace-action="new-goal">
      <span class="ws-icon">＋</span>
      <span class="ws-copy"><b>新建学习目标</b><small>用大白话说你想学什么</small></span>
    </button>
    <button class="workspace-item" data-workspace-action="backup">
      <span class="ws-icon">💾</span>
      <span class="ws-copy"><b>备份学习数据</b><small>导出全部目标、笔记与进度</small></span>
    </button>
    <button class="workspace-item" data-workspace-action="restore">
      <span class="ws-icon">📥</span>
      <span class="ws-copy"><b>恢复备份</b><small>从之前导出的文件恢复</small></span>
    </button>`;
  menu.classList.toggle("open", wasOpen);
  menu.querySelectorAll("[data-workspace-id]").forEach(item => {
    item.addEventListener("click", async () => {
      const id = item.dataset.workspaceId;
      menu.classList.remove("open");
      button.setAttribute("aria-expanded", "false");
      try {
        if (!id) await loadBaseGraph({ view: "graph" });
        else if (id !== state.activeGoalId) await loadGoal(id);
      } catch (error) {
        notify(error.message, "error");
      }
    });
  });
  menu.querySelectorAll("[data-workspace-action]").forEach(item => {
    item.addEventListener("click", () => {
      const action = item.dataset.workspaceAction;
      menu.classList.remove("open");
      button.setAttribute("aria-expanded", "false");
      if (action === "new-goal") openGoalModal();
      else if (action === "backup") exportBackup();
      else if (action === "restore") {
        const input = $("#backup-file-input");
        if (input) { input.value = ""; input.click(); }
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
      ? "示例模式 · 接入真 AI"
      : `${model || effective} 已接入`;
  }
  const button = $("#model-pill");
  state.demo = effective === "demo";
  document.body.classList.toggle("demo-mode", state.demo);
  if (button) {
    const thinking = (state.config && state.config.thinking_mode)
      || (state.health && state.health.thinking_mode) || "auto";
    const thinkingLabel = { off: "关闭", auto: "自动", low: "轻度", medium: "标准", high: "深度" }[thinking] || thinking;
    const base = effective === "demo"
      ? "当前是示例模式：内容由本地模板生成，不是真 AI 回答。点这里接入真实 AI"
      : `已接入真实 AI：${effective}${model ? " · " + model : ""}，点击修改`;
    button.title = `${base} · 思考模式：${thinkingLabel}`;
  }
  if (workbench && typeof workbench.setDemoMode === "function") workbench.setDemoMode(state.demo);
  const goalNote = $("#goal-mode-note");
  if (goalNote) {
    goalNote.textContent = state.demo
      ? "示例模式不接 AI，内容由本地模板生成，适合先熟悉界面；接入真实 AI 后会结合你的描述生成。"
      : "已接入真实 AI，会根据你的描述生成学习路径。";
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
    if (!(state.treeView === "list" && state.view === "tree")) {
      let rootLabel = viewState.treeRoot || "";
      let rootMeta = `${viewState.treeUnique} 个知识点 · ${viewState.treeDepth} 层`;
      if (rootLabel.startsWith("EXAMPLE:")) {
        rootLabel = `示例路线 · ${BEGINNER_EXAMPLE.title}`;
        rootMeta = "零基础示例（点任意节点即可以此开始）";
        $("#tb-home").style.display = "none";
      } else if (rootLabel.startsWith("ANCHOR:")) {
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
          if (state.goal && state.goal.isGlobal) rootLabel = "示例路线 · " + rootLabel;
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
    }
    $("#tb-dir-back").classList.toggle("active", viewState.treeDir === "back");
    $("#tb-dir-fwd").classList.toggle("active", viewState.treeDir === "fwd");
    $("#tb-style-tree").classList.toggle("active", viewState.treeStyle === "tree");
    $("#tb-style-dag").classList.toggle("active", viewState.treeStyle === "dag");
    $(".depth-btns").style.display = viewState.treeStyle === "tree" ? "flex" : "none";
    $$(".depth-btns [data-depth]").forEach(button => {
      button.classList.toggle("active", Number(button.dataset.depth) === (state.treeDepthPref || 1));
    });
    $("#tb-hard").classList.toggle("active", viewState.hardOnly);
    $("#tb-hard").textContent = viewState.hardOnly ? "☑ 只看必须先学" : "☐ 只看必须先学";
  }
  const guide = $("#canvas-guide");
  const showGuide = !viewState.sel && (viewState.mode === "tree" || !state.goal || state.goal.isGlobal);
  if (guide) {
    guide.textContent = viewState.mode === "tree"
      ? "点一下知识点看讲解 · 双击展开它需要先学什么"
      : "点一下知识点看讲解 · 右侧可以直接提问";
    guide.classList.toggle("hide", !showGuide);
  }
  if (previousMode !== viewState.mode) scheduleCanvasResize(true);
  if (viewState.sel && !String(viewState.sel).startsWith("ANCHOR:")) refreshNodeDock(viewState.sel);
  else if (!viewState.sel) hideNodeDock();
}

function applyTheme(theme) {
  state.theme = theme === "light" ? "light" : "dark";
  document.body.classList.toggle("light", state.theme === "light");
  storageSet("knet.theme", state.theme);
  const button = $("#btn-theme");
  if (button) button.textContent = state.theme === "light" ? "☾ 切换暗色模式" : "☀ 切换亮色模式";
  if (canvas) canvas.setTheme(state.theme === "light");
  // 域配色随主题切换：已渲染的分类胶囊 / 搜索下拉 / 总览卡片需要跟着重绘，否则仍是旧主题的低对比度颜色
  if (state.graph) renderGraphBar();
  if ($("#search-drop")?.style.display === "block") renderSearch($("#q")?.value || "");
  if ($("#overview-modal")?.classList.contains("open")) renderOverviewGrid();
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
      if ($("#shortcuts-modal")?.classList.contains("open")) closeShortcutsModal();
      else if ($("#overview-modal")?.classList.contains("open")) closeOverviewModal();
      else if ($("#onboarding-modal")?.classList.contains("open")) closeOnboarding();
      else if ($("#data-location-modal")?.classList.contains("open")) closeDataLocationModal();
      else if ($("#goal-modal")?.classList.contains("open")) closeGoalModal();
      else if ($("#goal-edit-modal")?.classList.contains("open")) closeGoalEdit();
      else if ($("#node-edit-modal")?.classList.contains("open")) closeNodeEdit();
      else if ($("#settings-modal")?.classList.contains("open")) closeSettings();
      else if ($(".popover.open") || $("#legend")?.classList.contains("open")) closeAllPopovers();
      else if (workbench && workbench.chatQuickOpen) workbench.closeTransient();
      else if ($("#search-drop")?.style.display === "block") hideSearch();
      else if (canvas && canvas.state.traceKind === "domain") canvas.clearAll();
      return;
    }
    if (event.isComposing || event.keyCode === 229) return;
    if (event.target.closest("input, textarea, select, [contenteditable]")) return;
    if ($(".modal-backdrop.open")) return;
    if (!event.ctrlKey && !event.metaKey && !event.altKey && (event.key === "?" || (event.key === "/" && event.shiftKey))) {
      event.preventDefault();
      openShortcutsModal();
      return;
    }
    if (!event.ctrlKey && !event.metaKey && !event.altKey && (event.key === "o" || event.key === "O")) {
      event.preventDefault();
      openOverviewModal();
      return;
    }
    if (event.altKey && event.key === "1") {
      event.preventDefault();
      $("#btn-view-tree")?.click();
    } else if (event.altKey && event.key === "2") {
      event.preventDefault();
      $("#btn-view-graph")?.click();
    } else if (!event.ctrlKey && !event.metaKey && !event.altKey && !(state.view === "tree" && state.treeView === "list")) {
      if (event.key === "+" || event.key === "=") { event.preventDefault(); canvas.zoomIn(); }
      else if (event.key === "-") { event.preventDefault(); canvas.zoomOut(); }
      else if (event.key === "0") { event.preventDefault(); canvas.fit(); }
    }
  });
}

function bindTreebar() {
  $$("#tree-view-seg [data-tree-view]").forEach(button => {
    button.addEventListener("click", () => {
      state.treeView = button.dataset.treeView === "canvas" ? "canvas" : "list";
      storageSet("knet.treeView", state.treeView);
      applyTreeViewMode();
      if (state.treeView === "canvas") scheduleCanvasResize(true);
    });
  });
  $("#tb-back")?.addEventListener("click", () => canvas.treeBack());
  $("#tb-home")?.addEventListener("click", () => {
    if (!state.goal || state.goal.isGlobal) return;
    state.view = "tree";
    canvas.openTree("ANCHOR:" + state.goal.id, { smartInitial: true });
    updateViewButtons();
    applyTreeViewMode();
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
// 学习路径清单视图（小白默认视图）
// ===========================================================================
function applyTreeViewMode() {
  const listMode = state.treeView === "list" && state.view === "tree";
  const stage = $("#stage");
  const list = $("#route-list");
  if (stage) stage.classList.toggle("list-mode", listMode);
  if (list) list.hidden = !listMode;
  const treebar = $("#treebar");
  if (treebar) treebar.classList.toggle("list-mode", listMode);
  $$("#tree-view-seg [data-tree-view]").forEach(button => {
    button.classList.toggle("active", button.dataset.treeView === state.treeView);
  });
  if (listMode) renderRouteList();
  else if (canvas) updateFromCanvas(canvas.getViewState());
  if (canvas) canvas.resize();
}

function routeStatusText(status) {
  return { mastered: "已会", learning: "在学", skipped: "跳过" }[status] || "未学";
}

function renderRouteList() {
  const host = $("#route-list");
  if (!host || !state.graph || !state.goal) return;
  if (!(state.treeView === "list" && state.view === "tree")) return;
  const nodesById = new Map((state.graph.nodes || []).map(node => [node.id, node]));
  const isGlobal = !!state.goal.isGlobal;
  let steps = [];
  let title = state.goal.title || "学习路径";
  let subtitle = "";
  let note = "";
  let exampleSteps = null;
  if (isGlobal) {
    title = `示例路线 · ${BEGINNER_EXAMPLE.title}`;
    subtitle = "你还没有自己的学习目标。下面是一条给完全零基础的人准备的示例路线，可以先看看 knet 会怎样带你学。";
    exampleSteps = BEGINNER_EXAMPLE.steps;
    state.routeExample = {
      title: BEGINNER_EXAMPLE.title,
      prompt: BEGINNER_EXAMPLE.prompt,
      background: BEGINNER_EXAMPLE.background,
      depth: BEGINNER_EXAMPLE.depth,
    };
    note = `<div class="route-list-actions">
      <button class="btn primary sm" data-route-action="use-example">用这个示例开始</button>
      <button class="btn sm" data-route-action="use-agent-example">🤖 从零做出自己的 AI Agent</button>
      <button class="btn sm" data-route-action="new-goal">＋ 新建我自己的目标</button>
    </div>`;
  } else {
    steps = state.goal.steps || [];
    const stats = state.goal.stats || {};
    const pct = Math.round(stats.progress_pct || 0);
    subtitle = `已掌握 ${stats.mastered_count || 0}/${stats.node_count || 0}（${pct}%） · 共 ${steps.length} 个学习阶段`;
    state.routeExample = null;
    const nextId = stats.recommended_next_node_id;
    const nextNode = nextId ? nodesById.get(nextId) : null;
    note = `<div class="route-progress-bar" aria-label="目标学习进度 ${pct}%"><i style="width:${pct}%"></i></div>`
      + (state.goal.done ? `<div class="route-goal-done"><b>学完你能做到：</b>${escapeHtml(state.goal.done)}</div>` : "")
      + (nextNode ? `<button type="button" class="route-next-cta" data-route-node="${escapeHtml(nextNode.id)}">
          <span class="route-next-badge">推荐下一步</span>
          <b>${escapeHtml(nextNode.name)}</b>
          <small>${escapeHtml(nextNode.summary || "点开继续学习")}</small>
          <span class="route-next-go">开始学习 →</span>
        </button>` : "");
  }
  const stepList = exampleSteps ? [] : steps.map((step, index) => ({
    code: step.code || `第${index + 1}步`,
    label: step.label || `阶段 ${index + 1}`,
    goal: step.goal || "",
    nodes: (step.nodes || []).filter(id => nodesById.has(id)),
  })).filter(step => step.nodes.length);
  let html = `<div class="route-list-inner">
    <header class="route-list-head">
      <h2>${escapeHtml(title)}</h2>
      <p>${escapeHtml(subtitle)}</p>
    </header>
    ${note}`;
  if (exampleSteps) {
    exampleSteps.forEach(step => {
      html += `<section class="route-step">
        <div class="route-step-head">
          <span class="route-step-no">${escapeHtml(step.code)}</span>
          <div><h3>${escapeHtml(step.label)}</h3>${step.goal ? `<p>${escapeHtml(step.goal)}</p>` : ""}</div>
        </div>
        <div class="route-step-nodes">`;
      step.items.forEach(item => {
        html += `<button type="button" class="route-node-card example" data-route-action="use-example">
          <span class="route-node-dot"></span>
          <span class="route-node-main">
            <b>${escapeHtml(item.name)}</b>
            <small>${escapeHtml(item.summary)}</small>
          </span>
          <span class="route-node-state">试试示例 →</span>
        </button>`;
      });
      html += `</div></section>`;
    });
    html += `</div>`;
  } else if (!stepList.length) {
    html += `<div class="route-list-empty"><b>还没有可以显示的知识点</b><p>点「＋ 新建目标」生成一条学习路径。</p></div></div>`;
  } else {
    stepList.forEach(step => {
      const stepDone = step.nodes.filter(id => {
        const st = (nodesById.get(id)?._progress || {}).status;
        return st === "mastered" || st === "skipped";
      }).length;
      const stepComplete = step.nodes.length > 0 && stepDone === step.nodes.length;
      html += `<section class="route-step${stepComplete ? " complete" : ""}">
        <div class="route-step-head">
          <span class="route-step-no">${escapeHtml(step.code)}</span>
          <div class="route-step-copy"><h3>${escapeHtml(step.label)}</h3>${step.goal ? `<p>${escapeHtml(step.goal)}</p>` : ""}</div>
          <span class="route-step-count${stepComplete ? " done" : ""}">${stepDone}/${step.nodes.length}${stepComplete ? " ✓" : ""}</span>
        </div>
        <div class="route-step-nodes">`;
      step.nodes.forEach(id => {
        const node = nodesById.get(id);
        if (!node) return;
        const status = (node._progress && node._progress.status) || "unstarted";
        const activeClass = state.selectedNodeId === id ? " active" : "";
        const markers = `${node._origin === "agent" ? '<span class="route-node-mark" title="补充的知识点">✨</span>' : ""}${node._has_note ? '<span class="route-node-mark" title="已有学习笔记">📝</span>' : ""}`;
        html += `<button type="button" class="route-node-card status-${status}${activeClass}" data-route-node="${escapeHtml(id)}">
          <span class="route-node-dot"></span>
          <span class="route-node-main">
            <b>${escapeHtml(node.name || id)}${markers}</b>
            <small>${escapeHtml(node.summary || "点开查看讲解")}</small>
          </span>
          <span class="route-node-state">${routeStatusText(status)}</span>
        </button>`;
      });
      html += `</div></section>`;
    });
    html += `</div>`;
  }
  host.innerHTML = html;
  const tbTitle = $("#tb-root-title");
  const tbMeta = $("#tb-root-meta");
  if (tbTitle) tbTitle.textContent = title;
  const stats = state.goal.stats || {};
  if (tbMeta) {
    tbMeta.textContent = isGlobal
      ? "示例路线"
      : `已掌握 ${stats.mastered_count || 0}/${stats.node_count || 0} · ${Math.round(stats.progress_pct || 0)}%`;
  }
  const tbBack = $("#tb-back"); if (tbBack) tbBack.style.display = "none";
  const tbHome = $("#tb-home"); if (tbHome) tbHome.style.display = "none";
}

function syncRouteListActive() {
  $$("#route-list [data-route-node]").forEach(btn => {
    btn.classList.toggle("active", btn.dataset.routeNode === state.selectedNodeId);
  });
}

function bindRouteList() {
  const host = $("#route-list");
  host?.addEventListener("click", event => {
    const nodeButton = event.target.closest("[data-route-node]");
    if (nodeButton) {
      state.selectedNodeId = nodeButton.dataset.routeNode;
      syncRouteListActive();
      navigateToNode(nodeButton.dataset.routeNode);
      return;
    }
    const actionButton = event.target.closest("[data-route-action]");
    if (!actionButton) return;
    const action = actionButton.dataset.routeAction;
    if (action === "new-goal") openGoalModal();
    if (action === "use-example" && state.routeExample) openGoalModal(state.routeExample);
    if (action === "use-agent-example") {
      workbench.createGoal(EXAMPLES.agent.title, EXAMPLES.agent.prompt);
    }
  });
}

// ===========================================================================
// Graph context bar / filters
// ===========================================================================
const DOMAIN_COLOR = {
  product: "#f59e0b", design: "#f472b6", frontend: "#38bdf8", backend: "#22c55e",
  data: "#14b8a6", "ai-app": "#a78bfa", "ai-core": "#818cf8", "ai-agent": "#06b6d4",
  arch: "#eab308", ops: "#94a3b8", security: "#ef4444", cs: "#60a5fa", math: "#c084fc", craft: "#fb923c",
};
// 亮色主题专用：原霓虹色在浅色背景上对比度只有 1.8–2.8:1，搜索下拉与分类胶囊里的域圆点/文字会看不清
const DOMAIN_COLOR_LIGHT = {
  product: "#9f6607", design: "#b05284", frontend: "#247aa1", backend: "#17833f",
  data: "#0e8074", "ai-app": "#7a65b7", "ai-core": "#636bbe", "ai-agent": "#047d92",
  arch: "#8f6d05", ops: "#697382", security: "#d03b3b", cs: "#4474b1", math: "#a154ad", craft: "#a76128",
};
const domainColor = domain =>
  (state.theme === "light" ? DOMAIN_COLOR_LIGHT : DOMAIN_COLOR)[domain]
  || (state.theme === "light" ? "#4474b1" : "#60a5fa");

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
    { id: "hard", label: "必须先学", color: "var(--hard)", on: canvas.state.showHard },
    { id: "soft", label: "建议先学", color: "var(--soft)", on: canvas.state.showSoft },
    { id: "rel", label: "相关知识点", color: "var(--rel)", on: canvas.state.showRel },
    { id: "anchor", label: "目标起点", color: "var(--gold)", on: canvas.state.showAnchors },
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
    <div class="filter-section-title">连线类型</div>
    <div class="filter-grid">
      ${edgePills.map(pill => `
        <span class="l-pill ${pill.on ? "on" : "off"}" data-edge="${pill.id}" style="color:${pill.color}">
          <span class="dot" style="background:${pill.color}"></span>${pill.label}
        </span>`).join("")}
    </div>
    <div class="filter-section-title">知识分类（Shift+单击 只看这一类）</div>
    <div class="filter-grid">
      <span class="l-pill" data-domain-all style="color:var(--accent)">全部分类</span>
      ${domains.map(domain => `
        <span class="l-pill ${activeDomains.has(domain) ? "on" : "off"}" data-domain="${domain}" style="color:${domainColor(domain)}">
          <span class="dot" style="background:${domainColor(domain)}"></span>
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
  input.setAttribute("role", "combobox");
  input.setAttribute("aria-autocomplete", "list");
  input.setAttribute("aria-controls", "search-drop");
  input.setAttribute("aria-expanded", "false");
  drop.setAttribute("role", "listbox");
  input.addEventListener("input", () => {
    if (state.searchTimer) clearTimeout(state.searchTimer);
    const val = input.value;
    if (!val.trim()) {
      hideSearch();
      return;
    }
    state.searchTimer = setTimeout(() => {
      state.searchTimer = null;
      renderSearch(val);
    }, 120);
  });
  input.addEventListener("focus", () => { if (input.value.trim()) renderSearch(input.value); });
  input.addEventListener("keydown", event => {
    if (event.key === "Escape") {
      hideSearch();
      input.blur();
      return;
    }
    if (drop.style.display !== "block" || !state.searchResults.length) return;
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
    }
  });
  document.addEventListener("click", event => {
    if (!event.target.closest(".search-wrap")) hideSearch();
  });
  window.addEventListener("keydown", event => {
    if (event.isComposing || event.keyCode === 229) return;
    if ($(".modal-backdrop.open")) return;
    if (event.key === "/" && !event.shiftKey && !event.ctrlKey && !event.metaKey && !event.altKey
      && document.activeElement !== input && !event.target.closest("input, textarea, select, [contenteditable]")) {
      event.preventDefault();
      input.focus();
    }
  });
}

function renderSearch(query) {
  const drop = $("#search-drop");
  const input = $("#q");
  const value = String(query || "").trim();
  if (!value) { hideSearch(); return; }
  state.searchResults = canvas.search(value, 14);
  state.searchIndex = 0;
  if (!state.searchResults.length) {
    drop.innerHTML = `<div class="s-empty">未找到包含「${escapeHtml(value)}」的知识点，试试换个关键词或在右侧直接提问</div>`;
  } else {
    drop.innerHTML = state.searchResults.map((node, index) => `
      <div class="s-item ${index === 0 ? "act" : ""}" role="option" aria-selected="${index === 0 ? "true" : "false"}" data-id="${escapeHtml(node.id)}">
        <span class="s-dot" style="background:${domainColor(node.domain)}"></span>
        <div class="s-main">
          <div class="s-name">${escapeHtml(node.name)}${node._in_goal ? ' <span class="s-tag">当前目标</span>' : ""}</div>
          <div class="s-meta">${escapeHtml(node.domain_name || node.domain)} · ${escapeHtml(node.id)}</div>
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
  input?.setAttribute("aria-expanded", "true");
}

function highlightSearch() {
  $$("#search-drop .s-item").forEach((element, index) => {
    const active = index === state.searchIndex;
    element.classList.toggle("act", active);
    element.setAttribute("aria-selected", active ? "true" : "false");
    if (active) element.scrollIntoView({ block: "nearest" });
  });
}

function chooseSearch(node) {
  if (!node) return;
  hideSearch();
  const input = $("#q");
  if (input) { input.value = ""; input.blur(); }
  navigateToNode(node.id, { depth: 3 });
}

function hideSearch() {
  if (state.searchTimer) {
    clearTimeout(state.searchTimer);
    state.searchTimer = null;
  }
  const drop = $("#search-drop");
  if (drop) drop.style.display = "none";
  $("#q")?.setAttribute("aria-expanded", "false");
}

// ===========================================================================
// Goal creation modal
// ===========================================================================
function bindGoalModal() {
  $("#goal-close")?.addEventListener("click", () => { if (!state.goalStreaming) closeGoalModal(); });
  $("#goal-cancel")?.addEventListener("click", () => { if (!state.goalStreaming) closeGoalModal(); });
  $("#goal-submit")?.addEventListener("click", submitGoal);
  $("#goal-title")?.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); submitGoal(); }
  });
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
  $("#goal-submit").textContent = "✨ 生成学习路径";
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
  $("#goal-submit").textContent = "正在生成…";
  $("#goal-progress-panel").classList.add("show");
  $("#goal-stage-list").innerHTML = "";
  $("#goal-delta-preview").textContent = "";
  $("#goal-progress-bar").style.width = "8%";
  $("#goal-progress-title").textContent = "正在理解你的目标…";
  goalStage("正在理解你的目标…");
  try {
    const done = await api.streamGenerateGoal({
      title,
      prompt,
      user_background: background,
      depth: state.newDepth,
      reuse_base: true,
    }, {
      onMeta: meta => {
        $("#goal-progress-title").textContent = meta.provider === "demo"
          ? "示例模式正在生成（模板内容）…"
          : `正在使用 AI 生成 · ${meta.depth || ""}`;
      },
      onStage: data => {
        if (data && data.message) goalStage(data.message);
        $("#goal-progress-title").textContent = (data && data.message) || "正在生成…";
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
    if (!done) throw new Error("生成没有正常结束，请重试一次");
    $$("#goal-stage-list .stage-item.pending").forEach(item => {
      item.classList.remove("pending");
      item.classList.add("done");
      const dot = item.querySelector(".stage-dot");
      if (dot) dot.textContent = "✓";
    });
    goalStage("完成：学习路径已保存。");
    $("#goal-progress-bar").style.width = "100%";
    state.goalStreaming = false;
    $("#goal-modal").classList.remove("open");
    const summary = done.summary || {};
    await refreshGoals();
    await loadGoal(done.goal_id);
    notify(`学习目标已生成：共 ${summary.node_count || 0} 个知识点（新增 ${summary.added_count || 0} 个）`, "success");
  } catch (error) {
    if (error.name === "AbortError") return;
    state.goalStreaming = false;
    $("#goal-error").textContent = error.message || String(error);
    $("#goal-submit").disabled = false;
    $("#goal-submit").textContent = "↻ 重新生成";
    $("#goal-progress-title").textContent = "生成失败，可修改后重试";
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
  $("#edit-goal-title")?.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); saveGoalEdit(); }
  });
  $("#node-edit-close")?.addEventListener("click", closeNodeEdit);
  $("#node-edit-cancel")?.addEventListener("click", closeNodeEdit);
  $("#node-edit-modal")?.addEventListener("click", event => {
    if (event.target.id === "node-edit-modal") closeNodeEdit();
  });
  $("#node-edit-save")?.addEventListener("click", saveNodeEdit);
  $("#edit-node-name")?.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); saveNodeEdit(); }
  });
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
  const targetId = editingNode.id;
  const name = $("#edit-node-name").value.trim();
  if (!name) {
    $("#node-edit-error").textContent = "节点名称不能为空";
    return;
  }
  try {
    const result = await api.patchGoalNode(state.activeGoalId, targetId, {
      name,
      summary: $("#edit-node-summary").value.trim(),
      why: $("#edit-node-why").value.trim(),
    });
    closeNodeEdit();
    applyWorkspaceGraph(state.activeGoalId, result.graph, {});
    workbench.setNode(targetId, result.graph);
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
function detectService(config = {}) {
  const provider = String(config.provider || "demo").toLowerCase();
  const base = String(config.base_url || "").toLowerCase();
  if (provider === "demo") return "demo";
  if (provider === "anthropic") return "anthropic";
  if (base.includes("deepseek")) return "deepseek";
  if (base.includes("openai.com")) return "openai";
  if (base.includes("localhost") || base.includes("127.0.0.1")) return "ollama";
  if (provider === "openai") return base ? "custom" : "demo";
  return "demo";
}

function friendlyConfigError(message) {
  const text = String(message || "");
  if (/api[_ ]?key|unauthorized|authentication|\b401\b|\b403\b/i.test(text)) {
    return "API Key 没有填对，或者还没填。请回到上面重新复制一次，注意不要多复制空格。";
  }
  if (/timed? out|timeout|network|fetch|urlopen|getaddrinfo|name or service/i.test(text)) {
    return "连不上这个服务。请检查网络，或者换一个服务再试。";
  }
  if (/404|model.*not|model_not_found/i.test(text)) {
    return "接口地址或模型名不对。DeepSeek 默认用 deepseek-chat，可以展开「高级设置」检查。";
  }
  return text || "连接失败，请稍后重试。";
}

function bindSettingsModal() {
  $("#settings-close")?.addEventListener("click", closeSettings);
  $("#settings-cancel")?.addEventListener("click", closeSettings);
  $("#settings-modal")?.addEventListener("click", event => {
    if (event.target.id === "settings-modal") closeSettings();
  });
  $$("#cfg-services [data-service]").forEach(button => {
    button.addEventListener("click", () => selectSettingsService(button.dataset.service));
  });
  $("#cfg-temperature")?.addEventListener("input", event => {
    $("#cfg-temp-value").textContent = Number(event.target.value).toFixed(1);
  });
  $$("#cfg-thinking [data-thinking]").forEach(button => {
    button.addEventListener("click", () => {
      $$("#cfg-thinking [data-thinking]").forEach(item => item.classList.toggle("active", item === button));
    });
  });
  $("#cfg-test")?.addEventListener("click", testConnection);
  $("#settings-save")?.addEventListener("click", testAndSaveSettings);
  $("#cfg-test-save")?.addEventListener("click", testAndSaveSettings);
  $("#cfg-copy-link")?.addEventListener("click", copyServiceLink);
  $("#cfg-clear-key")?.addEventListener("click", clearSavedKey);
  $("#cfg-api-key")?.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.isComposing) { event.preventDefault(); testAndSaveSettings(); }
  });
}

function selectSettingsService(name, options = {}) {
  const def = AI_SERVICES[name] || AI_SERVICES.demo;
  state.settingsService = name;
  if (options.fill !== false && name !== "demo" && name !== "custom") {
    $("#cfg-provider").value = def.provider;
    $("#cfg-base-url").value = def.base_url;
    $("#cfg-model").value = def.model;
  }
  if (name === "custom") {
    const presetUrls = new Set(Object.values(AI_SERVICES).map(item => item.base_url).filter(Boolean));
    const presetModels = new Set(Object.values(AI_SERVICES).map(item => item.model).filter(Boolean));
    if (presetUrls.has($("#cfg-base-url").value.trim())) $("#cfg-base-url").value = "";
    if (presetModels.has($("#cfg-model").value.trim())) $("#cfg-model").value = "";
    $("#cfg-provider").value = def.provider;
    $("#cfg-advanced").open = true;
  }
  $("#cfg-api-key").value = "";
  $("#cfg-test-result").textContent = "";
  $("#cfg-test-result").className = "test-result";
  $("#cfg-error").textContent = "";
  renderSettingsService();
  refreshSettingsStatus();
}

function savedKeyForService(name) {
  const cfg = state.config || {};
  const map = cfg.saved_services || {};
  if (map[name]) return map[name];
  if (detectService(cfg) === name && cfg.has_api_key) return cfg.api_key || "已设置";
  return "";
}

function renderSettingsService() {
  const name = state.settingsService;
  const def = AI_SERVICES[name] || AI_SERVICES.demo;
  $$("#cfg-services [data-service]").forEach(button => {
    button.classList.toggle("active", button.dataset.service === name);
  });
  const guide = $("#cfg-guide");
  if (guide) {
    guide.innerHTML = `<div class="cfg-guide-title">${escapeHtml(def.title)}</div>
      <ol>${def.steps.map(step => `<li>${step}</li>`).join("")}</ol>
      ${def.cost ? `<p class="cfg-cost">${def.cost}</p>` : ""}`;
  }
  const keyBlock = $("#cfg-key-block");
  if (keyBlock) keyBlock.style.display = def.needsKey ? "" : "none";
  const copyLink = $("#cfg-copy-link");
  if (copyLink) copyLink.style.display = def.link ? "" : "none";
  const dataNote = $("#cfg-data-note");
  if (dataNote) {
    const dir = state.config && state.config.data_dir;
    dataNote.innerHTML = dir
      ? `数据保存位置：<code>${escapeHtml(dir)}</code>。换电脑或重装前，记得在「更多 → 备份全部学习数据」备份。`
      : "学习数据只保存在本机。建议定期在「更多 → 备份全部学习数据」备份。";
  }
}

function refreshSettingsStatus() {
  const cfg = state.config || {};
  const status = $("#cfg-status");
  if (status) {
    const effective = cfg.effective_provider || (state.health && state.health.provider) || "demo";
    status.innerHTML = effective === "demo"
      ? '<span class="cfg-status-dot demo"></span>当前：<b>示例模式</b>（内容由模板生成，不是真 AI）'
      : `<span class="cfg-status-dot live"></span>当前：<b>已接入真实 AI</b> · ${escapeHtml(cfg.model || effective)}`;
  }
  const svc = state.settingsService;
  const def = AI_SERVICES[svc] || AI_SERVICES.demo;
  const savedKey = savedKeyForService(svc);
  const keyInput = $("#cfg-api-key");
  if (keyInput) {
    keyInput.placeholder = savedKey
      ? `已保存 ${def.label} Key：${savedKey}（留空不修改）`
      : `把 ${def.label} 的 API Key 粘贴到这里`;
  }
  const keyHint = $("#cfg-key-hint");
  if (keyHint) {
    keyHint.textContent = savedKey
      ? `已保存 ${def.label} 的 Key：${savedKey}（留空表示继续使用；换其他服务商不会串用）`
      : `还没有保存 ${def.label} 的 Key。粘贴后点「测试并保存」。`;
  }
  const clear = $("#cfg-clear-key");
  if (clear) {
    clear.disabled = !savedKey;
    clear.textContent = savedKey ? `清除 ${def.label} 已保存的 Key` : "当前服务还没有保存 Key";
  }
}

async function openSettings() {
  try {
    state.config = await api.getConfig();
  } catch (error) {
    notify(error.message, "error");
  }
  const config = state.config || {};
  state.settingsService = detectService(config);
  $("#cfg-provider").value = config.provider === "anthropic" ? "anthropic" : "openai";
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
    ? `已保存 ${config.api_key || "Key"}（留空不修改）`
    : "把 API Key 粘贴到这里";
  $("#cfg-test-result").textContent = "";
  $("#cfg-test-result").className = "test-result";
  $("#cfg-error").textContent = "";
  $("#cfg-advanced").open = false;
  $("#settings-modal").classList.add("open");
  renderSettingsService();
  refreshSettingsStatus();
}

function closeSettings() {
  $("#settings-modal").classList.remove("open");
}

function settingsPayload() {
  return {
    service: state.settingsService,
    provider: state.settingsService === "demo" ? "demo" : $("#cfg-provider").value,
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
    result.textContent = response.ok
      ? `✓ ${response.message || "连接成功"}`
      : `✕ ${friendlyConfigError(response.message)}`;
    return response;
  } catch (error) {
    result.className = "test-result fail";
    result.textContent = "✕ " + friendlyConfigError(error.message);
    return { ok: false, message: error.message };
  } finally {
    button.disabled = false;
  }
}

async function testAndSaveSettings() {
  const footerButton = $("#settings-save");
  const bodyButton = $("#cfg-test-save");
  if ((footerButton && footerButton.disabled) || (bodyButton && bodyButton.disabled)) return;
  if (footerButton) footerButton.disabled = true;
  if (bodyButton) bodyButton.disabled = true;
  const result = $("#cfg-test-result");
  const errorEl = $("#cfg-error");
  errorEl.textContent = "";
  try {
    const payload = settingsPayload();
    const def = AI_SERVICES[state.settingsService] || AI_SERVICES.demo;
    if (state.settingsService === "custom" && (!payload.base_url || !payload.model)) {
      $("#cfg-advanced").open = true;
      result.className = "test-result fail";
      result.textContent = "✕ 请先在「高级设置」里填写接口地址（Base URL）和模型名称（Model）。";
      return;
    }
    if (def.needsKey && !payload.api_key && !savedKeyForService(state.settingsService)) {
      result.className = "test-result fail";
      result.textContent = `✕ 还没有填写 ${def.label} 的 API Key。请先粘贴 Key，再点「测试并保存」。`;
      $("#cfg-api-key")?.focus();
      return;
    }
    if (state.settingsService !== "demo") {
      result.className = "test-result";
      result.textContent = "正在测试连接…";
      const test = await api.testConfig(payload);
      if (!test.ok) {
        result.className = "test-result fail";
        result.textContent = "✕ " + friendlyConfigError(test.message);
        return;
      }
      result.className = "test-result ok";
      result.textContent = `✓ 连接成功${test.latency_ms != null ? ` · ${test.latency_ms}ms` : ""}`;
    }
    state.config = await api.saveConfig(payload);
    if (workbench && typeof workbench.setThinkingMode === "function") {
      workbench.setThinkingMode(state.config.thinking_mode || "auto");
    }
    renderAgentStatus();
    renderSettingsService();
    refreshSettingsStatus();
    closeSettings();
    notify(state.config.effective_provider === "demo"
      ? "已保存。当前仍是示例模式（不是真 AI 回答）"
      : `已保存，已接入真实 AI：${state.config.model || state.config.effective_provider}`, "success");
    if (state.health) {
      api.getHealth().then(health => { state.health = health; renderAgentStatus(); }).catch(() => {});
    }
  } catch (error) {
    const message = friendlyConfigError(error.message);
    errorEl.textContent = message;
    notify(message, "error");
  } finally {
    if (footerButton) footerButton.disabled = false;
    if (bodyButton) bodyButton.disabled = false;
  }
}

async function copyServiceLink() {
  const def = AI_SERVICES[state.settingsService];
  const link = def && def.link;
  if (!link) return;
  try {
    await navigator.clipboard.writeText(link);
    notify("已复制链接，粘到浏览器打开即可", "success");
  } catch {
    window.prompt("复制这个链接到浏览器打开：", link);
  }
}

async function clearSavedKey() {
  const svc = state.settingsService;
  const def = AI_SERVICES[svc] || AI_SERVICES.demo;
  if (!savedKeyForService(svc)) return;
  if (!window.confirm(`确定清除 ${def.label} 已保存的 API Key 吗？如果当前正在使用它，清除后会回到示例模式。`)) return;
  try {
    state.config = await api.saveConfig({ clear_api_key: true, service: svc });
    renderAgentStatus();
    refreshSettingsStatus();
    notify(`已清除 ${def.label} 保存的 API Key`, "success");
  } catch (error) {
    notify(error.message, "error");
  }
}

// ===========================================================================
// Onboarding / data location / narrow screen
// ===========================================================================
let onboardingIndex = 0;

function maybeShowOnboarding(force = false) {
  if (!force && window.innerWidth < 640) return;
  if (storageGet("knet.onboarding.v1")) return;
  if (state.goals && state.goals.length) return; // 已有目标的老用户不打断，可从「更多 → 新手引导」重看
  openOnboarding();
}

function openOnboarding() {
  onboardingIndex = 0;
  storageSet("knet.onboarding.v1", "1");
  renderOnboarding();
  $("#onboarding-modal")?.classList.add("open");
}

function closeOnboarding() {
  $("#onboarding-modal")?.classList.remove("open");
}

function renderOnboarding() {
  const slide = ONBOARDING_SLIDES[onboardingIndex] || ONBOARDING_SLIDES[0];
  const title = $("#ob-title");
  const sub = $("#ob-sub");
  const content = $("#ob-content");
  const prev = $("#ob-prev");
  const next = $("#ob-next");
  const skip = $("#ob-skip");
  const dots = $("#ob-dots");
  if (title) title.textContent = slide.title;
  if (sub) sub.textContent = slide.sub;
  if (content) content.innerHTML = slide.html;
  const last = onboardingIndex >= ONBOARDING_SLIDES.length - 1;
  if (prev) prev.hidden = onboardingIndex === 0;
  if (next) next.hidden = last;
  if (skip) skip.hidden = last;
  if (dots) dots.innerHTML = ONBOARDING_SLIDES.map((_, index) =>
    `<span class="${index === onboardingIndex ? "active" : ""}"></span>`).join("");
  content?.querySelectorAll("[data-ob-action]").forEach(button => {
    button.addEventListener("click", () => {
      const action = button.dataset.obAction;
      closeOnboarding();
      if (action === "example-web") openGoalModal(EXAMPLES.web);
      else if (action === "new") openGoalModal();
      else if (action === "browse") {
        state.view = "graph";
        canvas.setMode("graph");
        canvas.fit();
        updateViewButtons();
        applyTreeViewMode();
        scheduleCanvasResize(true);
      }
    });
  });
}

function bindOnboarding() {
  $("#ob-next")?.addEventListener("click", () => {
    if (onboardingIndex < ONBOARDING_SLIDES.length - 1) {
      onboardingIndex += 1;
      renderOnboarding();
    }
  });
  $("#ob-prev")?.addEventListener("click", () => {
    if (onboardingIndex > 0) {
      onboardingIndex -= 1;
      renderOnboarding();
    }
  });
  $("#ob-skip")?.addEventListener("click", closeOnboarding);
  $("#ob-close")?.addEventListener("click", closeOnboarding);
  $("#onboarding-modal")?.addEventListener("click", event => {
    if (event.target.id === "onboarding-modal") closeOnboarding();
  });
}

function maybeShowMobileNotice() {
  if (window.innerWidth >= 640) return;
  if (storageGet("knet.mobileContinue")) return;
  $("#mobile-notice")?.classList.add("open");
}

function bindMobileNotice() {
  $("#mobile-continue")?.addEventListener("click", () => {
    storageSet("knet.mobileContinue", "1");
    $("#mobile-notice")?.classList.remove("open");
    maybeShowOnboarding(true);
  });
  window.addEventListener("resize", () => {
    if (window.innerWidth >= 640) $("#mobile-notice")?.classList.remove("open");
  });
}

function closeDataLocationModal() {
  $("#data-location-modal")?.classList.remove("open");
}

function bindDataLocationModal() {
  $("#data-loc-close")?.addEventListener("click", closeDataLocationModal);
  $("#data-loc-ok")?.addEventListener("click", closeDataLocationModal);
  $("#data-location-modal")?.addEventListener("click", event => {
    if (event.target.id === "data-location-modal") closeDataLocationModal();
  });
  $("#data-loc-copy")?.addEventListener("click", async () => {
    const text = $("#data-loc-path")?.textContent || "";
    if (!text) return;
    try {
      await navigator.clipboard.writeText(text);
      notify("已复制数据目录路径", "success");
    } catch {
      window.prompt("复制这个路径：", text);
    }
  });
  $("#data-loc-backup")?.addEventListener("click", () => {
    closeDataLocationModal();
    exportBackup();
  });
}

async function showDataLocation() {
  try {
    state.config = await api.getConfig();
  } catch {
    // 使用已知信息
  }
  const dir = (state.config && state.config.data_dir) || "程序目录下的 data 或 workspace 文件夹";
  const pathEl = $("#data-loc-path");
  if (pathEl) pathEl.textContent = dir;
  $("#data-location-modal")?.classList.add("open");
}

// ===========================================================================
// 14 域学习总览 & 快捷键速查弹窗
// ===========================================================================
const DOMAIN_ORDER = [
  "ai-agent", "ai-app", "ai-core", "frontend", "backend", "data",
  "arch", "ops", "security", "cs", "math", "product", "design", "craft",
];
const PROGRESS_RANK = { unstarted: 0, skipped: 1, learning: 2, mastered: 3 };

function bindOverviewModal() {
  $("#overview-close")?.addEventListener("click", closeOverviewModal);
  $("#overview-ok")?.addEventListener("click", closeOverviewModal);
  $("#overview-modal")?.addEventListener("click", event => {
    if (event.target.id === "overview-modal") closeOverviewModal();
  });
  $("#overview-grid")?.addEventListener("click", event => {
    const card = event.target.closest("[data-overview-domain]");
    if (!card) return;
    const domain = card.dataset.overviewDomain;
    const domainName = card.dataset.overviewName || domain;
    const count = card.dataset.overviewCount || "";
    focusDomainOnMap(domain, domainName, count);
  });
}

function closeOverviewModal() {
  $("#overview-modal")?.classList.remove("open");
}

function focusDomainOnMap(domain, domainName = "", count = "") {
  if (!domain || !canvas) return;
  closeOverviewModal();
  state.view = "graph";
  updateViewButtons();
  applyTreeViewMode();
  canvas.resize();
  canvas.setMode("graph");
  if (state.goal && !state.goal.isGlobal && state.scope !== "all") {
    state.scope = "all";
    canvas.setScope("all");
  }
  const allDomains = [...new Set((state.graph && state.graph.nodes || []).map(n => n.domain).filter(Boolean))];
  if (allDomains.length) canvas.setDomains(allDomains);
  updateScopeButtons();
  renderGraphBar();
  canvas.resize();
  canvas.highlightDomain(domain, { fit: true, animate: true });
  notify(`已聚焦「${domainName || domain}」域${count ? `（${count} 个知识点）` : ""}，按 Esc 或点空白处恢复全景`, "info");
}

async function openOverviewModal() {
  const modal = $("#overview-modal");
  if (!modal) return;
  let baseGraph = state.baseGraph;
  try {
    baseGraph = await api.getGraph();
    state.baseGraph = baseGraph;
  } catch {
    baseGraph = baseGraph || state.graph;
  }
  const baseNodes = (baseGraph && baseGraph.nodes) || [];
  const activeMap = new Map();
  for (const node of (state.graph && state.graph.nodes) || []) {
    if (node._origin === "base" || !node._origin) activeMap.set(node.id, node);
  }
  const domainMap = new Map();
  let totalAll = 0;
  let totalMastered = 0;
  let totalLearning = 0;
  let totalUnstarted = 0;
  let totalSkipped = 0;

  for (const node of baseNodes) {
    const dom = node.domain;
    if (!dom) continue;
    const globalStatus = (node._progress && node._progress.status) || "unstarted";
    const activeNode = activeMap.get(node.id);
    const activeStatus = (activeNode && activeNode._progress && activeNode._progress.status) || "unstarted";
    const status = (PROGRESS_RANK[activeStatus] || 0) > (PROGRESS_RANK[globalStatus] || 0) ? activeStatus : globalStatus;
    if (!domainMap.has(dom)) {
      domainMap.set(dom, {
        domain: dom,
        name: node.domain_name || dom,
        color: domainColor(dom),
        total: 0,
        mastered: 0,
        learning: 0,
        skipped: 0,
        unstarted: 0,
      });
    }
    const bucket = domainMap.get(dom);
    bucket.total += 1;
    totalAll += 1;
    if (status === "mastered") { bucket.mastered += 1; totalMastered += 1; }
    else if (status === "learning") { bucket.learning += 1; totalLearning += 1; }
    else if (status === "skipped") { bucket.skipped += 1; totalSkipped += 1; }
    else { bucket.unstarted += 1; totalUnstarted += 1; }
  }

  const ordered = [...domainMap.values()].sort((a, b) => {
    const ia = DOMAIN_ORDER.indexOf(a.domain);
    const ib = DOMAIN_ORDER.indexOf(b.domain);
    if (ia !== -1 && ib !== -1) return ia - ib;
    if (ia !== -1) return -1;
    if (ib !== -1) return 1;
    return b.total - a.total;
  });

  state.overviewDomains = ordered;
  const masteredPct = totalAll ? Math.round((totalMastered * 1000) / totalAll) / 10 : 0;
  const learningPct = totalAll ? Math.round((totalLearning * 1000) / totalAll) / 10 : 0;

  const summary = $("#overview-summary");
  if (summary) {
    summary.innerHTML = `
      <div class="overview-summary-top">
        <div class="overview-summary-pct">${masteredPct}% <small>全库 ${ordered.length} 域 · ${totalAll} 个知识节点</small></div>
        <div class="overview-stat-pills">
          <span class="ov-pill mastered"><i></i>已掌握 ${totalMastered}</span>
          <span class="ov-pill learning"><i></i>学习中 ${totalLearning}</span>
          <span class="ov-pill unstarted"><i></i>未开始 ${totalUnstarted}${totalSkipped ? ` · 跳过 ${totalSkipped}` : ""}</span>
        </div>
      </div>
      <div class="overview-total-bar" aria-label="全库掌握进度 ${masteredPct}%">
        <span class="seg-mastered" style="width:${masteredPct}%"></span>
        <span class="seg-learning" style="width:${learningPct}%"></span>
      </div>`;
  }

  renderOverviewGrid();
  modal.classList.add("open");
}

function renderOverviewGrid() {
  const grid = $("#overview-grid");
  const ordered = state.overviewDomains || [];
  if (!grid) return;
  grid.innerHTML = ordered.map(item => {
    const mPct = item.total ? Math.round((item.mastered * 1000) / item.total) / 10 : 0;
    const lPct = item.total ? Math.round((item.learning * 1000) / item.total) / 10 : 0;
    return `
      <button type="button" class="overview-domain-card"
        data-overview-domain="${escapeHtml(item.domain)}"
        data-overview-name="${escapeHtml(item.name)}"
        data-overview-count="${item.total}"
        style="--dom-color:${domainColor(item.domain)}">
        <div class="ov-dom-head">
          <span class="ov-dom-dot"></span>
          <span class="ov-dom-name">${escapeHtml(item.name)}</span>
          <span class="ov-dom-pct">${Math.round(mPct)}%</span>
        </div>
        <div class="ov-dom-bar">
          <span class="ov-dom-bar-m" style="width:${mPct}%"></span>
          <span class="ov-dom-bar-l" style="width:${lPct}%"></span>
        </div>
        <div class="ov-dom-meta">
          <span>已掌握 <b>${item.mastered}</b> · 学习中 <b>${item.learning}</b> · 未开始 <b>${item.unstarted}</b></span>
          <span>共 ${item.total}</span>
        </div>
      </button>`;
  }).join("");
}

function bindShortcutsModal() {
  $("#shortcuts-close")?.addEventListener("click", closeShortcutsModal);
  $("#shortcuts-ok")?.addEventListener("click", closeShortcutsModal);
  $("#shortcuts-modal")?.addEventListener("click", event => {
    if (event.target.id === "shortcuts-modal") closeShortcutsModal();
  });
}

function openShortcutsModal() {
  $("#shortcuts-modal")?.classList.add("open");
}

function closeShortcutsModal() {
  $("#shortcuts-modal")?.classList.remove("open");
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
