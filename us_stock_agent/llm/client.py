"""Unified LLM client supporting Gemini Interactions API and OpenAI-compatible endpoints."""

from __future__ import annotations

import json
import logging
import threading
import time
from abc import ABC, abstractmethod
from typing import Any, TypeVar

import requests
from pydantic import BaseModel

from us_stock_agent.config import AppConfig

logger = logging.getLogger(__name__)

T = TypeVar("T", bound=BaseModel)

UNSUPPORTED_SCHEMA_KEYS = {
    "$defs",
    "definitions",
    "minLength",
    "maxLength",
    "minProperties",
    "maxProperties",
    "uniqueItems",
    "contains",
    "minContains",
    "maxContains",
    "default",
}


def clean_json_schema_for_gemini(schema_model: type[BaseModel]) -> dict[str, Any]:
    """Convert a Pydantic v2 JSON schema into an inlined Gemini-compatible schema."""
    raw = schema_model.model_json_schema()
    defs = raw.get("$defs", {})

    def resolve(node: Any, seen_refs: frozenset[str] = frozenset()) -> Any:
        if isinstance(node, list):
            return [resolve(item, seen_refs) for item in node]
        if not isinstance(node, dict):
            return node

        if "$ref" in node:
            ref_path = str(node["$ref"])
            ref_name = ref_path.rsplit("/", 1)[-1]
            if ref_name in defs and ref_name not in seen_refs:
                merged = dict(defs[ref_name])
                for k, v in node.items():
                    if k != "$ref":
                        merged[k] = v
                return resolve(merged, seen_refs | {ref_name})

        # Simplify Pydantic's anyOf: [T, {type: null}] into nullable type array when simple
        if "anyOf" in node and isinstance(node["anyOf"], list):
            non_null = [x for x in node["anyOf"] if x != {"type": "null"}]
            has_null = len(non_null) < len(node["anyOf"])
            if has_null and len(non_null) == 1:
                resolved_inner = resolve(non_null[0], seen_refs)
                if isinstance(resolved_inner, dict) and isinstance(resolved_inner.get("type"), str):
                    out_node = dict(resolved_inner)
                    out_node["type"] = [resolved_inner["type"], "null"]
                    for k, v in node.items():
                        if k not in {"anyOf"} and k not in UNSUPPORTED_SCHEMA_KEYS:
                            out_node.setdefault(k, v)
                    return out_node

        cleaned: dict[str, Any] = {}
        for k, v in node.items():
            if k in UNSUPPORTED_SCHEMA_KEYS:
                continue
            cleaned[k] = resolve(v, seen_refs)
        return cleaned

    return resolve(raw)


def _strip_json_fences(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        lines = stripped.splitlines()
        if len(lines) >= 3 and lines[-1].strip().startswith("```"):
            stripped = "\n".join(lines[1:-1]).strip()
    return stripped


class BaseLLMClient(ABC):
    """Abstract interface for structured and text LLM generation."""

    model_label: str = "unknown"

    @abstractmethod
    def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        schema_model: type[T],
        fast: bool = False,
    ) -> T:
        """Generate a validated Pydantic model instance."""

    @abstractmethod
    def generate_text(
        self,
        system_instruction: str,
        user_prompt: str,
        fast: bool = False,
    ) -> str:
        """Generate plain text output."""


