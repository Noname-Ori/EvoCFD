from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from typing import Any
from urllib import error, request

from .http_deadline import urlopen_with_deadline


VISION_COMPAT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"
DEFAULT_RESIDUAL_VLM_MODEL = "ZHIPU/GLM-5.3-Flash"


class VisionClientError(RuntimeError):
    """Raised when an OpenAI-compatible vision API cannot return usable output."""


@dataclass(slots=True)
class OpenAICompatibleVisionClient:
    api_key: str | None = None
    model: str = DEFAULT_RESIDUAL_VLM_MODEL
    base_url: str = VISION_COMPAT_BASE_URL
    timeout_seconds: int = 120
    max_tokens: int = 4096
    max_retries: int = 2
    retry_base_delay_seconds: float = 2.0
    retry_max_delay_seconds: float = 8.0
    enable_thinking: bool | None = None
    reasoning_effort: str = ""
    last_usage: dict[str, Any] | None = None

    @classmethod
    def from_env(
        cls,
        *,
        model: str | None = None,
        base_url: str | None = None,
        timeout_seconds: int | None = None,
        max_tokens: int | None = None,
    ) -> "OpenAICompatibleVisionClient":
        enable_thinking = os.environ.get("RESIDUAL_VLM_ENABLE_THINKING")
        return cls(
            api_key=(
                os.environ.get("RESIDUAL_VLM_API_KEY")
                or os.environ.get("DASHSCOPE_API_KEY")
                or os.environ.get("QWEN_API_KEY")
                or os.environ.get("GLM_API_KEY")
                or os.environ.get("ZHIPU_API_KEY")
            ),
            model=model or os.environ.get("RESIDUAL_VLM_MODEL", DEFAULT_RESIDUAL_VLM_MODEL),
            base_url=(base_url or os.environ.get("RESIDUAL_VLM_BASE_URL", VISION_COMPAT_BASE_URL)).rstrip("/"),
            timeout_seconds=timeout_seconds
            if timeout_seconds is not None
            else int(os.environ.get("RESIDUAL_VLM_TIMEOUT_SECONDS", "120")),
            max_tokens=max_tokens
            if max_tokens is not None
            else int(os.environ.get("RESIDUAL_VLM_MAX_TOKENS", "4096")),
            max_retries=int(os.environ.get("RESIDUAL_VLM_MAX_RETRIES", "2")),
            retry_base_delay_seconds=float(os.environ.get("RESIDUAL_VLM_RETRY_BASE_DELAY_SECONDS", "2")),
            retry_max_delay_seconds=float(os.environ.get("RESIDUAL_VLM_RETRY_MAX_DELAY_SECONDS", "8")),
            enable_thinking=_parse_bool(enable_thinking) if enable_thinking is not None else None,
            reasoning_effort=os.environ.get("RESIDUAL_VLM_REASONING_EFFORT", ""),
        )

    def chat(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.0,
        response_format: dict[str, str] | None = None,
        max_tokens: int | None = None,
    ) -> str:
        if not self.api_key:
            raise VisionClientError(
                "Vision API key is missing; set RESIDUAL_VLM_API_KEY, DASHSCOPE_API_KEY, "
                "QWEN_API_KEY, GLM_API_KEY, or ZHIPU_API_KEY."
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
            "max_tokens": max_tokens if max_tokens is not None else self.max_tokens,
        }
        if self.enable_thinking is not None:
            payload["enable_thinking"] = self.enable_thinking
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        if response_format:
            payload["response_format"] = response_format

        body = json.dumps(payload).encode("utf-8")
        req = request.Request(
            f"{self.base_url.rstrip('/')}/chat/completions",
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )

        data: dict[str, Any] | None = None
        for attempt in range(max(0, self.max_retries) + 1):
            try:
                with urlopen_with_deadline(req, timeout_seconds=self.timeout_seconds) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                break
            except error.HTTPError as exc:
                message = exc.read().decode("utf-8", errors="replace")
                if _should_retry_http(exc.code) and attempt < self.max_retries:
                    time.sleep(_retry_delay_seconds(self, attempt))
                    continue
                raise VisionClientError(f"Vision API HTTP {exc.code}: {message}") from exc
            except (error.URLError, TimeoutError) as exc:
                if attempt < self.max_retries:
                    time.sleep(_retry_delay_seconds(self, attempt))
                    continue
                raise VisionClientError(f"Vision API request failed: {exc}") from exc
            except json.JSONDecodeError as exc:
                raise VisionClientError(f"Vision API request failed: {exc}") from exc
        if data is None:
            raise VisionClientError("Vision API request failed without a response.")

        try:
            self.last_usage = data.get("usage")
            choice = data["choices"][0]
            message = choice["message"]
            content = _message_content_text(message.get("content"))
        except (KeyError, IndexError, TypeError) as exc:
            raise VisionClientError(f"Vision API response shape is invalid: {data!r}") from exc
        if not content.strip():
            finish_reason = choice.get("finish_reason") if isinstance(choice, dict) else None
            reasoning = message.get("reasoning_content") if isinstance(message, dict) else None
            detail = f"finish_reason={finish_reason}"
            if reasoning:
                detail += "; response contained reasoning_content but empty content"
            raise VisionClientError(f"Vision API returned empty content ({detail}).")
        return content

    def chat_json(
        self,
        messages: list[dict[str, Any]],
        *,
        temperature: float = 0.0,
        max_tokens: int | None = None,
    ) -> dict[str, Any]:
        content = self.chat(messages, temperature=temperature, max_tokens=max_tokens)
        cleaned = _strip_json_fence(content)
        try:
            return json.loads(cleaned)
        except json.JSONDecodeError:
            start = cleaned.find("{")
            end = cleaned.rfind("}")
            if start >= 0 and end > start:
                try:
                    return json.loads(cleaned[start : end + 1])
                except json.JSONDecodeError:
                    pass
            raise VisionClientError(f"Vision response was not valid JSON: {content}") from None


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _should_retry_http(status_code: int) -> bool:
    return status_code == 429 or 500 <= status_code <= 599


def _retry_delay_seconds(client: OpenAICompatibleVisionClient, attempt: int) -> float:
    delay = client.retry_base_delay_seconds * (2 ** max(0, attempt))
    return max(0.0, min(client.retry_max_delay_seconds, delay))


def _strip_json_fence(content: str) -> str:
    stripped = content.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) >= 3 and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return stripped


def _message_content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                text = item.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return "" if content is None else str(content)
