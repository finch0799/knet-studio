#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Agent Provider：OpenAI 兼容 / Anthropic 兼容 SSE + 内置 Demo 启发式模式。

设计要点：
- 只用 urllib.request + json，无第三方依赖；
- 所有模型输出都经过 `extract_json` 容错解析（Markdown 围栏、前后解释、尾逗号）；
- 未配置 API Key 时自动回落到 Demo，保证零门槛可运行；
- 配置文件默认 `workspace/config.json`，API Key 对外永远脱敏；
- 绝不读取用户家目录下的 `.credentials.yaml` / `.env` 等外部凭据文件。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator

from . import prompts
from .graph_engine import DOMAIN_KEYWORDS, DOMAINS, REL_TYPES

DEFAULT_CONFIG = {
    "provider": "demo",
    "base_url": "",
    "api_key": "",
    "model": "",
    "temperature": 0.4,
    "thinking_mode": "auto",
    "service_keys": {},
}
PROVIDERS = ("demo", "openai", "anthropic")
THINKING_MODES = ("off", "auto", "low", "medium", "high")
ANTHROPIC_THINKING_BUDGETS = {"low": 1024, "medium": 4096, "high": 10000}

DEFAULT_BASE_URLS = {
    "openai": "https://api.openai.com/v1",
    "anthropic": "https://api.anthropic.com",
}
DEFAULT_MODELS = {
    "openai": "gpt-4o-mini",
    "anthropic": "claude-3-5-sonnet-latest",
}


def detect_service_id(provider: str, base_url: str = "") -> str:
    """根据 provider 与 base_url 识别前端服务商卡片槽位。"""
    p = str(provider or "demo").strip().lower()
    base = str(base_url or "").strip().lower()
    if p == "demo":
        return "demo"
    if p == "anthropic":
        return "anthropic"
    if "deepseek" in base:
        return "deepseek"
    if "openai.com" in base:
        return "openai"
    if "localhost" in base or "127.0.0.1" in base or "0.0.0.0" in base:
        return "ollama"
    if p == "openai":
        return "custom" if base else "demo"
    return "demo"


class ProviderError(RuntimeError):
    """外部模型调用失败（网络 / 鉴权 / 响应格式）。"""


# ---------------------------------------------------------------------------
# 配置
# ---------------------------------------------------------------------------
class ConfigStore:
    def __init__(self, path: str | Path):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def load(self) -> dict:
        config = dict(DEFAULT_CONFIG)
        config["service_keys"] = {}
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in DEFAULT_CONFIG:
                        if key in data and data[key] is not None:
                            config[key] = data[key]
            except (ValueError, OSError):
                pass
        config["provider"] = str(config.get("provider") or "demo").lower()
        if config["provider"] not in PROVIDERS:
            config["provider"] = "demo"
        config["thinking_mode"] = str(config.get("thinking_mode") or "auto").lower()
        if config["thinking_mode"] not in THINKING_MODES:
            config["thinking_mode"] = "auto"
        try:
            config["temperature"] = max(0.0, min(2.0, float(config.get("temperature", 0.4))))
        except (TypeError, ValueError):
            config["temperature"] = 0.4
        for key in ("base_url", "api_key", "model"):
            config[key] = str(config.get(key) or "").strip()
        raw_keys = config.get("service_keys")
        service_keys: dict[str, str] = {}
        if isinstance(raw_keys, dict):
            for k, v in raw_keys.items():
                name = str(k or "").strip().lower()
                val = str(v or "").strip()
                if name and val and name != "demo":
                    service_keys[name] = val
        svc = detect_service_id(config["provider"], config["base_url"])
        if config["api_key"] and svc not in ("demo", "ollama") and svc not in service_keys:
            service_keys[svc] = config["api_key"]
        config["service_keys"] = service_keys
        return config

    def save(self, config: dict) -> dict:
        service_keys = {
            str(k).strip().lower(): str(v).strip()
            for k, v in (config.get("service_keys") or {}).items()
            if str(k).strip() and str(v).strip() and str(k).strip().lower() != "demo"
        }
        clean = {
            "provider": config.get("provider", "demo"),
            "base_url": str(config.get("base_url") or "").strip(),
            "api_key": str(config.get("api_key") or "").strip(),
            "model": str(config.get("model") or "").strip(),
            "temperature": float(config.get("temperature", 0.4)),
            "thinking_mode": str(config.get("thinking_mode") or "auto").lower()
                if str(config.get("thinking_mode") or "auto").lower() in THINKING_MODES else "auto",
            "service_keys": service_keys,
        }
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(clean, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.path)
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass
        return clean

    def update(self, payload: dict) -> dict:
        current = self.load()
        prev_service = detect_service_id(current["provider"], current["base_url"])
        service_keys = dict(current.get("service_keys") or {})
        provider = str(payload.get("provider", current["provider"])).lower()
        if provider in PROVIDERS:
            current["provider"] = provider
        if "base_url" in payload:
            current["base_url"] = str(payload.get("base_url") or "").strip()
        if "model" in payload:
            current["model"] = str(payload.get("model") or "").strip()
        if "temperature" in payload:
            try:
                current["temperature"] = max(0.0, min(2.0, float(payload["temperature"])))
            except (TypeError, ValueError):
                pass
        explicit_service = str(payload.get("service") or "").strip().lower()
        active_service = detect_service_id(current["provider"], current["base_url"])
        target_service = explicit_service or active_service

        if payload.get("clear_all_keys"):
            service_keys.clear()
            current["api_key"] = ""
        elif payload.get("clear_api_key"):
            clear_target = explicit_service or prev_service
            service_keys.pop(clear_target, None)
            if clear_target == active_service or not explicit_service:
                current["api_key"] = ""
        else:
            new_key = ""
            if "api_key" in payload:
                key = str(payload.get("api_key") or "").strip()
                if key and "****" not in key and key != "__KEEP__":
                    new_key = key
            if new_key:
                current["api_key"] = new_key
                if target_service not in ("demo", "ollama"):
                    service_keys[target_service] = new_key
            elif target_service != prev_service:
                # 切换服务商时只取该服务商自己的 Key 槽位，避免跨服务商串 Key
                current["api_key"] = "" if target_service in ("demo", "ollama") else service_keys.get(target_service, "")
            elif target_service not in ("demo", "ollama") and not current["api_key"] and target_service in service_keys:
                current["api_key"] = service_keys[target_service]

        current["service_keys"] = service_keys
        if "thinking_mode" in payload:
            mode = str(payload.get("thinking_mode") or "auto").lower()
            if mode not in THINKING_MODES:
                raise ValueError(f"非法思考模式：{mode}")
            current["thinking_mode"] = mode
        return self.save(current)

    @staticmethod
    def mask_key(key: str) -> str:
        key = str(key or "")
        if not key:
            return ""
        if len(key) <= 8:
            return "****" + key[-2:]
        return f"{key[:3]}****{key[-4:]}"

    def public(self, catalog_size: int = 0, db_counts: dict | None = None) -> dict:
        config = self.load()
        effective = effective_provider(config)
        service = detect_service_id(config["provider"], config["base_url"])
        saved_services = {
            svc: self.mask_key(key)
            for svc, key in (config.get("service_keys") or {}).items()
            if key
        }
        out = {
            "provider": config["provider"],
            "effective_provider": effective,
            "service": service,
            "base_url": config["base_url"],
            "model": config["model"] or DEFAULT_MODELS.get(effective, ""),
            "temperature": config["temperature"],
            "thinking_mode": config.get("thinking_mode", "auto"),
            "thinking_modes": list(THINKING_MODES),
            "api_key": self.mask_key(config["api_key"]),
            "has_api_key": bool(config["api_key"]),
            "saved_services": saved_services,
            "base_nodes": catalog_size,
        }
        if db_counts:
            out["db"] = db_counts
        return out


def effective_provider(config: dict) -> str:
    provider = str(config.get("provider") or "demo").lower()
    if provider not in ("openai", "anthropic"):
        return "demo"
    if config.get("api_key"):
        return provider
    base_url = str(config.get("base_url") or "").lower()
    if provider == "openai" and ("localhost" in base_url or "127.0.0.1" in base_url or "0.0.0.0" in base_url):
        return provider
    return "demo"


# ---------------------------------------------------------------------------
# JSON 容错解析
# ---------------------------------------------------------------------------
def _balanced_json_slice(text: str) -> str | None:
    """从第一个 { 或 [ 开始，找到字符串感知的配平结束位置。"""
    start = None
    for index, char in enumerate(text):
        if char in "{[":
            start = index
            break
    if start is None:
        return None
    depth = 0
    in_string = False
    escape = False
    for index in range(start, len(text)):
        char = text[index]
        if in_string:
            if escape:
                escape = False
            elif char == "\\":
                escape = True
            elif char == '"':
                in_string = False
            continue
        if char == '"':
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                return text[start:index + 1]
    return None


def _try_json(text: str) -> Any | None:
    text = text.strip().lstrip("\ufeff")
    if not text:
        return None
    attempts = [text]
    sliced = _balanced_json_slice(text)
    if sliced and sliced != text:
        attempts.append(sliced)
    for attempt in attempts:
        try:
            return json.loads(attempt)
        except (ValueError, TypeError):
            fixed = re.sub(r",\s*([}\]])", r"\1", attempt)
            if fixed != attempt:
                try:
                    return json.loads(fixed)
                except (ValueError, TypeError):
                    pass
    return None


def extract_json(text: str) -> Any | None:
    """从模型输出中提取 JSON：支持 ```json 围栏、前后解释、尾逗号。"""
    if not text:
        return None
    text = str(text).strip().lstrip("\ufeff")
    candidates: list[str] = []
    for match in re.finditer(r"```(?:json|JSON)?\s*\n?([\s\S]*?)```", text):
        block = match.group(1).strip()
        if block:
            candidates.append(block)
    candidates.append(text)
    sliced = _balanced_json_slice(text)
    if sliced:
        candidates.append(sliced)
    for candidate in candidates:
        parsed = _try_json(candidate)
        if isinstance(parsed, (dict, list)):
            return parsed
    return None


# ---------------------------------------------------------------------------
# SSE 解析（可独立单元测试，无需网络）
# ---------------------------------------------------------------------------
def _decode_line(raw: Any) -> str:
    if isinstance(raw, bytes):
        return raw.decode("utf-8", errors="replace")
    return str(raw)


def iter_sse_events(lines: Iterable[Any]) -> Iterator[tuple[str, str]]:
    """把 SSE 行流解析为 `(event, data)`；兼容多行 data 与分块粘包。"""
    event = "message"
    data_lines: list[str] = []
    for raw in lines:
        line = _decode_line(raw).rstrip("\r\n")
        if line == "":
            if data_lines:
                yield event, "\n".join(data_lines)
            event = "message"
            data_lines = []
            continue
        if line.startswith(":"):
            continue
        if line.startswith("event:"):
            event = line[len("event:"):].strip()
        elif line.startswith("data:"):
            data_lines.append(line[len("data:"):].lstrip())
    if data_lines:
        yield event, "\n".join(data_lines)


def _json_or_none(data: str) -> dict | None:
    try:
        value = json.loads(data)
        return value if isinstance(value, dict) else None
    except (ValueError, TypeError):
        return None


