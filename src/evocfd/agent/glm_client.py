from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any
from urllib import error, request

from .http_deadline import urlopen_with_deadline

GLM_BASE_URL = "https://dashscope.aliyuncs.com/compatible-mode/v1"


class GlmClientError(RuntimeError):
    """Raised when the GLM-compatible API cannot return a usable response."""


@dataclass(slots=True)
class GlmClient:
    api_key: str | None = None
    model: str = "glm-5.2"
    base_url: str = GLM_BASE_URL
    timeout_seconds: int = 120
    enable_thinking: bool | None = False
    reasoning_effort: str = ""
    last_usage: dict[str, Any] | None = None

    @classmethod
    def from_env(cls) -> "GlmClient":
        enable_thinking = os.environ.get("GLM_ENABLE_THINKING")
        return cls(
            api_key=(
                os.environ.get("GLM_API_KEY")
                or os.environ.get("DASHSCOPE_API_KEY")
                or os.environ.get("ZHIPU_API_KEY")
            ),
            model=os.environ.get("GLM_MODEL", "glm-5.2"),
            base_url=os.environ.get("GLM_BASE_URL", GLM_BASE_URL).rstrip("/"),
            timeout_seconds=int(os.environ.get("GLM_TIMEOUT_SECONDS", "120")),
            enable_thinking=_parse_bool(enable_thinking) if enable_thinking is not None else False,
            reasoning_effort=os.environ.get("GLM_REASONING_EFFORT", ""),
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        response_format: dict[str, str] | None = None,
    ) -> str:
        if not self.api_key:
            raise GlmClientError("GLM API key is missing; set GLM_API_KEY, DASHSCOPE_API_KEY, or ZHIPU_API_KEY.")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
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

        try:
            with urlopen_with_deadline(req, timeout_seconds=self.timeout_seconds) as resp:
                data = json.loads(resp.read().decode("utf-8"))
        except error.HTTPError as exc:
            message = exc.read().decode("utf-8", errors="replace")
            raise GlmClientError(f"GLM API HTTP {exc.code}: {message}") from exc
        except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise GlmClientError(f"GLM API request failed: {exc}") from exc

        try:
            self.last_usage = data.get("usage")
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise GlmClientError(f"GLM API response shape is invalid: {data!r}") from exc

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
            raise GlmClientError(f"GLM response was not valid JSON: {content}") from exc


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}
