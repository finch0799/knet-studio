/**
 * graph_canvas.js —— knet 树网画布引擎（由 tools/viewer_template.html 迁移并模块化升级）
 *
 * 保留：力导向全景图、可折叠回溯树、合并共用 DAG 树、缩放/拖拽/固定、
 *       Hover Spotlight、两点寻路、路径光珠。
 * 新增：setGraphData 动态热重载、目标子网/全库切换、掌握度视觉、✨📝💬 角标、
 *       目标根 L0 进度百分比、当前目标路径高亮。
 */

const DOMAIN_COLOR = {
  design: "#f472b6", product: "#f59e0b", frontend: "#38bdf8", security: "#ef4444",
  craft: "#fb923c", ops: "#94a3b8", arch: "#eab308", backend: "#22c55e",
  data: "#14b8a6", "ai-app": "#a78bfa", "ai-core": "#818cf8", "ai-agent": "#06b6d4",
  cs: "#60a5fa", math: "#e879f9",
};
// 亮色主题专用：上面的霓虹色在 #f6f8fc 背景上对比度只有 1.8–2.8:1（远低于 WCAG AA 的 4.5:1），
// 会让域标签、节点和域云几乎看不见。这里换成同色相但压暗到 ≥4.5:1 的版本。
const DOMAIN_COLOR_LIGHT = {
  design: "#b05284", product: "#9f6607", frontend: "#247aa1", security: "#d03b3b",
  craft: "#a76128", ops: "#697382", arch: "#8f6d05", backend: "#17833f",
  data: "#0e8074", "ai-app": "#7a65b7", "ai-core": "#636bbe", "ai-agent": "#047d92",
  cs: "#4474b1", math: "#a154ad",
};
const LAYER_COLOR = { 0: "#fbbf24", 1: "#f59e0b", 2: "#38bdf8", 3: "#a78bfa", 4: "#34d399" };
const LAYER_COLOR_LIGHT = { 0: "#9a6d05", 1: "#9f6607", 2: "#247aa1", 3: "#7a65b7", 4: "#17833f" };
const LAYER_NAME = { 0: "目标起点", 1: "做什么", 2: "具体做法", 3: "为什么", 4: "基础原理" };
const REL_ZH = {
  implements: "实现", alternative: "替代", "part-of": "属于", uses: "使用",
  contrast: "对比", diagnoses: "诊断", evolves: "演进", bridges: "桥接",
};
const STATUS_META = {
  unstarted: { label: "未开始", color: "#748aa2" },
  learning: { label: "学习中", color: "#38bdf8" },
  mastered: { label: "已掌握", color: "#34d399" },
  skipped: { label: "已跳过", color: "#94a3b8" },
};
const CLUSTER_CENTERS = {
  design: { x: -640, y: -360 }, product: { x: -420, y: -380 },
  frontend: { x: -490, y: -110 }, security: { x: -240, y: 20 },
  craft: { x: -240, y: -260 }, ops: { x: 30, y: -310 },
  arch: { x: 250, y: -230 }, backend: { x: 30, y: -50 },
  data: { x: 260, y: 60 }, "ai-app": { x: 490, y: -120 },
  "ai-core": { x: 520, y: 210 }, "ai-agent": { x: 700, y: 20 },
  math: { x: 320, y: 410 }, cs: { x: -130, y: 340 },
};
const ANCHOR_CENTERS = {
  A1: { x: -410, y: -560 }, A2: { x: 560, y: -420 }, A3: { x: 190, y: -480 }, A4: { x: 740, y: -330 },
};