def parse_openai_sse_events(lines: Iterable[Any]) -> Iterator[tuple[str, str]]:
    """解析 OpenAI 兼容流，产出 `("thinking"|"text", 增量)`。"""
    for _event, data in iter_sse_events(lines):
        if data.strip() == "[DONE]":
            break
        payload = _json_or_none(data)
        if payload is None:
            continue
        if payload.get("error"):
            message = payload["error"]
            if isinstance(message, dict):
                message = message.get("message") or json.dumps(message, ensure_ascii=False)
            raise ProviderError(f"模型返回错误：{message}")
        choices = payload.get("choices") or []
        if not choices:
            continue
        choice = choices[0] or {}
        delta = choice.get("delta") or {}
        reasoning = delta.get("reasoning_content")
        if reasoning is None:
            reasoning = delta.get("reasoning")
        if reasoning:
            yield "thinking", str(reasoning)
        text = delta.get("content")
        if text is None:
            message = choice.get("message") or {}
            text = message.get("content") if isinstance(message, dict) else None
        if text:
            yield "text", str(text)


def parse_openai_sse(lines: Iterable[Any]) -> Iterator[str]:
    """向后兼容：只产出正文文本增量。"""
    for kind, text in parse_openai_sse_events(lines):
        if kind == "text":
            yield text


def parse_anthropic_sse_events(lines: Iterable[Any]) -> Iterator[tuple[str, str]]:
    """解析 Anthropic 流，产出 `("thinking"|"text", 增量)`。"""
    for event, data in iter_sse_events(lines):
        payload = _json_or_none(data)
        if payload is None:
            continue
        kind = payload.get("type") or event
        if kind == "error" or payload.get("error"):
            err = payload.get("error")
            if isinstance(err, dict):
                err = err.get("message") or json.dumps(err, ensure_ascii=False)
            raise ProviderError(f"Anthropic 返回错误：{err}")
        if kind == "content_block_delta":
            delta = payload.get("delta") or {}
            if delta.get("type") == "thinking_delta" or delta.get("thinking"):
                thinking = delta.get("thinking") or ""
                if thinking:
                    yield "thinking", str(thinking)
                continue
            text = delta.get("text")
            if text:
                yield "text", str(text)
        elif kind == "content_block_start":
            block = payload.get("content_block") or {}
            text = block.get("text")
            if text:
                yield "text", str(text)


def parse_anthropic_sse(lines: Iterable[Any]) -> Iterator[str]:
    """向后兼容：只产出正文文本增量。"""
    for kind, text in parse_anthropic_sse_events(lines):
        if kind == "text":
            yield text


def _stream_response(response, parser: Callable[[Iterable[Any]], Iterator[str]]) -> Iterator[str]:
    try:
        yield from parser(response)
    finally:
        try:
            response.close()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# HTTP Provider
