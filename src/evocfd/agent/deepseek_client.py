from __future__ import annotations

import json
import os
import random
import time
from dataclasses import dataclass
from typing import Any
from urllib import error, request

from .http_deadline import urlopen_with_deadline

DEEPSEEK_BASE_URL = "https://api.deepseek.com"
DASHSCOPE_COMPAT_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


class DeepSeekClientError(RuntimeError):
    """Raised when the DeepSeek API cannot return a usable response."""


@dataclass(slots=True)
class DeepSeekClient:
    api_key: str | None = None
    model: str = "deepseek-v4-pro"
    base_url: str = DEEPSEEK_BASE_URL
    timeout_seconds: int = 120
    max_retries: int = 2
    retry_base_delay_seconds: float = 2.0
    retry_max_delay_seconds: float = 30.0
    reasoning_effort: str = "high"
    enable_thinking: bool | None = None
    last_usage: dict[str, Any] | None = None

    @classmethod
    def from_env(cls) -> "DeepSeekClient":
        api_key = (
            os.environ.get("DEEPSEEK_API_KEY")
            or os.environ.get("DASHSCOPE_API_KEY")
            or os.environ.get("QWEN_API_KEY")
        )
        default_base_url = DEEPSEEK_BASE_URL if os.environ.get("DEEPSEEK_API_KEY") else DASHSCOPE_COMPAT_BASE_URL
        enable_thinking = os.environ.get("DEEPSEEK_ENABLE_THINKING")
        return cls(
            api_key=api_key,
            model=os.environ.get("DEEPSEEK_MODEL", "deepseek-v4-pro"),
            base_url=os.environ.get("DEEPSEEK_BASE_URL", default_base_url).rstrip("/"),
            timeout_seconds=int(os.environ.get("DEEPSEEK_TIMEOUT_SECONDS", "120")),
            max_retries=int(os.environ.get("DEEPSEEK_MAX_RETRIES", "2")),
            retry_base_delay_seconds=float(os.environ.get("DEEPSEEK_RETRY_BASE_DELAY_SECONDS", "2")),
            retry_max_delay_seconds=float(os.environ.get("DEEPSEEK_RETRY_MAX_DELAY_SECONDS", "30")),
            reasoning_effort=os.environ.get("DEEPSEEK_REASONING_EFFORT", "high"),
            enable_thinking=_parse_bool(enable_thinking) if enable_thinking is not None else None,
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        response_format: dict[str, str] | None = None,
    ) -> str:
        if not self.api_key:
            raise DeepSeekClientError(
                "DeepSeek API key is missing; set DEEPSEEK_API_KEY, DASHSCOPE_API_KEY, or QWEN_API_KEY."
            )

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if self.reasoning_effort:
            payload["reasoning_effort"] = self.reasoning_effort
        if self.enable_thinking is not None:
            payload["enable_thinking"] = self.enable_thinking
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
        last_error: Exception | None = None
        attempts = max(1, self.max_retries)
        for attempt in range(attempts):
            try:
                with urlopen_with_deadline(req, timeout_seconds=self.timeout_seconds) as resp:
                    data = json.loads(resp.read().decode("utf-8"))
                break
            except error.HTTPError as exc:
                message = exc.read().decode("utf-8", errors="replace")
                last_error = DeepSeekClientError(f"DeepSeek API HTTP {exc.code}: {message}")
                if _is_retryable_http_error(exc) and attempt < attempts - 1:
                    time.sleep(_retry_delay_seconds(self, attempt, exc))
                    continue
                raise last_error from exc
            except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
                last_error = exc
                if attempt < attempts - 1:
                    time.sleep(_retry_delay_seconds(self, attempt))
        else:
            raise DeepSeekClientError(f"DeepSeek API request failed after {self.max_retries} attempt(s): {last_error}") from last_error

        try:
            self.last_usage = data.get("usage")
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise DeepSeekClientError(f"DeepSeek API response shape is invalid: {data!r}") from exc

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
    ) -> dict[str, Any]:
        content = self.chat(
            messages,
            temperature=temperature,
            response_format={"type": "json_object"},
        )
        try:
            return json.loads(content)
        except json.JSONDecodeError as exc:
            raise DeepSeekClientError(f"DeepSeek response was not valid JSON: {content}") from exc


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _is_retryable_http_error(exc: error.HTTPError) -> bool:
    return exc.code in {429, 500, 502, 503, 504}


def _retry_delay_seconds(client: DeepSeekClient, attempt: int, exc: error.HTTPError | None = None) -> float:
    retry_after = _retry_after_seconds(exc) if exc is not None else None
    if retry_after is not None:
        return min(client.retry_max_delay_seconds, retry_after)
    base = max(0.0, client.retry_base_delay_seconds)
    maximum = max(base, client.retry_max_delay_seconds)
    delay = min(maximum, base * (2**attempt))
    return delay + random.uniform(0.0, min(1.0, delay)) if delay else 0.0


def _retry_after_seconds(exc: error.HTTPError) -> float | None:
    value = exc.headers.get("Retry-After") if exc.headers else None
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        return None
