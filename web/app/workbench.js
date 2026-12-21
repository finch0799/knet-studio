/**
 * workbench.js —— 右侧 440px 单节点 4-Tab 工作台。
 *
 * Tab 1 概览与补充 / Tab 2 提问 / Tab 3 学习 / Tab 4 记录。
 * 所有用户内容与 Agent 输出都先 HTML 转义，再套用受限 Markdown 渲染，严格防 XSS。
 */

import { api, escapeHtml } from "./api.js";

const STATUS_META = {
  unstarted: { label: "未开始", short: "未学", color: "var(--muted)", icon: "○" },
  learning: { label: "学习中", short: "在学", color: "var(--accent)", icon: "◐" },
  mastered: { label: "已掌握", short: "已会", color: "var(--down)", icon: "✓" },
  skipped: { label: "已跳过", short: "跳过", color: "var(--skip)", icon: "—" },
};
const VOL_LABEL = { stable: "稳定 5y+", slow: "较慢 2–5y", fast: "快变 <2y" };
const LAYER_NAME = { 0: "目标起点", 1: "做什么", 2: "具体做法", 3: "为什么", 4: "基础原理" };
const REL_ZH = {
  implements: "实现", alternative: "替代", "part-of": "属于", uses: "使用",
  contrast: "对比", diagnoses: "诊断", evolves: "演进", bridges: "桥接",
};
const TAB_DEFS = [
  { id: "overview", label: "概览&补充", icon: "✦" },
  { id: "chat", label: "提问", icon: "💬" },
  { id: "study", label: "学习", icon: "◎" },
  { id: "note", label: "记录", icon: "📝" },
];

const QUICK_PROMPTS = {
  explain: (name) => `请用通俗的类比讲懂「${name}」，并结合当前目标说明它到底解决什么问题。`,
  pitfall: (name) => `忽略「${name}」最可能踩什么坑？请给出可观察的失败信号和规避方式。`,
  landing: (name) => `结合当前目标，我该怎么把「${name}」落地？请给出最小可执行路径和验收方式。`,
  exercise: (name) => `请围绕「${name}」出一道 30 分钟内可完成的实操题，并给出验收标准。`,
};

const WELCOME_EXAMPLES = [
  {
    key: "agent",
    title: "从零做出自己的 AI Agent",
    prompt: "搭建一个能自主检索知识库、调用 MCP 工具并在沙箱执行验证的 AI Agent，掌握 ReAct 循环、记忆、人工审批、轨迹评测与越权防护。",
    domain: "ai-agent",
    badge: "AI Agent 新域",
  },
  {
    key: "web",
    title: "零基础做第一个网页",
    prompt: "从完全零基础开始，学会做一个能展示自我介绍的小网页，并发布到网上。",
    domain: "frontend",
    badge: "适合完全零基础",
  },
  {
    key: "rag",
    title: "RAG 客服助手",
    prompt: "用公司文档和 FAQ 做知识库，回答必须引用来源，2 周内上线，日活 500 以内。",
    domain: "ai-app",
    badge: "技术项目",
  },
  {
    key: "split",
    title: "订单服务拆分",
    prompt: "把单体订单服务拆成可灰度发布的微服务，要求双写迁移、可回滚、P95 不退化。",
    domain: "backend",
    badge: "技术项目",
  },
];