# ---------------------------------------------------------------------------
class HttpLLMProvider:
    def __init__(self, config: dict, timeout: float = 90.0):
        self.config = config
        self.kind = config.get("provider", "openai")
        self.api_key = str(config.get("api_key") or "")
        self.base_url = str(config.get("base_url") or DEFAULT_BASE_URLS.get(self.kind, "")).rstrip("/")
        self.model = str(config.get("model") or DEFAULT_MODELS.get(self.kind, ""))
        self.temperature = float(config.get("temperature", 0.4))
        self.thinking_mode = str(config.get("thinking_mode") or "auto").lower()
        if self.thinking_mode not in THINKING_MODES:
            self.thinking_mode = "auto"
        self.timeout = timeout

    @property
    def thinking_enabled(self) -> bool:
        return self.thinking_mode in ("low", "medium", "high")

    # ------------------------------------------------------------------ urls
    def _url(self) -> str:
        base = self.base_url
        if self.kind == "anthropic":
            if base.endswith("/messages"):
                return base
            if base.endswith("/v1"):
                return base + "/messages"
            return base + "/v1/messages"
        if base.endswith("/chat/completions"):
            return base
        if base.endswith("/v1"):
            return base + "/chat/completions"
        return base + "/v1/chat/completions"

    def _headers(self, stream: bool = True) -> dict:
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream" if stream else "application/json",
            "User-Agent": "knet-agent/1.0",
        }
        if self.kind == "anthropic":
            if self.api_key:
                headers["x-api-key"] = self.api_key
            headers["anthropic-version"] = "2023-06-01"
        else:
            if self.api_key:
                headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def _payload(self, messages: list[dict], stream: bool, max_tokens: int,
                 include_thinking: bool = True) -> dict:
        if self.kind == "anthropic":
            system_parts = [m["content"] for m in messages if m.get("role") == "system"]
            chat_messages = [
                {"role": m["role"], "content": m["content"]}
                for m in messages
                if m.get("role") in ("user", "assistant")
            ]
            payload = {
                "model": self.model,
                "messages": chat_messages,
                "max_tokens": max_tokens,
                "temperature": self.temperature,
                "stream": stream,
            }
            if system_parts:
                payload["system"] = "\n\n".join(system_parts)
            if include_thinking and self.thinking_enabled:
                budget = ANTHROPIC_THINKING_BUDGETS.get(self.thinking_mode, 4096)
                payload["thinking"] = {"type": "enabled", "budget_tokens": budget}
                payload["max_tokens"] = max(max_tokens, budget + 1024)
                payload["temperature"] = 1
            return payload
        payload = {
            "model": self.model,
            "messages": messages,
            "temperature": self.temperature,
            "max_tokens": max_tokens,
            "stream": stream,
        }
        if include_thinking and self.thinking_enabled:
            payload["reasoning_effort"] = self.thinking_mode
        return payload

    def _open(self, messages: list[dict], stream: bool, max_tokens: int = 4096,
              include_thinking: bool = True):
        body = json.dumps(
            self._payload(messages, stream, max_tokens, include_thinking),
            ensure_ascii=False,
        ).encode("utf-8")
        request = urllib.request.Request(self._url(), data=body, headers=self._headers(stream=stream), method="POST")
        try:
            return urllib.request.urlopen(request, timeout=self.timeout)
        except urllib.error.HTTPError as exc:
            try:
                detail = exc.read().decode("utf-8", errors="replace")[:800]
            except Exception:
                detail = ""
            # 不支持 reasoning_effort / thinking 的网关：自动去掉扩展字段重试一次
            if include_thinking and self.thinking_enabled and exc.code in (400, 422):
                return self._open(messages, stream, max_tokens, include_thinking=False)
            raise ProviderError(f"HTTP {exc.code}：{detail or exc.reason}") from exc
        except urllib.error.URLError as exc:
            raise ProviderError(f"无法连接模型服务：{exc.reason}") from exc
        except TimeoutError as exc:
            raise ProviderError("连接模型服务超时") from exc

    # --------------------------------------------------------------- stream
    def stream_events(self, messages: list[dict], max_tokens: int = 4096) -> Iterator[tuple[str, str]]:
        response = self._open(messages, stream=True, max_tokens=max_tokens)
        parser = parse_anthropic_sse_events if self.kind == "anthropic" else parse_openai_sse_events
        content_type = (response.headers.get("Content-Type") or "").lower()
        if "text/event-stream" not in content_type:
            try:
                raw = response.read().decode("utf-8", errors="replace")
            finally:
                response.close()
            payload = _json_or_none(raw)
            if payload:
                text = _extract_non_stream_text(payload, self.kind)
                if text:
                    yield "text", text
                    return
            raise ProviderError(f"模型返回了非 SSE 响应：{raw[:300]}")
        try:
            yield from parser(response)
        finally:
            try:
                response.close()
            except Exception:
                pass

    def stream_text(self, messages: list[dict], max_tokens: int = 4096) -> Iterator[str]:
        for kind, text in self.stream_events(messages, max_tokens=max_tokens):
            if kind == "text":
                yield text

    def _events(self, messages: list[dict], max_tokens: int = 4096) -> Iterator[tuple[str, str]]:
        """保留旧测试/旧调用方对 stream_text 的猴子补丁兼容。"""
        if "stream_text" in self.__dict__:
            for text in self.stream_text(messages, max_tokens=max_tokens):
                yield "text", text
            return
        yield from self.stream_events(messages, max_tokens=max_tokens)

    def complete_text(self, messages: list[dict], max_tokens: int = 4096) -> str:
        return "".join(self.stream_text(messages, max_tokens=max_tokens))

    # ---------------------------------------------------------- structured
    def generate_goal(
        self,
        *,
        title: str,
        prompt: str,
        user_background: str,
        depth: str,
        catalog: str,
        on_delta: Callable[[str], None] | None = None,
        on_stage: Callable[[str, str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> dict:
        messages = prompts.goal_generation_messages(title, prompt, user_background, depth, catalog)
        if on_stage:
            on_stage("call_model", "已提交结构化扩散协议，等待模型返回 JSON…")
        chunks: list[str] = []
        for kind, text in self._events(messages, max_tokens=6000):
            if kind == "thinking":
                if on_thinking:
                    on_thinking(text)
                continue
            chunks.append(text)
            if on_delta:
                on_delta(text)
        raw = "".join(chunks)
        data = extract_json(raw)
        if not isinstance(data, dict):
            # 一次温和的修复重试
            repair_messages = messages + [
                {"role": "user", "content": "上次输出无法解析为 JSON。请只输出合法 JSON，不要任何解释或 Markdown 围栏。"}
            ]
            raw2 = self.complete_text(repair_messages, max_tokens=6000)
            data = extract_json(raw2)
        if not isinstance(data, dict):
            raise ProviderError("模型未返回可解析的 JSON 结构，请检查模型是否支持严格 JSON 输出")
        return data

    def route_intent(
        self,
        *,
        message: str,
        active_goal: dict | None,
        focus_node: dict | None,
        goals: list[dict],
        catalog: str,
        history: list[dict] | None = None,
    ) -> dict:
        messages = prompts.route_intent_messages(
            message,
            active_goal=active_goal,
            focus_node=focus_node,
            goals=goals,
            catalog=catalog,
            history=history,
        )
        raw = self.complete_text(messages, max_tokens=1200)
        data = extract_json(raw)
        if not isinstance(data, dict):
            repair = messages + [{"role": "user", "content": "只输出合法 JSON，不要 Markdown。"}]
            data = extract_json(self.complete_text(repair, max_tokens=1200))
        if not isinstance(data, dict):
            raise ProviderError("意图路由未返回可解析 JSON")
        return data

    def expand_node(
        self,
        *,
        node: dict,
        goal: dict,
        context: dict,
        operator: str,
        instruction: str,
        count: int,
        catalog: str,
        on_delta: Callable[[str], None] | None = None,
        on_stage: Callable[[str, str], None] | None = None,
        background: str = "",
        prereq_status: str = "",
        note: str = "",
        on_thinking: Callable[[str], None] | None = None,
    ) -> dict:
        messages = prompts.expand_messages(
            node, goal, context.get("prereq", []), context.get("dependents", []),
            context.get("rel", []), operator, instruction, count, catalog,
            background=background, prereq_status=prereq_status, note=note,
        )
        if on_stage:
            on_stage("call_model", "已提交单节点扩散协议，等待模型返回 JSON…")
        chunks: list[str] = []
        for kind, text in self._events(messages, max_tokens=5000):
            if kind == "thinking":
                if on_thinking:
                    on_thinking(text)
                continue
            chunks.append(text)
            if on_delta:
                on_delta(text)
        data = extract_json("".join(chunks))
        if not isinstance(data, dict):
            # 与 generate_goal 相同的 1 次 JSON 修复重试
            repair_messages = messages + [
                {"role": "user", "content": "上次输出无法解析为 JSON。请只输出合法 JSON，不要任何解释或 Markdown 围栏。"}
            ]
            raw2 = self.complete_text(repair_messages, max_tokens=5000)
            data = extract_json(raw2)
        if not isinstance(data, dict):
            raise ProviderError("模型未返回可解析的扩散 JSON 结构")
        return data

    def chat(
        self,
        messages: list[dict],
        *,
        node: dict,
        goal: dict,
        context: dict,
        user_message: str,
        quick_action: str = "",
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        for kind, text in self._events(messages, max_tokens=2500):
            if kind == "thinking":
                if on_thinking:
                    on_thinking(text)
                continue
            if on_delta:
                on_delta(text)
            yield text

    def workspace_chat(
        self,
        messages: list[dict],
        *,
        goal: dict | None,
        focus_node: dict | None,
        context: dict | None,
        user_message: str,
        intent: str = "",
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        for kind, text in self._events(messages, max_tokens=3000):
            if kind == "thinking":
                if on_thinking:
                    on_thinking(text)
                continue
            if on_delta:
                on_delta(text)
            yield text

    def study_guide(
        self,
        messages: list[dict],
        *,
        node: dict,
        goal: dict,
        progress: dict | None = None,
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        for kind, text in self._events(messages, max_tokens=3000):
            if kind == "thinking":
                if on_thinking:
                    on_thinking(text)
                continue
            if on_delta:
                on_delta(text)
            yield text

    # ----------------------------------------------------------------- test
    def test_connection(self) -> dict:
        started = time.perf_counter()
        try:
            if self.kind == "anthropic":
                payload = {
                    "model": self.model,
                    "messages": [{"role": "user", "content": "只回复 OK"}],
                    "max_tokens": 8,
                    "temperature": 0,
                }
            else:
                payload = {
                    "model": self.model,
                    "messages": [{"role": "user", "content": "只回复 OK"}],
                    "max_tokens": 8,
                    "temperature": 0,
                }
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            request = urllib.request.Request(self._url(), data=body, headers=self._headers(stream=False), method="POST")
            with urllib.request.urlopen(request, timeout=25) as response:
                raw = response.read().decode("utf-8", errors="replace")
            latency = int((time.perf_counter() - started) * 1000)
            payload_obj = _json_or_none(raw)
            if not payload_obj:
                raise ProviderError(f"响应不是 JSON：{raw[:150]}")
            if payload_obj.get("error"):
                err = payload_obj["error"]
                if isinstance(err, dict):
                    err = err.get("message") or err
                raise ProviderError(str(err))
            text = _extract_non_stream_text(payload_obj, self.kind)
            return {"ok": True, "latency_ms": latency, "message": f"连接成功，模型回复：{text[:60] or 'OK'}"}
        except ProviderError as exc:
            latency = int((time.perf_counter() - started) * 1000)
            return {"ok": False, "latency_ms": latency, "message": str(exc)}
        except Exception as exc:  # noqa: BLE001 - 配置测试需要把错误报告给 UI
            latency = int((time.perf_counter() - started) * 1000)
            return {"ok": False, "latency_ms": latency, "message": f"{type(exc).__name__}: {exc}"}


def _extract_non_stream_text(payload: dict, kind: str) -> str:
    if kind == "anthropic":
        blocks = payload.get("content") or []
        return "".join(str(b.get("text") or "") for b in blocks if isinstance(b, dict))
    choices = payload.get("choices") or []
    if choices:
        message = choices[0].get("message") or {}
        return str(message.get("content") or choices[0].get("text") or "")
    return ""


# ---------------------------------------------------------------------------
# Demo Provider（离线启发式）
# ---------------------------------------------------------------------------
class DemoProvider:
    """无需 API Key 的离线启发式 Provider。

    基于基座 280 节点做关键词匹配复用，再生成合理的阶段、新节点与新边，
    并模拟 SSE 分阶段进度、上下文感知问答与学习指南。
    """

    name = "demo"

    def __init__(self, catalog: list[dict], chunk_delay: float = 0.003, thinking_mode: str = "auto"):
        self.catalog = list(catalog or [])
        self.by_id = {n["id"]: n for n in self.catalog}
        self.chunk_delay = chunk_delay
        self.thinking_mode = thinking_mode if thinking_mode in THINKING_MODES else "auto"

    def _thinking_enabled(self, text: str = "") -> bool:
        if self.thinking_mode == "off":
            return False
        if self.thinking_mode == "auto":
            return len(text or "") >= 12
        return True

    def _thinking_lines(self, subject: str, *, goal: bool = False) -> list[str]:
        if not self._thinking_enabled(subject):
            return []
        lines = [
            f"先判断「{subject}」是想学会一个东西，还是想做出一个东西，避免把两者混在一起。",
            "再看用户当前基础，挑最必要的内容，先保证能动手做出一个小结果。",
            "最后按学习顺序排列：先学不会就卡住的内容，再安排练习和小作品。",
        ]
        if goal:
            lines.insert(1, "同时检查是否已有相近目标，避免重复建一条一样的路线。")
        return lines

    # --------------------------------------------------------------- matching
    @staticmethod
    def _guess_domain(text: str) -> str:
        text = (text or "").lower()
        scores = {domain: 0 for domain in DOMAINS}
        for domain, keywords in DOMAIN_KEYWORDS.items():
            for keyword in keywords:
                if keyword and keyword.lower() in text:
                    scores[domain] += 3 if len(keyword) >= 3 else 1
        best = max(scores, key=lambda d: scores[d])
        return best if scores[best] > 0 else "ai-app"

    @staticmethod
    def _ngrams(text: str, sizes=(4, 3, 2)) -> Iterator[str]:
        text = re.sub(r"\s+", "", text or "")
        for size in sizes:
            for index in range(0, max(0, len(text) - size + 1)):
                token = text[index:index + size]
                if token.strip():
                    yield token

    def match_nodes(self, text: str, limit: int = 10, min_layer: int = 1) -> list[dict]:
        if not self.catalog:
            return []
        query = (text or "").lower()
        ascii_words = set(re.findall(r"[a-z][a-z0-9.+-]{1,}", query))
        grams = list(self._ngrams(text))
        domain_hint = self._guess_domain(text)
        scored: list[tuple[float, dict]] = []
        for node in self.catalog:
            if int(node.get("layer", 2)) < min_layer:
                continue
            haystack = " ".join([
                str(node.get("name", "")),
                str(node.get("summary", "")),
                " ".join(str(a) for a in (node.get("aliases") or [])),
                str(node.get("domain", "")),
            ]).lower()
            score = 0.0
            for gram in grams:
                if gram in haystack:
                    score += len(gram) * 1.2
            for word in ascii_words:
                if word in str(node.get("id", "")).lower():
                    score += 4
            if node.get("domain") == domain_hint:
                score += 2.5
            score += min(3.0, float(node.get("hub", 0) or 0) * 0.12)
            if score > 2.0:
                scored.append((score, node))
        scored.sort(key=lambda item: (-item[0], item[1].get("id", "")))
        return [node for _score, node in scored[:limit]]

    def _reuse_pool(self, text: str, count: int) -> list[dict]:
        matched = self.match_nodes(text, count)
        if len(matched) < count:
            seen = {n["id"] for n in matched}
            fallback = sorted(
                self.catalog,
                key=lambda n: (-float(n.get("hub", 0) or 0), int(n.get("layer", 2))),
            )
            for node in fallback:
                if node["id"] not in seen:
                    matched.append(node)
                    seen.add(node["id"])
                if len(matched) >= count:
                    break
        return matched[:count]

    @staticmethod
    def _stage(on_stage: Callable[[str, str], None] | None, step: str, message: str) -> None:
        if on_stage:
            on_stage(step, message)

    @staticmethod
    def _delta(on_delta: Callable[[str], None] | None, text: str) -> None:
        if on_delta:
            on_delta(text)

    # ------------------------------------------------------------ routing
    def route_intent(
        self,
        *,
        message: str,
        active_goal: dict | None,
        focus_node: dict | None,
        goals: list[dict],
        catalog: str = "",
        history: list[dict] | None = None,
    ) -> dict:
        text = (message or "").strip()
        lower = text.lower()
        active_id = (active_goal or {}).get("id", "")
        broad_shape = bool(re.fullmatch(
            r"(我想|想|我要|帮我)?(学|学习|了解|入门|研究|搞|做)?\s*"
            r"(ai|人工智能|机器学习|深度学习|python|后端|前端|编程|写代码|数据分析|产品|设计)?\s*$",
            lower,
        ))
        broad_direction = bool(re.search(r"(我想学|想学|我要学|帮我定|帮我规划|学习路线|入门|怎么学)", lower))
        broad = (broad_shape or broad_direction) and len(text) <= 40 and not re.search(
            r"(做一个|做个|搭建|上线|实现|开发|落地|完成|写一个|设计一个)", lower
        )
        if broad and re.search(r"(学|了解|入门|研究|ai|人工智能|python|后端|前端|编程|数据分析|产品|设计)", lower):
            track = self._beginner_track(text)
            domain = {
                "python": "backend",
                "ai": "ai-app",
                "web": "frontend",
            }.get(track) or self._guess_domain(text)
            beginner_option = {
                "python": {
                    "title": "零基础用 Python 做第一个小工具",
                    "prompt": "从完全零基础开始，学会写简单 Python 代码，做出一个能自动整理文件的小工具。",
                    "domain": "backend",
                },
                "ai": {
                    "title": "零基础学会用 AI 帮自己干活",
                    "prompt": "从零开始搞懂 AI 能做什么、怎么写清晰提示词，并做出一套自己的日常效率模板。",
                    "domain": "ai-app",
                },
            }.get(track) or {
                "title": "零基础做第一个网页",
                "prompt": "从完全零基础开始，学会做一个能展示自我介绍的小网页，并发布到网上。",
                "domain": "frontend",
            }
            domain_options = {
                "ai-agent": [
                    {"title": "从零做出自己的 AI Agent", "prompt": "搭建一个能自主检索知识库、调用 MCP 工具并在沙箱验证结果的 AI Agent，支持 ReAct 循环、记忆管理与轨迹评测", "domain": "ai-agent"},
                    {"title": "搭建自主编程 Coding Agent", "prompt": "在独立容器沙箱与 Git worktree 中实现读代码、局部编辑、跑测试自修的编程 Agent 闭环", "domain": "ai-agent"},
                    {"title": "做一个多 Agent 调研协作系统", "prompt": "用协调者—子 Agent 委派与上下文隔离完成并行调研并汇总可溯源报告", "domain": "ai-agent"},
                ],
                "ai-app": [
                    {"title": "从零做出自己的 AI Agent", "prompt": "搭建一个能自主检索知识库、调用 MCP 工具并在沙箱验证结果的 AI Agent，支持 ReAct 循环、记忆管理与轨迹评测", "domain": "ai-agent"},
                    {"title": "做一个 RAG 客服助手", "prompt": "用产品文档和 FAQ 做知识库，回答引用来源，2 周内上线", "domain": "ai-app"},
                    {"title": "AI 拍照识菜小程序", "prompt": "拍照识别菜品并给出热量与做法，先支持 50 道菜", "domain": "ai-app"},
                ],
                "backend": [
                    {"title": "订单服务拆分", "prompt": "把单体订单模块拆成独立服务，保证幂等与可回滚", "domain": "backend"},
                    {"title": "设计高并发短链服务", "prompt": "支持百万级短链生成与跳转，给出容量与降级方案", "domain": "backend"},
                    {"title": "搭建可观测告警闭环", "prompt": "为现有服务补指标、日志、追踪与告警演练", "domain": "ops"},
                ],
                "frontend": [
                    {"title": "做一个可用的数据看板", "prompt": "完成筛选、图表联动与移动端适配，2 周上线。", "domain": "frontend"},
                    {"title": "实现登录与权限前端闭环", "prompt": "支持登录、刷新令牌、路由守卫与错误态", "domain": "frontend"},
                    {"title": "优化首屏性能", "prompt": "把 LCP 降到 2.5s 内，给出测量、优化与回归报告。", "domain": "frontend"},
                ],
            }.get(domain) or [
                {"title": "做一个可验收的实战项目", "prompt": f"围绕「{text}」完成一个 2 周可上线的最小闭环。", "domain": domain},
                {"title": "补齐目标岗位的核心能力", "prompt": f"围绕「{text}」拆出能力清单与验收项目", "domain": domain},
                {"title": "完成一次端到端交付", "prompt": f"围绕「{text}」从需求到上线完整走一遍", "domain": domain},
            ]
            options = [beginner_option] + list(domain_options)[:2]
            return {
                "intent": "clarify_goal", "confidence": 0.92,
                "reason": "目标只有学习方向，没有具体交付物",
                "target_goal_id": "", "target_node_id": "", "operator": "",
                "highlight_domain": domain, "clarify_options": options,
                "confirm_actions": [], "fallback_actions": [],
            }

        # 与已有其他目标高度重合 -> 只确认，不静默切换
        best_goal, best_score = None, 0
        for goal in goals or []:
            if goal.get("id") == active_id:
                continue
            title = str(goal.get("title", ""))
            score = sum(1 for gram in set(self._ngrams(title, (3, 2))) if gram in text)
            if score > best_score:
                best_goal, best_score = goal, score
        if best_goal and best_score >= 3:
            return {
                "intent": "confirm_switch_goal", "confidence": 0.82,
                "reason": f"与已有目标「{best_goal.get('title')}」主题高度重合",
                "target_goal_id": best_goal.get("id", ""), "target_node_id": "", "operator": "",
                "highlight_domain": "", "clarify_options": [],
                "confirm_actions": [
                    {"action": "switch", "label": f"切换到「{best_goal.get('title')}」继续"},
                    {"action": "new", "label": "仍新建一个独立目标"},
                    {"action": "answer_only", "label": "只回答，不改目标"},
                ],
                "fallback_actions": [],
            }

        if focus_node and re.search(r"(拆|补|先修|对比|排障|继续|展开|细化|往下|下一步)", text):
            operator = "why" if re.search(r"(先修|前置|补)", text) else (
                "alt_fail" if re.search(r"(对比|排障|替代|故障)", text) else "how"
            )
            return {
                "intent": "expand_node", "confidence": 0.88,
                "reason": "围绕当前聚焦节点继续拆解",
                "target_goal_id": active_id, "target_node_id": focus_node.get("id", ""),
                "operator": operator, "highlight_domain": "", "clarify_options": [],
                "confirm_actions": [], "fallback_actions": [],
            }

        matched = self.match_nodes(text, limit=3)
        if matched and (re.search(r"[?？]|什么|怎么|为什么|讲讲|解释|区别|如何", text)
                        or (focus_node and matched[0]["id"] != focus_node.get("id"))):
            node = matched[0]
            return {
                "intent": "locate_and_chat", "confidence": 0.8,
                "reason": f"命中知识点「{node.get('name')}」",
                "target_goal_id": active_id, "target_node_id": node["id"], "operator": "",
                "highlight_domain": node.get("domain", ""), "clarify_options": [],
                "confirm_actions": [],
                "fallback_actions": [
                    {"action": "expand_why", "label": "围绕它拆解子步骤"},
                    {"action": "new_goal", "label": "单独建为新学习目标"},
                ],
            }

        if re.search(r"(做一个|做个|搭建|上线|实现|开发|落地|完成|建一个|帮我做|设计一个|写一个|零基础|第一个网页)", text):
            return {
                "intent": "create_goal", "confidence": 0.86,
                "reason": "用户描述了明确的新交付目标",
                "target_goal_id": "", "target_node_id": "", "operator": "",
                "highlight_domain": self._guess_domain(text), "clarify_options": [],
                "confirm_actions": [], "fallback_actions": [],
            }

        return {
            "intent": "chat_general", "confidence": 0.55,
            "reason": "通用学习咨询",
            "target_goal_id": active_id, "target_node_id": (focus_node or {}).get("id", ""),
            "operator": "", "highlight_domain": "", "clarify_options": [],
            "confirm_actions": [],
            "fallback_actions": [{"action": "new_goal", "label": "把这个问题变成学习目标"}],
        }

    # ------------------------------------------------------------ beginner
    @staticmethod
    def _beginner_track(text: str) -> str:
        lower = (text or "").lower()
        if re.search(r"(python|脚本|自动化|数据分析|爬虫|表格|整理文件)", lower):
            return "python"
        if re.search(r"(\bai\b|人工智能|大模型|chatgpt|deepseek|提示词|prompt|用\s*ai)", lower):
            return "ai"
        return "web"

    @staticmethod
    def _is_beginner_goal(text: str) -> bool:
        text = text or ""
        has_hint = re.search(
            r"(零基础|完全不懂|什么都不懂|没写过?代码|不会写代码|编程入门|学编程|第一个网页|网页入门|第一次学|新手入门|第一个小工具|用\s*ai\s*帮自己)",
            text,
            re.IGNORECASE,
        )
        if not has_hint:
            return False
        has_delivery = re.search(
            r"(上线|交付|拆分|微服务|高并发|系统设计|生产环境|监控告警|回滚|RAG|客服助手|小程序|数据看板|架构)",
            text,
        )
        return not has_delivery

    def _beginner_goal_payload(
        self,
        *,
        title: str,
        prompt: str,
        background: str,
        depth: str,
        on_stage: Callable[[str, str], None] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> dict:
        """零基础学习型目标的固定示例内容（示例模式，不调用大模型）。"""
        track = self._beginner_track(f"{title} {prompt} {background}")
        self._stage(on_stage, "parse", "正在理解你的目标与当前基础…")
        self._delta(on_delta, "目标类型：学习型（从零开始，做一个小作品）\n")
        time.sleep(self.chunk_delay * 3)
        self._stage(on_stage, "match", "正在整理最基础的入门内容…")

        slug = hashlib.sha1(f"{title}|{prompt}|{background}".encode("utf-8")).hexdigest()[:6]

        if track == "python":
            self._delta(on_delta, "准备内容：安装并运行第一行代码 → 变量与文字 → 条件与循环 → 读写文件 → 小工具\n")
            time.sleep(self.chunk_delay * 3)
            self._stage(on_stage, "generate", "正在生成学习阶段与练习…")

            def nid(tag: str) -> str:
                return f"be.goal-{slug}-{tag}"

            rows = [
                {
                    "tag": "run", "name": "装好 Python 并跑通第一行代码",
                    "summary": "在电脑上装好 Python，运行第一句 print，确认环境可用。",
                    "why": "先把工具装好、跑通第一行，后面所有练习才不会卡在打不开。",
                    "cando": ["在电脑上打开终端或编辑器，运行 print('你好')", "把这段代码存成 hello.py 并成功运行一次"],
                    "prereq": [], "kind": "capability",
                },
                {
                    "tag": "vars", "name": "变量、文字和数字",
                    "summary": "用变量给数据起名字，学会处理文字（字符串）和数字计算。",
                    "why": "几乎所有程序都在存数据、改数据，先会用变量就能写出有用的计算。",
                    "cando": ["写一段代码输入你的名字，打印一句问候语", "用变量算一次月度开销总和并打印结果"],
                    "prereq": [("run", "hard", "先能运行 Python 文件")], "kind": "capability",
                },
                {
                    "tag": "flow", "name": "条件判断与循环",
                    "summary": "用 if 做选择，用 for 让电脑自动重复做几十次枯燥动作。",
                    "why": "让电脑替你重复干活，正是学 Python 省时间的核心原因。",
                    "cando": ["用 if 判断成绩是否及格并输出不同提示", "用 for 循环把列表里的 5 条待办逐行打印出来"],
                    "prereq": [("vars", "hard", "先会定义变量和使用列表")], "kind": "capability",
                },
                {
                    "tag": "files", "name": "读取和整理本地文件",
                    "summary": "用 Python 读取一个文本或文件夹里的文件名，自动分类或统计。",
                    "why": "一旦程序能读写电脑里的文件，它就从练习题变成了真能省事的小工具。",
                    "cando": ["写脚本列出某个文件夹下的所有文件名", "把统计结果写入一个新的 txt 文件"],
                    "prereq": [("flow", "hard", "需要用循环逐个处理文件")], "kind": "capability",
                },
                {
                    "tag": "debug", "name": "看懂常见报错并排查",
                    "summary": "遇到红字报错不用慌：看最后一行错误类型和行号，一步步缩小范围。",
                    "why": "能自己读懂报错提示，学习速度会快很多。",
                    "cando": ["故意写错一个变量名，找到报错里提示的行号并修好", "用 print 打印中间变量的值定位一次逻辑错误"],
                    "prereq": [("flow", "soft", "写过几段代码后更容易遇到真实报错")], "kind": "capability",
                },
                {
                    "tag": "tool", "name": "做出你的第一个自动整理小工具",
                    "summary": "把前面学到的内容合起来，做一个按后缀自动分类或汇总清单的脚本。",
                    "why": "做出一个自己日常真能用上的小工具，才算真正入门。",
                    "cando": ["在一个测试文件夹上运行脚本，自动把文件按类型归类或生成清单", "向朋友用大白话讲清脚本每一步在干什么"],
                    "prereq": [("files", "hard", "需要能读写本地文件"), ("debug", "soft", "出问题时能自己排查")], "kind": "capability",
                },
            ]
            selected = {"run", "vars", "flow", "files", "tool"} if depth == "quick" else {r["tag"] for r in rows}
            stage_plan = [
                ("S0", "跑通第一行代码", "先让 Python 在电脑上跑起来", ["run", "vars"]),
                ("S1", "让电脑自动干活", "学会条件判断、循环和看报错", ["flow", "debug"]),
                ("S2", "处理真实文件", "让程序能读取和保存电脑里的文件", ["files"]),
                ("S3", "做出小工具", "把学到的合起来做一个真能用的脚本", ["tool"]),
            ]
            story = "从完全零基础开始，装好 Python、学会变量/循环/文件读写，做出一个能自动帮自己干活的小工具。"
            done = "你能独立写出并运行一个 Python 小脚本，自动整理一个测试文件夹或汇总一份文本清单，并能看懂常见报错。"
            non_goals = [
                "先不学复杂框架和面向对象，先把第一个实用小脚本跑通",
                "不要求背语法，会查、会改、能跑通就算学会",
            ]
            domain = "backend"
        elif track == "ai":
            self._delta(on_delta, "准备内容：认识 AI 边界 → 写好提示词 → 改写总结 → 多轮追问 → 效率模板\n")
            time.sleep(self.chunk_delay * 3)
            self._stage(on_stage, "generate", "正在生成学习阶段与练习…")

            def nid(tag: str) -> str:
                return f"ai.goal-{slug}-{tag}"

            rows = [
                {
                    "tag": "basics", "name": "搞懂 AI 擅长什么、不擅长什么",
                    "summary": "AI 擅长整理文字、举例子和给思路，但可能会一本正经胡说八道，关键事实要核对。",
                    "why": "知道边界才不会盲信，也知道什么任务交给 AI 最省力。",
                    "cando": ["列出 3 件你日常想让 AI 帮忙的事", "说出 2 个不能直接照搬 AI 答案的场景（如查最新数据、精确计算）"],
                    "prereq": [], "kind": "capability",
                },
                {
                    "tag": "prompt", "name": "写出清晰好用的提问（提示词）",
                    "summary": "给 AI 说清「你是谁 + 我要做什么 + 给谁看 + 输出格式」，回答质量立刻提升一大截。",
                    "why": "大多数人觉得 AI 不好用，其实是因为提问太含糊。",
                    "cando": ["把一句模糊提问改写成带背景、目标和格式要求的提问", "对比改写前后的回答差异"],
                    "prereq": [("basics", "hard", "先了解 AI 怎么理解你的指令")], "kind": "capability",
                },
                {
                    "tag": "iterate", "name": "多轮追问：把回答一步步改满意",
                    "summary": "不用一次问完美，把 AI 当成能随时修改的助手，直接说「太长了」「举个例子」「换个更口语的语气」。",
                    "why": "真实用好 AI 的关键是反复微调，而不是指望第一句就完美。",
                    "cando": ["针对一份初稿连续提出 2 轮具体修改要求", "让 AI 扮演提问者反过来检查你的内容漏洞"],
                    "prereq": [("prompt", "hard", "先能写出清晰的第一轮需求")], "kind": "capability",
                },
                {
                    "tag": "verify", "name": "核对事实与保护隐私",
                    "summary": "涉及数字、法规、引用时让 AI 标出不确定项并自己核对；不把密码、身份证号发给公开 AI。",
                    "why": "安全、靠谱地用 AI，比盲目追求花哨技巧重要得多。",
                    "cando": ["检查一次 AI 回答中的事实细节并修正一处不准确之处", "列出 3 类不该直接贴进 AI 聊天框的敏感信息"],
                    "prereq": [("basics", "soft", "结合 AI 的局限性更容易记住")], "kind": "capability",
                },
                {
                    "tag": "workflow", "name": "整理一套自己的日常效率模板",
                    "summary": "把你最常用的 3 类任务（如写周报、总结长文、学新概念）存成可复用的提问模板。",
                    "why": "沉淀成模板后，以后每次只需填新内容就能稳定拿到好结果。",
                    "cando": ["整理 3 条贴合你工作或学习的常用提问模板", "用这 3 条模板各自真实跑通一次任务"],
                    "prereq": [("iterate", "hard", "先会通过多轮追问打磨效果"), ("verify", "soft", "确保输出可靠且不泄密")], "kind": "capability",
                },
            ]
            selected = {"basics", "prompt", "iterate", "workflow"} if depth == "quick" else {r["tag"] for r in rows}
            stage_plan = [
                ("S0", "认识 AI", "搞懂 AI 能帮什么忙、哪些地方要小心", ["basics"]),
                ("S1", "把话说清楚", "学会写清晰提示词和多轮追问", ["prompt", "iterate"]),
                ("S2", "用得稳又安全", "学会核对事实与保护隐私", ["verify"]),
                ("S3", "变成日常助手", "沉淀一套你每天能复用的效率模板", ["workflow"]),
            ]
            story = "从完全零基础开始，搞懂 AI 的能力边界、学会写好提示词和多轮修改，做出一套真正帮自己省时间的日常模板。"
            done = "你能熟练用结构化提问和多轮追问完成日常总结、写作或学习任务，并有一套 3 条可复用的个人模板。"
            non_goals = [
                "不要求写代码或懂神经网络原理，先把 AI 用顺手",
                "不盲目收藏几百条用不上的提示词，只做贴合自己日常的 3 条",
            ]
            domain = "ai-app"
        else:
            self._delta(on_delta, "准备内容：认识文件 → HTML → CSS" + (" → 小作品 → 发布\n" if depth == "quick" else " → JavaScript → 小作品 → 发布\n"))
            time.sleep(self.chunk_delay * 3)
            self._stage(on_stage, "generate", "正在生成学习阶段与练习…")

            def nid(tag: str) -> str:
                return f"fe.goal-{slug}-{tag}"

            is_quick = depth == "quick"
            rows = [
                {
                    "tag": "files", "name": "认识文件、文件夹和路径",
                    "summary": "网页就是一个文件。先学会在电脑上找到它、新建它，并用浏览器打开它。",
                    "why": "找不到文件、改错文件是新手最常见的卡点，先认识文件，后面写网页才不容易迷路。",
                    "cando": ["在你的电脑上新建一个文件夹，并在里面放一个文本文件", "用自己的话说出文件、文件夹和路径分别是什么"],
                    "prereq": [], "kind": "capability",
                },
                {
                    "tag": "html", "name": "HTML：网页的骨架",
                    "summary": "HTML 用标签告诉浏览器：哪里是标题，哪里是段落，哪里是图片。",
                    "why": "所有网页都从 HTML 开始；有了骨架，才能往上面加颜色和排版。",
                    "cando": ["新建 index.html，写出一段带标题和段落文字的网页", "用浏览器打开它，能看到你写的文字"],
                    "prereq": [("files", "hard", "先能新建和打开一个文件")], "kind": "capability",
                },
                {
                    "tag": "css", "name": "CSS：把网页变好看",
                    "summary": "CSS 负责颜色、大小和排版。HTML 管「有什么」，CSS 管「长什么样」。",
                    "why": "同样的文字，加上样式才像一个真正的网页，也更容易阅读。",
                    "cando": ["给页面加上一种背景色，并调整文字大小", "说出 HTML 和 CSS 各自负责什么"],
                    "prereq": [("html", "hard", "先有一个能打开的网页")], "kind": "capability",
                },
                {
                    "tag": "responsive", "name": "让网页在手机上也好看",
                    "summary": "同一份网页在电脑和手机上屏幕大小不同，需要用简单的布局规则让它自动适应。",
                    "why": "别人多半会用手机打开你的网页，不看手机就会变成一行行挤在一起的字。",
                    "cando": ["把浏览器窗口缩窄，检查文字是否还能看清", "用一条 CSS 规则让两栏内容在手机上变成一栏"],
                    "prereq": [("css", "hard", "先掌握了基本的样式")], "kind": "capability",
                },
                {
                    "tag": "js", "name": "JavaScript：让网页会动",
                    "summary": "JavaScript 让网页能响应你的操作，比如点按钮后出现一句新文字。",
                    "why": "网页不只是用来看的；加一点交互，你的第一个作品会更有成就感。",
                    "cando": ["做一个按钮，点击后在页面上显示一句新文字", "说出 JavaScript 让网页发生了什么变化"],
                    "prereq": [("html", "hard", "先有网页骨架才能操作页面内容")], "kind": "capability",
                },
                {
                    "tag": "help", "name": "卡住时怎么查错和求助",
                    "summary": "遇到报错很正常。先看清错误信息，再把它连同你试过的步骤一起说给别人听。",
                    "why": "会不会求助，决定了你遇到问题要卡十分钟还是一下午。",
                    "cando": ["遇到报错时，先抄下错误信息并搜索", "把卡住的步骤和截图发给别人，并说明你已经试过什么"],
                    "prereq": [("js", "soft", "做过一点交互之后更容易遇到真实问题")], "kind": "capability",
                },
                {
                    "tag": "project", "name": "做出你的第一个个人介绍页",
                    "summary": (
                        "把学到的 HTML 和 CSS 合起来，做一个只属于你的个人介绍小网页。"
                        if is_quick else
                        "把学到的 HTML、CSS 和 JavaScript 合起来，做一个只属于你的小网页。"
                    ),
                    "why": "学完就忘是因为没有作品；做出一个能给别人看的东西，知识才真正属于你。",
                    "cando": ["完成一个包含标题、自我介绍和一张图的个人网页", "用浏览器打开并确认排版清楚不乱"],
                    "prereq": [("css", "hard", "需要基本的样式能力"), ("js", "hard", "需要能加一点交互"), ("responsive", "soft", "让手机上也好看")],
                    "kind": "capability",
                },
                {
                    "tag": "iterate", "name": "再迭代一次：加一个作品展示区",
                    "summary": "在第一版的基础上继续修改，看看「改一点、再看一次」是怎样让作品变好的。",
                    "why": "真正的学习发生在第一次做完之后：能改、敢改，才算学会。",
                    "cando": ["给个人网页加一个「我的作品」区块", "修改后刷新页面确认变化"],
                    "prereq": [("project", "hard", "先有第一版作品")], "kind": "capability",
                },
                {
                    "tag": "publish", "name": "把网页发布到网上",
                    "summary": "把本地文件变成别人点开链接就能看到的网页，你的作品就真的上线了。",
                    "why": "发布是把练习变成作品的最后一步，也能让你第一次体会到「做完一件事」的感觉。",
                    "cando": ["把网页发布到一个能分享的网址", "把链接发给朋友，确认对方能打开"],
                    "prereq": [("project", "hard", "先有一个完整的本地网页")], "kind": "capability",
                },
            ]
            if is_quick:
                selected = {"files", "html", "css", "project", "publish"}
                stage_plan = [
                    ("S0", "认识网页", "先能打开一个自己写的网页", ["files", "html"]),
                    ("S1", "让网页好看", "给网页加上颜色和排版", ["css"]),
                    ("S2", "做出小作品", "用 HTML 和 CSS 做成一个个人介绍页", ["project"]),
                    ("S3", "发布到网上", "得到一个能分享的网址", ["publish"]),
                ]
                story = "从零开始，先认识网页，再用 HTML 和 CSS 做出一个个人介绍小网页，最后发布到网上。"
                done = "你能独立做出一个排版整洁的个人介绍网页并发布成一个可分享的网址；能说出 HTML 和 CSS 各自负责什么。"
            else:
                selected = {row["tag"] for row in rows} if depth == "deep" else {row["tag"] for row in rows if row["tag"] != "iterate"}
                stage_plan = [
                    ("S0", "认识网页", "先能打开一个自己写的网页", ["files", "html"]),
                    ("S1", "让页面好看", "学会用 CSS 排版，并让手机上也能看", ["css", "responsive"]),
                    ("S2", "让页面会动", "加上一点 JavaScript，并知道卡住时怎么求助", ["js", "help"]),
                    ("S3", "做出小作品", "做出你的个人介绍页，并继续迭代一次", ["project", "iterate"]),
                    ("S4", "发布到网上", "得到一个能分享的网址", ["publish"]),
                ]
                story = "从零开始，先认识网页，再用 HTML、CSS 和 JavaScript 做一个小作品，最后发布到网上。"
                done = "你能独立做出一个在电脑和手机上都能正常打开的个人介绍网页，并有一个可以分享的网址；能说出 HTML、CSS、JavaScript 各自负责什么。"
            non_goals = [
                "不要求学完所有前端知识，先把第一个小作品做完",
                "不引入框架和复杂工具，避免一开始就被环境问题卡住",
                "不追求一次就完美，先做出来再慢慢改",
            ]
            domain = "frontend"

        new_nodes: list[dict] = []
        for row in rows:
            if row["tag"] not in selected:
                continue
            prereq = [
                {"id": nid(parent), "strength": strength, "reason": reason}
                for parent, strength, reason in row["prereq"]
                if parent in selected
            ]
            new_nodes.append({
                "id": nid(row["tag"]),
                "name": row["name"],
                "kind": row["kind"],
                "layer": 2,
                "domain": domain,
                "depth": 3,
                "level": 2,
                "vol": "stable",
                "summary": row["summary"],
                "why": row["why"],
                "cando": row["cando"],
                "prereq": prereq,
                "rel": [],
            })

        steps = [
            {
                "code": code, "label": label, "goal": goal,
                "nodes": [nid(tag) for tag in tags if tag in selected],
            }
            for code, label, goal, tags in stage_plan
            if any(tag in selected for tag in tags)
        ]

        self._stage(on_stage, "validate", "正在检查学习顺序是否连贯…")
        self._delta(on_delta, f"生成 {len(new_nodes)} 个知识点、{len(steps)} 个学习阶段，准备写入学习路径。\n")
        time.sleep(self.chunk_delay * 3)
        return {
            "story": story,
            "done": done,
            "non_goals": non_goals,
            "steps": steps,
            "reused_nodes": [],
            "new_nodes": new_nodes,
            "new_edges": [],
        }

    # ------------------------------------------------------------ goal
    def generate_goal(
        self,
        *,
        title: str,
        prompt: str,
        user_background: str,
        depth: str,
        catalog: str = "",
        on_delta: Callable[[str], None] | None = None,
        on_stage: Callable[[str, str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> dict:
        text = f"{title} {prompt} {user_background}"
        if on_thinking:
            for line in self._thinking_lines(title or prompt, goal=True):
                on_thinking(line + "\n")
        if self._is_beginner_goal(text):
            return self._beginner_goal_payload(
                title=title, prompt=prompt, background=user_background, depth=depth,
                on_stage=on_stage, on_delta=on_delta,
            )
        domain = self._guess_domain(text)
        depth_config = {
            "quick": (3, 6),
            "standard": (5, 9),
            "deep": (7, 13),
        }
        new_count, reuse_count = depth_config.get(depth, depth_config["standard"])
        self._stage(on_stage, "parse", "解析目标边界、交付物与验收判据…")
        self._delta(on_delta, f"目标域推断：{domain}（{DOMAINS.get(domain, domain)}）\n")
        time.sleep(self.chunk_delay * 4)

        self._stage(on_stage, "match", f"匹配基座 {len(self.catalog)} 节点，优先复用已有语义 ID…")
        reuse_nodes = self._reuse_pool(text, reuse_count)
        reused_ids = [n["id"] for n in reuse_nodes]
        self._delta(on_delta, f"匹配到 {len(reused_ids)} 个基座节点：" + "、".join(reused_ids[:6]) + "\n")
        time.sleep(self.chunk_delay * 4)

        self._stage(on_stage, "generate", "生成阶段与能力节点，补全基座缺失的语义 ID…")
        slug = hashlib.sha1(f"{title}|{prompt}".encode("utf-8")).hexdigest()[:6]
        prefix = domain
        core_name = title.strip() or "目标"

        def nid(tag: str) -> str:
            return f"{prefix}.goal-{slug}-{tag}"

        base_prereq = [n for n in reuse_nodes if int(n.get("layer", 2)) >= 2]
        strong_prereq = [n for n in reuse_nodes if int(n.get("layer", 2)) >= 3]
        p0 = base_prereq[0]["id"] if base_prereq else None
        p1 = base_prereq[1]["id"] if len(base_prereq) > 1 else p0
        foundation0 = strong_prereq[0]["id"] if strong_prereq else None

        new_nodes: list[dict] = []
        new_edges: list[dict] = []

        def add_node(
            tag: str,
            name: str,
            layer: int,
            summary: str,
            why: str,
            cando: list[str],
            prereq: list[dict] | None = None,
            rel: list[dict] | None = None,
            kind: str | None = None,
        ) -> str:
            node_id = nid(tag)
            new_nodes.append({
                "id": node_id,
                "name": name,
                "kind": kind or ("foundation" if layer >= 3 else "capability"),
                "layer": layer,
                "domain": domain,
                "depth": 3,
                "level": 3,
                "vol": "slow",
                "summary": summary,
                "why": why,
                "cando": cando,
                "prereq": prereq or [],
                "rel": rel or [],
            })
            return node_id

        want_arch = new_count >= 5
        want_observe = new_count >= 5
        want_mechanism = new_count >= 7
        want_failure = new_count >= 7

        scope_id = add_node(
            "scope",
            f"{core_name} · 交付边界与验收设计",
            2,
            f"把「{core_name}」拆成可交付范围、成功指标与明确不做项，避免目标发散。",
            "没有边界与验收判据，后续实现无法判断做到什么程度算完成。",
            [f"写出「{core_name}」的 3 条可验收判据与 3 条 non-goals", "和利益相关方确认范围，冻结第一版交付清单"],
            [{"id": p0, "strength": "soft", "reason": "需要理解需求与验收的基本方法"}] if p0 else [],
        )
        arch_id = add_node(
            "arch",
            f"{core_name} · 端到端链路与技术选型",
            2,
            f"画出「{core_name}」从输入到产出的端到端链路，并给出关键技术选型理由。",
            "链路不清会导致集成阶段返工，选型缺少依据会在容量或成本上失控。",
            ["画出包含数据流、依赖与失败点的链路图", "为 2 个关键选型写出对比表与决策理由"],
            [{"id": scope_id, "strength": "hard", "reason": "先明确交付边界才能做选型"}]
            + ([{"id": p1, "strength": "soft", "reason": "复用基座中的架构能力"}] if p1 else []),
        ) if want_arch else None
        impl_id = add_node(
            "impl",
            f"{core_name} · 最小可用实现与联调",
            2,
            f"完成「{core_name}」的最小可用闭环，打通真实输入、处理与输出。",
            "只有跑通端到端最小闭环，才能暴露真实的接口、数据与性能问题。",
            ["用真实样例跑通一次完整链路并保留日志", "记录并修复至少 3 个联调问题"],
            [{"id": arch_id or scope_id, "strength": "hard", "reason": "按既定链路与选型实现"}],
        )
        eval_id = add_node(
            "eval",
            f"{core_name} · 效果评估与回归基线",
            2,
            f"为「{core_name}」建立可重复的效果评估集与回归基线，防止迭代劣化。",
            "没有基线与评估集，任何优化都无法证明有效，也无法发现回归。",
            ["建立 20 条真实样例的评估集并记录基线分数", "把评估脚本接入一次可重复执行的回归流程"],
            [{"id": impl_id, "strength": "hard", "reason": "需要可运行实现才能评估"}],
        )
        observe_id = add_node(
            "observe",
            f"{core_name} · 上线监控与回滚预案",
            2,
            f"为「{core_name}」补齐上线监控、告警阈值与可执行回滚预案。",
            "没有监控与回滚，线上异常只能靠用户投诉发现，故障持续时间不可控。",
            ["定义 3 个核心指标与告警阈值", "演练一次回滚并记录耗时"],
            [{"id": eval_id, "strength": "soft", "reason": "评估指标可转化为线上监控指标"}],
        ) if want_observe else None
        mechanism_id = add_node(
            "mechanism",
            f"{core_name} · 核心机制与失效边界",
            3,
            f"解释「{core_name}」依赖的核心机制、成立前提与失效边界。",
            "只会在顺境中调用而不理解机制，遇到边界条件时无法定位根因。",
            ["画出机制的关键状态与不变量", "构造一个边界输入并解释系统为何失效"],
            [{"id": foundation0, "strength": "soft", "reason": "需要基座中的底层机制作为支撑"}] if foundation0 else [],
            kind="foundation",
        ) if want_mechanism else None
        failure_id = add_node(
            "failure",
            f"{core_name} · 失败模式与降级策略",
            3,
            f"枚举「{core_name}」的主要失败模式，并给出检测信号与降级策略。",
            "失败模式未预先设计，异常会直接放大为不可用事故。",
            ["列出 5 类失败模式及对应检测信号", "实现一个可自动触发的降级开关"],
            [{"id": mechanism_id, "strength": "hard", "reason": "失败模式需要机制层解释"}] if mechanism_id else [],
            kind="foundation",
        ) if want_failure else None
        # 额外节点按深度追加
        pool = [
            ("cost", f"{core_name} · 成本与性能预算", 2, "把延迟、吞吐与成本量化成可验证的预算。", "没有预算约束，方案会在规模化时不可持续。",
             ["给出 P95 延迟与单次成本预算", "用压测验证预算是否成立"], eval_id),
            ("security", f"{core_name} · 权限与数据安全边界", 2, "明确数据分级、权限边界与敏感信息处理方式。", "权限与数据边界缺失会直接构成合规风险。",
             ["画出角色-资源权限矩阵", "对敏感字段做一次脱敏与访问审计验证"], arch_id or scope_id),
            ("iteration", f"{core_name} · 迭代实验与反馈闭环", 2, "建立从线上反馈到下一轮迭代的实验闭环。", "没有反馈闭环，优化只能靠猜。",
             ["设计一个可灰度实验并定义成功指标", "把用户反馈归类并转化为下一轮需求"], observe_id or eval_id),
            ("theory", f"{core_name} · 理论假设与不变量", 4, "提炼目标背后的理论假设与必须保持的不变量。", "不变量被破坏时，系统会在长期运行中缓慢劣化。",
             ["写出 3 条系统不变量", "为每条不变量设计一个自动检查"], mechanism_id or eval_id),
        ]
        for tag, name, layer, summary, why, cando, parent in pool:
            if len(new_nodes) >= new_count:
                break
            add_node(tag, name, layer, summary, why, cando,
                     [{"id": parent, "strength": "soft", "reason": "承接上一层的产出"}] if parent else [],
                     kind="foundation" if layer >= 3 else "capability")
        # 如果深度要求更多节点，补充通用能力节点
        extra_index = 1
        while len(new_nodes) < new_count:
            add_node(
                f"extra-{extra_index}",
                f"{core_name} · 关键能力补强 {extra_index}",
                2,
                f"补强「{core_name}」在真实场景中的一项关键执行能力。",
                "该能力缺失会让目标在复杂场景下无法稳定复现。",
                ["完成一个真实场景的演练并记录结果", "总结一条可复用的检查清单"],
                [{"id": impl_id, "strength": "soft", "reason": "在最小闭环上补强"}],
            )
            extra_index += 1

        # 横向关联：把新节点接入基座网络
        if reuse_nodes:
            new_edges.append({
                "edge_kind": "rel", "from_id": impl_id, "to_id": reuse_nodes[0]["id"],
                "strength_or_type": "uses", "reason": "复用基座能力完成实现",
            })
        if len(reuse_nodes) > 1:
            new_edges.append({
                "edge_kind": "rel", "from_id": eval_id, "to_id": reuse_nodes[1]["id"],
                "strength_or_type": "bridges", "reason": "评估需要对齐基座中的相邻能力",
            })
        if failure_id and mechanism_id:
            new_edges.append({
                "edge_kind": "rel", "from_id": failure_id, "to_id": mechanism_id,
                "strength_or_type": "part-of", "reason": "失败模式从属于核心机制",
            })

        stage_plan = [
            ("S0", "目标与边界", "冻结范围、验收判据与 non-goals", [scope_id]),
            ("S1", "基础准备", "补齐机制与理论先修", [x for x in (mechanism_id, failure_id) if x]),
            ("S2", "核心实现", "打通端到端最小闭环", [x for x in (arch_id, impl_id) if x]),
            ("S3", "评估与联调", "建立评估集、基线并修复问题", [eval_id]),
            ("S4", "上线与运营", "监控、回滚与迭代闭环", [x for x in (observe_id,) if x]),
        ]
        # 将复用节点按层/域分配到阶段
        for node in reuse_nodes:
            layer = int(node.get("layer", 2))
            target = 1 if layer >= 3 else (4 if node.get("domain") in ("ops", "security") else 2)
            if node["id"] not in stage_plan[target][3]:
                stage_plan[target][3].append(node["id"])
        # 按深度裁剪后可能整段没有节点：丢掉空阶段并重排 S0..Sn，避免前端出现阶段编号断档
        planned = [(label, goal, list(dict.fromkeys(nodes))) for _, label, goal, nodes in stage_plan if nodes]
        steps = [
            {"code": f"S{index}", "label": label, "goal": goal, "nodes": nodes}
            for index, (label, goal, nodes) in enumerate(planned)
        ]

        self._stage(on_stage, "validate", "执行 knet 无环校验、层级单调性检查与基座去重…")
        self._delta(on_delta, f"生成 {len(new_nodes)} 个新节点、{len(new_edges)} 条横向关联，准备入库校验。\n")
        time.sleep(self.chunk_delay * 4)

        story = (
            f"用户要在既有知识网络中找到最短路径，交付「{core_name}」："
            f"先冻结边界，再复用 {len(reused_ids)} 个基座能力，补齐 {len(new_nodes)} 个缺失环节，最后用可验收指标闭环。"
        )
        done = (
            f"「{core_name}」端到端链路可稳定运行；评估集与基线可重复；"
            f"核心指标达到预算；监控告警与回滚预案经过一次演练。"
        )
        non_goals = [
            "不追求一次性覆盖所有边缘场景，先保证主链路可验收",
            "不在本目标内重建基座已有能力，优先复用并只补缺口",
            "不引入未经验证的重型依赖或不可回滚的架构改造",
        ]
        return {
            "story": story,
            "done": done,
            "non_goals": non_goals,
            "steps": steps,
            "reused_nodes": reused_ids,
            "new_nodes": new_nodes,
            "new_edges": new_edges,
        }

    # --------------------------------------------------------- expansion
    def expand_node(
        self,
        *,
        node: dict,
        goal: dict,
        context: dict,
        operator: str,
        instruction: str,
        count: int,
        catalog: str = "",
        on_delta: Callable[[str], None] | None = None,
        on_stage: Callable[[str, str], None] | None = None,
        background: str = "",
        prereq_status: str = "",
        note: str = "",
        on_thinking: Callable[[str], None] | None = None,
    ) -> dict:
        if on_thinking:
            for line in self._thinking_lines(str(node.get("name") or node.get("id") or "")):
                on_thinking(line + "\n")
        count = max(1, min(8, int(count or 3)))
        domain = str(node.get("domain") or "craft")
        layer = int(node.get("layer", 2))
        name = str(node.get("name") or node.get("id"))
        node_id = str(node.get("id"))
        slug = hashlib.sha1(f"{node_id}|{operator}|{instruction}".encode("utf-8")).hexdigest()[:6]
        text = f"{name} {node.get('summary', '')} {instruction}"
        matched = self.match_nodes(text, 4)
        base_prereq = [n for n in matched if int(n.get("layer", 2)) >= max(2, layer)]

        self._stage(on_stage, "analyze", f"分析节点「{name}」的上下文与已有先修/关联…")
        self._delta(on_delta, f"算子：{operator}；目标：{goal.get('title', '')}\n")
        time.sleep(self.chunk_delay * 3)

        new_nodes: list[dict] = []
        new_edges: list[dict] = []
        reused: list[str] = []

        def add(
            tag: str,
            title: str,
            target_layer: int,
            summary: str,
            why: str,
            cando: list[str],
            prereq: list[dict] | None = None,
            rel: list[dict] | None = None,
            kind: str | None = None,
        ) -> str:
            new_id = f"{domain}.{tag}-{slug}"
            new_nodes.append({
                "id": new_id,
                "name": title,
                "kind": kind or ("foundation" if target_layer >= 3 else "capability"),
                "layer": target_layer,
                "domain": domain,
                "depth": 3,
                "level": 3,
                "vol": node.get("vol", "slow"),
                "summary": summary,
                "why": why,
                "cando": cando,
                "prereq": prereq or [],
                "rel": rel or [],
            })
            return new_id

        self._stage(on_stage, "generate", "围绕当前节点生成新的能力/机制节点与关系…")
        if operator == "why":
            target_layer = min(4, max(3, layer + 1))
            deeper = [n for n in matched if int(n.get("layer", 2)) >= target_layer]
            parent_prereq = deeper[0]["id"] if deeper else None
            templates = [
                (f"{name}的底层机制", f"解释「{name}」为什么成立，以及它依赖的关键机制。",
                 "不理解机制，只会在固定套路里调用，遇到边界条件无法判断根因。",
                 ["画出该机制的关键状态与输入输出", "构造一个边界输入并解释失效原因"]),
                (f"{name}的前提假设与不变量", f"明确「{name}」成立所依赖的前提假设与必须保持的不变量。",
                 "前提被破坏时系统会静默出错，而不是显式失败。",
                 ["列出 3 条前提假设", "为每条不变量写一个可自动检查的断言"]),
                (f"{name}的理论与权衡边界", f"提炼「{name}」背后的理论依据与不同方案的权衡边界。",
                 "没有权衡框架，选型只能凭直觉，无法解释为什么不用另一种方案。",
                 ["用一张表对比 2 种实现的理论代价", "给出一个不该使用它的真实场景"]),
            ]
            for index in range(count):
                title, summary, why, cando = templates[index % len(templates)]
                add(
                    f"why{index + 1}",
                    f"{title}（{index + 1}）",
                    target_layer,
                    summary,
                    why,
                    cando,
                    [{"id": parent_prereq, "strength": "soft", "reason": "需要基座底层机制支撑"}] if parent_prereq else [],
                    kind="foundation" if target_layer >= 3 else "capability",
                )
            # 新机制成为当前节点的先修
            for item in new_nodes:
                new_edges.append({
                    "edge_kind": "prereq", "from_id": node_id, "to_id": item["id"],
                    "strength_or_type": "soft", "reason": f"补强「{name}」的前置机制",
                })
        elif operator == "how":
            target_layer = max(1, min(2, layer if layer <= 2 else 2))
            templates = [
                ("步骤拆解", f"把「{name}」拆成可执行的最小步骤，并定义每步的完成信号。",
                 "步骤不拆细，执行时会在模糊环节反复返工。",
                 ["写出 5 个可执行步骤及完成信号", "按步骤跑一遍并记录卡点"]),
                ("接口与数据契约", f"明确「{name}」落地时的输入输出、数据结构与错误码契约。",
                 "契约不清会让人工联调变成猜谜，异常路径无法覆盖。",
                 ["写出接口字段表与错误码表", "用 mock 数据验证 3 条异常路径"]),
                ("验收脚本", f"为「{name}」编写可重复执行的验收脚本与样例数据。",
                 "没有自动化验收，每次改动都要靠手工回归，容易漏测。",
                 ["编写一个覆盖主链路的验收脚本", "在 CI 或本地一键执行并输出报告"]),
            ]
            for index in range(count):
                title, summary, why, cando = templates[index % len(templates)]
                add(
                    f"how{index + 1}",
                    f"{name} · {title}（{index + 1}）",
                    target_layer,
                    summary,
                    why,
                    cando,
                    [{"id": node_id, "strength": "hard", "reason": f"必须先掌握「{name}」"}],
                )
            # 新子能力依赖当前节点（已在 prereq 中）
        elif operator == "alt_fail":
            rel_types = ["alternative", "contrast", "diagnoses"]
            templates = [
                ("替代方案对比", "alternative", f"评估「{name}」的替代方案与切换成本。",
                 "只知一种方案会在约束变化时失去选择空间。",
                 ["列出 2 个替代方案与切换成本", "给出一个明确的选型决策表"]),
                ("易混概念对照", "contrast", f"对照「{name}」与相邻易混概念的边界。",
                 "概念混淆会导致在错误场景使用错误工具。",
                 ["写出一张 3 列对照表（概念/适用/禁用）", "各举一个真实误用案例"]),
                ("故障诊断与排障", "diagnoses", f"为「{name}」建立症状到根因的排障路径。",
                 "没有排障路径，线上问题只能靠反复试错。",
                 ["写出症状 → 检查项 → 根因的决策树", "用一次真实故障复盘验证"]),
            ]
            for index in range(count):
                title, rel_type, summary, why, cando = templates[index % len(templates)]
                new_id = add(
                    f"alt{index + 1}",
                    f"{name} · {title}",
                    max(1, min(2, layer if layer <= 2 else 2)),
                    summary,
                    why,
                    cando,
                    rel=[{"type": rel_type, "to": node_id}],
                )
                new_edges.append({
                    "edge_kind": "rel", "from_id": new_id, "to_id": node_id,
                    "strength_or_type": rel_type, "reason": f"围绕「{name}」的横向对比/排障",
                })
        else:
            custom = instruction.strip() or f"围绕「{name}」补强一项关键能力"
            target_layer = max(1, min(2, layer if layer <= 2 else 2))
            for index in range(count):
                add(
                    f"custom{index + 1}",
                    f"{name} · {custom[:24]}（{index + 1}）",
                    target_layer,
                    f"按用户指令「{custom}」围绕「{name}」补充的可执行能力。",
                    f"该能力补齐后，才能把「{name}」稳定应用到当前目标。",
                    [f"围绕「{custom}」完成一个真实练习", "写出练习结果与下一步改进项"],
                    prereq=[{"id": node_id, "strength": "soft", "reason": "在当前节点基础上扩展"}] if layer <= target_layer else [],
                    rel=[{"type": "uses", "to": node_id}],
                )

        # 复用基座节点，横向接入网络
        for item in matched[:2]:
            if item["id"] == node_id:
                continue
            reused.append(item["id"])
            new_edges.append({
                "edge_kind": "rel", "from_id": node_id, "to_id": item["id"],
                "strength_or_type": "uses", "reason": "复用基座中的相邻能力形成网络",
            })

        self._stage(on_stage, "validate", "执行自环拦截、层级单调与先修 DAG 无环校验…")
        self._delta(on_delta, f"生成 {len(new_nodes)} 个节点、{len(new_edges)} 条关系。\n")
        time.sleep(self.chunk_delay * 3)
        return {
            "reused_nodes": reused,
            "new_nodes": new_nodes,
            "new_edges": new_edges,
            "story": "",
            "done": "",
            "non_goals": [],
            "steps": [],
        }

    # ------------------------------------------------------------- chat
    def _stream_markdown(self, text: str, on_delta: Callable[[str], None] | None = None) -> Iterator[str]:
        # 按 18-30 字符切块，模拟真实模型的流式输出
        index = 0
        step = 22
        while index < len(text):
            chunk = text[index:index + step]
            index += step
            if on_delta:
                on_delta(chunk)
            if self.chunk_delay:
                time.sleep(self.chunk_delay)
            yield chunk

    def chat(
        self,
        messages: list[dict],
        *,
        node: dict,
        goal: dict,
        context: dict,
        user_message: str,
        quick_action: str = "",
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        name = node.get("name", node.get("id"))
        if on_thinking:
            for line in self._thinking_lines(str(name)):
                on_thinking(line + "\n")
        node_id = node.get("id", "")
        cando = node.get("cando") or []
        prereq = context.get("prereq") or []
        dependents = context.get("dependents") or []
        goal_title = goal.get("title", "") or "当前目标"
        question = (user_message or "").strip()
        quick = quick_action or ""

        intro = {
            "explain": f"先把「{name}」讲成人话：它不是为了考试存在，而是为了解决「{goal_title}」里一个具体的卡点。",
            "pitfall": f"「{name}」最危险的地方不是不会用，而是**以为自己在用**。下面按失败信号来拆。",
            "landing": f"把「{name}」落进「{goal_title}」，关键不是学完，而是找到最小可验收闭环。",
            "exercise": f"给你一道围绕「{name}」的实操题，做完就能判断是否真的掌握。",
        }.get(quick, f"你问的是「{name}」在「{goal_title}」里的用法。先给结论，再拆依据。")

        lines = [
            f"## {name}",
            "",
            f"> {intro}",
            "",
            "### 一句话结论",
            "",
            f"{str(node.get('summary') or name).rstrip('。.!！')}。在目标「{goal_title}」里，它是你需要掌握的一步。"
            f"学懂的标准不是「看过」，而是能独立做完下面的小练习。",
            "",
            "### 为什么它在这里",
            "",
            f"{node.get('why') or '缺少它会导致后续环节无法稳定成立。'}",
            "",
        ]
        if prereq:
            lines += [
                "### 学之前先确认",
                "",
                "在继续之前，确认你已经能：",
                "",
            ]
            for item in prereq[:4]:
                strength = "必须先会" if item.get("strength", "hard") == "hard" else "会一点更好"
                lines.append(f"- {item.get('name', '')}（{strength}）")
            lines.append("")
        if quick == "pitfall":
            lines += [
                "### 三个典型踩坑",
                "",
                "1. **只复制步骤，不理解边界**：换个输入就失效。现象是「本地能跑、线上不对」。",
                "2. **跳过先修直接上手**：调不通时无法判断是工具问题还是前置概念缺失。",
                "3. **没有验收信号**：做完不知道对不对，最后靠感觉判断。",
                "",
                "规避方式：每个动作都配一个可观察的验证信号，先小样本跑通再放量。",
                "",
            ]
        elif quick == "exercise":
            lines += [
                "### 实操题（30 分钟）",
                "",
                f"围绕「{name}」构造一个最小场景：",
                "",
                "1. 准备 3 条真实输入，其中 1 条是边界或异常输入；",
                "2. 跑通主链路并记录关键中间结果；",
                "3. 故意制造一次失败，写出你如何定位根因；",
                "4. 给出你会如何验证修复有效。",
                "",
                "**验收标准**：能解释每一步为什么这样做；异常输入有明确处理；"
                "结果可被他人按你的记录复现。",
                "",
            ]
        else:
            lines += [
                "### 可以这样开始",
                "",
                f"1. 用一句话写下「{name}」在你的目标里解决什么问题；",
                f"2. 先看它需要哪些前置（{'、'.join(p.get('name', '') for p in prereq[:3]) or '不需要前置，可以直接开始'}），把缺的先补上；",
                "3. 做一个小练习，只做最必要的一步，先让它跑起来；",
                "4. 对照下面的「学会的标准」检查，没通过就回到第 2 步；",
                "5. 把结论写进笔记，下次遇到可以直接翻。",
                "",
            ]
        if cando:
            lines += ["### 学会的标准（照着做）", ""]
            for item in cando[:5]:
                lines.append(f"- [ ] {item}")
            lines.append("")
        if dependents:
            lines += [
                "### 学会后可以接着学",
                "",
                "、".join(f"{d.get('name', '')}" for d in dependents[:5]),
                "",
            ]
        if question:
            lines += [
                "### 针对你的问题",
                "",
                f"你问：“{question}”。",
                "",
                f"先用一句话回答：先弄清「{name}」在解决什么问题、什么时候用、什么时候不用；"
                "再拿一个小例子试一试，能复述并做对，才算真的学会。",
                "",
            ]
        lines += [
            "---",
            "",
            "下一步：在「学懂它」里勾选你能做到的标准；做不到的，点「还要先学什么？」补充先学内容。",
        ]
        yield from self._stream_markdown("\n".join(lines), on_delta)

    def workspace_chat(
        self,
        messages: list[dict],
        *,
        goal: dict | None,
        focus_node: dict | None,
        context: dict | None,
        user_message: str,
        intent: str = "",
        on_delta: Callable[[str], None] | None = None,
        on_thinking: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        if focus_node:
            yield from self.chat(
                messages,
                node=focus_node,
                goal=goal or {"title": "全库浏览"},
                context=context or {},
                user_message=user_message,
                on_delta=on_delta,
                on_thinking=on_thinking,
            )
            return
        if on_thinking:
            for line in self._thinking_lines(user_message):
                on_thinking(line + "\n")
        goal_title = (goal or {}).get("title", "全库知识网")
        lines = [
            f"## 关于「{goal_title}」",
            "",
            f"> 收到：{user_message}",
            "",
            "### 先给结论",
            "",
            "不用先把所有基础学完再开始。选一个你真正想做成的小东西，边做边补最必要的基础，"
            "学得更快，也更不容易放弃。",
            "",
            "### 建议的下一步",
            "",
            "1. **说清你想做成什么**：一句话说明做给谁、用来做什么；",
            "2. **先做最小版本**：只保留一两个最必要的功能，先让它跑起来；",
            "3. **每学一点就检查一次**：写一句「我做到了什么」，比看完多少教程更可靠；",
            "4. **需要帮助时直接问**：把你卡住的步骤和看到的报错贴给我。",
            "",
            "如果你愿意，我可以直接把这个方向拆成一条可照着学的路径。",
        ]
        yield from self._stream_markdown("\n".join(lines), on_delta)

    # -------------------------------------------------------- study guide
    def study_guide(
        self,
        messages: list[dict],
        *,
        node: dict,
        goal: dict,
        progress: dict | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> Iterator[str]:
        name = node.get("name", node.get("id"))
        goal_title = goal.get("title", "")
        cando = node.get("cando") or []
        custom = (progress or {}).get("custom_cando") or []
        goal_text = f"{goal_title} {goal.get('prompt', '')}"
        if re.search(r"(零基础|学编程|什么都不懂|没写过?代码|第一个网页|新手入门)", goal_text):
            lines = [
                f"# {name} · 学习卡",
                "",
                f"> 目标：{goal_title}",
                "",
                "## 它是什么（用大白话说）",
                "",
                f"{node.get('summary') or name}",
                "",
                f"**为什么需要学它**：{node.get('why') or '它是继续往下学的基础。'}",
                "",
                "## 跟着做",
                "",
            ]
            for index, item in enumerate(cando, 1):
                lines.append(f"{index}. {item}")
            lines += [
                f"{len(cando) + 1}. 做完后，用自己的话把「{name}」讲给一个朋友听；讲不清的地方回到上面再看一遍。",
                "",
                "## 容易卡住的地方",
                "",
                "- **看着懂、动手就不会**：这很正常。把例子亲手敲一遍，哪怕照着抄，也比只看强。",
                "- **报错了不知道怎么办**：先抄下完整的报错信息，再搜索；把报错和截图发出来求助会更快。",
                "- **一次想学太多**：先只完成上面的一个练习，做完了再学下一步。",
                "",
                "## 自测",
                "",
                f"1. 用一句大白话说明「{name}」是什么、用来做什么。",
                f"2. 不看答案，独立完成一次「{(cando[0] if cando else '动手试一试')}」。",
                "3. 如果让你把这个知识点教给刚入门的朋友，你会怎么举例？",
                "",
                "> 示例模式的学习卡由本地模板生成，仅供体验；接入真实 AI 后会结合你的情况讲得更细。",
                "",
            ]
            if custom:
                lines += ["## 你补充的验收项", ""] + [f"- [ ] {item}" for item in custom] + [""]
            yield from self._stream_markdown("\n".join(lines), on_delta)
            return
        lines = [
            f"# {name} · 学习卡",
            "",
            f"> 目标：{goal_title} · 节点 `{node.get('id')}` · L{node.get('layer')} / {node.get('domain')}",
            "",
            "## 核心心智模型",
            "",
            f"{node.get('summary') or name}。把它放进「{goal_title}」时，先问三个问题：",
            "",
            "1. **它解决什么问题**：没有它，哪一步会变得不可靠？",
            "2. **它的边界在哪**：什么输入/规模/约束下不再适用？",
            "3. **它和相邻概念的区别**：什么时候该用它，什么时候该换方案？",
            "",
            f"一句话记忆：*{name} 的价值不在「会用」，而在「知道何时不该用」。*",
            "",
            "## 最小实战步骤",
            "",
            f"1. **对齐目标**：写出「{name}」在当前目标中的输入、输出与失败信号。",
            "2. **补最必要的基础**：只补会卡住当前这一步的内容，不要展开成无限学习。",
            "3. **跑最小闭环**：用 3 条真实样例跑通，保留日志与中间结果。",
            "4. **制造一次失败**：构造边界输入，观察系统如何失败，记录根因。",
            "5. **建立验收**：把下面的 cando 变成可重复执行的检查。",
            "6. **写回笔记**：记录结论、仍不确定的边界与下一步。",
            "",
            "## 常见踩坑",
            "",
            "1. **现象**：示例能跑，真实数据失败。**原因**：只验证了理想输入。**规避**：先收集边界样例。",
            "2. **现象**：调参很久没有提升。**原因**：没有基线，无法判断是否真的变好。**规避**：先固化评估集与基线。",
            "3. **现象**：上线后问题发现很慢。**原因**：缺少可观察指标。**规避**：每个关键环节至少一个日志或指标。",
            "4. **现象**：换个环境就不可用。**原因**：隐含依赖未显式声明。**规避**：把配置、版本与数据依赖写进运行说明。",
            "",
            "## 自测检验题",
            "",
            f"1. 用 3 句话解释「{name}」的核心机制，并指出一个它不适用的场景。",
            "2. 给出一个边界输入，说明系统会发生什么，你如何检测。",
            "3. 如果要把延迟降低 30%，你会先改哪一层？为什么？",
            "4. 设计一个能在 10 分钟内跑完的回归检查，覆盖主链路与一个异常路径。",
            "5. 写出你会如何向非技术同学解释它的价值与限制。",
            "",
            "**参考答案要点**：机制题看是否提到前提与不变量；边界题看是否有可观察信号；"
            "优化题看是否有基线；回归题看是否覆盖异常；表达题看是否能不用术语讲清权衡。",
            "",
        ]
        if cando or custom:
            lines += ["## 本节点的验收清单", ""]
            for item in cando:
                lines.append(f"- [ ] {item}")
            for item in custom:
                lines.append(f"- [ ] {item}（自定义）")
            lines.append("")
        yield from self._stream_markdown("\n".join(lines), on_delta)

    # --------------------------------------------------------------- test
    def test_connection(self) -> dict:
        return {
            "ok": True,
            "latency_ms": 1,
            "message": "示例模式可用：基于知识库做关键词匹配和模板生成，无需 API Key（不是真 AI 回答）。",
        }


# ---------------------------------------------------------------------------
# 工厂
# ---------------------------------------------------------------------------
def build_provider(config: dict, catalog: list[dict], *, force_demo: bool = False):
    effective = "demo" if force_demo else effective_provider(config)
    if effective == "demo":
        return DemoProvider(catalog, thinking_mode=str(config.get("thinking_mode") or "auto"))
    return HttpLLMProvider(config)


def provider_name(provider) -> str:
    return "demo" if isinstance(provider, DemoProvider) else str(getattr(provider, "kind", "unknown"))


def provider_model(provider, config: dict) -> str:
    if isinstance(provider, DemoProvider):
        return "demo-heuristic-v1"
    return str(getattr(provider, "model", "") or config.get("model") or "")
