from __future__ import annotations

import json
import os
from dataclasses import dataclass
from typing import Any
from urllib import error, request

from .http_deadline import urlopen_with_deadline


class QwenClientError(RuntimeError):
    """Raised when the Qwen-compatible API cannot return a usable response."""


@dataclass(slots=True)
class QwenClient:
    api_key: str | None = None
    model: str = "qwen-plus"
    base_url: str = "https://dashscope.aliyuncs.com/compatible-mode/v1"
    timeout_seconds: int = 60
    enable_thinking: bool | None = None
    last_usage: dict[str, Any] | None = None

    @classmethod
    def from_env(cls) -> "QwenClient":
        enable_thinking = os.environ.get("QWEN_ENABLE_THINKING")
        return cls(
            api_key=os.environ.get("DASHSCOPE_API_KEY") or os.environ.get("QWEN_API_KEY"),
            model=os.environ.get("QWEN_MODEL", "qwen-plus"),
            base_url=os.environ.get(
                "QWEN_BASE_URL", "https://dashscope.aliyuncs.com/compatible-mode/v1"
            ).rstrip("/"),
            timeout_seconds=int(os.environ.get("QWEN_TIMEOUT_SECONDS", "60")),
            enable_thinking=(
                _parse_bool(enable_thinking) if enable_thinking is not None else None
            ),
        )

    def chat(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float = 0.0,
        response_format: dict[str, str] | None = None,
    ) -> str:
        if not self.api_key:
            raise QwenClientError("Qwen API key is missing; set DASHSCOPE_API_KEY or QWEN_API_KEY.")

        payload: dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": temperature,
            "stream": False,
        }
        if self.enable_thinking is not None:
            payload["enable_thinking"] = self.enable_thinking
        if response_format and self._supports_json_mode():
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
            raise QwenClientError(f"Qwen API HTTP {exc.code}: {message}") from exc
        except (error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise QwenClientError(f"Qwen API request failed: {exc}") from exc

        try:
            self.last_usage = data.get("usage")
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise QwenClientError(f"Qwen API response shape is invalid: {data!r}") from exc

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
            return json.loads(_strip_json_fence(content))
        except json.JSONDecodeError as exc:
            raise QwenClientError(f"Qwen response was not valid JSON: {content}") from exc

    def _supports_json_mode(self) -> bool:
        if self.enable_thinking is True:
            return False
        return self.model.strip().lower() != "kimi-k3"


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in {"1", "true", "yes", "on", "enabled"}


def _strip_json_fence(content: str) -> str:
    stripped = content.strip()
    if not stripped.startswith("```"):
        return stripped
    lines = stripped.splitlines()
    if len(lines) >= 3 and lines[-1].strip() == "```":
        return "\n".join(lines[1:-1]).strip()
    return stripped