function esc(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;").replace(/</g, "&lt;")
    .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

function statusOf(node) {
  return (node && node._progress && node._progress.status) || "unstarted";
}

export class GraphCanvas {
  constructor(canvas, options = {}) {
    this.cv = canvas;
    this.ctx = canvas.getContext("2d");
    this.opts = options;
    this.graph = { nodes: [], prereq: [], rel: [], anchors: [], stats: {}, goal: null };
    this.nodes = [];
    this.byId = {};
    this.anchors = [];
    this.prereqOf = {};
    this.depOf = {};
    this.relOf = {};
    this.domainNames = {};
    this.rootSet = new Set();
    this.gNodes = [];
    this.gById = {};
    this.gEdges = [];
    this._domainGroups = {};
    this._gAdj = {};
    this._searchIndex = [];
    this._hasVisibleLearning = false;
    this._seed = 20261212;
    this.simAlpha = 0;
    this.view = { x: 0, y: 0, k: 0.65 };
    this.animView = null;
    this.flowT = 0;
    this.rafId = null;
    this.lastFrameTime = 0;
    this.dirty = false;
    this.pan = null;
    this.dragNode = null;
    this.moved = false;
    this.lastTipId = null;
    this.exampleAnchor = null;
    this.W = 0;
    this.H = 0;
    this.DPR = 1;

    this.state = {
      mode: "graph",
      scope: "goal",
      light: false,
      colorBy: "domain",
      domains: new Set(),
      showHard: true,
      showSoft: true,
      showRel: false,
      showAnchors: true,
      sel: null,
      hover: null,
      hoverEdge: null,
      hoverFade: 0,
      hoverTarget: 0,
      lastHoverKey: null,
      lastHoverEdge: null,
      hoverLeaveTimer: null,
      traceKind: null,
      traceDir: "back",
      traceDepth: 2,
      hardOnly: false,
      pathPickFrom: null,
      pathResult: null,
      hiNodes: null,
      hiDist: new Map(),
      hiCore: new Set(),
      chainOrder: [],
      treeRoot: null,
      treeHistory: [],
      treeDir: "back",
      treeStyle: "tree",
      treeCollapsed: new Set(),
      treePulseId: null,
      treePulseUntil: 0,
    };
    this.treeLayout = {
      items: [], byKey: {}, primaryById: {}, edges: [],
      bounds: { x0: -200, y0: -200, x1: 800, y1: 400 },
      uniqueCount: 0, maxDepth: 0,
    };
    this._bindEvents();
    this.resize();
  }

  // ======================================================================
  // Data
  // ======================================================================
  setGraphData(graph, opts = {}) {
    const previous = this.gById;
    const previousAnchors = {};
    for (const id in previous) {
      if (previous[id].isAnchor) previousAnchors[id] = previous[id];
      else previousAnchors[id] = previous[id];
    }
    this.graph = graph || { nodes: [], prereq: [], rel: [], anchors: [], stats: {}, goal: null };
    this.nodes = Array.isArray(this.graph.nodes) ? this.graph.nodes : [];
    this.byId = {};
    this.domainNames = {};
    this.rootSet = new Set((this.graph.stats && this.graph.stats.roots) || []);
    for (const node of this.nodes) {
      this.byId[node.id] = node;
      if (node.domain_name) this.domainNames[node.domain] = node.domain_name;
    }
    const allDomains = new Set(this.nodes.map(n => n.domain).filter(Boolean));
    if (!this.state.domains || this.state.domains.size === 0) {
      this.state.domains = new Set(allDomains);
    } else {
      const kept = new Set([...this.state.domains].filter(d => allDomains.has(d)));
      this.state.domains = kept.size ? kept : new Set(allDomains);
    }
    this.anchors = Array.isArray(this.graph.anchors) ? this.graph.anchors.slice() : [];
    this.anchors.sort((a, b) => (a.id === (this.graph.goal && this.graph.goal.id) ? -1 : 0) - (b.id === (this.graph.goal && this.graph.goal.id) ? -1 : 0));

    this.prereqOf = {};
    this.depOf = {};
    this.relOf = {};
    for (const node of this.nodes) {
      this.prereqOf[node.id] = [];
      this.depOf[node.id] = [];
      this.relOf[node.id] = [];
    }
    for (const edge of this.graph.prereq || []) {
      if (this.prereqOf[edge.topicId] && this.depOf[edge.prerequisiteId]) {
        this.prereqOf[edge.topicId].push(edge);
        this.depOf[edge.prerequisiteId].push(edge);
      }
    }
    for (const edge of this.graph.rel || []) {
      if (this.relOf[edge.from] && this.relOf[edge.to]) {
        this.relOf[edge.from].push(edge);
        if (edge.to !== edge.from) this.relOf[edge.to].push(edge);
      }
    }

    this._seed = 20261212;
    this.gNodes = [];
    this.gById = {};
    this.gEdges = [];
    this._domainGroups = {};
    this._gAdj = {};
    this._searchIndex = [];

    const goalAnchorId = this.graph.goal ? this.graph.goal.id : null;
    this.anchors.forEach((anchor, index) => {
      const isGoal = anchor.id === goalAnchorId;
      const fallback = isGoal
        ? { x: 0, y: -760 }
        : { x: -700 + index * 320, y: -500 };
      const center = isGoal ? { x: 0, y: -760 } : (ANCHOR_CENTERS[anchor.id] || fallback);
      const id = "ANCHOR:" + anchor.id;
      const old = previousAnchors[id];
      const gn = {
        id, isAnchor: true, anchor, name: `${anchor.id} ${anchor.name}`,
        shortName: `${anchor.id} · ${String(anchor.name || "").split("（")[0]}`,
        domain: "__anchor__", layer: 0,
        x: old ? old.x : center.x, y: old ? old.y : center.y,
        vx: 0, vy: 0, fx: null, fy: null, r: isGoal ? 24 : 22,
        _center: center,
      };
      this.gNodes.push(gn);
      this.gById[id] = gn;
    });

    for (const node of this.nodes) {
      const center = CLUSTER_CENTERS[node.domain] || { x: 0, y: 0 };
      const old = previous[node.id];
      const radius = node.layer === 1 ? 14.5 : Math.min(16, Math.max(7.2,
        6.2 + Math.sqrt((Number(node.deg_in) || 0) * 1.4 + (Number(node.rel_deg) || 0) * 0.5) * 1.65));
      const angle = this._rand() * Math.PI * 2;
      const spread = 30 + this._rand() * 150;
      const gn = {
        id: node.id, isAnchor: false, node, name: node.name,
        domain: node.domain, layer: node.layer,
        x: old ? old.x : center.x + Math.cos(angle) * spread,
        y: old ? old.y : center.y + Math.sin(angle) * spread,
        vx: 0, vy: 0, fx: null, fy: null, r: radius,
      };
      this.gNodes.push(gn);
      this.gById[node.id] = gn;
    }

    for (const edge of this.graph.prereq || []) {
      if (this.gById[edge.prerequisiteId] && this.gById[edge.topicId]) {
        this.gEdges.push({
          source: this.gById[edge.prerequisiteId],
          target: this.gById[edge.topicId],
          kind: edge.strength === "soft" ? "soft" : "hard",
          label: edge.strength === "soft" ? "建议先学" : "必须先学",
          _agent: edge._origin === "agent",
        });
      }
    }
    for (const edge of this.graph.rel || []) {
      if (this.gById[edge.from] && this.gById[edge.to]) {
        this.gEdges.push({
          source: this.gById[edge.from], target: this.gById[edge.to],
          kind: "rel", label: REL_ZH[edge.type] || edge.type, _agent: edge._origin === "agent",
        });
      }
    }
    this.anchors.forEach(anchor => {
      const anchorNode = this.gById["ANCHOR:" + anchor.id];
      if (!anchorNode) return;
      const direct = new Set();
      for (const step of anchor.steps || []) {
        for (const nodeId of step.nodes || []) direct.add(nodeId);
      }
      const isGoal = anchor.id === goalAnchorId;
      const l1s = [...direct].filter(id => this.byId[id] && this.byId[id].layer === 1);
      const targets = isGoal ? [...direct].slice(0, 10) : (l1s.length ? l1s : [...direct].slice(0, 6));
      for (const nodeId of targets) {
        if (this.gById[nodeId]) {
          this.gEdges.push({
            source: this.gById[nodeId], target: anchorNode,
            kind: "anchor", label: isGoal ? "目标阶段" : "交付目标", _agent: false,
          });
        }
      }
    });

    this.nodes.forEach(node => {
      const name = String(node.name || "").toLowerCase();
      const id = String(node.id || "").toLowerCase();
      const aliases = (node.aliases || []).map(a => String(a || "").toLowerCase()).filter(Boolean);
      const domainName = String(node.domain_name || node.domain || "").toLowerCase();
      const summary = String(node.summary || "").toLowerCase();
      this._searchIndex.push({
        node,
        id,
        name,
        aliases,
        domainName,
        summary,
        haystack: `${id} ${name} ${aliases.join(" ")} ${domainName} ${summary}`,
      });
    });

    for (const gn of this.gNodes) {
      this._gAdj[gn.id] = [];
      if (!gn.isAnchor && gn.domain) {
        (this._domainGroups[gn.domain] = this._domainGroups[gn.domain] || []).push(gn);
      }
    }
    for (const edge of this.gEdges) {
      this._gAdj[edge.source.id]?.push(edge);
      if (edge.target.id !== edge.source.id) this._gAdj[edge.target.id]?.push(edge);
    }
    this._recomputeLearningCache();

    if (opts.settle !== false) {
      const ticks = opts.initial === false ? 26 : 200;
      let alpha = opts.initial === false ? 0.35 : 1.0;
      for (let i = 0; i < ticks; i++) {
        this.stepForce(alpha);
        alpha *= opts.initial === false ? 0.94 : 0.982;
      }
      for (const gn of this.gNodes) { gn.vx = 0; gn.vy = 0; }
    }

    if (this.state.mode === "tree") {
      const root = this.state.treeRoot;
      if (!root || (!this.gById[root] && !this.byId[root])) {
        this.state.treeRoot = this._defaultTreeRoot();
      }
      this.buildTreeLayout();
    }
    this.state.sel = this.state.sel && this.byId[this.state.sel] ? this.state.sel : null;
    if (opts.fit !== false) this.fitCurrent(false);
    if (opts.focusId && this.gById[opts.focusId]) {
      this.focusNode(opts.focusId, { select: false, animate: true });
    }
    this.requestDraw();
    this.emitChange();
  }

  _rand() {
    this._seed = (this._seed * 1664525 + 1013904223) >>> 0;
    return this._seed / 4294967296;
  }

  _defaultTreeRoot() {
    const goalId = this.graph.goal && this.graph.goal.id;
    if (goalId && this.gById["ANCHOR:" + goalId]) return "ANCHOR:" + goalId;
    if (this.state.sel && this.byId[this.state.sel]) return this.state.sel;
    const scene = this.nodes.find(n => n.layer === 1);
    return scene ? scene.id : (this.nodes[0] && this.nodes[0].id) || null;
  }

  // ======================================================================
  // Force simulation
  // ======================================================================
  stepForce(alpha) {
    const nodes = this.gNodes;
    const N = nodes.length;
    for (let i = 0; i < N; i++) {
      const a = nodes[i];
      for (let j = i + 1; j < N; j++) {
        const b = nodes[j];
        let dx = b.x - a.x;
        let dy = b.y - a.y;
        let d2 = dx * dx + dy * dy;
        if (d2 < 0.01) { dx = 0.5; dy = 0.5; d2 = 0.5; }
        const d = Math.sqrt(d2);
        const sameDom = a.domain === b.domain;
        if (d < 290) {
          const rep = (sameDom ? 760 : 1250) / (d2 + 120);
          const fx = (dx / d) * rep * alpha;
          const fy = (dy / d) * rep * alpha;
          a.vx -= fx; a.vy -= fy;
          b.vx += fx; b.vy += fy;
        }
        const minD = a.r + b.r + (sameDom ? 30 : 38);
        if (d < minD) {
          const push = (minD - d) * 0.28;
          const px = (dx / d) * push;
          const py = (dy / d) * push;
          if (a.fx === null) { a.x -= px; a.y -= py; }
          if (b.fx === null) { b.x += px; b.y += py; }
        }
      }
    }
    for (const edge of this.gEdges) {
      if (edge.kind === "rel") continue;
      const a = edge.source;
      const b = edge.target;
      const dx = b.x - a.x;
      const dy = b.y - a.y;
      const d = Math.sqrt(dx * dx + dy * dy) || 1;
      const targetLen = edge.kind === "anchor" ? 130 : (a.domain === b.domain ? 64 : 145);
      const strength = edge.kind === "hard" ? 0.036 : (edge.kind === "anchor" ? 0.04 : 0.016);
      const f = (d - targetLen) * strength * alpha;
      const fx = (dx / d) * f;
      const fy = (dy / d) * f;
      a.vx += fx; a.vy += fy;
      b.vx -= fx; b.vy -= fy;
    }
    for (const node of nodes) {
      if (node.fx !== null) {
        node.x = node.fx; node.y = node.fy; node.vx = 0; node.vy = 0;
        continue;
      }
      const center = node.isAnchor
        ? node._center
        : (CLUSTER_CENTERS[node.domain] || { x: 0, y: 0 });
      const gravity = node.isAnchor ? 0.08 : 0.042;
      node.vx += (center.x - node.x) * gravity * alpha;
      node.vy += (center.y - node.y) * gravity * alpha;
      node.vx *= 0.78; node.vy *= 0.78;
      node.x += node.vx; node.y += node.vy;
    }
  }

  // ======================================================================
  // Camera / animation
  // ======================================================================
  resize() {
    const parent = this.cv.parentElement;
    const rect = parent.getBoundingClientRect();
    this.DPR = Math.min(2, window.devicePixelRatio || 1);
    this.W = Math.max(1, rect.width);
    this.H = Math.max(1, rect.height);
    this.cv.width = Math.floor(this.W * this.DPR);
    this.cv.height = Math.floor(this.H * this.DPR);
    this.ctx.setTransform(this.DPR, 0, 0, this.DPR, 0, 0);
    this.requestDraw();
  }

  sx(x) { return x * this.view.k + this.view.x; }
  sy(y) { return y * this.view.k + this.view.y; }
  wx(x) { return (x - this.view.x) / this.view.k; }
  wy(y) { return (y - this.view.y) / this.view.k; }

  animateTo(target, duration = 260) {
    this.animView = { t0: performance.now(), dur: duration, from: { ...this.view }, to: target };
    this.ensureLoop();
  }

  fitBounds(bounds, padX = 56, padY = 56, animate = true) {
    const bw = Math.max(120, bounds.x1 - bounds.x0);
    const bh = Math.max(120, bounds.y1 - bounds.y0);
    const maxK = this.state.mode === "tree" ? 1.3 : 1.15;
    const k = Math.max(0.16, Math.min((this.W - padX * 2) / bw, (this.H - padY * 2) / bh, maxK));
    const target = { k, x: this.W / 2 - (bounds.x0 + bw / 2) * k, y: this.H / 2 - (bounds.y0 + bh / 2) * k };
    if (animate) this.animateTo(target, 280);
    else { this.view = target; this.draw(); }
  }

  fitCurrent(animate = true) {
    if (this.state.mode === "tree") this.fitBounds(this.treeLayout.bounds, 56, 60, animate);
    else this.fitBounds(this.getGraphBounds(), 48, 52, animate);
  }

  fit() { this.fitCurrent(true); }

  focusWorld(x, y, minK = 1.05, animate = true) {
    const k = Math.max(this.view.k, minK);
    const target = { k, x: this.W / 2 - x * k, y: this.H / 2 - y * k };
    if (animate) this.animateTo(target, 280);
    else { this.view = target; this.draw(); }
  }

  _isCanvasHidden() {
    return (typeof document !== "undefined" && document.hidden)
      || this.W <= 1 || this.H <= 1
      || (this.cv && this.cv.offsetParent === null);
  }

  _recomputeLearningCache() {
    this._hasVisibleLearning = false;
    for (const gn of this.gNodes) {
      if (!gn.isAnchor && statusOf(gn.node) === "learning" && this.nodeVisible(gn)) {
        this._hasVisibleLearning = true;
        return;
      }
    }
  }

  requestDraw() {
    this.dirty = true;
    if (!this._isCanvasHidden()) this.ensureLoop();
  }

  ensureLoop() {
    if (this.rafId || this._isCanvasHidden()) return;
    this.lastFrameTime = performance.now();
    this.rafId = requestAnimationFrame(now => this.tick(now));
  }

  tick(now) {
    this.rafId = null;
    if (this._isCanvasHidden()) {
      this.dirty = true;
      return;
    }
    const dt = Math.min(50, Math.max(1, now - this.lastFrameTime));
    this.lastFrameTime = now;
    let more = false;
    if (this.animView) {
      const t = Math.min(1, (now - this.animView.t0) / this.animView.dur);
      const eased = 1 - Math.pow(1 - t, 3);
      this.view.x = this.animView.from.x + (this.animView.to.x - this.animView.from.x) * eased;
      this.view.y = this.animView.from.y + (this.animView.to.y - this.animView.from.y) * eased;
      this.view.k = this.animView.from.k + (this.animView.to.k - this.animView.from.k) * eased;
      if (t >= 1) this.animView = null;
      else more = true;
    }
    if (this.simAlpha > 0.008 && this.state.mode === "graph") {
      this.stepForce(this.simAlpha);
      this.simAlpha *= 0.93;
      more = true;
    }
    const diff = this.state.hoverTarget - this.state.hoverFade;
    if (Math.abs(diff) > 0.005) {
      this.state.hoverFade += diff * (1 - Math.exp(-dt / 65));
      more = true;
    } else {
      this.state.hoverFade = this.state.hoverTarget;
      if (this.state.hoverFade === 0) {
        this.state.lastHoverKey = null;
        this.state.lastHoverEdge = null;
      }
    }
    const wantFlow = this.state.mode === "tree"
      ? (this.state.hoverFade > 0.01 || !!this.state.hoverEdge || now < this.state.treePulseUntil)
      : (!!this.activeHighlight() || !!this.state.hoverEdge || this._hasVisibleLearning);
    if (wantFlow) {
      this.flowT = (now * 0.00036) % 1;
      more = true;
    }
    this.dirty = false;
    this.draw();
    if (more || this.dirty) this.rafId = requestAnimationFrame(next => this.tick(next));
  }

  // ======================================================================
  // Trace / selection
  // ======================================================================
  recomputeGraphTrace() {
    this.state.hiNodes = null;
    this.state.hiDist = new Map();
    this.state.hiCore = new Set();
    this.state.chainOrder = [];
    if (this.state.traceKind === "backtrack" && this.state.sel) {
      if (this.state.sel.startsWith("ANCHOR:")) {
        const anchor = this.anchors.find(a => a.id === this.state.sel.slice(7));
        if (anchor) {
          const direct = new Set();
          for (const step of anchor.steps || []) {
            for (const id of step.nodes || []) direct.add(id);
          }
          const depth = Math.max(0, this.state.traceDepth - 1);
          const distanceMap = this.backtrackMap(direct, depth, this.state.hardOnly, "back");
          this.state.hiNodes = new Set([this.state.sel, ...distanceMap.keys()]);
          this.state.hiDist.set(this.state.sel, 0);
          distanceMap.forEach((d, id) => this.state.hiDist.set(id, d + 1));
          this.state.hiCore.add(this.state.sel);
          for (const id of direct) if (this.byId[id]) this.state.hiCore.add(id);
        }
      } else if (this.byId[this.state.sel]) {
        const id = this.state.sel;
        this.state.hiCore.add(id);
        const highlighted = new Set([id]);
        this.state.hiDist.set(id, 0);
        if (this.state.traceDir === "back" || this.state.traceDir === "both") {
          this.backtrackMap([id], this.state.traceDepth, this.state.hardOnly, "back").forEach((d, key) => {
            highlighted.add(key);
            if (!this.state.hiDist.has(key) || d < this.state.hiDist.get(key)) this.state.hiDist.set(key, d);
          });
        }
        if (this.state.traceDir === "fwd" || this.state.traceDir === "both") {
          this.backtrackMap([id], this.state.traceDepth, this.state.hardOnly, "fwd").forEach((d, key) => {
            highlighted.add(key);
            if (!this.state.hiDist.has(key)) this.state.hiDist.set(key, -d);
          });
        }
        this.state.hiNodes = highlighted;
        this.state.chainOrder = this.longestChainTo(id);
      }
    } else if (this.state.traceKind === "path" && this.state.pathResult) {
      this.state.hiNodes = new Set(this.state.pathResult.nodes);
      this.state.pathResult.mainPath.forEach((id, index) => {
        this.state.hiCore.add(id);
        this.state.hiDist.set(id, index);
      });
      this.state.chainOrder = this.state.pathResult.mainPath;
    }
    this.emitChange();
    this.ensureLoop();
  }

  backtrackMap(seeds, maxDepth = 99, hardOnly = false, direction = "back") {
    const dist = new Map();
    const queue = [];
    for (const seed of seeds) { dist.set(seed, 0); queue.push(seed); }
    while (queue.length) {
      const current = queue.shift();
      const d = dist.get(current);
      if (d >= maxDepth) continue;
      const edges = direction === "back" ? (this.prereqOf[current] || []) : (this.depOf[current] || []);
      for (const edge of edges) {
        if (hardOnly && edge.strength !== "hard") continue;
        const next = direction === "back" ? edge.prerequisiteId : edge.topicId;
        if (!dist.has(next)) { dist.set(next, d + 1); queue.push(next); }
      }
    }
    return dist;
  }

  longestChainTo(id) {
    const memo = {};
    const parent = {};
    const dfs = (u) => {
      if (memo[u] !== undefined) return memo[u];
      let best = 1;
      let par = null;
      for (const edge of this.prereqOf[u] || []) {
        const cost = dfs(edge.prerequisiteId) + (edge.strength === "hard" ? 1.001 : 1);
        if (cost > best) { best = cost; par = edge.prerequisiteId; }
      }
      memo[u] = best;
      parent[u] = par;
      return best;
    };
    dfs(id);
    const out = [];
    let current = id;
    while (current) { out.push(current); current = parent[current]; }
    return out.reverse();
  }

  selectNode(id, opts = {}) {
    if (!id) { this.clearAll(); return; }
    if (id.startsWith("ANCHOR:")) {
      this.state.sel = id;
      this.state.traceKind = "backtrack";
      this.state.traceDepth = Math.min(this.state.traceDepth, 1);
      this.recomputeGraphTrace();
      if (opts.center && this.gById[id]) this.focusWorld(this.gById[id].x, this.gById[id].y, 0.9);
      this.emitChange();
      return;
    }
    if (!this.byId[id]) return;
    this.state.sel = id;
    this.state.traceKind = "backtrack";
    this.state.pathResult = null;
    if (opts.depth != null) this.state.traceDepth = opts.depth;
    this.recomputeGraphTrace();
    if (opts.center && this.gById[id]) this.focusWorld(this.gById[id].x, this.gById[id].y, 1.0);
    if (typeof this.opts.onSelect === "function") this.opts.onSelect(id, this.byId[id]);
    this.emitChange();
  }

  focusNode(id, opts = {}) {
    if (!id) return;
    if (this.state.mode === "tree") {
      this.openTree(id, { resetCollapse: false });
      return;
    }
    const gn = this.gById[id];
    if (gn) {
      if (opts.select !== false) this.selectNode(id, { center: false });
      this.focusWorld(gn.x, gn.y, opts.minK || 1.05, opts.animate !== false);
    }
  }

  clearAll() {
    this.resetHover();
    this.state.sel = null;
    this.state.traceKind = null;
    this.state.pathPickFrom = null;
    this.state.pathResult = null;
    this.state.hiNodes = null;
    this.state.hiDist.clear();
    this.state.hiCore.clear();
    this.state.chainOrder = [];
    this.emitChange();
    this.requestDraw();
  }

  resetHover() {
    if (this.state.hoverLeaveTimer) {
      clearTimeout(this.state.hoverLeaveTimer);
      this.state.hoverLeaveTimer = null;
    }
    this.state.hover = null;
    this.state.hoverEdge = null;
    this.state.lastHoverKey = null;
    this.state.lastHoverEdge = null;
    this.state.hoverFade = 0;
    this.state.hoverTarget = 0;
    this.hideTip();
  }

  // ======================================================================
  // Mode / scope
  // ======================================================================
  setMode(mode) {
    if (mode !== "graph" && mode !== "tree") return;
    this.resetHover();
    this.state.mode = mode;
    if (mode === "tree") {
      if (!this.state.treeRoot) this.state.treeRoot = this._defaultTreeRoot();
      if (this.state.treeRoot && this.byId[this.state.sel]) this.state.treeRoot = this.state.sel;
      this.openTree(this.state.treeRoot, { resetCollapse: false, keepHistory: false });
    } else {
      this.recomputeGraphTrace();
      this.fitCurrent(true);
    }
    this.emitChange();
  }

  setScope(scope) {
    this.state.scope = scope === "all" ? "all" : "goal";
    this._recomputeLearningCache();
    this.recomputeGraphTrace();
    this.fitCurrent(true);
    this.emitChange();
  }

  setTheme(light) {
    this.state.light = !!light;
    this.requestDraw();
  }

  setDomains(domains) {
    this.state.domains = new Set(domains);
    this._recomputeLearningCache();
    this.fitCurrent(true);
  }

  setColorBy(mode) {
    this.state.colorBy = mode === "layer" ? "layer" : "domain";
    this.requestDraw();
  }

  toggleEdge(kind) {
    if (kind === "hard") this.state.showHard = !this.state.showHard;
    if (kind === "soft") this.state.showSoft = !this.state.showSoft;
    if (kind === "rel") this.state.showRel = !this.state.showRel;
    if (kind === "anchor") this.state.showAnchors = !this.state.showAnchors;
    this.emitChange();
    this.requestDraw();
  }

  // ======================================================================
  // Visibility / colors
  // ======================================================================
  nodeVisible(gn) {
    if (gn.isAnchor) {
      if (!this.state.showAnchors) return false;
      if (this.state.scope === "goal") {
        const goalId = this.graph.goal && this.graph.goal.id;
        return gn.anchor.id === goalId;
      }
      return true;
    }
    if (!this.state.domains.has(gn.node.domain)) return false;
    if (this.state.scope === "goal") {
      return !!(gn.node._in_goal || gn.node._goal_context);
    }
    return true;
  }

  nodeColor(gn) {
    if (gn.isAnchor) return this.pal().gold;
    if (this.state.colorBy === "layer") {
      return (this.state.light ? LAYER_COLOR_LIGHT : LAYER_COLOR)[gn.layer]
        || (this.state.light ? "#247aa1" : "#38bdf8");
    }
    return (this.state.light ? DOMAIN_COLOR_LIGHT : DOMAIN_COLOR)[gn.domain]
      || (this.state.light ? "#4474b1" : "#60a5fa");
  }

  edgeEnabled(edge) {
    if (edge.kind === "hard") return this.state.showHard;
    if (edge.kind === "soft") return this.state.showSoft && !this.state.hardOnly;
    if (edge.kind === "rel") return this.state.showRel || (this.state.traceKind === "path" && this.state.pathResult);
    if (edge.kind === "anchor") return this.state.showAnchors;
    return true;
  }

  highlightDomain(domain, opts = {}) {
    if (!domain) return;
    const ids = new Set(this.nodes.filter(node => node.domain === domain).map(node => node.id));
    if (!ids.size) return;
    if (!this.state.domains.has(domain)) {
      this.state.domains.add(domain);
      this._recomputeLearningCache();
    }
    this.state.sel = null;
    this.state.traceKind = "domain";
    this.state.hiNodes = ids;
    this.state.hiCore = new Set();
    this.state.hiDist = new Map([...ids].map(id => [id, 0]));
    if (opts.fit) {
      let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
      for (const id of ids) {
        const gn = this.gById[id];
        if (!gn) continue;
        x0 = Math.min(x0, gn.x - gn.r - 48);
        x1 = Math.max(x1, gn.x + gn.r + 48);
        y0 = Math.min(y0, gn.y - gn.r - 48);
        y1 = Math.max(y1, gn.y + gn.r + 48);
      }
      if (x0 <= x1) this.fitBounds({ x0, y0, x1, y1 }, 64, 64, opts.animate !== false);
    }
    this.requestDraw();
    this.emitChange();
  }

  activeHighlight() {
    if (!this.state.hiNodes) return null;
    // 「融入全库」时保留完整网络可见，只通过目标路径金色描边与 Agent 边高亮；
    // 目标子网或两点寻路仍使用 Spotlight 聚焦。
    if (this.state.scope === "all" && !["path", "domain"].includes(this.state.traceKind)) return null;
    return this.state.hiNodes;
  }

  getGraphBounds() {
    let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    for (const gn of this.gNodes) {
      if (!this.nodeVisible(gn)) continue;
      x0 = Math.min(x0, gn.x - gn.r - 40);
      x1 = Math.max(x1, gn.x + gn.r + 40);
      y0 = Math.min(y0, gn.y - gn.r - 40);
      y1 = Math.max(y1, gn.y + gn.r + 40);
    }
    if (x0 > x1) return { x0: -600, y0: -400, x1: 600, y1: 400 };
    return { x0, y0, x1, y1 };
  }

  // ======================================================================
  // Tree layout
  // ======================================================================
  setExampleAnchor(anchor) {
    this.exampleAnchor = anchor || null;
  }

  getChildrenForTreeItem(item) {
    if (item.isAnchor) {
      const anchor = item.anchor;
      const steps = (anchor.steps || []).filter(step => (step.nodes || []).length || (step.items || []).length || step.label);
      if (steps.length) {
        return steps.map(step => {
          const ids = (step.nodes || []).filter(id => this.byId[id]);
          const exampleItems = Array.isArray(step.items) ? step.items : [];
          if (!ids.length && exampleItems.length) {
            return {
              id: `STEP:${anchor.id}:${step.code}`,
              isStep: true, anchorId: anchor.id, step,
              label: `${step.code} ${step.label}`,
              sub: `${exampleItems.length} 个示例知识点${step.goal ? " · " + step.goal : ""}`,
              domain: "__anchor__", layer: 0, strength: "anchor",
              stepComplete: false, stepProgress: 0,
            };
          }
          const done = ids.filter(id => ["mastered", "skipped"].includes(statusOf(this.byId[id]))).length;
          const total = ids.length;
          const complete = total > 0 && done === total;
          const pct = total ? Math.round(100 * done / total) : 0;
          return {
            id: `STEP:${anchor.id}:${step.code}`,
            isStep: true, anchorId: anchor.id, step,
            label: `${step.code} ${step.label}`,
            sub: `${done}/${total} 已掌握 · ${pct}%${complete ? " ✓" : ""}${step.goal ? " · " + step.goal : ""}`,
            domain: "__anchor__", layer: 0, strength: "anchor",
            stepComplete: complete, stepProgress: pct,
          };
        });
      }
      return this.nodes.filter(n => n._in_goal).slice(0, 20).map(n => ({
        id: n.id, label: n.name, sub: `${this.domainNames[n.domain] || n.domain}`,
        domain: n.domain, layer: n.layer, strength: "hard",
      }));
    }
    if (item.isStep) {
      const realNodes = (item.step.nodes || []).filter(id => this.byId[id]);
      if (realNodes.length) {
        return realNodes.map(id => {
          const node = this.byId[id];
          return {
            id, label: node.name,
            sub: `${this.domainNames[node.domain] || node.domain}`,
            domain: node.domain, layer: node.layer, strength: "hard",
          };
        });
      }
      if (Array.isArray(item.step.items) && item.step.items.length) {
        return item.step.items.map((ex, idx) => ({
          id: ex.id || `EXAMPLE_NODE:${item.step.code}:${idx}`,
          label: ex.name,
          sub: "示例知识点 · 点击用此示例开始",
          summary: ex.summary || "",
          domain: ex.domain || "frontend",
          layer: 2,
          strength: "hard",
          isExampleNode: true,
        }));
      }
      return [];
    }
    if (item.isExampleNode) return [];
    const edges = this.state.treeDir === "back"
      ? (this.prereqOf[item.id] || [])
      : (this.depOf[item.id] || []);
    return edges
      .filter(edge => !this.state.hardOnly || edge.strength === "hard")
      .slice()
      .sort((a, b) => {
        const aHard = a.strength === "hard" ? 0 : 1;
        const bHard = b.strength === "hard" ? 0 : 1;
        if (aHard !== bHard) return aHard - bHard;
        const aId = this.state.treeDir === "back" ? a.prerequisiteId : a.topicId;
        const bId = this.state.treeDir === "back" ? b.prerequisiteId : b.topicId;
        return (Number(this.byId[bId] && this.byId[bId].hub) || 0) - (Number(this.byId[aId] && this.byId[aId].hub) || 0);
      })
      .map(edge => {
        const childId = this.state.treeDir === "back" ? edge.prerequisiteId : edge.topicId;
        const node = this.byId[childId];
        return {
          id: childId, label: node.name,
          sub: `${this.domainNames[node.domain] || node.domain}`,
          domain: node.domain, layer: node.layer, strength: edge.strength,
        };
      });
  }

  buildTreeLayout() {
    const layout = this.treeLayout;
    layout.items = [];
    layout.byKey = {};
    layout.primaryById = {};
    layout.edges = [];
    layout.uniqueCount = 0;
    layout.maxDepth = 0;
    const root = this.state.treeRoot;
    if (!root) return;
    const isExampleRoot = root.startsWith("EXAMPLE:");
    const isAnchorRoot = root.startsWith("ANCHOR:") || isExampleRoot;
    const rootAnchor = isExampleRoot
      ? (this.exampleAnchor && (`EXAMPLE:${this.exampleAnchor.id}` === root) ? this.exampleAnchor : null)
      : (isAnchorRoot ? this.anchors.find(a => a.id === root.slice(7)) : null);
    const rootNode = !isAnchorRoot ? this.byId[root] : null;
    if (!rootAnchor && !rootNode) return;
    if (this.state.treeStyle === "dag" && !isAnchorRoot) {
      this.buildDedupDagTree(rootNode);
      return;
    }
    const rootItem = isAnchorRoot
      ? {
          key: "R", id: root, isAnchor: true, isExample: isExampleRoot, anchor: rootAnchor,
          label: isExampleRoot
            ? `示例 · ${String(rootAnchor.name || "零基础示例")}`
            : ((this.graph && this.graph.goal && this.graph.goal.id === rootAnchor.id)
                ? String(rootAnchor.name || "当前目标")
                : `${rootAnchor.id} · ${String(rootAnchor.name || "").split("（")[0]}`),
          sub: `${(rootAnchor.steps || []).length} 个学习阶段`,
          domain: "__anchor__", layer: 0, depth: 0,
        }
      : {
          key: "R", id: rootNode.id, isAnchor: false,
          label: rootNode.name,
          sub: `${this.domainNames[rootNode.domain] || rootNode.domain}`,
          domain: rootNode.domain, layer: rootNode.layer, depth: 0,
        };
    const claimed = new Set([rootItem.id]);
    const refCounts = {};
    const queue = [rootItem];
    const childrenMap = new Map();
    while (queue.length) {
      const current = queue.shift();
      const rawKids = this.getChildrenForTreeItem(current);
      current.childCount = rawKids.length;
      current.hasChildren = rawKids.length > 0;
      current.collapsed = this.state.treeCollapsed.has(current.key);
      if (current.collapsed || !rawKids.length) {
        childrenMap.set(current.key, []);
        continue;
      }
      const kidItems = [];
      rawKids.forEach((rawKid, index) => {
        const key = `${current.key}/${index}:${rawKid.id}`;
        const seen = !rawKid.isStep && claimed.has(rawKid.id);
        if (seen) {
          refCounts[rawKid.id] = (refCounts[rawKid.id] || 1) + 1;
          kidItems.push({
            key, id: rawKid.id, label: rawKid.label, sub: "已展开 · 点击跳转",
            domain: rawKid.domain, layer: rawKid.layer, depth: current.depth + 1,
            isRef: true, hasChildren: false, childCount: 0, collapsed: false,
            edgeStrength: rawKid.strength,
          });
        } else {
          if (!rawKid.isStep) claimed.add(rawKid.id);
          const child = {
            key, id: rawKid.id, isStep: !!rawKid.isStep, isExampleNode: !!rawKid.isExampleNode,
            summary: rawKid.summary || "", anchorId: rawKid.anchorId, step: rawKid.step,
            label: rawKid.label, sub: rawKid.sub, domain: rawKid.domain, layer: rawKid.layer,
            depth: current.depth + 1, isRef: false, edgeStrength: rawKid.strength,
            stepComplete: !!rawKid.stepComplete, stepProgress: rawKid.stepProgress || 0,
          };
          kidItems.push(child);
          queue.push(child);
        }
      });
      childrenMap.set(current.key, kidItems);
    }
    const CARD_W = 214, CARD_H = 56, REF_W = 166, REF_H = 34, COL_GAP = 66, ROW_GAP = 14;
    let nextY = 0;
    const place = (item) => {
      const kids = childrenMap.get(item.key) || [];
      const w = item.isRef ? REF_W : CARD_W;
      const h = item.isRef ? REF_H : CARD_H;
      item.w = w;
      item.h = h;
      item.x = item.depth * (CARD_W + COL_GAP);
      layout.maxDepth = Math.max(layout.maxDepth, item.depth);
      if (!kids.length) {
        item.y = nextY + h / 2;
        nextY += h + ROW_GAP;
      } else {
        kids.forEach(kid => place(kid));
        item.y = (kids[0].y + kids[kids.length - 1].y) / 2;
      }
      if (!item.isRef && !item.isStep) {
        item.refCount = refCounts[item.id] || 0;
        layout.primaryById[item.id] = item;
      }
      layout.items.push(item);
      layout.byKey[item.key] = item;
      kids.forEach(kid => layout.edges.push({
        fromKey: item.key, toKey: kid.key, strength: kid.edgeStrength, isRef: kid.isRef,
      }));
    };
    place(rootItem);
    layout.uniqueCount = claimed.size;
    this.computeTreeBounds();
  }

  buildDedupDagTree(rootNode) {
    const layout = this.treeLayout;
    const reach = this.backtrackMap([rootNode.id], 99, this.state.hardOnly, this.state.treeDir);
    const subIds = [...reach.keys()];
    const inSub = new Set(subIds);
    const kidsOf = {};
    const parsOf = {};
    subIds.forEach(id => { kidsOf[id] = []; parsOf[id] = []; });
    const edgesRaw = [];
    for (const u of subIds) {
      const edges = this.state.treeDir === "back" ? (this.prereqOf[u] || []) : (this.depOf[u] || []);
      for (const edge of edges) {
        if (this.state.hardOnly && edge.strength !== "hard") continue;
        const v = this.state.treeDir === "back" ? edge.prerequisiteId : edge.topicId;
        if (inSub.has(v)) {
          kidsOf[u].push(v);
          parsOf[v].push(u);
          edgesRaw.push({ from: u, to: v, strength: edge.strength });
        }
      }
    }
    const depthOf = {};
    const visiting = new Set();
    const calcDepth = (id) => {
      if (id === rootNode.id) return (depthOf[id] = 0);
      if (depthOf[id] !== undefined) return depthOf[id];
      if (visiting.has(id)) return reach.get(id) || 1;
      visiting.add(id);
      let depth = 1;
      for (const parent of parsOf[id]) depth = Math.max(depth, calcDepth(parent) + 1);
      visiting.delete(id);
      return (depthOf[id] = depth);
    };
    let maxDepth = 0;
    subIds.forEach(id => { maxDepth = Math.max(maxDepth, calcDepth(id)); });
    const cols = Array.from({ length: maxDepth + 1 }, () => []);
    subIds.forEach(id => cols[depthOf[id]].push(id));
    cols.forEach(col => col.sort((a, b) => {
      const na = this.byId[a], nb = this.byId[b];
      return String(na.domain).localeCompare(String(nb.domain))
        || (Number(nb.hub) || 0) - (Number(na.hub) || 0);
    }));
    const indexOf = {};
    const syncIndex = () => cols.forEach(col => col.forEach((id, index) => { indexOf[id] = index; }));
    syncIndex();
    for (let pass = 0; pass < 4; pass++) {
      for (let depth = 1; depth <= maxDepth; depth++) {
        cols[depth].sort((a, b) => {
          const avg = (id) => parsOf[id].length
            ? parsOf[id].reduce((sum, p) => sum + indexOf[p], 0) / parsOf[id].length
            : indexOf[id];
          return avg(a) - avg(b);
        });
        syncIndex();
      }
      for (let depth = maxDepth - 1; depth >= 1; depth--) {
        cols[depth].sort((a, b) => {
          const avg = (id) => kidsOf[id].length
            ? kidsOf[id].reduce((sum, c) => sum + indexOf[c], 0) / kidsOf[id].length
            : indexOf[id];
          return avg(a) - avg(b);
        });
        syncIndex();
      }
    }
    const CARD_W = 214, CARD_H = 56, COL_GAP = 68, ROW_GAP = 14;
    cols.forEach((col, depth) => {
      const x = depth * (CARD_W + COL_GAP);
      const total = col.length * CARD_H + (col.length - 1) * ROW_GAP;
      col.forEach((id, index) => {
        const node = this.byId[id];
        const item = {
          key: id, id, label: node.name,
          sub: `${this.domainNames[node.domain] || node.domain}`,
          domain: node.domain, layer: node.layer,
          x, y: -total / 2 + index * (CARD_H + ROW_GAP) + CARD_H / 2,
          w: CARD_W, h: CARD_H, depth, isRef: false,
          hasChildren: false, childCount: kidsOf[id].length,
          collapsed: false, refCount: parsOf[id].length > 1 ? parsOf[id].length : 0,
        };
        layout.items.push(item);
        layout.byKey[id] = item;
        layout.primaryById[id] = item;
      });
    });
    edgesRaw.forEach(edge => layout.edges.push({
      fromKey: edge.from, toKey: edge.to, strength: edge.strength, isRef: false,
    }));
    layout.uniqueCount = subIds.length;
    layout.maxDepth = maxDepth;
    this.computeTreeBounds();
  }

  computeTreeBounds() {
    const layout = this.treeLayout;
    let x0 = 1e9, y0 = 1e9, x1 = -1e9, y1 = -1e9;
    for (const item of layout.items) {
      x0 = Math.min(x0, item.x - item.w / 2);
      x1 = Math.max(x1, item.x + item.w / 2);
      y0 = Math.min(y0, item.y - item.h / 2);
      y1 = Math.max(y1, item.y + item.h / 2);
    }
    layout.bounds = x0 > x1
      ? { x0: -200, y0: -200, x1: 600, y1: 400 }
      : { x0: x0 - 48, x1: x1 + 64, y0: y0 - 60, y1: y1 + 48 };
  }

  openTree(id, opts = {}) {
    this.resetHover();
    if (!id) id = this.state.sel || this._defaultTreeRoot();
    if (!id) return;
    if (opts.keepHistory !== false && this.state.treeRoot && this.state.treeRoot !== id) {
      this.state.treeHistory.push(this.state.treeRoot);
    }
    this.state.mode = "tree";
    this.state.treeRoot = id;
    if (!id.startsWith("ANCHOR:") && !id.startsWith("EXAMPLE:") && this.byId[id]) this.state.sel = id;
    this.state.traceKind = "backtrack";
    this.state.traceDir = this.state.treeDir;
    if (opts.resetCollapse !== false) this.state.treeCollapsed.clear();
    const initDepth = opts.depth != null ? opts.depth : (id.startsWith("EXAMPLE:") ? 2 : (id.startsWith("ANCHOR:") ? 1 : 3));
    if (this.state.treeStyle === "tree") {
      this.buildTreeLayout();
      for (const item of this.treeLayout.items) {
        if (item.depth >= initDepth && item.hasChildren) this.state.treeCollapsed.add(item.key);
      }
      if (opts.smartInitial) {
        const stage = this.treeLayout.items.find(item => item.isStep && item.depth === 1
          && (item.step?.nodes || []).some(nid => this.byId[nid]
            && !["mastered", "skipped"].includes(statusOf(this.byId[nid]))));
        if (stage) this.state.treeCollapsed.delete(stage.key);
      }
    }
    this.buildTreeLayout();
    this.recomputeGraphTrace();
    this.fitCurrent(true);
    this.emitChange();
  }

  setTreeStyle(style) {
    this.state.treeStyle = style === "dag" ? "dag" : "tree";
    this.state.treeCollapsed.clear();
    this.buildTreeLayout();
    this.fitCurrent(true);
    this.emitChange();
  }

  setTreeDir(direction) {
    this.state.treeDir = direction === "fwd" ? "fwd" : "back";
    this.state.treeCollapsed.clear();
    this.buildTreeLayout();
    this.fitCurrent(true);
    this.emitChange();
  }

  setTreeExpandDepth(depth) {
    this.state.treeCollapsed.clear();
    if (depth < 90) {
      this.buildTreeLayout();
      for (const item of this.treeLayout.items) {
        if (item.depth >= depth && item.hasChildren) this.state.treeCollapsed.add(item.key);
      }
    }
    this.buildTreeLayout();
    this.fitCurrent(true);
    this.emitChange();
  }

  toggleHardOnly() {
    this.state.hardOnly = !this.state.hardOnly;
    this.state.treeCollapsed.clear();
    this.buildTreeLayout();
    this.recomputeGraphTrace();
    this.fitCurrent(true);
    this.emitChange();
  }

  treeBack() {
    const previous = this.state.treeHistory.pop();
    if (previous) this.openTree(previous, { keepHistory: false, resetCollapse: false });
  }

  // ======================================================================
  // Path finding
  // ======================================================================
  findPathBetween(a, b) {
    if (a === b) return { kind: "same", nodes: new Set([a]), mainPath: [a] };
    const ancestorsA = this.backtrackMap([a], 99, false, "back");
    const ancestorsB = this.backtrackMap([b], 99, false, "back");
    let low = null;
    let high = null;
    if (ancestorsB.has(a)) { low = a; high = b; }
    else if (ancestorsA.has(b)) { low = b; high = a; }
    if (low && high) {
      const up = this.backtrackMap([high], 99, false, "back");
      const down = this.backtrackMap([low], 99, false, "fwd");
      const between = new Set([...up.keys()].filter(key => down.has(key)));
      const queue = [[low]];
      const seen = new Set([low]);
      let shortest = [low, high];
      while (queue.length) {
        const path = queue.shift();
        const last = path[path.length - 1];
        if (last === high) { shortest = path; break; }
        for (const edge of this.depOf[last] || []) {
          if (between.has(edge.topicId) && !seen.has(edge.topicId)) {
            seen.add(edge.topicId);
            queue.push([...path, edge.topicId]);
          }
        }
      }
      return { kind: "prereq", low, high, nodes: between, mainPath: shortest };
    }
    const queue = [[a]];
    const seen = new Set([a]);
    while (queue.length) {
      const path = queue.shift();
      const last = path[path.length - 1];
      if (last === b) return { kind: "bridge", low: a, high: b, nodes: new Set(path), mainPath: path };
      const neighbours = new Set();
      for (const edge of this.prereqOf[last] || []) neighbours.add(edge.prerequisiteId);
      for (const edge of this.depOf[last] || []) neighbours.add(edge.topicId);
      for (const edge of this.relOf[last] || []) neighbours.add(edge.from === last ? edge.to : edge.from);
      for (const next of neighbours) {
        if (!seen.has(next)) { seen.add(next); queue.push([...path, next]); }
      }
    }
    return null;
  }

  startPathFrom(id) {
    this.state.mode = "graph";
    this.state.pathPickFrom = id;
    this.state.sel = id;
    this.state.traceKind = "backtrack";
    this.recomputeGraphTrace();
    this.emitChange();
  }

  runPathTrace(a, b) {
    const result = this.findPathBetween(a, b);
    if (!result) {
      if (typeof this.opts.onNotice === "function") this.opts.onNotice("未找到连通路径", "warn");
      this.emitChange();
      return;
    }
    this.state.mode = "graph";
    this.state.traceKind = "path";
    this.state.pathResult = result;
    this.state.sel = b;
    this.state.traceDepth = 99;
    this.recomputeGraphTrace();
    if (this.gById[b]) this.focusWorld(this.gById[b].x, this.gById[b].y, 0.95);
    if (typeof this.opts.onSelect === "function" && this.byId[b]) this.opts.onSelect(b, this.byId[b]);
    if (typeof this.opts.onNotice === "function") {
      this.opts.onNotice(`路径：最短 ${result.mainPath.length} 步 · 共 ${result.nodes.size} 个节点`, "success");
    }
  }

  // ======================================================================
  // Palette / draw helpers
  // ======================================================================
  pal() {
    return this.state.light ? {
      bg: "#f6f8fc", grid: "rgba(100,116,139,0.16)", edgeIdle: "rgba(100,116,139,0.18)",
      hard: "#ea580c", soft: "#2563eb", rel: "#9333ea", down: "#047857", gold: "#b45309",
      text: "#0f172a", sub: "#64748b", cardBg: "#ffffff", cardBorder: "#cbd5e1",
      labelBg: "rgba(255,255,255,0.92)", selRing: "#0369a1", clusterAlpha: 0.08,
    } : {
      bg: "#080c12", grid: "rgba(148,163,184,0.10)", edgeIdle: "rgba(148,163,184,0.13)",
      hard: "#fb923c", soft: "#60a5fa", rel: "#c084fc", down: "#34d399", gold: "#fbbf24",
      text: "#e8f0f8", sub: "#7b91a8", cardBg: "#121b29", cardBorder: "#273850",
      labelBg: "rgba(11,17,26,0.90)", selRing: "#38bdf8", clusterAlpha: 0.075,
    };
  }

  roundRect(c, x, y, w, h, r) {
    r = Math.min(r, w / 2, h / 2);
    c.beginPath();
    c.moveTo(x + r, y);
    c.arcTo(x + w, y, x + w, y + h, r);
    c.arcTo(x + w, y + h, x, y + h, r);
    c.arcTo(x, y + h, x, y, r);
    c.arcTo(x, y, x + w, y, r);
    c.closePath();
  }

  truncText(c, text, maxWidth) {
    if (c.measureText(text).width <= maxWidth) return text;
    let value = text;
    while (value.length > 1 && c.measureText(value + "…").width > maxWidth) value = value.slice(0, -1);
    return value + "…";
  }

  drawArrowHead(c, tx, ty, angle, size, color) {
    c.save();
    c.translate(tx, ty);
    c.rotate(angle);
    c.fillStyle = color;
    c.beginPath();
    c.moveTo(0, 0);
    c.lineTo(-size * 1.5, -size * 0.6);
    c.lineTo(-size * 1.1, 0);
    c.lineTo(-size * 1.5, size * 0.6);
    c.closePath();
    c.fill();
    c.restore();
  }

  drawDotGrid(palette) {
    const step = 42 * this.view.k;
    if (step < 14) return;
    const ox = ((this.view.x % step) + step) % step;
    const oy = ((this.view.y % step) + step) % step;
    this.ctx.fillStyle = palette.grid;
    for (let x = ox; x < this.W; x += step) {
      for (let y = oy; y < this.H; y += step) this.ctx.fillRect(x, y, 1.5, 1.5);
    }
  }

  quadPoint(x1, y1, cx, cy, x2, y2, t) {
    const mt = 1 - t;
    return { x: mt * mt * x1 + 2 * mt * t * cx + t * t * x2, y: mt * mt * y1 + 2 * mt * t * cy + t * t * y2 };
  }

  cubicPoint(x1, y1, cx1, cy1, cx2, cy2, x2, y2, t) {
    const mt = 1 - t;
    return {
      x: mt * mt * mt * x1 + 3 * mt * mt * t * cx1 + 3 * mt * t * t * cx2 + t * t * t * x2,
      y: mt * mt * mt * y1 + 3 * mt * mt * t * cy1 + 3 * mt * t * t * cy2 + t * t * t * y2,
    };
  }

  drawLightBead(c, x, y, color) {
    c.save();
    c.setLineDash([]);
    const gradient = c.createRadialGradient(x, y, 0.5, x, y, 6.5);
    gradient.addColorStop(0, "#ffffff");
    gradient.addColorStop(0.35, color);
    gradient.addColorStop(1, color + "00");
    c.fillStyle = gradient;
    c.globalAlpha = 0.92;
    c.beginPath();
    c.arc(x, y, 6.5, 0, Math.PI * 2);
    c.fill();
    c.restore();
  }

  quadGeometry(edge) {
    const x1 = this.sx(edge.source.x), y1 = this.sy(edge.source.y);
    const x2 = this.sx(edge.target.x), y2 = this.sy(edge.target.y);
    const dx = x2 - x1, dy = y2 - y1;
    const dist = Math.hypot(dx, dy) || 1;
    const bend = Math.min(34, dist * 0.12);
    const cx = (x1 + x2) / 2 - (dy / dist) * bend;
    const cy = (y1 + y2) / 2 + (dx / dist) * bend;
    const targetR = edge.target.r * this.view.k + 4;
    const ex = x2 - cx, ey = y2 - cy;
    const ed = Math.hypot(ex, ey) || 1;
    return { x1, y1, cx, cy, tx: x2 - (ex / ed) * targetR, ty: y2 - (ey / ed) * targetR };
  }

  drawQuadEdge(c, x1, y1, x2, y2, targetR, arrow, arrowColor, showBead = false) {
    const dx = x2 - x1, dy = y2 - y1;
    const dist = Math.hypot(dx, dy) || 1;
    const bend = Math.min(34, dist * 0.12);
    const cx = (x1 + x2) / 2 - (dy / dist) * bend;
    const cy = (y1 + y2) / 2 + (dx / dist) * bend;
    const ex = x2 - cx, ey = y2 - cy;
    const ed = Math.hypot(ex, ey) || 1;
    const tx = x2 - (ex / ed) * targetR;
    const ty = y2 - (ey / ed) * targetR;
    c.beginPath();
    c.moveTo(x1, y1);
    c.quadraticCurveTo(cx, cy, tx, ty);
    c.stroke();
    if (arrow) {
      const angle = Math.atan2(ty - cy, tx - cx);
      this.drawArrowHead(c, tx, ty, angle, Math.max(4.5, c.lineWidth * 2.4), arrowColor);
    }
    if (showBead && dist > 32) {
      const point = this.quadPoint(x1, y1, cx, cy, tx, ty, this.flowT);
      this.drawLightBead(c, point.x, point.y, arrowColor);
    }
    return this.quadPoint(x1, y1, cx, cy, tx, ty, 0.5);
  }

  // ======================================================================
  // Draw graph
  // ======================================================================
  drawGraph(palette) {
    this.drawDotGrid(palette);
    const highlighted = this.activeHighlight();
    if (this.state.colorBy === "domain") {
      for (const domain of Object.keys(CLUSTER_CENTERS)) {
        if (!this.state.domains.has(domain)) continue;
        const group = this._domainGroups[domain];
        if (!group || !group.length) continue;
        const members = this.state.scope === "goal" ? group.filter(gn => this.nodeVisible(gn)) : group;
        if (!members.length) continue;
        let cx = 0, cy = 0;
        for (const gn of members) { cx += gn.x; cy += gn.y; }
        cx /= members.length;
        cy /= members.length;
        let radius = 60;
        for (const gn of members) { radius = Math.max(radius, Math.hypot(gn.x - cx, gn.y - cy) + 34); }
        const screenX = this.sx(cx), screenY = this.sy(cy);
        const screenR = Math.max(1, radius * Math.max(0.01, this.view.k));
        const color = (this.state.light ? DOMAIN_COLOR_LIGHT : DOMAIN_COLOR)[domain]
          || (this.state.light ? "#4474b1" : "#60a5fa");
        this.ctx.save();
        const gradient = this.ctx.createRadialGradient(screenX, screenY, screenR * 0.1, screenX, screenY, screenR);
        gradient.addColorStop(0, color + (highlighted ? "08" : "18"));
        gradient.addColorStop(1, color + "00");
        this.ctx.fillStyle = gradient;
        this.ctx.beginPath();
        this.ctx.arc(screenX, screenY, screenR, 0, Math.PI * 2);
        this.ctx.fill();
        this.ctx.globalAlpha = highlighted ? 0.25 : (this.state.light ? 0.92 : 0.72);
        const name = this.domainNames[domain] || (members[0]?.node?.domain_name) || domain;
        this.ctx.font = `700 ${Math.max(11, Math.min(16, 15 * this.view.k))}px -apple-system, 'PingFang SC', sans-serif`;
        this.ctx.fillStyle = color;
        this.ctx.textAlign = "center";
        this.ctx.textBaseline = "middle";
        this.ctx.fillText(name, screenX, this.sy(cy - radius * 0.62));
        this.ctx.restore();
      }
    }

    const hoverNodeId = this.state.hover || (this.state.hoverFade > 0.01 ? this.state.lastHoverKey : null);
    const hoverEdge = this.state.hoverEdge || (this.state.hoverFade > 0.01 ? this.state.lastHoverEdge : null);
    const hoverAmount = highlighted ? 0 : this.state.hoverFade;
    let hoverSet = null;
    if (!highlighted && hoverAmount > 0.01) {
      if (hoverEdge) {
        hoverSet = new Set([hoverEdge.source.id, hoverEdge.target.id]);
      } else if (hoverNodeId && this.gById[hoverNodeId]) {
        hoverSet = new Set([hoverNodeId]);
        for (const edge of this._gAdj[hoverNodeId] || []) {
          if (!this.edgeEnabled(edge)) continue;
          hoverSet.add(edge.source.id === hoverNodeId ? edge.target.id : edge.source.id);
        }
      }
    }

    const highlightedEdges = [];
    for (const edge of this.gEdges) {
      if (!this.edgeEnabled(edge)) continue;
      if (!this.nodeVisible(edge.source) || !this.nodeVisible(edge.target)) continue;
      if (highlighted) {
        if (highlighted.has(edge.source.id) && highlighted.has(edge.target.id)) highlightedEdges.push(edge);
        continue;
      }
      const isHover = hoverEdge === edge || (hoverNodeId && !hoverEdge && (edge.source.id === hoverNodeId || edge.target.id === hoverNodeId));
      if (isHover && hoverAmount > 0.01) { highlightedEdges.push(edge); continue; }
      const x1 = this.sx(edge.source.x), y1 = this.sy(edge.source.y);
      const x2 = this.sx(edge.target.x), y2 = this.sy(edge.target.y);
      if (Math.max(x1, x2) < -30 || Math.min(x1, x2) > this.W + 30
        || Math.max(y1, y2) < -30 || Math.min(y1, y2) > this.H + 30) continue;
      const dim = hoverSet ? (1 - hoverAmount * 0.72) : 1;
      this.ctx.save();
      this.ctx.strokeStyle = edge.kind === "anchor" ? palette.gold : (edge.kind === "rel" ? palette.rel : palette.edgeIdle);
      let alpha = edge.kind === "anchor" ? 0.28 : (edge.kind === "rel" ? 0.18 : (edge.kind === "hard" ? 0.72 : 0.42));
      if (edge._agent && this.state.scope === "all") alpha = Math.min(0.95, alpha + 0.22);
      this.ctx.globalAlpha = alpha * dim;
      this.ctx.lineWidth = edge.kind === "hard" ? 0.95 : 0.65;
      if (edge.kind === "rel") this.ctx.setLineDash([3, 4]);
      this.drawQuadEdge(this.ctx, x1, y1, x2, y2, edge.target.r * this.view.k + 2,
        this.view.k > 0.85, edge.kind === "anchor" ? palette.gold : palette.edgeIdle, false);
      this.ctx.restore();
    }

    for (const edge of highlightedEdges) {
      const x1 = this.sx(edge.source.x), y1 = this.sy(edge.source.y);
      const x2 = this.sx(edge.target.x), y2 = this.sy(edge.target.y);
      let color = edge.kind === "hard" ? palette.hard
        : (edge.kind === "soft" ? palette.soft : (edge.kind === "anchor" ? palette.gold : palette.rel));
      if (this.state.traceKind === "backtrack" && this.state.sel && edge.kind !== "anchor" && edge.kind !== "rel") {
        const ds = this.state.hiDist.get(edge.source.id);
        const dt = this.state.hiDist.get(edge.target.id);
        if (ds !== undefined && ds <= 0 && dt !== undefined && dt < 0) color = palette.down;
      }
      const isDirect = this.state.sel && (edge.source.id === this.state.sel || edge.target.id === this.state.sel);
      const onMain = this.state.hiCore.has(edge.source.id) && this.state.hiCore.has(edge.target.id);
      const isExactHover = hoverEdge === edge;
      const blend = highlighted ? 1 : hoverAmount;
      this.ctx.save();
      this.ctx.strokeStyle = color;
      const baseWidth = (isExactHover || isDirect || onMain) ? 2.5 : (edge.kind === "hard" ? 1.7 : 1.25);
      this.ctx.lineWidth = 0.9 + (baseWidth - 0.9) * blend;
      this.ctx.globalAlpha = highlighted
        ? ((isDirect || onMain || isExactHover) ? 0.95 : 0.72)
        : (0.35 + 0.6 * blend);
      if (edge.kind === "soft" || edge.kind === "rel") this.ctx.setLineDash([5, 4]);
      const midpoint = this.drawQuadEdge(this.ctx, x1, y1, x2, y2, edge.target.r * this.view.k + 4,
        edge.kind !== "rel", color, !!highlighted || isExactHover);
      const showPill = isExactHover || (isDirect && highlightedEdges.length <= 36)
        || (!highlighted && hoverAmount > 0.35 && highlightedEdges.length <= 16);
      if (showPill) {
        this.ctx.setLineDash([]);
        this.ctx.globalAlpha = highlighted ? 0.95 : Math.min(0.95, hoverAmount * 1.15);
        this.ctx.font = "600 12px -apple-system, 'PingFang SC', sans-serif";
        const width = this.ctx.measureText(edge.label).width + 8;
        this.roundRect(this.ctx, midpoint.x - width / 2, midpoint.y - 8, width, 16, 4);
        this.ctx.fillStyle = palette.labelBg;
        this.ctx.fill();
        this.ctx.strokeStyle = color;
        this.ctx.lineWidth = isExactHover ? 1.3 : 0.85;
        this.ctx.stroke();
        this.ctx.fillStyle = color;
        this.ctx.textAlign = "center";
        this.ctx.textBaseline = "middle";
        this.ctx.fillText(edge.label, midpoint.x, midpoint.y);
      }
      this.ctx.restore();
    }

    const activeNodes = [];
    for (const gn of this.gNodes) {
      if (!this.nodeVisible(gn)) continue;
      const x = this.sx(gn.x), y = this.sy(gn.y);
      if (x < -90 || x > this.W + 90 || y < -90 || y > this.H + 90) continue;
      if (highlighted) {
        if (highlighted.has(gn.id)) { activeNodes.push({ gn, x, y }); continue; }
        this.drawGraphNode(palette, gn, x, y, 0.14, false);
      } else if (hoverSet) {
        if (hoverSet.has(gn.id)) { activeNodes.push({ gn, x, y }); continue; }
        this.drawGraphNode(palette, gn, x, y, 1 - hoverAmount * 0.58, false);
      } else {
        this.drawGraphNode(palette, gn, x, y, 1, false);
      }
    }
    for (const item of activeNodes) this.drawGraphNode(palette, item.gn, item.x, item.y, 1, true);

    const placed = [];
    const candidates = (highlighted ? activeNodes.map(item => item.gn) : this.gNodes.filter(gn => this.nodeVisible(gn)))
      .slice()
      .sort((a, b) =>
        (b.id === this.state.sel ? 10000 : 0) - (a.id === this.state.sel ? 10000 : 0)
        || (b.isAnchor ? 2000 : 0) - (a.isAnchor ? 2000 : 0)
        || (this.state.hiCore.has(b.id) ? 800 : 0) - (this.state.hiCore.has(a.id) ? 800 : 0)
        || (b.layer === 1 ? 500 : 0) - (a.layer === 1 ? 500 : 0)
        || ((b.node ? Number(b.node.hub) || 0 : 0) - (a.node ? Number(a.node.hub) || 0 : 0)));
    const focusIds = new Set();
    if (hoverEdge && hoverAmount > 0.1) { focusIds.add(hoverEdge.source.id); focusIds.add(hoverEdge.target.id); }
    else if (hoverNodeId && hoverAmount > 0.1) focusIds.add(hoverNodeId);
    const focusSeed = (hoverNodeId && hoverAmount > 0.1) ? hoverNodeId : this.state.sel;
    if (focusSeed && !focusSeed.startsWith("ANCHOR:") && this.byId[focusSeed]) {
      focusIds.add(focusSeed);
      for (const edge of this._gAdj[focusSeed] || []) {
        focusIds.add(edge.source.id === focusSeed ? edge.target.id : edge.source.id);
      }
    }
    const labelVisible = (gn, important) => {
      if (important || gn.isAnchor) return true;
      if (focusIds.has(gn.id)) return true;
      const zoom = this.view.k;
      const node = gn.node;
      if (node && node._in_goal) return true;
      const hub = node ? Number(node.hub) || 0 : 0;
      if (zoom < 0.78) return hub >= 8;
      if (zoom < 0.95) return hub >= 5 || gn.layer === 1;
      if (zoom < 1.15) return hub >= 2 || gn.layer === 1;
      return true;
    };
    const drawLabel = (gn, force, alpha) => {
      const x = this.sx(gn.x), y = this.sy(gn.y);
      if (x < -40 || x > this.W + 40 || y < -40 || y > this.H + 40) return;
      const important = force || gn.id === this.state.sel || gn.isAnchor || this.state.hiCore.has(gn.id);
      if (!labelVisible(gn, important)) return;
      const radius = gn.r * Math.min(1.4, Math.max(0.55, this.view.k));
      const fontSize = gn.isAnchor ? 12.5 : (gn.id === this.state.sel || force || important ? 12 : 12);
      this.ctx.font = `${(important || (gn.node && Number(gn.node.hub) >= 7)) ? 600 : 400} ${fontSize}px -apple-system, 'PingFang SC', sans-serif`;
      const text = gn.isAnchor ? gn.shortName : (gn.name.length > 13 && !important ? gn.name.slice(0, 12) + "…" : gn.name);
      const width = this.ctx.measureText(text).width + 10;
      const height = fontSize + 6;
      const lx = x - width / 2, ly = y + radius + 4;
      if (!force && gn.id !== this.state.sel && !gn.isAnchor) {
        const clash = placed.some(box => lx < box.x + box.w + 3 && lx + width + 3 > box.x
          && ly < box.y + box.h + 2 && ly + height + 2 > box.y);
        if (clash) return;
      }
      placed.push({ x: lx, y: ly, w: width, h: height });
      this.ctx.save();
      this.ctx.globalAlpha = alpha;
      this.roundRect(this.ctx, lx, ly, width, height, 4);
      this.ctx.fillStyle = palette.labelBg;
      this.ctx.fill();
      if (gn.id === this.state.sel || gn.isAnchor || force) {
        this.ctx.strokeStyle = gn.isAnchor ? palette.gold : palette.selRing;
        this.ctx.lineWidth = 1.2;
        this.ctx.stroke();
      }
      this.ctx.fillStyle = gn.isAnchor ? palette.gold : palette.text;
      this.ctx.textAlign = "center";
      this.ctx.textBaseline = "middle";
      this.ctx.fillText(text, x, ly + height / 2);
      this.ctx.restore();
    };
    for (const gn of candidates) {
      if (focusIds.has(gn.id)) continue;
      drawLabel(gn, false, hoverSet ? (hoverSet.has(gn.id) ? 1 : 1 - hoverAmount * 0.55) : 1);
    }
    for (const id of focusIds) {
      if (this.gById[id] && this.nodeVisible(this.gById[id])) drawLabel(this.gById[id], true, Math.max(0.75, hoverAmount));
    }
  }

  drawGraphNode(palette, gn, x, y, alpha, highlighted) {
    const color = this.nodeColor(gn);
    const radius = gn.r * Math.min(1.4, Math.max(0.55, this.view.k));
    const selected = gn.id === this.state.sel;
    const hovered = gn.id === this.state.hover;
    const isRoot = !gn.isAnchor && this.rootSet.has(gn.id);
    const node = gn.node;
    const status = node ? statusOf(node) : "unstarted";
    const isGoalAnchor = gn.isAnchor && this.graph.goal && gn.anchor.id === this.graph.goal.id;

    this.ctx.save();
    let effectiveAlpha = alpha;
    if (status === "skipped" && !gn.isAnchor) effectiveAlpha *= 0.42;
    this.ctx.globalAlpha = effectiveAlpha;

    if (node && node._in_goal && this.state.scope === "all" && !gn.isAnchor) {
      this.ctx.beginPath();
      this.ctx.arc(x, y, radius + 4.5, 0, Math.PI * 2);
      this.ctx.strokeStyle = palette.gold + "66";
      this.ctx.lineWidth = 1.6;
      this.ctx.stroke();
    }
    if (status === "learning" && !gn.isAnchor) {
      const pulse = 0.5 + 0.5 * Math.sin(performance.now() / 320);
      this.ctx.beginPath();
      this.ctx.arc(x, y, radius + 3 + pulse * 3.2, 0, Math.PI * 2);
      const pulseRgb = this.state.light ? "3,105,161" : "56,189,248";
      this.ctx.strokeStyle = `rgba(${pulseRgb},${0.25 + pulse * 0.5})`;
      this.ctx.lineWidth = 2;
      this.ctx.stroke();
    }
    if (selected || hovered || gn.isAnchor) {
      this.ctx.beginPath();
      this.ctx.arc(x, y, radius + (selected ? 7 : 4.5), 0, Math.PI * 2);
      this.ctx.fillStyle = (selected ? palette.selRing : color) + "28";
      this.ctx.fill();
    }
    this.ctx.beginPath();
    this.ctx.arc(x, y, radius, 0, Math.PI * 2);
    this.ctx.fillStyle = gn.isAnchor ? (this.state.light ? "#fef3c7" : "#261f0d") : color;
    if (selected || (highlighted && this.state.hiCore.has(gn.id))) {
      this.ctx.shadowColor = selected ? palette.selRing : color;
      this.ctx.shadowBlur = 16;
    }
    this.ctx.fill();
    this.ctx.shadowBlur = 0;
    if (status === "mastered" && !gn.isAnchor) {
      this.ctx.strokeStyle = palette.down;
      this.ctx.lineWidth = 3;
    } else if (status === "learning" && !gn.isAnchor) {
      this.ctx.strokeStyle = palette.selRing;
      this.ctx.lineWidth = 2.2;
    } else {
      this.ctx.strokeStyle = selected ? "#fff" : (gn.isAnchor ? palette.gold
        : (gn.layer === 1 ? palette.gold : (this.state.light ? "#ffffff" : "#0b1017")));
      this.ctx.lineWidth = selected ? 2.6 : (gn.isAnchor ? 2.4 : (gn.layer === 1 ? 2.0 : 1.4));
    }
    this.ctx.stroke();

    this.ctx.textAlign = "center";
    this.ctx.textBaseline = "middle";
    if (gn.isAnchor) {
      if (isGoalAnchor) {
        const pct = Math.round(Number(this.graph.stats && this.graph.stats.progress_pct) || 0);
        const start = -Math.PI / 2;
        const end = start + Math.PI * 2 * Math.max(0, Math.min(100, pct)) / 100;
        this.ctx.beginPath();
        this.ctx.arc(x, y, radius + 4, start, start + Math.PI * 2);
        this.ctx.strokeStyle = "rgba(251,191,36,0.18)";
        this.ctx.lineWidth = 3.5;
        this.ctx.stroke();
        this.ctx.beginPath();
        this.ctx.arc(x, y, radius + 4, start, end);
        this.ctx.strokeStyle = palette.down;
        this.ctx.lineWidth = 3.5;
        this.ctx.stroke();
        this.ctx.fillStyle = palette.gold;
        this.ctx.font = `800 ${Math.max(9, radius * 0.52)}px ui-monospace, sans-serif`;
        this.ctx.fillText(`${pct}%`, x, y + 0.5);
      } else {
        this.ctx.fillStyle = palette.gold;
        this.ctx.font = `800 ${Math.max(9, radius * 0.65)}px ui-monospace, sans-serif`;
        this.ctx.fillText(gn.anchor.id, x, y + 0.5);
      }
    } else if (highlighted && this.state.hiDist.has(gn.id) && this.state.traceKind === "backtrack" && radius >= 7) {
      const distance = this.state.hiDist.get(gn.id);
      if (distance !== 0) {
        this.ctx.fillStyle = "#06101a";
        this.ctx.font = `800 ${Math.max(8, Math.min(11, radius * 0.9))}px ui-monospace, sans-serif`;
        this.ctx.fillText(String(Math.abs(distance)), x, y + 0.5);
      }
    } else if (isRoot && radius >= 7) {
      this.ctx.fillStyle = "#06101a";
      this.ctx.font = `800 ${Math.max(7.5, radius * 0.72)}px -apple-system, sans-serif`;
      this.ctx.fillText("根", x, y + 0.5);
    }
    if (status === "mastered" && !gn.isAnchor) {
      this.ctx.fillStyle = palette.down;
      this.ctx.beginPath();
      this.ctx.arc(x + radius * 0.72, y + radius * 0.72, Math.max(4.5, radius * 0.34), 0, Math.PI * 2);
      this.ctx.fill();
      this.ctx.fillStyle = this.state.light ? "#ffffff" : "#04130d";
      this.ctx.font = `800 ${Math.max(6.5, radius * 0.36)}px sans-serif`;
      this.ctx.fillText("✓", x + radius * 0.72, y + radius * 0.74);
    }
    if (node && node._origin === "agent" && !gn.isAnchor && radius >= 5) {
      this.ctx.font = `${Math.max(8, radius * 0.7)}px sans-serif`;
      this.ctx.fillText("✨", x + radius * 0.72, y - radius * 0.78);
    }
    if (node && node._has_note && !gn.isAnchor && radius >= 6) {
      this.ctx.font = `${Math.max(7.5, radius * 0.58)}px sans-serif`;
      this.ctx.fillText("📝", x - radius * 0.82, y + radius * 0.78);
    }
    if (node && node._msg_count > 0 && !gn.isAnchor && radius >= 6) {
      this.ctx.font = `${Math.max(7.5, radius * 0.58)}px sans-serif`;
      this.ctx.fillText("💬", x - radius * 0.82, y - radius * 0.78);
    }
    if (gn.fx !== null) {
      this.ctx.beginPath();
      this.ctx.arc(x + radius * 0.72, y - radius * 0.72, 3, 0, Math.PI * 2);
      this.ctx.fillStyle = "#fff";
      this.ctx.fill();
    }
    this.ctx.restore();
  }

  // ======================================================================
  // Draw tree
  // ======================================================================
  drawTree(palette) {
    this.drawDotGrid(palette);
    const CARD_W = 214, COL_GAP = this.state.treeStyle === "dag" ? 68 : 66;
    // 缩放到很小（或手机竖屏）时列间距只有几十像素，完整列标题会互相压字，因此按实际间距逐级缩短
    const colScreenGap = (CARD_W + COL_GAP) * this.view.k;
    for (let depth = 0; depth <= this.treeLayout.maxDepth; depth++) {
      const x = this.sx(depth * (CARD_W + COL_GAP));
      this.ctx.save();
      this.ctx.strokeStyle = palette.cardBorder;
      this.ctx.globalAlpha = 0.25;
      this.ctx.setLineDash([3, 5]);
      this.ctx.beginPath();
      this.ctx.moveTo(x, 34);
      this.ctx.lineTo(x, this.H - 16);
      this.ctx.stroke();
      this.ctx.setLineDash([]);
      this.ctx.globalAlpha = 0.85;
      this.ctx.font = "700 12px -apple-system, 'PingFang SC', sans-serif";
      this.ctx.fillStyle = depth === 0 ? palette.selRing : palette.sub;
      this.ctx.textAlign = "center";
      let label = depth === 0
        ? (this.state.treeDir === "back" ? "目标（起点）" : "最基础的起点")
        : (this.state.treeDir === "back" ? `往前第 ${depth} 层：先学什么` : `往后第 ${depth} 层：学完能学什么`);
      if (this.ctx.measureText(label).width > colScreenGap - 8) {
        label = depth === 0 ? "起点" : `第 ${depth} 层`;
      }
      this.ctx.fillText(label, x, 18);
      this.ctx.restore();
    }

    const hoverEdge = this.state.hoverEdge || (this.state.hoverFade > 0.01 ? this.state.lastHoverEdge : null);
    const hoverNode = this.state.hover || (this.state.hoverFade > 0.01 ? this.state.lastHoverKey : null);
    for (const edge of this.treeLayout.edges) {
      const a = this.treeLayout.byKey[edge.fromKey];
      const b = this.treeLayout.byKey[edge.toKey];
      if (!a || !b) continue;
      const x1 = this.sx(a.x + a.w / 2 + (a.hasChildren && this.state.treeStyle === "tree" ? 8 : 0));
      const y1 = this.sy(a.y);
      const x2 = this.sx(b.x - b.w / 2);
      const y2 = this.sy(b.y);
      const color = edge.strength === "anchor" ? palette.gold
        : (this.state.treeDir === "fwd" ? palette.down : (edge.strength === "hard" ? palette.hard : palette.soft));
      const exact = hoverEdge === edge;
      const adjacent = exact || (hoverNode && (hoverNode === a.key || hoverNode === b.key));
      const boost = adjacent ? this.state.hoverFade : 0;
      this.ctx.save();
      this.ctx.strokeStyle = color;
      this.ctx.lineWidth = (edge.strength === "hard" ? 1.7 : 1.2) + boost * (exact ? 1.3 : 0.7);
      this.ctx.globalAlpha = edge.isRef ? 0.5 + boost * 0.35 : 0.76 + boost * 0.24;
      if (edge.strength === "soft" || edge.isRef) this.ctx.setLineDash([5, 4]);
      const dx = Math.max(28, Math.abs(x2 - x1) * 0.48);
      this.ctx.beginPath();
      this.ctx.moveTo(x1, y1);
      this.ctx.bezierCurveTo(x1 + dx, y1, x2 - dx, y2, x2, y2);
      this.ctx.stroke();
      this.ctx.setLineDash([]);
      this.drawArrowHead(this.ctx, x2, y2, 0, Math.max(4.5, 4.5 * Math.min(1.2, this.view.k)), color);
      if (!edge.isRef && adjacent && boost > 0.25) {
        const t = this.state.treeDir === "back" ? (1 - this.flowT) : this.flowT;
        const point = this.cubicPoint(x1, y1, x1 + dx, y1, x2 - dx, y2, x2, y2, t);
        this.drawLightBead(this.ctx, point.x, point.y, color);
      }
      if (exact && boost > 0.2) {
        const midpoint = this.cubicPoint(x1, y1, x1 + dx, y1, x2 - dx, y2, x2, y2, 0.5);
        const label = edge.strength === "anchor" ? "阶段"
          : (edge.strength === "hard" ? "必须先学" : "建议先学");
        this.ctx.globalAlpha = Math.min(0.95, boost * 1.15);
        this.ctx.font = "600 12px -apple-system, 'PingFang SC', sans-serif";
        const width = this.ctx.measureText(label).width + 8;
        this.roundRect(this.ctx, midpoint.x - width / 2, midpoint.y - 8, width, 16, 4);
        this.ctx.fillStyle = palette.labelBg;
        this.ctx.fill();
        this.ctx.strokeStyle = color;
        this.ctx.lineWidth = 1.1;
        this.ctx.stroke();
        this.ctx.fillStyle = color;
        this.ctx.textAlign = "center";
        this.ctx.textBaseline = "middle";
        this.ctx.fillText(label, midpoint.x, midpoint.y);
      }
      this.ctx.restore();
    }

    const now = performance.now();
    for (const item of this.treeLayout.items) {
      const x = this.sx(item.x - item.w / 2);
      const y = this.sy(item.y - item.h / 2);
      const w = item.w * this.view.k;
      const h = item.h * this.view.k;
      if (x + w < -40 || x > this.W + 40 || y + h < -40 || y > this.H + 40) continue;
      const node = this.byId[item.id];
      const status = node ? statusOf(node) : "unstarted";
      const recommended = !!(this.graph && this.graph.stats
        && this.graph.stats.recommended_next_node_id === item.id);
      const color = item.isStep && item.stepComplete ? palette.down
        : (item.isAnchor || item.isStep ? palette.gold
          : (this.state.colorBy === "layer"
            ? ((this.state.light ? LAYER_COLOR_LIGHT : LAYER_COLOR)[item.layer] || (this.state.light ? "#247aa1" : "#38bdf8"))
            : ((this.state.light ? DOMAIN_COLOR_LIGHT : DOMAIN_COLOR)[item.domain] || (this.state.light ? "#4474b1" : "#60a5fa"))));
      const isRoot = item.depth === 0;
      const selected = item.id === this.state.sel;
      const hovered = this.state.hover === item.key;
      const pulsing = this.state.treePulseId === item.id && now < this.state.treePulseUntil && !item.isRef;
      this.ctx.save();
      if (status === "skipped" && !item.isRef) this.ctx.globalAlpha = 0.5;
      this.roundRect(this.ctx, x, y, w, h, Math.max(5, (item.isRef ? 14 : 10) * this.view.k));
      this.ctx.fillStyle = item.isRef ? (this.state.light ? "#f1f5f9" : "#0e1520") : palette.cardBg;
      if (isRoot || selected || pulsing) {
        this.ctx.shadowColor = pulsing ? palette.gold : (isRoot ? palette.selRing : color);
        this.ctx.shadowBlur = pulsing ? 22 : 14;
      }
      this.ctx.fill();
      this.ctx.shadowBlur = 0;
      if (item.isRef) this.ctx.setLineDash([4, 3]);
      if (status === "mastered" && !item.isRef) this.ctx.strokeStyle = palette.down;
      else if (status === "learning" && !item.isRef) this.ctx.strokeStyle = palette.selRing;
      else this.ctx.strokeStyle = pulsing ? palette.gold : (isRoot ? palette.selRing : (selected || hovered ? color : palette.cardBorder));
      this.ctx.lineWidth = (isRoot || selected || pulsing) ? 2.2 : (hovered ? 1.7 : (status === "mastered" ? 2 : 1.1));
      this.ctx.stroke();
      this.ctx.setLineDash([]);

      const orbRadius = Math.max(3.5, (item.isRef ? 4.5 : 6.5) * this.view.k);
      const orbX = x + Math.max(10, 14 * this.view.k);
      this.ctx.beginPath();
      this.ctx.arc(orbX, y + h / 2, orbRadius, 0, Math.PI * 2);
      this.ctx.fillStyle = status === "mastered" ? palette.down : (status === "learning" ? palette.selRing : color);
      this.ctx.fill();

      const textX = orbX + orbRadius + Math.max(6, 8 * this.view.k);
      const maxTextWidth = Math.max(20, w - (textX - x) - 10);
      const showSub = !item.isRef && h >= 30;
      const fontSize = Math.min(13, Math.max(10, h * (showSub ? 0.25 : 0.38)));
      this.ctx.font = `${(isRoot || !item.isRef) ? 700 : 500} ${fontSize}px -apple-system, 'PingFang SC', sans-serif`;
      this.ctx.fillStyle = item.isRef ? palette.sub : palette.text;
      this.ctx.textAlign = "left";
      this.ctx.textBaseline = "middle";
      const prefix = item.isRef ? "↗ " : "";
      this.ctx.fillText(this.truncText(this.ctx, prefix + item.label, maxTextWidth), textX, showSub ? y + h * 0.34 : y + h * 0.5);

      if (showSub) {
        const subSize = Math.min(11.5, Math.max(10, h * 0.205));
        this.ctx.font = `400 ${subSize}px ui-monospace, Consolas, -apple-system, sans-serif`;
        this.ctx.fillStyle = palette.sub;
        let meta = item.sub;
        if (status === "mastered") meta = "✓ 已掌握 · " + meta;
        else if (status === "learning") meta = "● 学习中 · " + meta;
        else if (status === "skipped") meta = "跳过 · " + meta;
        if (recommended) meta = "🎯 下一站 · " + meta;
        if (!item.isAnchor && !item.isStep && this.rootSet.has(item.id)) meta += " · 底层根";
        else if (item.refCount > 1) meta += ` · 共用×${item.refCount}`;
        this.ctx.fillText(this.truncText(this.ctx, meta, maxTextWidth), textX, y + h * 0.71);
      }
      if (item.isStep && item.stepComplete) {
        this.ctx.font = `700 ${Math.max(9, h * 0.2)}px sans-serif`;
        this.ctx.textAlign = "right";
        this.ctx.fillStyle = palette.down;
        this.ctx.fillText("✓", x + w - 9, y + h * 0.3);
      }
      if (node && node._origin === "agent" && !item.isRef) {
        this.ctx.font = `${Math.max(9, h * 0.2)}px sans-serif`;
        this.ctx.textAlign = "right";
        this.ctx.fillText("✨", x + w - 8, y + h * 0.3);
      }
      if (node && (node._has_note || node._msg_count > 0) && !item.isRef) {
        this.ctx.font = `${Math.max(8, h * 0.17)}px sans-serif`;
        this.ctx.textAlign = "right";
        this.ctx.fillText(`${node._has_note ? "📝" : ""}${node._msg_count ? "💬" : ""}`, x + w - 8, y + h * 0.72);
      }
      if (this.state.treeStyle === "tree" && item.hasChildren) {
        const buttonRadius = Math.max(8, Math.min(14, 10 * this.view.k)) * (hovered ? 1.16 : 1);
        const bx = x + w, by = y + h / 2;
        this.ctx.beginPath();
        this.ctx.arc(bx, by, buttonRadius, 0, Math.PI * 2);
        this.ctx.fillStyle = item.collapsed ? palette.selRing : palette.cardBg;
        if (hovered) {
          this.ctx.shadowColor = item.collapsed ? palette.selRing : color;
          this.ctx.shadowBlur = 12;
        }
        this.ctx.fill();
        this.ctx.shadowBlur = 0;
        this.ctx.strokeStyle = item.collapsed ? palette.selRing : color;
        this.ctx.lineWidth = hovered ? 2 : 1.4;
        this.ctx.stroke();
        this.ctx.fillStyle = item.collapsed ? (this.state.light ? "#ffffff" : "#06131f") : palette.text;
        this.ctx.font = `700 ${Math.max(8.5, buttonRadius * 0.95)}px ui-monospace, sans-serif`;
        this.ctx.textAlign = "center";
        this.ctx.textBaseline = "middle";
        this.ctx.fillText(item.collapsed ? `+${item.childCount}` : "−", bx, by + 0.5);
      } else if (!item.isStep && !item.isAnchor && !item.isRef
        && (selected || this.state.hover === item.key) && node) {
        const bx = x + w, by = y + h / 2;
        this.ctx.beginPath();
        this.ctx.arc(bx, by, 11, 0, Math.PI * 2);
        this.ctx.fillStyle = palette.cardBg;
        this.ctx.fill();
        this.ctx.strokeStyle = palette.gold;
        this.ctx.lineWidth = 1.4;
        this.ctx.stroke();
        this.ctx.fillStyle = palette.gold;
        this.ctx.font = "700 9px ui-monospace, sans-serif";
        this.ctx.textAlign = "center";
        this.ctx.textBaseline = "middle";
        this.ctx.fillText("✨+", bx, by + 0.5);
      }
      this.ctx.restore();
    }
  }

  draw() {
    const palette = this.pal();
    this.ctx.clearRect(0, 0, this.W, this.H);
    this.ctx.fillStyle = palette.bg;
    this.ctx.fillRect(0, 0, this.W, this.H);
    if (this.state.mode === "tree") this.drawTree(palette);
    else this.drawGraph(palette);
  }

  // ======================================================================
  // Hit testing / pointer
  // ======================================================================
  mousePos(event) {
    const rect = this.cv.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  hitGraph(mx, my) {
    let best = null;
    let bestDistance = 1e9;
    for (const gn of this.gNodes) {
      if (!this.nodeVisible(gn)) continue;
      const radius = gn.r * Math.min(1.4, Math.max(0.55, this.view.k)) + 6;
      const distance = Math.hypot(this.sx(gn.x) - mx, this.sy(gn.y) - my);
      if (distance <= radius && distance < bestDistance) { bestDistance = distance; best = gn; }
    }
    return best;
  }

  hitTarget(mx, my) {
    if (this.state.mode === "graph") {
      const gn = this.hitGraph(mx, my);
      if (!gn) return { kind: "empty" };
      return {
        kind: gn.isAnchor ? "anchor" : "node",
        node: gn.isAnchor ? null : gn.node,
        anchor: gn.isAnchor ? gn.anchor : null,
        graphNode: gn,
      };
    }
    const hit = this.hitTree(mx, my);
    if (!hit) return { kind: "empty" };
    if (hit.type === "toggle") return { kind: "plus", item: hit.item };
    const item = hit.item;
    if (item.isStep) return { kind: "stage", item };
    if (item.isAnchor) return { kind: "anchor", item, anchor: item.anchor };
    return {
      kind: "node",
      item,
      node: this.byId[item.id] || null,
    };
  }

  isTreeRoot(id) {
    return String(this.state.treeRoot || "") === String(id || "");
  }

  treeItemFor(id) {
    return (this.treeLayout.items || []).find(item => item.id === id && !item.isRef) || null;
  }

  toggleBranchByKey(key) {
    if (!key) return false;
    if (this.state.treeCollapsed.has(key)) this.state.treeCollapsed.delete(key);
    else this.state.treeCollapsed.add(key);
    this.buildTreeLayout();
    this.emitChange();
    this.requestDraw();
    return this.state.treeCollapsed.has(key);
  }

  hitTree(mx, my) {
    const xw = this.wx(mx), yw = this.wy(my);
    if (this.state.treeStyle === "tree") {
      for (const item of this.treeLayout.items) {
        if (!item.hasChildren) continue;
        const bx = this.sx(item.x + item.w / 2), by = this.sy(item.y);
        if (Math.hypot(mx - bx, my - by) <= Math.max(12, 13 * this.view.k)) {
          return { type: "toggle", item };
        }
      }
      for (const item of this.treeLayout.items) {
        if (item.hasChildren || item.isStep || item.isAnchor || item.isRef) continue;
        if (!(item.id === this.state.sel || this.state.hover === item.key)) continue;
        const bx = this.sx(item.x + item.w / 2), by = this.sy(item.y);
        if (Math.hypot(mx - bx, my - by) <= Math.max(12, 13 * this.view.k)) {
          return { type: "leaf-expand", item };
        }
      }
    }
    for (const item of this.treeLayout.items) {
      if (Math.abs(xw - item.x) <= item.w / 2 + 3 && Math.abs(yw - item.y) <= item.h / 2 + 3) {
        return { type: "item", item };
      }
    }
    return null;
  }

  hitGraphEdge(mx, my) {
    let best = null;
    let bestDistance = 8.5;
    const highlight = this.activeHighlight();
    for (const edge of this.gEdges) {
      if (!this.edgeEnabled(edge)) continue;
      if (!this.nodeVisible(edge.source) || !this.nodeVisible(edge.target)) continue;
      if (highlight && !(highlight.has(edge.source.id) && highlight.has(edge.target.id))) continue;
      const geometry = this.quadGeometry(edge);
      if (mx < Math.min(geometry.x1, geometry.tx, geometry.cx) - 10
        || mx > Math.max(geometry.x1, geometry.tx, geometry.cx) + 10) continue;
      if (my < Math.min(geometry.y1, geometry.ty, geometry.cy) - 10
        || my > Math.max(geometry.y1, geometry.ty, geometry.cy) + 10) continue;
      for (let i = 1; i <= 9; i++) {
        const point = this.quadPoint(geometry.x1, geometry.y1, geometry.cx, geometry.cy, geometry.tx, geometry.ty, i / 10);
        const distance = Math.hypot(mx - point.x, my - point.y);
        if (distance < bestDistance) { bestDistance = distance; best = edge; }
      }
    }
    return best;
  }

  hitTreeEdge(mx, my) {
    let best = null;
    let bestDistance = 8.5;
    for (const edge of this.treeLayout.edges) {
      const a = this.treeLayout.byKey[edge.fromKey];
      const b = this.treeLayout.byKey[edge.toKey];
      if (!a || !b) continue;
      const x1 = this.sx(a.x + a.w / 2 + (a.hasChildren && this.state.treeStyle === "tree" ? 8 : 0));
      const y1 = this.sy(a.y);
      const x2 = this.sx(b.x - b.w / 2);
      const y2 = this.sy(b.y);
      if (mx < Math.min(x1, x2) - 10 || mx > Math.max(x1, x2) + 10) continue;
      if (my < Math.min(y1, y2) - 10 || my > Math.max(y1, y2) + 10) continue;
      const dx = Math.max(28, Math.abs(x2 - x1) * 0.48);
      for (let i = 1; i <= 9; i++) {
        const point = this.cubicPoint(x1, y1, x1 + dx, y1, x2 - dx, y2, x2, y2, i / 10);
        const distance = Math.hypot(mx - point.x, my - point.y);
        if (distance < bestDistance) { bestDistance = distance; best = edge; }
      }
    }
    return best;
  }

  setHoverState(nodeKey, edge) {
    const hasTarget = !!(nodeKey || edge);
    if (hasTarget) {
      if (this.state.hoverLeaveTimer) {
        clearTimeout(this.state.hoverLeaveTimer);
        this.state.hoverLeaveTimer = null;
      }
      const changed = nodeKey !== this.state.hover || edge !== this.state.hoverEdge;
      this.state.hover = nodeKey;
      this.state.hoverEdge = edge;
      this.state.lastHoverKey = nodeKey;
      this.state.lastHoverEdge = edge;
      this.state.hoverTarget = 1;
      this.cv.classList.add("pointer");
      if (changed || this.state.hoverFade < 1) this.requestDraw();
    } else {
      this.cv.classList.remove("pointer");
      if ((this.state.hover || this.state.hoverEdge) && !this.state.hoverLeaveTimer) {
        this.state.hoverLeaveTimer = setTimeout(() => {
          this.state.hoverLeaveTimer = null;
          this.state.hover = null;
          this.state.hoverEdge = null;
          this.state.hoverTarget = 0;
          this.hideTip();
          this.requestDraw();
        }, 55);
      }
    }
  }

  showTip(key, html, px, py) {
    const tip = this.opts.tipElement || document.getElementById("tip");
    if (!tip) return;
    if (this.lastTipId !== key) { this.lastTipId = key; tip.innerHTML = html; }
    const tx = Math.min(this.W - 315, Math.max(8, px + 16));
    const ty = Math.min(this.H - 130, Math.max(8, py + 12));
    tip.style.transform = `translate3d(${tx}px, ${ty}px, 0)`;
    tip.classList.add("show");
  }

  hideTip() {
    this.lastTipId = null;
    const tip = this.opts.tipElement || document.getElementById("tip");
    if (tip) tip.classList.remove("show");
  }

  _bindEvents() {
    const cv = this.cv;
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden && (this.dirty || this._hasVisibleLearning || this.animView || this.simAlpha > 0.008)) {
        this.ensureLoop();
      }
    });
    cv.addEventListener("mouseleave", () => {
      if (!this.dragNode && !this.pan) {
        if (this.state.hoverLeaveTimer) {
          clearTimeout(this.state.hoverLeaveTimer);
          this.state.hoverLeaveTimer = null;
        }
        this.state.hover = null;
        this.state.hoverEdge = null;
        this.state.hoverTarget = 0;
        cv.classList.remove("pointer");
        this.hideTip();
        this.requestDraw();
      }
    });
    cv.addEventListener("mousedown", event => {
      this.animView = null;
      const point = this.mousePos(event);
      this.moved = false;
      if (this.state.mode === "graph") {
        const gn = this.hitGraph(point.x, point.y);
        if (gn) {
          this.dragNode = { gn, sx: point.x, sy: point.y, ox: gn.x, oy: gn.y };
          cv.classList.add("dragging");
          this.hideTip();
          return;
        }
      }
      this.pan = { x: point.x, y: point.y, vx: this.view.x, vy: this.view.y };
      cv.classList.add("dragging");
      this.hideTip();
    });
    window.addEventListener("mousemove", event => {
      const point = this.mousePos(event);
      if (this.dragNode) {
        const dx = point.x - this.dragNode.sx;
        const dy = point.y - this.dragNode.sy;
        if (Math.hypot(dx, dy) > 4) this.moved = true;
        this.dragNode.gn.fx = this.dragNode.ox + dx / this.view.k;
        this.dragNode.gn.fy = this.dragNode.oy + dy / this.view.k;
        this.dragNode.gn.x = this.dragNode.gn.fx;
        this.dragNode.gn.y = this.dragNode.gn.fy;
        this.simAlpha = 0.22;
        this.ensureLoop();
        return;
      }
      if (this.pan) {
        const dx = point.x - this.pan.x;
        const dy = point.y - this.pan.y;
        if (Math.hypot(dx, dy) > 4) this.moved = true;
        this.view.x = this.pan.vx + dx;
        this.view.y = this.pan.vy + dy;
        this.requestDraw();
        return;
      }
      if (event.target !== cv) {
        this.setHoverState(null, null);
        this.hideTip();
        return;
      }
      if (this.state.mode === "graph") {
        const gn = this.hitGraph(point.x, point.y);
        if (gn) {
          this.setHoverState(gn.id, null);
          if (gn.isAnchor) {
            this.showTip(gn.id, `<div class="t-head">${esc(gn.anchor.id)} · ${esc(gn.anchor.name)}</div>
              <div class="t-sum">${esc(gn.anchor.story || "")}<br><span style="color:var(--accent)">点一下看说明 · 双击按阶段展开</span></div>`, point.x, point.y);
          } else {
            const node = gn.node;
            const meta = STATUS_META[statusOf(node)] || STATUS_META.unstarted;
            this.showTip(gn.id, `<div class="t-head">${esc(node.name)}</div>
              <div class="t-sub">${esc(this.domainNames[node.domain] || node.domain)} · ${LAYER_NAME[node.layer] || ""} · ${meta.label}</div>
              <div class="t-sum">${esc(node.summary)}<br><span style="color:var(--accent)">点一下看讲解 · 双击展开学习树</span></div>`, point.x, point.y);
          }
          return;
        }
        const edge = this.hitGraphEdge(point.x, point.y);
        if (edge) {
          this.setHoverState(null, edge);
          const sourceName = edge.source.isAnchor ? edge.source.shortName : edge.source.name;
          const targetName = edge.target.isAnchor ? edge.target.shortName : edge.target.name;
          const key = `E:${edge.source.id}->${edge.target.id}:${edge.kind}`;
          this.showTip(key, `<div class="t-head">${esc(sourceName)} → ${esc(targetName)}</div>
            <div class="t-sub">关系：${esc(edge.label)}${edge._agent ? " · 后来补充" : ""}</div>
            <div class="t-sum">${edge.kind === "hard" ? "必须先学：不理解前者，后者很难真正学会"
              : (edge.kind === "soft" ? "建议先学：先了解前者有助于更快上手"
                : (edge.kind === "anchor" ? "这是阶段之间的连接" : "相关知识点，不是前置要求"))}</div>`, point.x, point.y);
          return;
        }
        this.setHoverState(null, null);
      } else {
        const hit = this.hitTree(point.x, point.y);
        if (hit) {
          this.setHoverState(hit.item.key, null);
          if (hit.type === "toggle") {
            this.showTip(hit.item.key, `<div class="t-head">${hit.item.collapsed ? `点击展开 ${hit.item.childCount} 个知识点` : "点击收起这个分支"}</div>
              <div class="t-sum">${esc(hit.item.label)} · 单击节点查看详情，右键更多操作</div>`, point.x, point.y);
          } else if (hit.type === "item") {
            const item = hit.item;
            if (item.isRef) {
              this.showTip(item.key, `<div class="t-head">↗ ${esc(item.label)}（重复出现的知识点）</div>
                <div class="t-sum">这个知识点在别处已经出现，点一下直接跳过去；双击则以它为起点重新展开。</div>`, point.x, point.y);
            } else if (item.isExampleNode) {
              this.showTip(item.key, `<div class="t-head">${esc(item.label)}</div>
                <div class="t-sub">零基础示例路线</div>
                <div class="t-sum">${esc(item.summary || item.sub)}<br><span style="color:var(--accent)">点一下用这个示例开始学习</span></div>`, point.x, point.y);
            } else if (this.byId[item.id]) {
              const node = this.byId[item.id];
              const meta = STATUS_META[statusOf(node)] || STATUS_META.unstarted;
              this.showTip(item.key, `<div class="t-head">${esc(node.name)}</div>
                <div class="t-sub">${esc(this.domainNames[node.domain] || node.domain)} · ${LAYER_NAME[node.layer] || ""} · ${meta.label}</div>
                <div class="t-sum">${esc(node.summary)}<br><span style="color:var(--accent)">点一下看讲解 · 双击展开学习树</span></div>`, point.x, point.y);
            } else {
              this.showTip(item.key, `<div class="t-head">${esc(item.label)}</div><div class="t-sum">${esc(item.sub)}</div>`, point.x, point.y);
            }
          } else {
            this.showTip(hit.item.key, `<div class="t-head">${esc(hit.item.label)}</div><div class="t-sum">${esc(hit.item.sub || "")}</div>`, point.x, point.y);
          }
          return;
        }
        const edge = this.hitTreeEdge(point.x, point.y);
        if (edge) {
          this.setHoverState(null, edge);
          const a = this.treeLayout.byKey[edge.fromKey];
          const b = this.treeLayout.byKey[edge.toKey];
          const label = edge.strength === "anchor" ? "阶段连接" : (edge.strength === "hard" ? "必须先学" : "建议先学");
          const key = `TE:${edge.fromKey}->${edge.toKey}`;
          this.showTip(key, `<div class="t-head">${esc(a.label)} ${this.state.treeDir === "back" ? "← 依赖" : "→ 解锁"} ${esc(b.label)}</div>
            <div class="t-sub">关系：${label}</div>`, point.x, point.y);
          return;
        }
        this.setHoverState(null, null);
      }
    });
    window.addEventListener("mouseup", () => {
      const wasDragging = !!this.dragNode;
      this.dragNode = null;
      this.pan = null;
      cv.classList.remove("dragging");
      if (wasDragging) this.emitChange();
    });
    cv.addEventListener("click", event => {
      if (this.moved) return;
      const point = this.mousePos(event);
      if (this.state.mode === "graph") {
        const gn = this.hitGraph(point.x, point.y);
        if (!gn) {
          if (this.state.pathPickFrom) { this.state.pathPickFrom = null; this.emitChange(); }
          return;
        }
        if (this.state.pathPickFrom && !gn.isAnchor) {
          // 右键「📍 两点寻路」后左键点终点：先取起点并清空横幅状态，再执行寻路
          const from = this.state.pathPickFrom;
          this.state.pathPickFrom = null;
          if (from !== gn.id) {
            this.runPathTrace(from, gn.id);
          } else {
            this.selectNode(gn.id, { center: false });
            this.emitChange();
          }
        } else if (event.shiftKey && this.state.sel && !this.state.sel.startsWith("ANCHOR:") && !gn.isAnchor && this.state.sel !== gn.id) {
          this.runPathTrace(this.state.sel, gn.id);
        } else if (gn.isAnchor) {
          // 寻路待选终点时点到锚点：仍清空状态，避免顶部横幅卡住
          if (this.state.pathPickFrom) this.state.pathPickFrom = null;
          this.selectNode(gn.id, { center: false });
          if (typeof this.opts.onAnchor === "function") this.opts.onAnchor(gn.anchor);
        } else {
          this.selectNode(gn.id, { center: false });
        }
      } else {
        const hit = this.hitTree(point.x, point.y);
        if (!hit) return;
        const item = hit.item;
        if (hit.type === "leaf-expand") {
          this.state.sel = item.id;
          if (typeof this.opts.onLeafExpand === "function") this.opts.onLeafExpand(item.id, this.byId[item.id]);
          return;
        }
        if (hit.type === "toggle" || item.isStep) {
          const key = item.key;
          if (this.state.treeCollapsed.has(key)) this.state.treeCollapsed.delete(key);
          else this.state.treeCollapsed.add(key);
          this.buildTreeLayout();
          this.emitChange();
          this.requestDraw();
          return;
        }
        if (item.isRef) {
          const primary = this.treeLayout.primaryById[item.id];
          if (primary) {
            this.state.treePulseId = item.id;
            this.state.treePulseUntil = performance.now() + 1400;
            this.focusWorld(primary.x, primary.y, Math.max(this.view.k, 0.9));
          }
          if (this.byId[item.id]) {
            this.state.sel = item.id;
            if (typeof this.opts.onSelect === "function") this.opts.onSelect(item.id, this.byId[item.id]);
          }
          return;
        }
        if (item.isExampleNode || (item.isAnchor && item.isExample)) {
          if (typeof this.opts.onExampleClick === "function") this.opts.onExampleClick(item);
          return;
        }
        if (item.isAnchor) {
          this.state.sel = item.id;
          if (typeof this.opts.onAnchor === "function") this.opts.onAnchor(item.anchor);
          return;
        }
        if (this.byId[item.id]) this.selectNode(item.id, { center: false });
      }
    });
    cv.addEventListener("dblclick", event => {
      const point = this.mousePos(event);
      if (this.state.mode === "graph") {
        const gn = this.hitGraph(point.x, point.y);
        if (gn) this.openTree(gn.id, { smartInitial: false, depth: 3 });
      } else {
        const hit = this.hitTree(point.x, point.y);
        if (hit && hit.item && !hit.item.isRef && !hit.item.isStep) {
          const item = hit.item;
          if (item.hasChildren || this.treeLayout.items.some(child => child.depth > item.depth
            && String(child.key).startsWith(item.key + "/"))) {
            if (this.state.treeCollapsed.has(item.key)) this.state.treeCollapsed.delete(item.key);
            else this.state.treeCollapsed.add(item.key);
            this.buildTreeLayout();
            this.emitChange();
            this.requestDraw();
          }
        }
      }
    });
    cv.addEventListener("wheel", event => {
      event.preventDefault();
      this.animView = null;
      const point = this.mousePos(event);
      const before = { x: this.wx(point.x), y: this.wy(point.y) };
      const k = Math.min(3.6, Math.max(0.16, this.view.k * (event.deltaY < 0 ? 1.15 : 0.87)));
      this.view.k = k;
      this.view.x = point.x - before.x * k;
      this.view.y = point.y - before.y * k;
      this.requestDraw();
    }, { passive: false });
  }

  // ======================================================================
  // Search / zoom / misc
  // ======================================================================
  search(query, limit = 14) {
    const q = String(query || "").trim().toLowerCase();
    if (!q) return [];
    const tokens = q.split(/\s+/).filter(Boolean);
    const scored = [];
    for (const entry of this._searchIndex) {
      if (!tokens.every(tok => entry.haystack.includes(tok))) continue;
      let score = 0;
      if (entry.id === q || entry.name === q) score += 1000;
      else if (entry.name.startsWith(q) || entry.aliases.some(a => a === q || a.startsWith(q))) score += 520;
      else if (entry.name.includes(q) || entry.aliases.some(a => a.includes(q))) score += 260;
      else if (entry.id.includes(q) || entry.domainName.includes(q)) score += 120;
      else score += 40;
      if (entry.node._in_goal) score += 90;
      score += Math.min(60, (Number(entry.node.hub) || 0) * 1.5);
      scored.push({ node: entry.node, score });
    }
    scored.sort((a, b) => b.score - a.score || (Number(b.node.hub) || 0) - (Number(a.node.hub) || 0));
    return scored.slice(0, limit).map(item => item.node);
  }

  zoomIn() {
    const k = Math.min(3.6, this.view.k * 1.28);
    this.animateTo({ k, x: this.W / 2 - this.wx(this.W / 2) * k, y: this.H / 2 - this.wy(this.H / 2) * k }, 180);
  }

  zoomOut() {
    const k = Math.max(0.16, this.view.k * 0.78);
    this.animateTo({ k, x: this.W / 2 - this.wx(this.W / 2) * k, y: this.H / 2 - this.wy(this.H / 2) * k }, 180);
  }

  unpinAll() {
    for (const gn of this.gNodes) { gn.fx = null; gn.fy = null; }
    this.simAlpha = 0.45;
    this.ensureLoop();
  }

  hasPinned() {
    return this.gNodes.some(gn => gn.fx !== null);
  }

  refreshProgress(nodeId, progress) {
    const node = this.byId[nodeId];
    if (!node) return;
    node._progress = progress;
    this._recomputeLearningCache();
    this.requestDraw();
  }

  refreshFlags(nodeId, flags = {}) {
    const node = this.byId[nodeId];
    if (!node) return;
    if (flags._has_note != null) node._has_note = flags._has_note;
    if (flags._msg_count != null) node._msg_count = flags._msg_count;
    this.requestDraw();
  }

  setNodeFlagsFromGraph() {
    this.requestDraw();
  }

  emitChange() {
    if (typeof this.opts.onChange === "function") {
      this.opts.onChange(this.getViewState());
    }
  }

  getViewState() {
    return {
      mode: this.state.mode,
      scope: this.state.scope,
      sel: this.state.sel,
      traceKind: this.state.traceKind,
      traceDir: this.state.traceDir,
      traceDepth: this.state.traceDepth,
      hardOnly: this.state.hardOnly,
      treeRoot: this.state.treeRoot,
      treeStyle: this.state.treeStyle,
      treeDir: this.state.treeDir,
      treeHistory: this.state.treeHistory.slice(),
      treeUnique: this.treeLayout.uniqueCount,
      treeDepth: this.treeLayout.maxDepth,
      hiNodes: this.state.hiNodes ? this.state.hiNodes.size : 0,
      pathPickFrom: this.state.pathPickFrom,
      pathResult: this.state.pathResult ? {
        kind: this.state.pathResult.kind,
        mainPath: this.state.pathResult.mainPath.slice(),
        low: this.state.pathResult.low,
        high: this.state.pathResult.high,
        count: this.state.pathResult.nodes.size,
      } : null,
      chainOrder: this.state.chainOrder.slice(),
      selectedNode: this.state.sel && this.byId[this.state.sel] ? this.byId[this.state.sel] : null,
    };
  }

  destroy() {
    if (this.rafId) cancelAnimationFrame(this.rafId);
    this.rafId = null;
  }
}
