/**
 * api.js —— knet-agent REST + SSE 客户端。
 *
 * 使用 fetch + ReadableStream 手动解析 SSE 帧，兼容：
 * - `event: xxx` / 多行 `data:`；
 * - 任意分块粘包、`\r\n`；
 * - 服务端在 SSE 之前返回 JSON 错误。
 */

export class ApiError extends Error {
  constructor(message, status = 0, payload = null) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.payload = payload;
  }
}

export function escapeHtml(value) {
  return String(value == null ? "" : value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

async function readJson(response) {
  const text = await response.text();
  if (!text) return {};
  try {
    return JSON.parse(text);
  } catch (error) {
    throw new ApiError(`响应不是合法 JSON：${text.slice(0, 160)}`, response.status);
  }
}

async function request(method, path, body, options = {}) {
  const init = {
    method,
    headers: { Accept: "application/json" },
    cache: "no-store",
    signal: options.signal,
  };
  if (body !== undefined) {
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    throw new ApiError(`网络请求失败：${error.message}`, 0);
  }
  const payload = await readJson(response);
  if (!response.ok) {
    throw new ApiError(payload.error || payload.message || `HTTP ${response.status}`, response.status, payload);
  }
  return payload;
}

/**
 * 流式 POST，解析 SSE 帧。
 * @returns {Promise<object|null>} done 事件的数据
 */
export async function streamSSE(path, body, handlers = {}) {
  let response;
  try {
    response = await fetch(path, {
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify(body || {}),
      cache: "no-store",
      signal: handlers.signal,
    });
  } catch (error) {
    if (error.name === "AbortError") throw error;
    throw new ApiError(`网络请求失败：${error.message}`, 0);
  }
  if (!response.ok) {
    const payload = await readJson(response);
    throw new ApiError(payload.error || `HTTP ${response.status}`, response.status, payload);
  }
  if (!response.body) throw new ApiError("浏览器不支持流式响应", 0);

  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  let donePayload = null;

  const handleFrame = (frame) => {
    if (!frame.trim()) return;
    let event = "message";
    const dataLines = [];
    for (const rawLine of frame.split(/\r?\n/)) {
      if (!rawLine || rawLine.startsWith(":")) continue;
      if (rawLine.startsWith("event:")) {
        event = rawLine.slice(6).trim();
      } else if (rawLine.startsWith("data:")) {
        dataLines.push(rawLine.slice(5).replace(/^ /, ""));
      }
    }
    if (!dataLines.length) return;
    const rawData = dataLines.join("\n");
    let data = rawData;
    try {
      data = JSON.parse(rawData);
    } catch {
      // 允许纯文本事件
    }
    switch (event) {
      case "stage":
        handlers.onStage?.(data);
        break;
      case "meta":
        handlers.onMeta?.(data);
        break;
      case "delta":
        handlers.onDelta?.(typeof data === "string" ? data : (data.text || ""));
        break;
      case "thinking":
        handlers.onThinking?.(typeof data === "string" ? data : (data.text || ""));
        break;
      case "cached":
        handlers.onCached?.(data);
        break;
      case "done":
        donePayload = data;
        handlers.onDone?.(data);
        break;
      case "error": {
        const message = typeof data === "string" ? data : (data.message || "流式请求失败");
        const error = new ApiError(message, 200, data);
        handlers.onError?.(error);
        throw error;
      }
      default:
        handlers.onMessage?.(event, data);
    }
  };

  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let separator = buffer.match(/\r?\n\r?\n/);
      while (separator && separator.index !== undefined) {
        const frame = buffer.slice(0, separator.index);
        buffer = buffer.slice(separator.index + separator[0].length);
        handleFrame(frame);
        separator = buffer.match(/\r?\n\r?\n/);
      }
    }
    buffer += decoder.decode();
    if (buffer.trim()) handleFrame(buffer);
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // ignore
    }
  }
  return donePayload;
}

const encode = (value) => encodeURIComponent(String(value));

export const api = {
  getHealth: () => request("GET", "/api/health"),
  getConfig: () => request("GET", "/api/config"),
  saveConfig: (payload) => request("PUT", "/api/config", payload),
  testConfig: (payload) => request("POST", "/api/config/test", payload),
  getGraph: () => request("GET", "/api/graph"),
  getGoals: () => request("GET", "/api/goals"),
  getGoal: (goalId) => request("GET", `/api/goals/${encode(goalId)}`),
  getGoalGraph: (goalId) => request("GET", `/api/goals/${encode(goalId)}/graph`),
  deleteGoal: (goalId) => request("DELETE", `/api/goals/${encode(goalId)}`),
  getGoalMessages: (goalId, focusNodeId = "") =>
    request("GET", `/api/goals/${encode(goalId)}/messages${focusNodeId ? `?focus_node_id=${encode(focusNodeId)}` : ""}`),
  clearGoalMessages: (goalId) => request("DELETE", `/api/goals/${encode(goalId)}/messages`),
  undoBatch: (goalId, batchId = "") =>
    request("POST", `/api/goals/${encode(goalId)}/undo`, batchId ? { batch_id: batchId } : {}),
  patchGoal: (goalId, payload) => request("PATCH", `/api/goals/${encode(goalId)}`, payload),
  deleteGoalNode: (goalId, nodeId) =>
    request("DELETE", `/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}`),
  patchGoalNode: (goalId, nodeId, payload) =>
    request("PATCH", `/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}`, payload),
  attachNode: (goalId, nodeId, stepCode = "") =>
    request("POST", `/api/goals/${encode(goalId)}/nodes/attach`, { node_id: nodeId, step_code: stepCode }),
  getNodeState: (goalId, nodeId) =>
    request("GET", `/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}/state`),
  deleteChat: (goalId, nodeId) =>
    request("DELETE", `/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}/chat`),
  updateProgress: (goalId, nodeId, payload) =>
    request("PUT", `/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}/progress`, payload),
  saveNote: (goalId, nodeId, payload) =>
    request("PUT", `/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}/note`, payload),
  appendNote: (goalId, nodeId, snippetMd) =>
    request("POST", `/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}/note/append`, { snippet_md: snippetMd }),
  exportUrl: (goalId) => `/api/goals/${encode(goalId)}/export/markdown`,
  backupExportUrl: () => "/api/backup/export",
  importBackup: (backup, mode = "merge") => request("POST", "/api/backup/import", { backup, mode }),

  streamWorkspaceChat: (payload, handlers) => streamSSE("/api/workspace/chat", payload, handlers),
  streamGenerateGoal: (payload, handlers) => streamSSE("/api/goals/generate", payload, handlers),
  streamExpand: (goalId, payload, handlers) =>
    streamSSE(`/api/goals/${encode(goalId)}/expand`, payload, handlers),
  streamChat: (goalId, nodeId, payload, handlers) =>
    streamSSE(`/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}/chat`, payload, handlers),
  streamStudyGuide: (goalId, nodeId, payload, handlers) =>
    streamSSE(`/api/goals/${encode(goalId)}/nodes/${encode(nodeId)}/study-guide`, payload, handlers),
};