class GeminiLLMClient(BaseLLMClient):
    """Google Gemini API client using the official google-genai Interactions API."""

    def __init__(
        self,
        api_key: str,
        primary_model: str = "gemini-4-hydrogen",
        fast_model: str = "gemini-3.5-flash-lite",
        backup_model: str = "gemini-3.1-flash-lite",
        min_interval_sec: float = 4.0,
        circuit_breaker_threshold: int = 2,
    ) -> None:
        from google import genai
        from google.genai import types

        self._client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=45000,
                retry_options=types.HttpRetryOptions(attempts=1),
            ),
        )
        self.primary_model = primary_model
        self.fast_model = fast_model
        self.backup_model = backup_model
        self.min_interval_sec = max(0.0, min_interval_sec)
        self.circuit_breaker_threshold = max(1, circuit_breaker_threshold)
        self.model_label = f"gemini:{primary_model}"
        self._rate_lock = threading.Lock()
        self._last_call_ts = 0.0
        self._health_lock = threading.Lock()
        self._model_failures: dict[str, int] = {}

    def _throttle(self) -> None:
        if self.min_interval_sec <= 0:
            return
        with self._rate_lock:
            now = time.monotonic()
            wait = self.min_interval_sec - (now - self._last_call_ts)
            if wait > 0:
                time.sleep(wait)
            self._last_call_ts = time.monotonic()

    def _candidate_models(self, fast: bool) -> list[str]:
        raw = (
            [self.fast_model, self.backup_model, self.primary_model]
            if fast
            else [self.primary_model, self.fast_model, self.backup_model]
        )
        deduped = list(dict.fromkeys(m for m in raw if m))
        with self._health_lock:
            healthy = [m for m in deduped if self._model_failures.get(m, 0) < self.circuit_breaker_threshold]
        return healthy or deduped

    def _record_success(self, model: str) -> None:
        with self._health_lock:
            self._model_failures[model] = 0

    def _record_failure(self, model: str) -> None:
        with self._health_lock:
            self._model_failures[model] = self._model_failures.get(model, 0) + 1

    def _call_interaction(
        self,
        model: str,
        system_instruction: str,
        user_prompt: str,
        response_format: dict[str, Any] | None = None,
    ) -> str:
        last_exc: Exception | None = None
        for attempt in range(2):
            self._throttle()
            try:
                kwargs: dict[str, Any] = {
                    "model": model,
                    "system_instruction": system_instruction,
                    "input": user_prompt,
                    "store": False,
                }
                if response_format is not None:
                    kwargs["response_format"] = response_format
                interaction = self._client.interactions.create(**kwargs)
                text = getattr(interaction, "output_text", None)
                if not text:
                    raise RuntimeError("Empty output_text returned by Gemini Interactions API")
                self._record_success(model)
                return str(text)
            except Exception as exc:
                last_exc = exc
                msg = str(exc).lower()
                is_rate_limit = "429" in msg or "quota" in msg or "too many requests" in msg
                is_overloaded = "503" in msg or "service_unavailable" in msg or "high demand" in msg
                is_transient = is_rate_limit or is_overloaded or any(
                    tok in msg for tok in ("500", "502", "504", "timeout")
                )
                if attempt == 0 and is_transient:
                    backoff = 6.0 if is_rate_limit else 2.0
                    logger.warning(
                        "Gemini API transient error on %s (attempt 1/2): %s. Retrying in %.1fs...",
                        model,
                        exc,
                        backoff,
                    )
                    time.sleep(backoff)
                    continue
                if is_rate_limit or is_overloaded:
                    self._record_failure(model)
                break
        raise RuntimeError(f"Gemini call failed on model {model}: {last_exc}") from last_exc

    def _call_with_fallback(
        self,
        system_instruction: str,
        user_prompt: str,
        response_format: dict[str, Any] | None,
        fast: bool,
    ) -> str:
        models = self._candidate_models(fast=fast)
        last_exc: Exception | None = None
        for idx, model in enumerate(models):
            try:
                return self._call_interaction(
                    model=model,
                    system_instruction=system_instruction,
                    user_prompt=user_prompt,
                    response_format=response_format,
                )
            except Exception as exc:
                last_exc = exc
                if idx + 1 < len(models):
                    logger.warning(
                        "Model %s failed (%s); failing over to %s",
                        model,
                        exc,
                        models[idx + 1],
                    )
        raise RuntimeError(f"All Gemini candidate models failed: {last_exc}") from last_exc

    def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        schema_model: type[T],
        fast: bool = False,
    ) -> T:
        schema = clean_json_schema_for_gemini(schema_model)
        response_format = {
            "type": "text",
            "mime_type": "application/json",
            "schema": schema,
        }
        raw_text = self._call_with_fallback(
            system_instruction=system_instruction,
            user_prompt=user_prompt,
            response_format=response_format,
            fast=fast,
        )
        return schema_model.model_validate_json(_strip_json_fences(raw_text))

    def generate_text(
        self,
        system_instruction: str,
        user_prompt: str,
        fast: bool = False,
    ) -> str:
        return self._call_with_fallback(
            system_instruction=system_instruction,
            user_prompt=user_prompt,
            response_format=None,
            fast=fast,
        )


class OpenAICompatibleLLMClient(BaseLLMClient):
    """Lightweight OpenAI-compatible client (supports Ollama, Groq, OpenRouter free tiers)."""

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str = "",
        min_interval_sec: float = 1.0,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.api_key = api_key
        self.min_interval_sec = max(0.0, min_interval_sec)
        self.model_label = f"openai-compat:{model}"
        self._rate_lock = threading.Lock()
        self._last_call_ts = 0.0

    def _throttle(self) -> None:
        if self.min_interval_sec <= 0:
            return
        with self._rate_lock:
            now = time.monotonic()
            wait = self.min_interval_sec - (now - self._last_call_ts)
            if wait > 0:
                time.sleep(wait)
            self._last_call_ts = time.monotonic()

    def _chat(self, system_instruction: str, user_prompt: str, json_mode: bool = False) -> str:
        self._throttle()
        url = f"{self.base_url}/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system_instruction},
                {"role": "user", "content": user_prompt},
            ],
        }
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        resp = requests.post(url, headers=headers, json=payload, timeout=90)
        resp.raise_for_status()
        data = resp.json()
        return str(data["choices"][0]["message"]["content"])

    def generate_structured(
        self,
        system_instruction: str,
        user_prompt: str,
        schema_model: type[T],
        fast: bool = False,
    ) -> T:
        schema_str = json.dumps(clean_json_schema_for_gemini(schema_model), ensure_ascii=False)
        augmented_prompt = (
            f"{user_prompt}\n\n"
            f"请严格返回符合以下 JSON Schema 的纯 JSON 对象（不要输出额外说明）：\n{schema_str}"
        )
        raw = self._chat(system_instruction, augmented_prompt, json_mode=True)
        return schema_model.model_validate_json(_strip_json_fences(raw))

    def generate_text(
        self,
        system_instruction: str,
        user_prompt: str,
        fast: bool = False,
    ) -> str:
        return self._chat(system_instruction, user_prompt, json_mode=False)


def create_llm_client(config: AppConfig) -> BaseLLMClient | None:
    """Create configured LLM client, or return None if disabled/unconfigured."""
    if config.no_llm:
        return None
    if config.gemini_api_key:
        return GeminiLLMClient(
            api_key=config.gemini_api_key,
            primary_model=config.gemini_model,
            fast_model=config.gemini_fast_model,
            min_interval_sec=config.gemini_min_interval_sec,
        )
    if config.openai_base_url and config.openai_model:
        return OpenAICompatibleLLMClient(
            base_url=config.openai_base_url,
            model=config.openai_model,
            api_key=config.openai_api_key,
        )
    return None