function inlineMarkdown(escaped) {
  let text = escaped;
  text = text.replace(/`([^`]+)`/g, "<code>$1</code>");
  text = text.replace(/\*\*([^*]+)\*\*/g, "<strong>$1</strong>");
  text = text.replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g,
    '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  return text;
}

/** 安全 Markdown：先转义 HTML，再支持标题/列表/粗体/行内代码/代码块/引用/分割线。 */
export function renderMarkdown(markdown) {
  let text = String(markdown == null ? "" : markdown).replace(/\r\n/g, "\n");
  const codeBlocks = [];
  text = text.replace(/```([A-Za-z0-9_+-]*)\n?([\s\S]*?)```/g, (_match, _lang, code) => {
    const index = codeBlocks.length;
    codeBlocks.push(escapeHtml(code.replace(/\n$/, "")));
    return `\u0000CODE${index}\u0000`;
  });
  const escaped = escapeHtml(text);
  const lines = escaped.split("\n");
  const html = [];
  let listType = null;
  const closeList = () => {
    if (listType) { html.push(`</${listType}>`); listType = null; }
  };
  for (const rawLine of lines) {
    const line = rawLine;
    const trimmed = line.trim();
    const codeMatch = trimmed.match(/^\u0000CODE(\d+)\u0000$/);
    if (codeMatch) {
      closeList();
      html.push(`<div class="code-wrap"><button type="button" class="code-copy" data-copy-code>复制</button><pre><code>${codeBlocks[Number(codeMatch[1])] || ""}</code></pre></div>`);
      continue;
    }
    if (!trimmed) { closeList(); continue; }
    if (/^---+$/.test(trimmed)) { closeList(); html.push("<hr>"); continue; }
    const heading = trimmed.match(/^(#{1,4})\s+(.*)$/);
    if (heading) {
      closeList();
      const level = Math.min(4, heading[1].length + 1);
      html.push(`<h${level}>${inlineMarkdown(heading[2])}</h${level}>`);
      continue;
    }
    if (/^&gt;\s?/.test(trimmed)) {
      closeList();
      html.push(`<blockquote>${inlineMarkdown(trimmed.replace(/^&gt;\s?/, ""))}</blockquote>`);
      continue;
    }
    const unordered = trimmed.match(/^[-*+]\s+(.*)$/);
    if (unordered) {
      if (listType !== "ul") { closeList(); html.push("<ul>"); listType = "ul"; }
      html.push(`<li>${inlineMarkdown(unordered[1])}</li>`);
      continue;
    }
    const ordered = trimmed.match(/^\d+[.)]\s+(.*)$/);
    if (ordered) {
      if (listType !== "ol") { closeList(); html.push("<ol>"); listType = "ol"; }
      html.push(`<li>${inlineMarkdown(ordered[1])}</li>`);
      continue;
    }
    if (listType === "ul" && !/^\s{2,}/.test(line)) { closeList(); }
    closeList();
    html.push(`<p>${inlineMarkdown(trimmed)}</p>`);
  }
  closeList();
  return html.join("\n");
}

function nodeById(graph, id) {
  return (graph.nodes || []).find(node => node.id === id) || null;
}

/** 只允许 http/https 参考链接，拦截 javascript: / data: 等可执行协议。 */
function safeSourceUrl(url) {
  const text = String(url == null ? "" : url).trim();
  return /^https?:\/\//i.test(text) ? text : "";
}

function longestChain(graph, id) {
  const prereqOf = {};
  for (const edge of graph.prereq || []) {
    (prereqOf[edge.topicId] = prereqOf[edge.topicId] || []).push(edge.prerequisiteId);
  }
  const memo = {};
  const parent = {};
  const dfs = (nodeId) => {
    if (memo[nodeId] !== undefined) return memo[nodeId];
    let best = 1;
    let bestParent = null;
    for (const pid of prereqOf[nodeId] || []) {
      const cost = dfs(pid) + 1;
      if (cost > best) { best = cost; bestParent = pid; }
    }
    memo[nodeId] = best;
    parent[nodeId] = bestParent;
    return best;
  };
  dfs(id);
  const chain = [];
  let current = id;
  while (current) { chain.push(current); current = parent[current]; }
  return chain.reverse();
}

export class Workbench {
  constructor(container, options = {}) {
    this.container = container;
    this.opts = options;
    this.goal = null;
    this.graph = { nodes: [], prereq: [], rel: [] };
    this.nodeId = null;
    this.node = null;
    this.progress = { status: "unstarted", cando_checked: [], custom_cando: [], study_guide_md: "" };
    this.note = { content_md: "", tags: [] };
    this.messages = [];
    this.activeTab = "overview";
    this.loadToken = 0;
    this.loading = false;
    this.error = "";
    this.chatStreaming = false;
    this.chatRaw = "";
    this.chatQuick = "";
    this.guideStreaming = false;
    this.guideRaw = "";
    this.expandStreaming = false;
    this.expandStages = [];
    this.expandDelta = "";
    this.expandResult = "";
    this.notePreview = false;
    this.noteSaveTimer = null;
    this.pendingNoteSnapshot = null;
    this.noteSaving = false;
    this.noteSavedAt = "";
    this.expandMoreOpen = false;
    this.chatQuickOpen = false;
    this.candoAddOpen = false;
    this.noteTagsOpen = false;
    this.goalMessages = [];
    this.goalMessagesLoading = false;
    this.goalLoadToken = 0;
    this.focusFilter = "all";
    this.depthPref = "standard";
    this.liveUser = null;
    this.liveAssistant = null;
    this.liveRoute = null;
    this.liveHint = "";
    this.liveBatch = null;
    this.thinkingMode = "auto";
    this.demoMode = false;
    this.chatAbort = null;
    this._chatAutoScroll = true;
    this.collapsed = false;
    this.container.classList.remove("collapsed");
    this._renderEmpty();
    document.addEventListener("click", event => {
      if (!this.chatQuickOpen) return;
      if (event.target.closest("#wb-chat-quick-pop, #wb-chat-quick-toggle")) return;
      this.chatQuickOpen = false;
      this.container.querySelector("#wb-chat-quick-pop")?.classList.remove("open");
    });
    document.addEventListener("mouseup", () => setTimeout(() => this._showSelectionPopup(), 10));
    // 代码块「复制」统一委托到容器，覆盖对话气泡、学习指南与笔记预览
    this.container.addEventListener("click", event => {
      const button = event.target.closest && event.target.closest("[data-copy-code]");
      if (button) this._copyCodeBlock(button);
    });
  }

  // ======================================================================
  // Public
  // ======================================================================
  setGoal(goal, graph = null) {
    this.goal = goal;
    if (graph) this.graph = graph;
    if (!goal) {
      this.nodeId = null;
      this.node = null;
      this._renderLanding();
      return;
    }
    if (!this.nodeId) this._renderLanding();
    this._loadGoalMessages();
  }

  async setNode(nodeId, graph, options = {}) {
    if (!this.goal) return;
    if (!nodeId) {
      this.nodeId = null;
      this.node = null;
      this.loading = false;
      this.error = "";
      this.graph = graph || this.graph;
      this.activeTab = "chat";
      this._renderLanding();
      this._loadGoalMessages();
      return;
    }
    if (this.noteSaveTimer) {
      clearTimeout(this.noteSaveTimer);
      this.noteSaveTimer = null;
      const pending = this.pendingNoteSnapshot;
      this.pendingNoteSnapshot = null;
      if (pending) this._commitNote(pending);
    }
    this.graph = graph || this.graph;
    this.nodeId = nodeId;
    this.node = nodeById(this.graph, nodeId);
    this.error = "";
    this.loading = true;
    this.chatRaw = "";
    this.chatStreaming = false;
    this.guideStreaming = false;
    this.expandStreaming = false;
    this.expandStages = [];
    this.expandDelta = "";
    this.expandResult = "";
    this.expandMoreOpen = false;
    this.chatQuickOpen = false;
    this.candoAddOpen = false;
    this.noteTagsOpen = false;
    this.notePreview = false;
    this.messages = [];
    this.progress = { status: "unstarted", cando_checked: [], custom_cando: [], study_guide_md: "" };
    this.note = { content_md: "", tags: [] };
    this.activeTab = options.tab || "study";
    this._renderShell();
    const token = ++this.loadToken;
    try {
      const state = await api.getNodeState(this.goal.id, nodeId);
      if (token !== this.loadToken) return;
      this.node = state.node || this.node;
      this.progress = state.progress || this.progress;
      this.note = state.note || this.note;
      this.messages = state.messages || [];
      this.loading = false;
      this._renderShell();
      this.setTab(this.activeTab);
    } catch (error) {
      if (token !== this.loadToken) return;
      this.loading = false;
      this.error = error.message || String(error);
      this._renderShell();
    }
  }

  updateGraph(graph) {
    this.graph = graph || this.graph;
    if (this.goal && graph && graph.goal) this.goal = graph.goal;
    if (!this.nodeId) {
      this._renderLanding();
      return;
    }
    const node = nodeById(this.graph, this.nodeId);
    if (node) this.node = node;
    if (!this.loading && !this.error) this.setTab(this.activeTab, { rerenderOnly: true });
  }

  refreshFlags(nodeId, flags = {}) {
    if (nodeId !== this.nodeId) return;
    if (flags._has_note != null) this.noteHasContent = flags._has_note;
    if (flags._msg_count != null) this.msgCount = flags._msg_count;
  }

  getSelectedId() {
    return this.nodeId;
  }

  closeTransient() {
    this.chatQuickOpen = false;
    this.container.querySelector("#wb-chat-quick-pop")?.classList.remove("open");
  }

  toggleCollapsed() {
    this.collapsed = !this.collapsed;
    this.container.classList.toggle("collapsed", this.collapsed);
  }

  setCollapsed(value) {
    this.collapsed = !!value;
    this.container.classList.toggle("collapsed", this.collapsed);
  }

  setThinkingMode(mode) {
    this.thinkingMode = mode || "auto";
    const select = this.container.querySelector("#wb-think-select");
    if (select && select.value !== this.thinkingMode) select.value = this.thinkingMode;
  }

  setDemoMode(value) {
    const next = !!value;
    if (this.demoMode === next) return;
    this.demoMode = next;
    if (this.goal && !this.loading) {
      if (this.node) {
        this._renderShell();
        this._renderStudy();
        this._renderChat();
        this._renderNote();
      } else {
        this._renderLanding();
      }
    }
  }

  // ======================================================================
  // P0 landing + persistent chat
  // ======================================================================
  _scopeId() {
    return this.goal && this.goal.id ? this.goal.id : "__global__";
  }

  _isGlobal() {
    return !this.goal || this.goal.isGlobal;
  }

  _missionHtml() {
    if (!this.goal || this._isGlobal()) return "";
    const stats = this.goal.stats || (this.graph && this.graph.stats) || {};
    const steps = stats.step_stats || (this.goal.steps || []).map(step => ({
      code: step.code, label: step.label, total: (step.nodes || []).length,
      mastered: 0, skipped: 0, pct: 0,
    }));
    const nextId = stats.recommended_next_node_id;
    const nextNode = nextId ? nodeById(this.graph, nextId) : null;
    const pct = Math.round(stats.progress_pct || 0);
    return `
      <div class="mission-card">
        <div class="mission-kicker">当前目标</div>
        <h3>${escapeHtml(this.goal.title || "未命名目标")}</h3>
        <div class="mission-progress"><i style="width:${pct}%"></i></div>
        <div class="mission-meta">
          <span>${stats.mastered_count || 0}/${stats.node_count || 0} 已掌握 · ${pct}%</span>
          ${stats.skipped_count ? `<span>已跳过 ${stats.skipped_count}</span>` : ""}
        </div>
        <p class="mission-done">学完你能做到：${escapeHtml(this.goal.done || "尚未填写，可在「更多 → 编辑当前目标信息」补全")}</p>
        <details>
          <summary>查看目标说明 / 暂时不做 / 阶段进度</summary>
          ${this.goal.story ? `<p class="mission-done">${escapeHtml(this.goal.story)}</p>` : ""}
          ${(this.goal.non_goals || []).length ? `<p class="mission-done">暂时不做：${escapeHtml(this.goal.non_goals.join("；"))}</p>` : ""}
          <div class="mission-steps">
            ${steps.map(step => `
              <div class="mission-step">
                <span>${escapeHtml(step.code || "")}</span>
                <span>${escapeHtml(step.label || "")}</span>
                <span class="bar"><i style="width:${Math.round(step.pct || 0)}%"></i></span>
                <span>${step.mastered || 0}/${step.total || 0}</span>
              </div>`).join("")}
          </div>
        </details>
        ${nextId ? `<button class="mission-next" data-next="${escapeHtml(nextId)}">🎯 推荐下一步：${escapeHtml(nextNode ? nextNode.name : nextId)} → 开始学习</button>` : ""}
      </div>`;
  }

  _demoNoticeHtml() {
    return this.demoMode ? `
      <div class="demo-notice">
        <span>🧪 当前是<strong>示例模式</strong>：内容由本地模板生成，<b>不是真 AI 回答</b>。</span>
        <button type="button" data-open-settings>接入真实 AI →</button>
      </div>` : "";
  }

  _welcomeHtml() {
    return `
      <div class="welcome-card">
        <h2>你想学什么，或者想做成什么？</h2>
        <p>用大白话直接说。完全不知道从哪开始，就先点一个示例；不确定方向时，我会先给你几个具体选项。</p>
        <div class="welcome-examples">
          ${WELCOME_EXAMPLES.map((item, index) => `
            <button class="welcome-example" data-example-index="${index}" data-domain="${escapeHtml(item.domain)}">
              <span class="welcome-example-title">${escapeHtml(item.title)}</span>
              <em>${escapeHtml(item.badge)}</em>
              <small>${escapeHtml(item.prompt.slice(0, 36))}…</small>
            </button>`).join("")}
        </div>
        <div class="welcome-chips">
          <button class="chip" data-welcome-q="网页是怎么显示出来的？">网页是怎么显示出来的？</button>
          <button class="chip" data-welcome-q="我想学编程，但是什么都不懂">我想学编程，但是什么都不懂</button>
        </div>
      </div>`;
  }

  _renderLanding() {
    if (!this.goal) {
      this.container.innerHTML = `<div class="wb-shell"><div class="wb-scroll">${this._welcomeHtml()}</div></div>`;
      return;
    }
    const realGoal = !this._isGlobal();
    const hasMessages = this.goalMessages.length > 0;
    const welcomeBlock = realGoal
      ? ""
      : hasMessages
        ? `<details class="welcome-fold"><summary>✨ 查看示例目标与快速提问</summary>${this._welcomeHtml()}</details>`
        : this._welcomeHtml();
    this.container.innerHTML = `
      <div class="wb-shell">
        <div class="wb-topline">
          <div class="grow">
            <h2>${realGoal ? "当前学习目标" : "学习助手"}</h2>
            <div class="sub">${realGoal ? "可以随时接着问，不会丢上下文" : "公共知识库 · 直接说你想学什么即可"}</div>
          </div>
          ${hasMessages ? `<button type="button" class="btn sm ghost" id="wb-clear-chat" title="清空当前对话记录"${this.chatStreaming ? " disabled" : ""}>清空对话</button>` : ""}
          <button type="button" class="btn sm ghost wb-mobile-close" data-wb-collapse title="收起助手面板">收起</button>
        </div>
        ${this._demoNoticeHtml() ? `<div class="wb-demo-bar">${this._demoNoticeHtml()}</div>` : ""}
        ${realGoal ? `<div class="wb-mission-wrap">${this._missionHtml()}</div>` : ""}
        <div class="wb-scroll chat-scroll" id="wb-goal-chat">
          ${welcomeBlock}
          <div id="wb-live-route"></div>
          <div id="wb-goal-msgs">${this._goalMessagesHtml()}</div>
        </div>
        <button type="button" class="scroll-bottom-btn" id="wb-scroll-bottom">↓ 回到最新</button>
        ${this._composeHtml(false)}
      </div>`;
    this._bindLanding();
    this._scrollGoalChat(true);
  }

  _composeHtml(withFocus = true) {
    return `
      <div class="wb-compose">
        ${withFocus && this.node ? `<div class="focus-pill">🎯 正在问：${escapeHtml(this.node.name)} <button data-focus-clear title="切回目标任务">×</button></div>` : ""}
        <textarea id="wb-goal-input" rows="2" placeholder="${withFocus && this.node ? "针对这个知识点提问，或直接说下一步想做什么…" : "直接说你想学什么，或者问一个学习问题…"}"></textarea>
        <div class="wb-compose-row">
          <span class="hint" id="wb-goal-hint">${this.liveHint || "Enter 发送 · Shift+Enter 换行"}</span>
          ${this.chatStreaming
            ? `<button type="button" class="btn danger sm" id="wb-goal-stop" title="停止生成">■ 停止</button>`
            : `<button type="button" class="btn primary sm" id="wb-goal-send">发送</button>`}
        </div>
      </div>`;
  }

  _bindLanding() {
    const panel = this.container;
    panel.querySelectorAll("[data-next]").forEach(button => {
      button.addEventListener("click", () => this._navigate(button.dataset.next));
    });
    panel.querySelectorAll("[data-example-index]").forEach(button => {
      button.addEventListener("click", () => {
        const item = WELCOME_EXAMPLES[Number(button.dataset.exampleIndex)];
        this._sendWorkspace(`就按「${item.title}」生成学习路径`, {
          type: "create_goal", title: item.title, prompt: item.prompt, domain: item.domain,
        });
      });
    });
    panel.querySelectorAll("[data-open-settings]").forEach(button => {
      button.addEventListener("click", () => {
        if (typeof this.opts.onOpenSettings === "function") this.opts.onOpenSettings();
      });
    });
    panel.querySelectorAll("[data-welcome-q]").forEach(button => {
      button.addEventListener("click", () => this._sendWorkspace(button.dataset.welcomeQ));
    });
    panel.querySelector("#wb-clear-chat")?.addEventListener("click", () => this._clearGoalChat());
    panel.querySelector("[data-wb-collapse]")?.addEventListener("click", () => {
      if (typeof this.opts.onClose === "function") this.opts.onClose();
      else this.setCollapsed(true);
    });
    panel.querySelector("#wb-goal-send")?.addEventListener("click", () => this._sendWorkspaceFromInput());
    panel.querySelector("#wb-goal-stop")?.addEventListener("click", () => this._stopStreaming());
    panel.querySelector("#wb-think-select")?.addEventListener("change", event => this._changeThinkingMode(event.target.value));
    panel.querySelector("#wb-goal-input")?.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        this._sendWorkspaceFromInput();
      }
    });
    panel.querySelector("#wb-depth")?.addEventListener("change", event => { this.depthPref = event.target.value; });
    panel.querySelector("[data-focus-clear]")?.addEventListener("click", () => this.setNode(null, this.graph));
    this._bindScrollTracker(panel);
    this._bindGoalMessageActions(panel);
  }

  _bindNodeChatCompose() {
    const panel = this.container.querySelector("#wb-chat");
    if (!panel) return;
    panel.querySelector("#wb-clear-chat")?.addEventListener("click", () => this._clearGoalChat());
    panel.querySelector("[data-wb-collapse]")?.addEventListener("click", () => {
      if (typeof this.opts.onClose === "function") this.opts.onClose();
      else this.setCollapsed(true);
    });
    panel.querySelector("#wb-goal-send")?.addEventListener("click", () => {
      const input = panel.querySelector("#wb-goal-input");
      const message = input ? input.value.trim() : "";
      if (!message || this.chatStreaming) return;
      input.value = "";
      this._sendWorkspace(message);
    });
    panel.querySelector("#wb-goal-stop")?.addEventListener("click", () => this._stopStreaming());
    panel.querySelector("#wb-think-select")?.addEventListener("change", event => this._changeThinkingMode(event.target.value));
    panel.querySelector("#wb-goal-input")?.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.shiftKey && !event.isComposing && event.keyCode !== 229) {
        event.preventDefault();
        panel.querySelector("#wb-goal-send")?.click();
      }
    });
    panel.querySelector("#wb-depth")?.addEventListener("change", event => { this.depthPref = event.target.value; });
    panel.querySelector("[data-focus-clear]")?.addEventListener("click", () => this.setNode(null, this.graph));
    panel.querySelectorAll("[data-chat-filter]").forEach(button => {
      button.addEventListener("click", () => {
        this.focusFilter = button.dataset.chatFilter;
        panel.querySelectorAll("[data-chat-filter]").forEach(item => item.classList.toggle("active", item === button));
        this._renderChat();
      });
    });
    panel.querySelectorAll("[data-node-prompt]").forEach(button => {
      button.addEventListener("click", () => this._sendWorkspace(button.dataset.nodePrompt));
    });
    panel.querySelector("[data-chat-to-study]")?.addEventListener("click", () => this.setTab("study"));
    this._bindScrollTracker(panel);
  }

  _sendWorkspaceFromInput() {
    const input = this.container.querySelector("#wb-goal-input");
    const message = input ? input.value.trim() : "";
    if (!message || this.chatStreaming) return;
    input.value = "";
    this._sendWorkspace(message);
  }

  async _loadGoalMessages() {
    if (!this.goal) return;
    const token = ++this.goalLoadToken;
    const scope = this._scopeId();
    this.goalMessagesLoading = true;
    try {
      const result = await api.getGoalMessages(scope);
      if (token !== this.goalLoadToken || scope !== this._scopeId()) return;
      this.goalMessages = result.messages || [];
    } catch {
      if (token !== this.goalLoadToken) return;
      this.goalMessages = this.goalMessages || [];
    } finally {
      if (token !== this.goalLoadToken) return;
      this.goalMessagesLoading = false;
      if (this.nodeId) this._renderChatSurface();
      else this._renderLanding();
    }
  }

  _filteredGoalMessages() {
    if (this.focusFilter === "node" && this.nodeId) {
      return this.goalMessages.filter(item => item.focus_node_id === this.nodeId);
    }
    return this.goalMessages;
  }

  _goalMessagesHtml() {
    const messages = this._filteredGoalMessages();
    const live = [];
    if (this.liveUser) live.push(this.liveUser);
    if (this.liveAssistant) live.push(this.liveAssistant);
    if (!messages.length && !live.length) {
      return `<div class="empty" style="padding:10px 2px">还没有对话。直接说你想学什么，或点上面的示例开始。</div>`;
    }
    return messages.map(item => this._goalMessageHtml(item)).join("")
      + live.map(item => this._goalMessageHtml(item)).join("");
  }

  _goalMessageHtml(message) {
    const meta = message.meta || {};
    const isUser = message.role === "user";
    const route = ["clarify_goal", "confirm_switch_goal"].includes(meta.intent)
      ? `<div class="route-banner"><b>${escapeHtml(meta.route_label || meta.intent)}</b></div>`
      : "";
    const clarify = (meta.clarify_options || []).length ? `
      <div class="card-box">
        <div class="title">选一个具体的学习目标</div>
        ${meta.clarify_options.map((item, index) => `
          <button class="option-card" data-clarify="${index}" data-clarify-title="${escapeHtml(item.title)}" data-clarify-prompt="${escapeHtml(item.prompt || "")}" data-clarify-domain="${escapeHtml(item.domain || "")}">
            ${escapeHtml(item.title)}<small>${escapeHtml(item.prompt || "")}</small>
          </button>`).join("")}
      </div>` : "";
    const confirm = (meta.confirm_actions || []).length ? `
      <div class="card-box">
        <div class="title">你想怎么做？</div>
        ${meta.confirm_actions.map((item, index) => `
          <button class="option-card" data-confirm="${index}" data-confirm-action="${escapeHtml(item.action || "")}" data-confirm-target="${escapeHtml(item.target_goal_id || meta.target_goal_id || "")}">
            ${escapeHtml(item.label || item.action)}
          </button>`).join("")}
      </div>` : "";
    const batch = (meta.batch_id && meta.intent !== "create_goal") ? `
      <div class="card-box">
        <div class="title">${meta.undone ? "已撤销" : `本次新增 ${(meta.added_nodes || []).length} 个知识点`}</div>
        <div class="receipt-row">
          ${(meta.added_nodes || []).slice(0, 8).map(node => `<button class="chip" data-go="${escapeHtml(node.id)}">${escapeHtml(node.name || node.id)}</button>`).join("")}
        </div>
        ${meta.undone || !meta.undoable ? "" : `<div class="receipt-row"><button class="btn sm" data-undo-batch="${escapeHtml(meta.batch_id)}">↩ 撤销这次补充</button><button class="btn sm" data-new-from-batch>🔀 单独建为一个新目标</button></div>`}
      </div>` : "";
    const fallbackActions = (meta.fallback_actions || []).filter(item =>
      !(meta.batch_id && item.action === "undo_batch"));
    const fallback = fallbackActions.length ? `
      <div class="chat-fallback">
        ${fallbackActions.map(item => `<button class="btn sm" data-fallback="${escapeHtml(item.action || "")}" data-fallback-batch="${escapeHtml(item.batch_id || "")}" data-fallback-target="${escapeHtml(item.target_goal_id || "")}">${escapeHtml(item.label || item.action)}</button>`).join("")}
      </div>` : "";
    const liveClass = message.id === "live-assistant" ? "live-bubble" : "";
    const isLive = message.id === "live-assistant";
    const thinking = String(meta.thinking || (isLive ? this.liveThinking : "") || "").trim();
    const thinkingBusy = isLive && !String(message.content || "").trim();
    const thinkingBox = !isUser && !this.demoMode && thinking ? `
      <details class="thinking-box" ${thinkingBusy ? "open" : ""}>
        <summary>${thinkingBusy ? '<span class="thinking-pulse"></span>💭 正在深度思考…' : "💭 已完成思考（点击查看思路）"}</summary>
        <div class="thinking-text">${escapeHtml(thinking)}</div>
      </details>` : "";
    const demoBadge = !isUser && (meta.demo || (isLive && this.demoMode))
      ? '<span class="demo-badge">示例生成</span>' : "";
    const msgActions = !isUser && !isLive && String(message.content || "").trim() ? `
      <div class="msg-actions">
        <button type="button" class="msg-act" data-copy-msg>📋 复制</button>
        ${this.node ? `<button type="button" class="msg-act" data-save-note>📌 存进笔记</button>` : ""}
        <button type="button" class="msg-act" data-retry-msg>↻ 重试</button>
      </div>` : "";
    return `
      <div class="wb-msg ${isUser ? "user" : "assistant"}" data-msg-id="${escapeHtml(message.id || "")}" data-focus-id="${escapeHtml(message.focus_node_id || "")}">
        ${isUser ? "" : `<div class="role">学习助手${demoBadge}</div>`}
        ${thinkingBox}
        ${isUser ? `<div class="bubble">${escapeHtml(message.content || "")}</div>` : `<div class="bubble markdown ${liveClass}">${renderMarkdown(message.content || "")}</div>`}
        ${msgActions}
        ${route}${clarify}${confirm}${batch}${fallback}
      </div>`;
  }

  _bindGoalMessageActions(root) {
    root.querySelectorAll("[data-go]").forEach(button => {
      button.addEventListener("click", () => this._navigate(button.dataset.go));
    });
    root.querySelectorAll("[data-copy-msg]").forEach(button => {
      button.addEventListener("click", async () => {
        const wrap = button.closest(".wb-msg");
        const msgId = wrap?.dataset.msgId;
        const found = this.goalMessages.find(m => String(m.id) === String(msgId));
        const text = (found && found.content) || wrap?.querySelector(".bubble")?.innerText || "";
        if (!text) return;
        await this._copyText(text);
        if (typeof this.opts.notify === "function") this.opts.notify("已复制到剪贴板", "success");
      });
    });
    root.querySelectorAll("[data-save-note]").forEach(button => {
      button.addEventListener("click", async () => {
        if (!this.node) return;
        const wrap = button.closest(".wb-msg");
        const msgId = wrap?.dataset.msgId;
        const found = this.goalMessages.find(m => String(m.id) === String(msgId));
        const text = (found && found.content) || wrap?.querySelector(".bubble")?.innerText || "";
        if (!text) return;
        try {
          const res = await api.appendNote(this._scopeId(), this.node.id, text);
          if (res && res.note) {
            this.note = res.note;
            if (this.activeTab === "note") this._renderNote();
          }
          if (typeof this.opts.onFlags === "function") this.opts.onFlags(this.node.id, { _has_note: true });
          if (typeof this.opts.notify === "function") this.opts.notify(`已存入「${this.node.name}」笔记`, "success");
        } catch (error) {
          if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
        }
      });
    });
    root.querySelectorAll("[data-retry-msg]").forEach(button => {
      button.addEventListener("click", () => {
        if (this.chatStreaming) return;
        const msgId = button.closest(".wb-msg")?.dataset.msgId;
        const idx = this.goalMessages.findIndex(m => String(m.id) === String(msgId));
        let prompt = "";
        for (let i = idx - 1; i >= 0; i--) {
          if (this.goalMessages[i].role === "user") { prompt = this.goalMessages[i].content; break; }
        }
        if (prompt) this._sendWorkspace(prompt);
      });
    });
    root.querySelectorAll("[data-clarify]").forEach(button => {
      button.addEventListener("click", () => {
        this._sendWorkspace(`就按「${button.dataset.clarifyTitle}」生成学习路径`, {
          type: "create_goal", title: button.dataset.clarifyTitle,
          prompt: button.dataset.clarifyPrompt, domain: button.dataset.clarifyDomain,
        });
      });
    });
    root.querySelectorAll("[data-confirm]").forEach(button => {
      button.addEventListener("click", () => {
        const action = button.dataset.confirmAction;
        if (["switch", "open_goal"].includes(action) && typeof this.opts.onNavigateGoal === "function") {
          this.opts.onNavigateGoal(button.dataset.confirmTarget);
        } else if (action === "new") {
          this.composeGoal("", "请基于刚才的话题新建一个独立目标。");
        } else {
          this._sendWorkspace("只回答刚才的问题，不切换也不新建目标。", { type: "chat_general" });
        }
      });
    });
    root.querySelectorAll("[data-undo-batch]").forEach(button => {
      button.addEventListener("click", () => this._undoBatch(button.dataset.undoBatch));
    });
    root.querySelectorAll("[data-new-from-batch]").forEach(button => {
      button.addEventListener("click", () => this.composeGoal("", "把刚才补充出来的内容单独建为一个新目标。"));
    });
    root.querySelectorAll("[data-fallback]").forEach(button => {
      button.addEventListener("click", () => {
        const action = button.dataset.fallback;
        if (action === "undo_batch") this._undoBatch(button.dataset.fallbackBatch);
        else if (action === "skip_clarify") {
          const msgEl = button.closest(".wb-msg");
          const firstOpt = msgEl ? msgEl.querySelector("[data-clarify='0']") : null;
          const title = (firstOpt && firstOpt.dataset.clarifyTitle) || "零基础做第一个网页";
          const prompt = (firstOpt && firstOpt.dataset.clarifyPrompt) || "从完全零基础开始，学会做一个能展示自我介绍的小网页，并发布到网上。";
          const domain = (firstOpt && firstOpt.dataset.clarifyDomain) || "frontend";
          this._sendWorkspace(`先按「${title}」直接生成`, {
            type: "create_goal", title, prompt, domain,
          });
        }
        else if (action === "new_goal") this.composeGoal("", "把刚才的内容单独建为一个新目标。");
        else if (action === "expand_why") this._sendWorkspace("围绕它拆成具体步骤", { type: "expand_node", operator: "how", target_node_id: this.nodeId || "" });
        else if (action === "locate") this._navigate(button.dataset.targetNode || "");
      });
    });
  }

  async _undoBatch(batchId) {
    if (!this.goal || this._isGlobal()) return;
    try {
      const result = await api.undoBatch(this.goal.id, batchId);
      if (typeof this.opts.onWorkspaceGraph === "function") this.opts.onWorkspaceGraph(this.goal.id, result.graph, {});
      this.graph = result.graph;
      await this._loadGoalMessages();
      if (typeof this.opts.notify === "function") this.opts.notify("已撤销这次补充", "success");
    } catch (error) {
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }

  async _copyCodeBlock(button) {
    const code = button.closest(".code-wrap")?.querySelector("pre code")?.textContent || "";
    if (!code) return;
    await this._copyText(code);
    const orig = button.textContent;
    button.textContent = "已复制";
    setTimeout(() => { button.textContent = orig; }, 1200);
  }

  async _copyText(text) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      ta.style.position = "fixed";
      ta.style.opacity = "0";
      document.body.appendChild(ta);
      ta.select();
      try { document.execCommand("copy"); } catch { /* ignore */ }
      ta.remove();
    }
  }

  async _clearGoalChat() {
    if (this.chatStreaming || !this.goal) return;
    const label = this._isGlobal() ? "当前探索对话记录" : `「${this.goal.title}」的对话记录`;
    if (!window.confirm(`确定清空${label}吗？清空后不影响已生成的知识树、进度与笔记。`)) return;
    try {
      await api.clearGoalMessages(this._scopeId());
      this.goalMessages = [];
      this.focusFilter = "all";
      this._chatAutoScroll = true;
      this._renderChatSurface();
      if (typeof this.opts.notify === "function") this.opts.notify("已清空对话记录", "success");
    } catch (error) {
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }

  _stopStreaming() {
    if (this.chatAbort) {
      try { this.chatAbort.abort(); } catch { /* ignore */ }
    }
  }

  async _changeThinkingMode(mode) {
    this.thinkingMode = mode || "auto";
    try {
      const updated = await api.saveConfig({ thinking_mode: this.thinkingMode });
      if (typeof this.opts.onThinkingChange === "function") this.opts.onThinkingChange(updated);
      const label = { off: "关闭", auto: "自动", low: "轻度", medium: "标准", high: "深度" }[this.thinkingMode] || this.thinkingMode;
      if (typeof this.opts.notify === "function") this.opts.notify(`思考模式已切换为「${label}」`, "success");
    } catch (error) {
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }

  _bindScrollTracker(root) {
    const scroller = root.querySelector("#wb-goal-chat") || root.querySelector("#wb-chat-list");
    const btn = root.querySelector("#wb-scroll-bottom");
    if (!scroller || !btn) return;
    const update = () => {
      const dist = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
      this._chatAutoScroll = dist < 64;
      btn.classList.toggle("show", dist > 120);
    };
    scroller.addEventListener("scroll", update, { passive: true });
    btn.addEventListener("click", () => {
      this._chatAutoScroll = true;
      scroller.scrollTo({ top: scroller.scrollHeight, behavior: "smooth" });
      btn.classList.remove("show");
    });
    update();
  }

  async _sendWorkspace(message, explicit = null) {
    if (this.chatStreaming || !message) return;
    if (!this.goal) return;
    this.chatStreaming = true;
    this._chatAutoScroll = true;
    this.chatAbort = new AbortController();
    this.liveUser = { id: "live-user", role: "user", content: message, focus_node_id: this.nodeId || "", meta: {} };
    this.liveAssistant = { id: "live-assistant", role: "assistant", content: "", focus_node_id: this.nodeId || "", meta: {} };
    this.liveRoute = null;
    this.liveThinking = "";
    this.liveHint = "正在理解你的意图…";
    this.liveBatch = null;
    this.suppressLiveDelta = !!(explicit && ["create_goal", "expand_node"].includes(explicit.type));
    this._renderChatSurface();
    let aborted = false;
    try {
      await api.streamWorkspaceChat({
        message,
        active_goal_id: this._scopeId(),
        focus_node_id: this.nodeId || "",
        depth_pref: this.depthPref,
        explicit_action: explicit || undefined,
      }, {
        signal: this.chatAbort.signal,
        onStage: data => {
          this.liveHint = data.message || data.step || "";
          const hint = this.container.querySelector("#wb-goal-hint");
          if (hint) hint.textContent = this.liveHint;
        },
        onThinking: text => {
          if (this.demoMode) return;
          this.liveThinking += text;
          this.liveAssistant.meta = { ...(this.liveAssistant.meta || {}), thinking: this.liveThinking };
          let box = this.container.querySelector(".thinking-box");
          if (!box) {
            this._renderChatSurface();
            box = this.container.querySelector(".thinking-box");
          }
          const target = box?.querySelector(".thinking-text");
          if (target) target.textContent = this.liveThinking;
          this.liveHint = "正在深度思考…";
          this._scrollGoalChat();
        },
        onDelta: text => {
          if (!this.suppressLiveDelta) {
            this.liveAssistant.content += text;
            const bubble = this.container.querySelector(".live-bubble");
            if (bubble) bubble.innerHTML = renderMarkdown(this.liveAssistant.content);
          }
          const box = this.container.querySelector(".thinking-box");
          if (box && box.open) {
            box.open = false;
            const summary = box.querySelector("summary");
            if (summary) summary.textContent = "💭 已完成思考（点击查看思路）";
          }
          this.liveHint = "正在生成…";
          this._scrollGoalChat();
        },
        onMessage: (event, data) => {
          if (event === "route") {
            this.liveRoute = data;
            if (["create_goal", "expand_node"].includes(data.intent)) this.suppressLiveDelta = true;
            if (data.highlight_domain && typeof this.opts.onHighlightDomain === "function") {
              this.opts.onHighlightDomain(data.highlight_domain);
            }
            this.liveAssistant.meta = { ...(this.liveAssistant.meta || {}), ...data };
            const target = this.container.querySelector("#wb-live-route");
            const routeText = data.intent === "create_goal" ? "正在生成学习路径…"
              : data.intent === "expand_node" ? "正在补充知识点…"
                : (data.label || "正在处理…");
            if (target) target.innerHTML = `<div class="route-banner"><b>${escapeHtml(routeText)}</b>${data.target_node_id && data.intent === "locate_and_chat" ? `<span>· ${escapeHtml(data.target_node_id)}</span>` : ""}</div>`;
          } else if (event === "graph_patch") {
            this.liveBatch = data;
            if (typeof this.opts.onWorkspaceGraph === "function") {
              this.opts.onWorkspaceGraph(data.goal_id, data.graph, data);
            }
          }
        },
        onDone: async data => {
          const switched = data.switched_to_goal_id;
          this.liveUser = null;
          this.liveAssistant = null;
          this.liveRoute = null;
          this.liveThinking = "";
          this.liveHint = "";
          this.chatStreaming = false;
          if (switched && typeof this.opts.onGoalCreated === "function") {
            await this.opts.onGoalCreated(switched);
            return;
          }
          await this._loadGoalMessages();
          if (data.focus_node_id && data.focus_node_id !== this.nodeId
            && typeof this.opts.onNavigate === "function") {
            this.opts.onNavigate(data.focus_node_id);
          }
          if (this.activeTab === "chat") this._renderChatSurface();
          this._scrollGoalChat();
        },
        onError: error => {
          this.liveHint = `失败：${error.message}`;
          if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
        },
      });
    } catch (error) {
      if (error.name === "AbortError") {
        aborted = true;
        const partial = (this.liveAssistant && this.liveAssistant.content) || "";
        const partialThink = this.liveThinking || "";
        if (this.liveUser) {
          this.goalMessages = [
            ...this.goalMessages,
            { ...this.liveUser, id: `local-u-${Date.now()}` },
            {
              id: `local-a-${Date.now()}`,
              role: "assistant",
              content: partial || "（已手动停止生成）",
              focus_node_id: this.nodeId || "",
              meta: { route_label: "已手动停止", thinking: partialThink },
            },
          ];
        }
        if (typeof this.opts.notify === "function") this.opts.notify("已停止生成", "info");
      } else if (typeof this.opts.notify === "function") {
        this.opts.notify(error.message, "error");
      }
    } finally {
      this.chatAbort = null;
      this.chatStreaming = false;
      this.liveUser = null;
      this.liveAssistant = null;
      this.liveThinking = "";
      this.liveHint = "";
      this._renderChatSurface();
      if (aborted) this._scrollGoalChat(true);
    }
  }

  _renderChatSurface() {
    if (!this.node) { this._renderLanding(); return; }
    this._renderChat();
  }

  _scrollGoalChat(force = false) {
    const scroller = this.container.querySelector("#wb-goal-chat") || this.container.querySelector("#wb-chat-list");
    if (!scroller) return;
    if (force || this._chatAutoScroll) {
      scroller.scrollTop = scroller.scrollHeight;
      this.container.querySelector("#wb-scroll-bottom")?.classList.remove("show");
    } else {
      const dist = scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight;
      this.container.querySelector("#wb-scroll-bottom")?.classList.toggle("show", dist > 120);
    }
  }

  expandNode(operator = "why") {
    if (!this.nodeId) return;
    this._sendWorkspace(`围绕当前知识点${operator === "why" ? "补充要先学的内容" : operator === "how" ? "拆成具体步骤" : "对比相近方案和排查问题"}`, {
      type: "expand_node", target_node_id: this.nodeId, operator,
    });
  }

  createGoal(title, prompt = "") {
    if (!title) return;
    this._sendWorkspace(`以此节点新建目标：${title}`, {
      type: "create_goal", title, prompt: prompt || title,
    });
  }

  composeGoal(title = "", prompt = "") {
    this.setNode(null, this.graph);
    const input = this.container.querySelector("#wb-goal-input");
    if (input) {
      input.value = title || prompt || "";
      input.focus();
    }
  }

  // ======================================================================
  // Shell
  // ======================================================================
  _renderEmpty() {
    this._renderLanding();
  }

  _renderNodeShell() {
    if (!this.node) { this._renderLanding(); return; }
    if (this.loading) {
      this.container.innerHTML = `<div class="wb-loading"><div class="wb-spinner"></div><div>正在读取节点状态…</div></div>`;
      return;
    }
    if (this.error) {
      this.container.innerHTML = `<div class="wb-error"><h3>无法加载节点</h3><p>${escapeHtml(this.error)}</p><button class="btn" id="wb-retry">重试</button></div>`;
      this.container.querySelector("#wb-retry")?.addEventListener("click", () => this.setNode(this.nodeId, this.graph));
      return;
    }
    const node = this.node;
    const status = (this.progress && this.progress.status) || "unstarted";
    const external = !node._in_goal && !this._isGlobal();
    const humanLayer = Number(node.layer) >= 3 ? "原理知识" : "动手能力";
    const originNote = node._origin === "agent" ? (this.demoMode ? " · ✨ 示例补充" : " · ✨ AI 补充") : "";
    const subline = `${escapeHtml(node.domain_name || node.domain)} · ${humanLayer}${originNote}${external ? " · 来自公共知识库" : ""}`;
    this.container.innerHTML = `
      <div class="wb-shell">
        <div class="node-head">
          <div class="node-title-row">
            <div class="grow" style="min-width:0;flex:1">
              <h2>${escapeHtml(node.name)}</h2>
              <div class="sub">${subline}</div>
            </div>
            <div class="menu-wrap node-tools">
              <button class="node-icon-btn" data-node-more title="更多操作">⋯</button>
              <div class="popover node-more-menu" id="node-more-menu">
                <button class="pop-item" data-focus-root>只看这个知识点的学习树</button>
                ${external && !this._isGlobal() ? `<button class="pop-item" data-attach>＋ 加入当前学习目标</button>` : ""}
                ${!this._isGlobal() && node._in_goal ? `<button class="pop-item" data-edit-node>编辑知识点信息</button><button class="pop-item danger" data-remove-node>从当前目标移出</button>` : ""}
                ${this._isGlobal() ? `<button class="pop-item" data-new-goal>＋ 以此知识点新建目标</button>` : ""}
              </div>
            </div>
            <button class="node-icon-btn" data-back-global title="返回目标全局">✕</button>
            <button type="button" class="btn sm ghost wb-mobile-close" data-wb-collapse title="收起助手面板">收起</button>
          </div>
          <div class="status-pills" id="wb-status-pills">
            ${Object.entries(STATUS_META).map(([key, value]) => `<button class="status-pill ${key === status ? "active" : ""}" data-status="${key}" style="--pill-color:${value.color}">${value.short}</button>`).join("")}
          </div>
        </div>
        <div class="wb-tabs3" id="wb-tabs">
          <button data-tab="study" class="${this.activeTab === "study" ? "active" : ""}">📖 学懂它</button>
          <button data-tab="chat" class="${this.activeTab === "chat" ? "active" : ""}">💬 提问</button>
          <button data-tab="note" class="${this.activeTab === "note" ? "active" : ""}">📝 记笔记</button>
        </div>
        <section class="wb-panel" data-panel="study" id="wb-study"></section>
        <section class="wb-panel" data-panel="chat" id="wb-chat"></section>
        <section class="wb-panel" data-panel="note" id="wb-note"></section>
      </div>`;
    this._bindNodeShell();
    this._renderChat();
    this._renderStudy();
    this._renderNote();
    this.setTab(this.activeTab, { rerenderOnly: true });
  }

  _bindNodeShell() {
    const root = this.container;
    root.querySelectorAll("[data-tab]").forEach(button => {
      button.addEventListener("click", () => this.setTab(button.dataset.tab));
    });
    root.querySelectorAll("[data-status]").forEach(button => {
      button.addEventListener("click", () => this._setStatus(button.dataset.status));
    });
    const closeNodeMenu = () => root.querySelector("#node-more-menu")?.classList.remove("open");
    root.querySelector("[data-node-more]")?.addEventListener("click", event => {
      event.stopPropagation();
      root.querySelector("#node-more-menu")?.classList.toggle("open");
    });
    root.querySelector("#node-more-menu")?.addEventListener("click", event => event.stopPropagation());
    root.querySelector("[data-back-global]")?.addEventListener("click", () => this.setNode(null, this.graph));
    root.querySelector("[data-wb-collapse]")?.addEventListener("click", () => {
      if (typeof this.opts.onClose === "function") this.opts.onClose();
      else this.setCollapsed(true);
    });
    root.querySelector("[data-focus-root]")?.addEventListener("click", () => {
      closeNodeMenu();
      if (typeof this.opts.onFocusRoot === "function") this.opts.onFocusRoot(this.node);
    });
    root.querySelector("[data-attach]")?.addEventListener("click", () => {
      closeNodeMenu();
      if (typeof this.opts.onAttachNode === "function") this.opts.onAttachNode(this.node);
    });
    root.querySelector("[data-edit-node]")?.addEventListener("click", () => {
      closeNodeMenu();
      if (typeof this.opts.onEditNode === "function") this.opts.onEditNode(this.node);
    });
    root.querySelector("[data-remove-node]")?.addEventListener("click", () => {
      closeNodeMenu();
      if (typeof this.opts.onRemoveNode === "function") this.opts.onRemoveNode(this.node);
    });
    root.querySelector("[data-new-goal]")?.addEventListener("click", () => {
      closeNodeMenu();
      if (typeof this.opts.onCreateGoalFromNode === "function") this.opts.onCreateGoalFromNode(this.node);
    });
    root.querySelectorAll("[data-chat-filter]").forEach(button => {
      button.addEventListener("click", () => {
        this.focusFilter = button.dataset.chatFilter;
        root.querySelectorAll("[data-chat-filter]").forEach(item => item.classList.toggle("active", item === button));
        this._renderChat();
      });
    });
  }

  _renderShell() {
    return this._renderNodeShell();
    if (this.loading) {
      this.container.innerHTML = `
        <div class="wb-loading">
          <div class="wb-spinner"></div>
          <div>正在读取节点状态…</div>
        </div>`;
      return;
    }
    if (this.error) {
      this.container.innerHTML = `
        <div class="wb-error">
          <h3>无法加载节点</h3>
          <p>${escapeHtml(this.error)}</p>
          <button class="btn" id="wb-retry">重试</button>
        </div>`;
      this.container.querySelector("#wb-retry")?.addEventListener("click", () => {
        this.setNode(this.nodeId, this.graph);
      });
      return;
    }
    const node = this.node;
    const status = (this.progress && this.progress.status) || "unstarted";
    const domainColor = {
      product: "#f59e0b", design: "#f472b6", frontend: "#38bdf8", backend: "#22c55e",
      data: "#14b8a6", "ai-app": "#a78bfa", "ai-core": "#818cf8", "ai-agent": "#06b6d4",
      arch: "#eab308", ops: "#94a3b8", security: "#ef4444", cs: "#60a5fa", math: "#c084fc", craft: "#fb923c",
    }[node.domain] || "#38bdf8";
    const origin = node._origin === "agent" ? "Agent 新节点" : "基座复用";
    this.container.innerHTML = `
      <div class="wb-head">
        <div class="wb-title-row">
          <span class="wb-orb" style="background:${domainColor};color:${domainColor}"></span>
          <div class="wb-title-wrap">
            <h2 title="${escapeHtml(node.name)}">${escapeHtml(node.name)}</h2>
            <div class="wb-subtitle">L${node.layer} · ${escapeHtml(node.domain_name || node.domain)} · ${origin}</div>
          </div>
          <button class="wb-close" id="wb-close" title="收起工作台">✕</button>
        </div>
        <div class="wb-status-row">
          <div class="status-pills" id="wb-status-pills">
            ${Object.entries(STATUS_META).map(([key, value]) => `
              <button class="status-pill ${key === status ? "active" : ""}" data-status="${key}"
                style="--pill-color:${value.color}" title="标记为${value.label}">${value.label}</button>
            `).join("")}
          </div>
        </div>
      </div>
      <nav class="wb-tabs" id="wb-tabs">
        ${TAB_DEFS.map(tab => `
          <button class="wb-tab ${tab.id === this.activeTab ? "active" : ""}" data-tab="${tab.id}">
            <span>${tab.icon}</span>${tab.label}
          </button>`).join("")}
      </nav>
      <div class="wb-body" id="wb-body">
        <section class="wb-panel" data-panel="overview" id="wb-overview"></section>
        <section class="wb-panel" data-panel="chat" id="wb-chat"></section>
        <section class="wb-panel" data-panel="study" id="wb-study"></section>
        <section class="wb-panel" data-panel="note" id="wb-note"></section>
      </div>`;
    this._bindShell();
    this._renderOverview();
    this._renderChat();
    this._renderStudy();
    this._renderNote();
    this.setTab(this.activeTab, { rerenderOnly: true });
  }

  _bindShell() {
    this.container.querySelector("#wb-close")?.addEventListener("click", () => {
      if (typeof this.opts.onClose === "function") this.opts.onClose();
      else this.toggleCollapsed();
    });
    this.container.querySelectorAll("[data-tab]").forEach(button => {
      button.addEventListener("click", () => this.setTab(button.dataset.tab));
    });
    this.container.querySelectorAll("[data-status]").forEach(button => {
      button.addEventListener("click", () => this._setStatus(button.dataset.status));
    });
  }

  setTab(tab, options = {}) {
    if (!["chat", "study", "note"].includes(tab)) tab = "chat";
    this.activeTab = tab;
    this.container.querySelectorAll("[data-tab]").forEach(button => {
      button.classList.toggle("active", button.dataset.tab === tab);
    });
    this.container.querySelectorAll(".wb-panel").forEach(panel => {
      panel.classList.toggle("active", panel.dataset.panel === tab);
    });
    if (options.rerenderOnly) {
      if (tab === "overview") this._renderOverview();
      if (tab === "chat") this._renderChat();
      if (tab === "study") this._renderStudy();
      if (tab === "note") this._renderNote();
    }
  }

  // ======================================================================
  // Progress
  // ======================================================================
  async _setStatus(status) {
    if (!this.goal || !this.nodeId || this.progress.status === status) return;
    const previous = this.progress.status;
    this.progress.status = status;
    this._updateStatusPills();
    try {
      const response = await api.updateProgress(this.goal.id, this.nodeId, { status });
      this.progress = response.progress;
      this._updateStatusPills();
      if (typeof this.opts.onProgress === "function") this.opts.onProgress(this.nodeId, response.progress, response.stats);
      if (typeof this.opts.notify === "function") this.opts.notify(`已标记为「${STATUS_META[status].label}」`, "success");
    } catch (error) {
      this.progress.status = previous;
      this._updateStatusPills();
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }

  _updateStatusPills() {
    const status = (this.progress && this.progress.status) || "unstarted";
    const meta = STATUS_META[status] || STATUS_META.unstarted;
    this.container.querySelectorAll("[data-status]").forEach(button => {
      button.classList.toggle("active", button.dataset.status === status);
    });
    const label = this.container.querySelector(".wb-status-label");
    if (label) {
      label.textContent = `${meta.icon} ${meta.label}`;
      label.style.color = meta.color;
    }
    if (this.node) {
      this.node._progress = this.progress;
    }
  }

  // ======================================================================
  // Overview
  // ======================================================================
  _relations() {
    const graph = this.graph || {};
    const id = this.nodeId;
    const prereq = (graph.prereq || [])
      .filter(edge => edge.topicId === id)
      .map(edge => ({ ...edge, node: nodeById(graph, edge.prerequisiteId) }))
      .filter(item => item.node);
    const dependents = (graph.prereq || [])
      .filter(edge => edge.prerequisiteId === id)
      .map(edge => ({ ...edge, node: nodeById(graph, edge.topicId) }))
      .filter(item => item.node);
    const rels = [];
    for (const edge of graph.rel || []) {
      if (edge.from === id) rels.push({ type: edge.type, other: nodeById(graph, edge.to) });
      else if (edge.to === id) rels.push({ type: edge.type, other: nodeById(graph, edge.from) });
    }
    return { prereq, dependents, rels: rels.filter(item => item.other) };
  }

  _renderOverview() {
    const panel = this.container.querySelector("#wb-overview");
    if (!panel || !this.node) return;
    const node = this.node;
    const { prereq, dependents, rels } = this._relations();
    const chain = longestChain(this.graph, node.id);
    const pathChips = chain.map((id, index) => {
      const item = nodeById(this.graph, id);
      if (!item) return "";
      return `${index ? '<span class="mc-arr">→</span>' : ""}<button class="chip mini ${id === node.id ? "current" : ""}" data-go="${escapeHtml(id)}">${escapeHtml(item.name)}</button>`;
    }).join("");
    const prereqChips = prereq.map(item => `
      <button class="chip" data-go="${escapeHtml(item.node.id)}">
        <span class="tag ${item.strength}">${item.strength === "hard" ? "必须先学" : "建议先学"}</span>${escapeHtml(item.node.name)}
      </button>`).join("");
    const dependentChips = dependents.slice(0, 14).map(item => `
      <button class="chip" data-go="${escapeHtml(item.node.id)}">${escapeHtml(item.node.name)}</button>`).join("");
    const relChips = rels.slice(0, 14).map(item => `
      <button class="chip" data-go="${escapeHtml(item.other.id)}">
        <span class="tag rel">${REL_ZH[item.type] || item.type}</span>${escapeHtml(item.other.name)}
      </button>`).join("");
    const stack = (node.stack || []).map(item => `
      <div class="kv-row"><span>${escapeHtml(item.stack)}</span><b>${escapeHtml(item.landing)}</b></div>`).join("");
    const sources = (node.sources || []).map(item => {
      const url = safeSourceUrl(item.url);
      return `
      <li>${url
        ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.title)}</a>`
        : escapeHtml(item.title)}
        <span class="src-conf">${item.confidence === "exact" ? "可核对" : "推断"}</span></li>`;
    }).join("");
    const anchors = (node.anchors || []).map(ref => `<span class="badge gold">${escapeHtml(ref)}</span>`).join("");
    const isGlobal = !!(this.goal && this.goal.isGlobal);
    const expandBar = isGlobal ? `
      <div class="expand-bar global-card">
        <span class="expand-bar-label">✦ 公共知识库</span>
        <span class="global-note" style="margin:0;flex:1">补充知识点需要先新建或选择一个学习目标。</span>
        <button class="btn primary sm" id="wb-create-goal">＋ 以此新建学习目标</button>
      </div>` : `
      <div class="expand-bar">
        <span class="expand-bar-label">✨ 补充知识点</span>
        <button class="btn" data-op="why" title="补充学它之前要先掌握的内容">还要先学什么</button>
        <button class="btn" data-op="how" title="把它拆成更具体的动手步骤">拆成具体步骤</button>
        <button class="btn" id="wb-expand-more">更多 ▾</button>
        <div class="expand-more ${this.expandMoreOpen ? "open" : ""}">
          <div class="expand-ops" style="grid-template-columns:1fr">
            <button class="btn expand-btn" data-op="alt_fail" title="看看相近方案、容易混的概念和常见问题">
              <b>对比</b><span>对比相近方案 / 排查问题</span>
            </button>
          </div>
          <div class="expand-custom">
            <input id="wb-custom-input" placeholder="还想补充什么？例如：结合我的 2 周时间安排" autocomplete="off">
            <select id="wb-count" title="期望新增节点数">
              <option value="2">2</option>
              <option value="3" selected>3</option>
              <option value="4">4</option>
              <option value="5">5</option>
            </select>
            <button class="btn primary sm" id="wb-custom-go">补充</button>
          </div>
        </div>
      </div>`;
    const progressBlock = `
      <div class="expand-progress ${this.expandStreaming || this.expandStages.length || this.expandResult ? "show" : ""}" id="wb-expand-progress">
        <div class="expand-stages" id="wb-expand-stages">${this._expandStageHtml()}</div>
        <pre class="expand-delta" id="wb-expand-delta">${escapeHtml(this.expandDelta)}</pre>
        ${this.expandResult ? `<div class="expand-result">${escapeHtml(this.expandResult)}</div>` : ""}
      </div>`;
    const relationCount = prereq.length + dependents.length + rels.length;
    const meta = [
      `L${node.layer}`,
      node.domain_name || node.domain,
      node.kind === "foundation" ? "基础原理" : "工程能力",
      VOL_LABEL[node.vol] || node.vol || "—",
      node._origin === "agent" ? (this.demoMode ? "示例补充" : "AI 补充") : "来自公共知识库",
    ];

    panel.innerHTML = `
      ${expandBar}
      ${progressBlock}

      <div class="sec first">
        <h3>是什么</h3>
        <p>${escapeHtml(node.summary || "—")}</p>
      </div>
      <div class="sec">
        <h3>为什么重要</h3>
        <p>${escapeHtml(node.why || "—")}</p>
      </div>

      <details class="wb-details">
        <summary>相关知识点（先学 ${prereq.length} · 学完能学 ${dependents.length} · 相关 ${rels.length}）</summary>
        <div class="wb-details-body">
          <div class="sec">
            <h3>必须先学</h3>
            ${prereqChips ? `<div class="chip-list">${prereqChips}</div>` : '<div class="empty">没有前置，可以直接开始</div>'}
          </div>
          ${chain.length > 1 ? `
          <div class="sec">
            <h3>最长的前置链（${chain.length} 步）</h3>
            <div class="mini-chain">${pathChips}</div>
          </div>` : ""}
          <div class="sec">
            <h3>学完可以接着学（${dependents.length}）</h3>
            ${dependentChips ? `<div class="chip-list">${dependentChips}</div>` : '<div class="empty">暂无直接后继</div>'}
          </div>
          <div class="sec">
            <h3>相关知识点（${rels.length}）</h3>
            ${relChips ? `<div class="chip-list">${relChips}</div>` : '<div class="empty">暂无相关知识点</div>'}
          </div>
        </div>
      </details>

      <details class="wb-details">
        <summary>更多信息（技术栈 / 来源 / 编号）</summary>
        <div class="wb-details-body">
          <div class="sec">
            <h3>语义 ID</h3>
            <p class="mono-line">${escapeHtml(node.id)}</p>
            <div class="kv">
              ${meta.map((item, index) => `<div class="kv-row"><span>${["层级", "知识域", "类型", "时效", "来源"][index]}</span><b>${escapeHtml(item)}</b></div>`).join("")}
            </div>
          </div>
          ${stack ? `<div class="sec"><h3>技术栈落点</h3><div class="kv">${stack}</div></div>` : ""}
          ${anchors ? `<div class="sec"><h3>用在哪里</h3><div class="chip-list">${anchors}</div></div>` : ""}
          ${sources ? `<div class="sec"><h3>权威来源</h3><ul class="src-list">${sources}</ul></div>` : ""}
        </div>
      </details>
    `;
    panel.querySelectorAll("[data-go]").forEach(button => {
      button.addEventListener("click", () => this._navigate(button.dataset.go));
    });
    panel.querySelectorAll("[data-op]").forEach(button => {
      button.addEventListener("click", () => this._startExpand(button.dataset.op, ""));
    });
    panel.querySelector("#wb-expand-more")?.addEventListener("click", () => {
      this.expandMoreOpen = !this.expandMoreOpen;
      this._renderOverview();
    });
    panel.querySelector("#wb-create-goal")?.addEventListener("click", () => {
      if (typeof this.opts.onCreateGoalFromNode === "function") {
        this.opts.onCreateGoalFromNode(this.node);
      }
    });
    panel.querySelector("#wb-custom-go")?.addEventListener("click", () => {
      const input = panel.querySelector("#wb-custom-input");
      const instruction = input ? input.value.trim() : "";
      if (!instruction) {
        if (typeof this.opts.notify === "function") this.opts.notify("请先写你想补充什么", "warn");
        return;
      }
      this._startExpand("custom", instruction);
    });
    panel.querySelector("#wb-custom-input")?.addEventListener("keydown", event => {
      if (event.key === "Enter") {
        event.preventDefault();
        panel.querySelector("#wb-custom-go")?.click();
      }
    });
    if (this.expandStreaming) this._setExpandButtonsDisabled(true);
  }

  _expandStageHtml() {
    if (!this.expandStages.length) {
      return '<div class="expand-placeholder">点上面的按钮，助手会补充相关知识点；这里会显示进度。</div>';
    }
    return this.expandStages.map((stage, index) => {
      const isLast = index === this.expandStages.length - 1;
      const pending = this.expandStreaming && isLast;
      return `<div class="expand-stage ${pending ? "pending" : "done"}">
        <span class="stage-dot">${pending ? "◌" : "✓"}</span>
        <span>${escapeHtml(stage.message)}</span>
      </div>`;
    }).join("");
  }

  _setExpandButtonsDisabled(disabled) {
    this.container.querySelectorAll("[data-op], #wb-custom-go, #wb-expand-more").forEach(button => {
      button.disabled = disabled;
    });
  }

  async _startExpand(operator, instruction, options = {}) {
    if (!this.goal || !this.nodeId || this.expandStreaming) return;
    if (this.goal.isGlobal) {
      if (typeof this.opts.notify === "function") {
        this.opts.notify("请先新建或选择一个学习目标，再补充知识点", "warn");
      }
      return;
    }
    const count = Number(this.container.querySelector("#wb-count")?.value || 3);
    this.expandStreaming = true;
    this.expandStages = [];
    this.expandDelta = "";
    this.expandResult = "";
    this._renderOverview();
    this._setExpandButtonsDisabled(true);
    const label = { why: "补充先学内容", how: "拆成具体步骤", alt_fail: "对比与排障", custom: "按你的要求补充" }[operator] || operator;
    this._pushExpandStage(`正在${label}…`);
    try {
      const done = await api.streamExpand(this.goal.id, {
        node_id: this.nodeId,
        operator,
        instruction,
        count,
      }, {
        signal: options.signal,
        onStage: data => this._pushExpandStage(data.message || data.step || ""),
        onDelta: text => {
          this.expandDelta = (this.expandDelta + text).slice(-1400);
          const pre = this.container.querySelector("#wb-expand-delta");
          if (pre) { pre.textContent = this.expandDelta; pre.scrollTop = pre.scrollHeight; }
        },
        onDone: data => {
          const added = (data.added_nodes || []).length;
          const reused = (data.reused_ids || []).length;
          const warnings = (data.validation_warnings || []).length;
          this.expandResult = `✨ 新增 ${added} 个知识点 · ${reused} 个来自公共知识库 · ${(data.added_edges || []).length} 条关系${warnings ? ` · ${warnings} 处自动调整` : ""}`;
          if (typeof this.opts.onGraphRefresh === "function") this.opts.onGraphRefresh(data.graph, data);
          if (typeof this.opts.notify === "function") this.opts.notify(`补充完成：新增 ${added} 个知识点`, "success");
        },
        onError: error => {
          this.expandResult = `补充失败：${error.message}`;
        },
      });
      if (!this.expandStages.length || this.expandStages[this.expandStages.length - 1].message !== "完成") {
        this._pushExpandStage("完成：已加入你的学习路径。");
      }
      if (done && done.graph) this.graph = done.graph;
    } catch (error) {
      if (error.name === "AbortError") return;
      this.expandResult = `补充失败：${error.message}`;
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    } finally {
      this.expandStreaming = false;
      this._renderOverview();
    }
  }

  _pushExpandStage(message) {
    if (!message) return;
    this.expandStages.push({ message });
    const container = this.container.querySelector("#wb-expand-stages");
    if (container) container.innerHTML = this._expandStageHtml();
    const progress = this.container.querySelector("#wb-expand-progress");
    if (progress) progress.classList.add("show");
  }

  _navigate(id) {
    if (!id) return;
    if (typeof this.opts.onNavigate === "function") this.opts.onNavigate(id);
  }

  // ======================================================================
  // Chat
  // ======================================================================
  _renderChat() {
    return this._renderNodeChat();
  }

  _nodeChatEmptyHtml() {
    const name = this.node ? this.node.name : "这个知识点";
    const prompts = [
      `💡 用大白话讲懂「${name}」`,
      "⚠️ 不懂这个会踩什么坑？",
      "🛠 给一个 5 分钟能上手的小例子",
    ];
    return `
      <div class="node-chat-empty">
        <p>对「${escapeHtml(name)}」有疑问？直接问，或点下面试试：</p>
        <div class="node-prompt-list">
          ${prompts.map(prompt => `<button data-node-prompt="${escapeHtml(prompt)}">${escapeHtml(prompt)}</button>`).join("")}
        </div>
      </div>`;
  }

  _renderNodeChat() {
    const panel = this.container.querySelector("#wb-chat");
    if (!panel || !this.node) return;
    const hasMessages = this.goalMessages.length > 0;
    const hasVisible = this._filteredGoalMessages().length > 0;
    panel.innerHTML = `
      ${this._demoNoticeHtml()}
      ${hasMessages ? `<div class="chat-toolbar">
        <div class="chat-filter">
          <button data-chat-filter="all" class="${this.focusFilter === "all" ? "active" : ""}">全部</button>
          <button data-chat-filter="node" class="${this.focusFilter === "node" ? "active" : ""}">仅看此节点</button>
        </div>
        <button type="button" class="btn sm ghost" id="wb-clear-chat" title="清空当前对话记录"${this.chatStreaming ? " disabled" : ""}>清空对话</button>
      </div>` : ""}
      ${hasMessages ? `<button class="node-chat-bridge" data-chat-to-study>📖 查看「${escapeHtml(this.node.name)}」讲解 →</button>` : ""}
      <div class="wb-scroll chat-scroll" id="wb-chat-list" style="height:100%">
        <div id="wb-live-route">${this.liveRoute ? `<div class="route-banner"><b>${escapeHtml(this.liveRoute.intent === "create_goal" ? "正在生成学习路径…" : this.liveRoute.intent === "expand_node" ? "正在补充知识点…" : (this.liveRoute.label || "正在处理…"))}</b></div>` : ""}</div>
        <div id="wb-goal-msgs">${hasVisible || this.liveUser || this.liveAssistant ? this._goalMessagesHtml() : this._nodeChatEmptyHtml()}</div>
      </div>
      <button type="button" class="scroll-bottom-btn" id="wb-scroll-bottom">↓ 回到最新</button>
      ${this._composeHtml(true)}
    `;
    this._bindGoalMessageActions(panel);
    this._bindNodeChatCompose();
    panel.querySelectorAll("[data-open-settings]").forEach(button => {
      button.addEventListener("click", () => {
        if (typeof this.opts.onOpenSettings === "function") this.opts.onOpenSettings();
      });
    });
    this._scrollGoalChat(true);
    return;
    /* legacy node chat renderer below is intentionally retired */
    const quick = [
      { key: "explain", label: "通俗讲懂" },
      { key: "pitfall", label: "忽略会踩什么坑" },
      { key: "landing", label: "结合目标怎么落地" },
      { key: "exercise", label: "出一道实操题" },
    ];
    const hasHistory = this.messages.length > 0;
    const quickButtons = quick.map(item => `
      <button class="chip quick ${this.chatQuick === item.key ? "active" : ""}" data-quick="${item.key}">${item.label}</button>`).join("");
    panel.innerHTML = `
      <div class="chat-list" id="wb-chat-list">
        ${hasHistory ? this.messages.map(message => this._messageHtml(message)).join("") : `
          <div class="chat-empty">
            <div class="chat-empty-icon">💬</div>
            <p>针对「${escapeHtml(this.node.name)}」向学习助手提问。上下文会自动带入当前目标、知识点说明、要先学的内容、笔记与掌握状态。</p>
            <div class="chat-quick" id="wb-chat-quick">${quickButtons}</div>
          </div>`}
      </div>
      <div class="chat-compose">
        ${hasHistory ? `
          <div class="chat-quick-pop ${this.chatQuickOpen ? "open" : ""}" id="wb-chat-quick-pop">
            ${quick.map(item => `<button class="pop-item" data-quick="${item.key}">${item.label}</button>`).join("")}
          </div>` : ""}
        <textarea id="wb-chat-input" rows="2" placeholder="问点什么…（Enter 发送，Shift+Enter 换行）"></textarea>
        <div class="chat-compose-row">
          ${hasHistory ? '<button class="btn sm" id="wb-chat-quick-toggle" title="快捷提问">💡 快捷</button>' : ""}
          ${hasHistory ? '<button class="btn sm" id="wb-chat-clear" title="清空该节点对话">清空会话</button>' : ""}
          <span class="chat-hint" id="wb-chat-hint"></span>
          <button class="btn primary sm" id="wb-chat-send">发送 ↵</button>
        </div>
      </div>`;
    panel.querySelectorAll("[data-quick]").forEach(button => {
      button.addEventListener("click", () => {
        if (this.chatStreaming) return;
        const key = button.dataset.quick;
        this.chatQuick = key;
        this.chatQuickOpen = false;
        const input = panel.querySelector("#wb-chat-input");
        const prompt = QUICK_PROMPTS[key] ? QUICK_PROMPTS[key](this.node.name) : "";
        if (input && !input.value.trim() && prompt) {
          input.value = prompt;
          this._sendChat();
        } else if (input) {
          input.focus();
        }
      });
    });
    panel.querySelector("#wb-chat-quick-toggle")?.addEventListener("click", event => {
      event.stopPropagation();
      this.chatQuickOpen = !this.chatQuickOpen;
      panel.querySelector("#wb-chat-quick-pop")?.classList.toggle("open", this.chatQuickOpen);
    });
    panel.querySelector("#wb-chat-send")?.addEventListener("click", () => this._sendChat());
    const input = panel.querySelector("#wb-chat-input");
    input?.addEventListener("keydown", event => {
      if (event.key === "Enter" && !event.shiftKey) {
        event.preventDefault();
        this._sendChat();
      }
    });
    panel.querySelector("#wb-chat-clear")?.addEventListener("click", () => this._clearChat());
    panel.querySelectorAll("[data-msg-action]").forEach(button => {
      button.addEventListener("click", () => {
        const message = this.messages.find(item => String(item.id) === button.dataset.msgId);
        if (!message) return;
        if (button.dataset.msgAction === "note") this._saveMessageToNote(message);
        if (button.dataset.msgAction === "expand") this._expandFromMessage(message);
      });
    });
    this._scrollChatToBottom();
  }

  _messageHtml(message) {
    const isUser = message.role === "user";
    const body = isUser
      ? `<p>${escapeHtml(message.content).replace(/\n/g, "<br>")}</p>`
      : renderMarkdown(message.content);
    return `
      <div class="chat-msg ${isUser ? "user" : "assistant"}" data-msg="${message.id}">
        <div class="chat-role">${isUser ? "你" : "Agent 导师"}</div>
        <div class="chat-body markdown">${body}</div>
        ${isUser ? "" : `
          <div class="chat-msg-actions">
            <button class="btn sm" data-msg-action="note" data-msg-id="${message.id}">📌 存入笔记</button>
            <button class="btn sm" data-msg-action="expand" data-msg-id="${message.id}">🌿 以此继续补充</button>
          </div>`}
      </div>`;
  }

  _scrollChatToBottom() {
    const list = this.container.querySelector("#wb-chat-list");
    if (list) list.scrollTop = list.scrollHeight;
  }

  async _sendChat() {
    if (!this.goal || !this.nodeId || this.chatStreaming) return;
    const panel = this.container.querySelector("#wb-chat");
    const input = panel?.querySelector("#wb-chat-input");
    const message = input ? input.value.trim() : "";
    if (!message) return;
    input.value = "";
    this.chatStreaming = true;
    this.chatQuickOpen = false;
    this.chatRaw = "";
    const quickAction = this.chatQuick;
    this.chatQuick = "";
    const userMessage = { id: `temp-u-${Date.now()}`, role: "user", content: message };
    const assistantMessage = { id: `temp-a-${Date.now()}`, role: "assistant", content: "" };
    this.messages.push(userMessage, assistantMessage);
    this._renderChat();
    const hint = this.container.querySelector("#wb-chat-hint");
    if (hint) hint.textContent = "Agent 正在思考…";
    const list = this.container.querySelector("#wb-chat-list");
    const messageNode = list?.querySelector(`[data-msg="${assistantMessage.id}"] .chat-body`);
    try {
      const done = await api.streamChat(this.goal.id, this.nodeId, {
        message,
        quick_action: quickAction,
      }, {
        onStage: data => {
          if (hint) hint.textContent = data.message || "";
        },
        onDelta: text => {
          this.chatRaw += text;
          if (messageNode) {
            messageNode.innerHTML = renderMarkdown(this.chatRaw);
            this._scrollChatToBottom();
          }
          if (hint) hint.textContent = "正在流式生成…";
        },
        onError: error => {
          if (hint) hint.textContent = `失败：${error.message}`;
        },
      });
      if (done && done.messages) {
        this.messages = done.messages;
      } else {
        assistantMessage.content = this.chatRaw;
      }
      if (typeof this.opts.onFlags === "function") {
        this.opts.onFlags(this.nodeId, { _msg_count: this.messages.length });
      }
    } catch (error) {
      if (error.name === "AbortError") return;
      this.messages = this.messages.filter(item => item.id !== assistantMessage.id);
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    } finally {
      this.chatStreaming = false;
      this.chatRaw = "";
      this._renderChat();
      if (this.activeTab === "chat") this.setTab("chat");
    }
  }

  async _clearChat() {
    if (!this.goal || !this.nodeId) return;
    try {
      await api.deleteChat(this.goal.id, this.nodeId);
      this.messages = [];
      this.chatQuickOpen = false;
      this._renderChat();
      if (typeof this.opts.onFlags === "function") this.opts.onFlags(this.nodeId, { _msg_count: 0 });
      if (typeof this.opts.notify === "function") this.opts.notify("已清空该节点对话", "success");
    } catch (error) {
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }

  async _saveMessageToNote(message) {
    if (!this.goal || !this.nodeId) return;
    try {
      const response = await api.appendNote(this.goal.id, this.nodeId, message.content);
      this.note = response.note;
      this.notePreview = false;
      this.noteSavedAt = new Date().toLocaleTimeString("zh-CN", { hour12: false });
      if (this.activeTab === "note") this._renderNote();
      if (typeof this.opts.onFlags === "function") this.opts.onFlags(this.nodeId, { _has_note: true });
      if (typeof this.opts.notify === "function") this.opts.notify("已摘录到笔记", "success");
    } catch (error) {
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }

  _showSelectionPopup() {
    this._removeSelectionPopup();
    const selection = window.getSelection();
    const text = selection ? String(selection).trim() : "";
    if (!text || text.length < 4 || !selection.rangeCount) return;
    const anchor = selection.anchorNode && (selection.anchorNode.nodeType === 1
      ? selection.anchorNode : selection.anchorNode.parentElement);
    const bubble = anchor && anchor.closest(".wb-msg.assistant .bubble");
    if (!bubble || !this.container.contains(bubble)) return;
    const rect = selection.getRangeAt(0).getBoundingClientRect();
    const pop = document.createElement("div");
    pop.className = "selection-pop";
    pop.id = "wb-selection-pop";
    pop.style.left = `${Math.max(8, rect.left)}px`;
    pop.style.top = `${Math.min(window.innerHeight - 44, rect.bottom + 8)}px`;
    pop.innerHTML = `<button data-sel-note>📌 摘录选中到笔记</button><button data-sel-extract>🌿 提取为子节点</button>`;
    document.body.appendChild(pop);
    pop.querySelector("[data-sel-note]")?.addEventListener("click", async () => {
      if (!this.nodeId) { this._removeSelectionPopup(); return; }
      try {
        const res = await api.appendNote(this._scopeId(), this.nodeId, text);
        if (res && res.note) {
          this.note = res.note;
          if (this.activeTab === "note") this._renderNote();
        }
        if (typeof this.opts.onFlags === "function") this.opts.onFlags(this.nodeId, { _has_note: true });
        if (typeof this.opts.notify === "function") this.opts.notify("已摘录选中内容到笔记", "success");
      } catch (error) {
        if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
      }
      this._removeSelectionPopup();
      window.getSelection()?.removeAllRanges();
    });
    pop.querySelector("[data-sel-extract]")?.addEventListener("click", () => {
      if (!this.nodeId) { this._removeSelectionPopup(); return; }
      this._removeSelectionPopup();
      this._sendWorkspace(`把这段回答提取为子节点：${text.slice(0, 120)}`, {
        type: "expand_node", target_node_id: this.nodeId, operator: "custom",
        instruction: `把这段回答提取为可验收的子节点：${text}`,
      });
      window.getSelection()?.removeAllRanges();
    });
  }

  _removeSelectionPopup() {
    document.querySelector("#wb-selection-pop")?.remove();
  }

  _expandFromMessage(message) {
    if (this.goal && this.goal.isGlobal) {
      if (typeof this.opts.onCreateGoalFromNode === "function") this.opts.onCreateGoalFromNode(this.node);
      return;
    }
    this.expandMoreOpen = true;
    this.setTab("overview");
    const input = this.container.querySelector("#wb-custom-input");
    if (input) {
      input.value = `根据这段回答继续补充：${message.content.replace(/[#*`>]/g, "").slice(0, 90)}`;
      input.focus();
      input.scrollIntoView({ behavior: "smooth", block: "center" });
    }
  }

  // ======================================================================
  // Study
  // ======================================================================
  _renderStudy() {
    return this._renderStudyP0();
  }

  _renderStudyP0() {
    const panel = this.container.querySelector("#wb-study");
    if (!panel || !this.node) return;
    const node = this.node;
    const cando = node.cando || [];
    const custom = this.progress.custom_cando || [];
    const checked = new Set(this.progress.cando_checked || []);
    const total = cando.length + custom.length;
    const checkedCount = cando.filter((item, index) => checked.has(item) || checked.has(index)).length
      + custom.filter(item => checked.has(item)).length;
    const allDone = total > 0 && checkedCount === total;
    const { prereq, dependents, rels } = this._relations();
    const unmet = prereq
      .filter(item => !["mastered", "skipped"].includes((item.node._progress || {}).status))
      .slice(0, 2);
    const guide = this.progress.study_guide_md || "";
    const guideBody = this.guideStreaming ? this.guideRaw : guide;
    const status = this.progress.status || "unstarted";
    const isGlobal = this._isGlobal();
    panel.innerHTML = `
      <div class="wb-scroll">
        ${this._demoNoticeHtml()}
        <div class="apple-card study-card">
          <div class="card-kicker">一句话看懂</div>
          <p class="study-summary">${escapeHtml(node.summary || "这个知识点暂时还没有摘要。")}</p>
          ${node.why ? `<p class="study-why">为什么需要它：${escapeHtml(node.why)}</p>` : ""}
          ${unmet.length ? `
            <div class="prereq-guide">👉 学之前建议先了解：
              ${unmet.map(item => `<button class="prereq-pill" data-go="${escapeHtml(item.node.id)}">${escapeHtml(item.node.name)}</button>`).join("")}
            </div>` : `<div class="ready-badge">✓ 可以直接开始学</div>`}
          <div class="card-actions">
            <button class="btn sm ${guide || this.guideStreaming ? "" : "primary"}" id="wb-guide-btn" ${this.guideStreaming ? "disabled" : ""}>
              ${this.guideStreaming ? "正在生成讲解…" : (guide ? "重新生成讲解" : "✨ 让助手讲透并出题")}
            </button>
            <button class="btn sm" id="wb-ask-ai">💬 没看懂？直接问助手</button>
          </div>
          ${guideBody ? `<div class="guide markdown" id="wb-guide">${renderMarkdown(guideBody)}</div>` : ""}
          ${guideBody ? `<div class="study-actions"><button class="btn sm" id="wb-quiz-me">💬 让助手考考我</button></div>` : ""}
        </div>

        <div class="apple-card study-card">
          <div class="card-head">
            <div><div class="card-kicker">动手试试</div><h3>学会的标准</h3></div>
            <span class="cando-count" id="wb-cando-title">${checkedCount}/${total} 已完成</span>
            <button class="btn sm" id="wb-cando-add-toggle">+ 加一条</button>
          </div>
          <div class="cando-check-list study-cando" id="wb-cando-list">
            ${cando.map((item, index) => `
              <label class="cando-item ${checked.has(item) || checked.has(index) ? "checked" : ""}">
                <input type="checkbox" data-cando="${escapeHtml(item)}" ${checked.has(item) || checked.has(index) ? "checked" : ""}>
                <span>${escapeHtml(item)}</span>
              </label>`).join("")}
            ${custom.map(item => `
              <label class="cando-item custom ${checked.has(item) ? "checked" : ""}">
                <input type="checkbox" data-cando="${escapeHtml(item)}" ${checked.has(item) ? "checked" : ""}>
                <span>${escapeHtml(item)} <em>自定义</em></span>
              </label>`).join("")}
            ${!total ? '<div class="empty">还没有学会的标准，点「+ 加一条」写一个你能做到的动作。</div>' : ""}
          </div>
          <div class="cando-add ${this.candoAddOpen ? "" : "hidden"}" id="wb-cando-add-row">
            <input id="wb-cando-input" placeholder="写一个你能做到的小动作…" autocomplete="off">
            <button class="btn sm" id="wb-cando-add">保存</button>
          </div>
          ${allDone && status !== "mastered" ? `<div class="study-cando-done">🎉 这些标准都做到了！<button class="btn sm" id="wb-mark-mastered" style="margin-left:6px">标为「已会」并继续 →</button></div>` : ""}
        </div>

        <div class="apple-card study-card">
          <div class="card-kicker">接下来</div>
          ${isGlobal ? `
            <div class="explore-plan">
              <h3>想围绕「${escapeHtml(node.name)}」系统学一遍？</h3>
              <p>让助手把这个知识点变成一条有先后顺序、能检查效果的学习路径。</p>
              <button class="btn" id="wb-plan-route">🎯 让助手为我生成学习路径</button>
            </div>` : `
            <h3>接下来想怎么深入？</h3>
            <div class="study-actions vertical-actions">
              <button class="btn" data-p0-expand="why">⬅ 还要先懂什么？</button>
              <button class="btn" data-p0-expand="how">➡ 具体怎么做？</button>
              <button class="btn" data-p0-expand="alt_fail">⇄ 有哪些坑和替代方案？</button>
            </div>
            <details class="quiet-details">
              <summary>用自己的话补充要求</summary>
              <div class="quiet-details-body">
                <input id="wb-p0-custom" placeholder="例如：我每天只有 1 小时，帮我拆细一点…" autocomplete="off">
                <button class="btn sm" id="wb-p0-custom-go">开始补充</button>
              </div>
            </details>`}
        </div>

        <div class="apple-card study-card quiet-card">
          <details class="quiet-details">
            <summary>相关知识点（先学 ${prereq.length} · 学完能学 ${dependents.length} · 相关 ${rels.length}）</summary>
            <div class="quiet-details-body">
              <div class="relation-block"><b>先学</b>${prereq.length ? `<div class="chip-list">${prereq.map(item => `<button class="chip" data-go="${escapeHtml(item.node.id)}">${escapeHtml(item.node.name)}</button>`).join("")}</div>` : '<span class="muted-text">无</span>'}</div>
              <div class="relation-block"><b>学完能学</b>${dependents.length ? `<div class="chip-list">${dependents.map(item => `<button class="chip" data-go="${escapeHtml(item.node.id)}">${escapeHtml(item.node.name)}</button>`).join("")}</div>` : '<span class="muted-text">暂无</span>'}</div>
              <div class="relation-block"><b>相关</b>${rels.length ? `<div class="chip-list">${rels.map(item => `<button class="chip" data-go="${escapeHtml(item.other.id)}">${escapeHtml(item.other.name)}</button>`).join("")}</div>` : '<span class="muted-text">暂无</span>'}</div>
            </div>
          </details>
          <details class="quiet-details">
            <summary>参考资料与延伸</summary>
            <div class="quiet-details-body">
              ${(node.stack || []).length ? `<div class="kv">${node.stack.map(item => `<div class="kv-row"><span>${escapeHtml(item.stack)}</span><b>${escapeHtml(item.landing)}</b></div>`).join("")}</div>` : ""}
              ${(node.sources || []).length ? `<ul class="src-list">${node.sources.map(item => {
                const url = safeSourceUrl(item.url);
                return `<li>${url ? `<a href="${escapeHtml(url)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.title)}</a>` : escapeHtml(item.title)}</li>`;
              }).join("")}</ul>` : '<span class="muted-text">暂无额外参考资料</span>'}
            </div>
          </details>
        </div>
      </div>`;
    panel.querySelectorAll("[data-go]").forEach(button => button.addEventListener("click", () => this._navigate(button.dataset.go)));
    panel.querySelectorAll("[data-open-settings]").forEach(button => button.addEventListener("click", () => {
      if (typeof this.opts.onOpenSettings === "function") this.opts.onOpenSettings();
    }));
    panel.querySelectorAll("[data-cando]").forEach(checkbox => checkbox.addEventListener("change", () => this._saveCando(panel)));
    panel.querySelector("#wb-cando-add-toggle")?.addEventListener("click", () => {
      this.candoAddOpen = !this.candoAddOpen;
      panel.querySelector("#wb-cando-add-row")?.classList.toggle("hidden", !this.candoAddOpen);
      if (this.candoAddOpen) panel.querySelector("#wb-cando-input")?.focus();
    });
    panel.querySelector("#wb-cando-add")?.addEventListener("click", () => this._addCando(panel));
    panel.querySelector("#wb-cando-input")?.addEventListener("keydown", event => {
      if (event.key === "Enter") { event.preventDefault(); this._addCando(panel); }
    });
    panel.querySelector("#wb-guide-btn")?.addEventListener("click", () => this._generateGuide());
    panel.querySelector("#wb-ask-ai")?.addEventListener("click", () => {
      this.setTab("chat");
      this._sendWorkspace(`请用大白话讲懂「${node.name}」，我完全是新手。`);
    });
    panel.querySelector("#wb-quiz-me")?.addEventListener("click", () => {
      this.setTab("chat");
      this._sendWorkspace(QUICK_PROMPTS.exercise(node.name));
    });
    panel.querySelector("#wb-plan-route")?.addEventListener("click", () => {
      if (typeof this.opts.onCreateGoalFromNode === "function") this.opts.onCreateGoalFromNode(this.node);
    });
    panel.querySelector("#wb-mark-mastered")?.addEventListener("click", async () => {
      await this._setStatus("mastered");
      const next = (this.goal.stats || {}).recommended_next_node_id;
      if (next && next !== this.nodeId) this._navigate(next);
    });
    panel.querySelectorAll("[data-p0-expand]").forEach(button => button.addEventListener("click", () => {
      this._sendWorkspace(`围绕当前知识点${button.dataset.p0Expand === "why" ? "补充要先学的内容" : button.dataset.p0Expand === "how" ? "拆成具体步骤" : "对比相近方案和排查问题"}`, {
        type: "expand_node", target_node_id: this.nodeId, operator: button.dataset.p0Expand,
      });
    }));
    panel.querySelector("#wb-p0-custom-go")?.addEventListener("click", () => {
      const input = panel.querySelector("#wb-p0-custom");
      const instruction = input ? input.value.trim() : "";
      if (instruction) this._sendWorkspace(instruction, { type: "expand_node", target_node_id: this.nodeId, operator: "custom", instruction });
    });
    if (this.expandStreaming) this._setExpandButtonsDisabled(true);
    return;
  }

  _renderStudyLegacy() {
    const panel = this.container.querySelector("#wb-study");
    if (!panel || !this.node) return;
    const cando = this.node.cando || [];
    const checked = new Set(this.progress.cando_checked || []);
    const custom = this.progress.custom_cando || [];
    const prereq = this._relations().prereq;
    const nextSteps = prereq
      .filter(item => (item.node._progress && item.node._progress.status) !== "mastered")
      .sort((a, b) => (a.strength === "hard" ? 0 : 1) - (b.strength === "hard" ? 0 : 1))
      .slice(0, 3);
    const guide = this.progress.study_guide_md || "";
    const guideBody = this.guideStreaming ? this.guideRaw : guide;
    panel.innerHTML = `
      <div class="sec first">
        <div class="sec-head-row">
          <h3 id="wb-cando-title">可验收清单（${checked.size}/${cando.length + custom.length}）</h3>
          <div class="note-tools">
            <span class="autosave" id="wb-cando-status"></span>
            <button class="btn sm" id="wb-cando-add-toggle">＋ 添加</button>
          </div>
        </div>
        <div class="cando-check-list" id="wb-cando-list">
          ${cando.map((item, index) => `
            <label class="cando-item ${checked.has(item) || checked.has(index) ? "checked" : ""}">
              <input type="checkbox" data-cando="${escapeHtml(item)}" ${checked.has(item) || checked.has(index) ? "checked" : ""}>
              <span>${escapeHtml(item)}</span>
            </label>`).join("")}
          ${custom.map(item => `
            <label class="cando-item custom ${checked.has(item) ? "checked" : ""}">
              <input type="checkbox" data-cando="${escapeHtml(item)}" ${checked.has(item) ? "checked" : ""}>
              <span>${escapeHtml(item)} <em>自定义</em></span>
            </label>`).join("")}
          ${!cando.length && !custom.length ? '<div class="empty">该节点暂无验收项</div>' : ""}
        </div>
        <div class="cando-add ${this.candoAddOpen ? "" : "hidden"}" id="wb-cando-add-row">
          <input id="wb-cando-input" placeholder="添加自定义验收项…" autocomplete="off">
          <button class="btn sm" id="wb-cando-add">保存</button>
        </div>
      </div>

      <div class="sec">
        <div class="sec-head-row">
          <h3>结构化学习指南</h3>
          <button class="btn sm ${guide || this.guideStreaming ? "" : "primary"}" id="wb-guide-btn" ${this.guideStreaming ? "disabled" : ""}>
            ${this.guideStreaming ? "生成中…" : (guide ? "重新生成" : "✨ 生成学习指南与自测题")}
          </button>
        </div>
        ${guideBody ? `<div class="guide markdown" id="wb-guide">${renderMarkdown(guideBody)}</div>` : `
          <div class="guide-empty">Agent 会基于当前目标与节点，生成「核心心智模型 / 最小实战步骤 / 常见踩坑 / 自测检验题」并持久缓存。</div>`}
      </div>

      <div class="sec">
        <h3>下一步建议学习</h3>
        ${nextSteps.length ? `
          <div class="next-list">
            ${nextSteps.map(item => `
              <button class="next-item" data-go="${escapeHtml(item.node.id)}">
                <span class="tag ${item.strength}">${item.strength === "hard" ? "必须先学" : "建议先学"}</span>
                <span class="next-name">${escapeHtml(item.node.name)}</span>
                <span class="next-status">${STATUS_META[(item.node._progress && item.node._progress.status) || "unstarted"].label}</span>
              </button>`).join("")}
          </div>` : `<div class="empty">${prereq.length ? "要先学的内容都掌握了，可以继续往后学。" : "这个知识点没有前置，可以直接开始练习。"}</div>`}
      </div>
    `;
    panel.querySelectorAll("[data-go]").forEach(button => {
      button.addEventListener("click", () => this._navigate(button.dataset.go));
    });
    panel.querySelectorAll("[data-cando]").forEach(checkbox => {
      checkbox.addEventListener("change", () => this._saveCando(panel));
    });
    panel.querySelector("#wb-cando-add-toggle")?.addEventListener("click", () => {
      this.candoAddOpen = !this.candoAddOpen;
      panel.querySelector("#wb-cando-add-row")?.classList.toggle("hidden", !this.candoAddOpen);
      if (this.candoAddOpen) panel.querySelector("#wb-cando-input")?.focus();
    });
    panel.querySelector("#wb-cando-add")?.addEventListener("click", () => this._addCando(panel));
    panel.querySelector("#wb-cando-input")?.addEventListener("keydown", event => {
      if (event.key === "Enter") { event.preventDefault(); this._addCando(panel); }
    });
    panel.querySelector("#wb-guide-btn")?.addEventListener("click", () => this._generateGuide());
  }

  async _saveCando(panel) {
    if (!this.goal || !this.nodeId) return;
    const list = [...panel.querySelectorAll("[data-cando]")];
    const checked = list.filter(item => item.checked).map(item => item.dataset.cando);
    panel.querySelectorAll(".cando-item").forEach(label => {
      const input = label.querySelector("input");
      label.classList.toggle("checked", !!input?.checked);
    });
    const candoTitle = panel.querySelector("#wb-cando-title");
    if (candoTitle) candoTitle.textContent = `${checked.length}/${list.length} 已完成`;
    try {
      const response = await api.updateProgress(this.goal.id, this.nodeId, {
        cando_checked: checked,
        custom_cando: this.progress.custom_cando || [],
      });
      this.progress = response.progress;
      this._updateStatusPills();
      if (typeof this.opts.onProgress === "function") this.opts.onProgress(this.nodeId, response.progress, response.stats);
      const status = panel.querySelector("#wb-cando-status");
      if (status) status.textContent = "已保存";
      const allChecked = list.length > 0 && list.every(item => item.checked);
      let banner = panel.querySelector(".study-cando-done");
      if (allChecked && !banner && this.progress.status !== "mastered") {
        const listNode = panel.querySelector("#wb-cando-list");
        if (listNode) {
          banner = document.createElement("div");
          banner.className = "study-cando-done";
          banner.innerHTML = '🎉 验收全通过！<button class="btn sm" id="wb-mark-mastered-inline" style="margin-left:6px">标为「已会」并继续 →</button>';
          listNode.after(banner);
          banner.querySelector("#wb-mark-mastered-inline")?.addEventListener("click", async () => {
            await this._setStatus("mastered");
            const next = (this.goal.stats || {}).recommended_next_node_id;
            if (next && next !== this.nodeId) this._navigate(next);
          });
        }
      } else if (!allChecked && banner) {
        banner.remove();
      }
    } catch (error) {
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }

  async _addCando(panel) {
    const input = panel.querySelector("#wb-cando-input");
    const value = input ? input.value.trim() : "";
    if (!value) return;
    const custom = [...(this.progress.custom_cando || [])];
    if (!custom.includes(value)) custom.push(value);
    try {
      const response = await api.updateProgress(this.goal.id, this.nodeId, {
        custom_cando: custom,
        cando_checked: this.progress.cando_checked || [],
      });
      this.progress = response.progress;
      this.node.cando = this.node.cando || [];
      this.candoAddOpen = false;
      if (typeof this.opts.onProgress === "function") this.opts.onProgress(this.nodeId, response.progress, response.stats);
      this._renderStudy();
    } catch (error) {
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }

  async _generateGuide() {
    if (!this.goal || !this.nodeId || this.guideStreaming) return;
    this.guideStreaming = true;
    this.guideRaw = "";
    this._renderStudy();
    const guideNode = () => this.container.querySelector("#wb-guide");
    try {
      const done = await api.streamStudyGuide(this.goal.id, this.nodeId, {
        regenerate: !!(this.progress.study_guide_md),
      }, {
        onCached: () => {
          const hint = this.container.querySelector("#wb-guide-hint");
          if (hint) hint.textContent = "已读取缓存";
        },
        onDelta: text => {
          this.guideRaw += text;
          const target = guideNode();
          if (target) {
            target.innerHTML = renderMarkdown(this.guideRaw);
          } else {
            const panel = this.container.querySelector("#wb-study");
            if (panel) {
              const card = panel.querySelector(".study-card");
              if (card) {
                const div = document.createElement("div");
                div.className = "guide markdown";
                div.id = "wb-guide";
                card.appendChild(div);
              }
            }
          }
        },
        onError: error => {
          if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
        },
      });
      if (done && done.guide) {
        this.progress.study_guide_md = done.guide;
        this.guideRaw = done.guide;
      }
      if (typeof this.opts.notify === "function") this.opts.notify("学习指南已生成并缓存", "success");
    } catch (error) {
      if (error.name === "AbortError") return;
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    } finally {
      this.guideStreaming = false;
      this._renderStudy();
    }
  }

  // ======================================================================
  // Note
  // ======================================================================
  _renderNote() {
    const panel = this.container.querySelector("#wb-note");
    if (!panel || !this.node) return;
    const content = this.note.content_md || "";
    const tags = (this.note.tags || []).join(", ");
    const tagCount = (this.note.tags || []).length;
    panel.innerHTML = `
      <div class="note-toolbar">
        <div class="seg small">
          <button class="note-mode ${this.notePreview ? "" : "active"}" data-mode="edit">编辑</button>
          <button class="note-mode ${this.notePreview ? "active" : ""}" data-mode="preview">预览</button>
        </div>
        <div class="note-tools">
          <button class="btn sm note-tag-toggle" id="wb-note-tags-toggle"># 标签${tagCount ? ` (${tagCount})` : ""}</button>
          <span class="autosave" id="wb-note-status">${this.noteSaving ? "保存中…" : (this.noteSavedAt ? `已保存 ${this.noteSavedAt}` : "自动保存")}</span>
        </div>
      </div>
      <div class="note-tags ${this.noteTagsOpen ? "" : "hidden"}" id="wb-note-tags-row">
        <label>标签</label>
        <input id="wb-note-tags" value="${escapeHtml(tags)}" placeholder="逗号分隔，如：RAG, 评估, 待复盘">
      </div>
      ${this.notePreview
        ? `<div class="note-preview markdown" id="wb-note-preview">${content ? renderMarkdown(content) : '<div class="empty">暂无笔记内容</div>'}</div>`
        : `<textarea class="note-editor" id="wb-note-editor" placeholder="随手记下你的理解、关键代码或踩坑心得…">${escapeHtml(content)}</textarea>`}
      <div class="note-hint">自动保存 · 对话里的好回答可一键「存为笔记」。</div>
    `;
    panel.querySelectorAll("[data-mode]").forEach(button => {
      button.addEventListener("click", () => {
        this.notePreview = button.dataset.mode === "preview";
        this._renderNote();
      });
    });
    panel.querySelector("#wb-note-tags-toggle")?.addEventListener("click", () => {
      this.noteTagsOpen = !this.noteTagsOpen;
      panel.querySelector("#wb-note-tags-row")?.classList.toggle("hidden", !this.noteTagsOpen);
      if (this.noteTagsOpen) panel.querySelector("#wb-note-tags")?.focus();
    });
    const editor = panel.querySelector("#wb-note-editor");
    editor?.addEventListener("input", () => {
      this.note.content_md = editor.value;
      this._scheduleNoteSave();
    });
    editor?.addEventListener("keydown", event => {
      if ((event.ctrlKey || event.metaKey) && event.key.toLowerCase() === "s") {
        event.preventDefault();
        this._saveNoteNow();
      }
    });
    editor?.addEventListener("blur", () => this._saveNoteNow());
    panel.querySelector("#wb-note-tags")?.addEventListener("input", event => {
      this.note.tags = event.target.value.split(/[,，]/).map(item => item.trim()).filter(Boolean);
      const toggle = panel.querySelector("#wb-note-tags-toggle");
      if (toggle) toggle.textContent = `# 标签${this.note.tags.length ? ` (${this.note.tags.length})` : ""}`;
      this._scheduleNoteSave();
    });
  }

  _scheduleNoteSave() {
    if (this.noteSaveTimer) clearTimeout(this.noteSaveTimer);
    const snapshot = {
      goalId: this.goal.id,
      nodeId: this.nodeId,
      content_md: this.note.content_md || "",
      tags: [...(this.note.tags || [])],
    };
    this.pendingNoteSnapshot = snapshot;
    this._setNoteStatus("未保存…");
    this.noteSaveTimer = setTimeout(() => {
      this.noteSaveTimer = null;
      if (this.pendingNoteSnapshot === snapshot) this.pendingNoteSnapshot = null;
      this._commitNote(snapshot);
    }, 700);
  }

  _setNoteStatus(text) {
    const status = this.container.querySelector("#wb-note-status");
    if (status) status.textContent = text;
  }

  async _saveNoteNow() {
    if (!this.goal || !this.nodeId) return;
    if (this.noteSaveTimer) {
      clearTimeout(this.noteSaveTimer);
      this.noteSaveTimer = null;
    }
    this.pendingNoteSnapshot = null;
    await this._commitNote({
      goalId: this.goal.id,
      nodeId: this.nodeId,
      content_md: this.note.content_md || "",
      tags: [...(this.note.tags || [])],
    });
  }

  async _commitNote(snapshot) {
    if (!snapshot || !snapshot.goalId || !snapshot.nodeId) return;
    this.noteSaving = true;
    if (snapshot.nodeId === this.nodeId) this._setNoteStatus("保存中…");
    try {
      const response = await api.saveNote(snapshot.goalId, snapshot.nodeId, {
        content_md: snapshot.content_md,
        tags: snapshot.tags,
      });
      if (snapshot.nodeId === this.nodeId) {
        this.note = response.note;
        this.noteSavedAt = new Date().toLocaleTimeString("zh-CN", { hour12: false });
        this._setNoteStatus(`已保存 ${this.noteSavedAt}`);
      }
      this.noteSaving = false;
      if (typeof this.opts.onFlags === "function") {
        this.opts.onFlags(snapshot.nodeId, { _has_note: !!response.note.content_md });
      }
    } catch (error) {
      this.noteSaving = false;
      if (snapshot.nodeId === this.nodeId) this._setNoteStatus("保存失败");
      if (typeof this.opts.notify === "function") this.opts.notify(error.message, "error");
    }
  }
}
