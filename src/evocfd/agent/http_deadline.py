from __future__ import annotations

import queue
import threading
from typing import Any
from urllib import request


def urlopen_with_deadline(req: request.Request, *, timeout_seconds: float) -> Any:
    """Run urllib with a wall-clock deadline on platforms where socket timeout is not enough."""
    try:
        timeout = max(0.001, float(timeout_seconds))
    except (TypeError, ValueError):
        return request.urlopen(req, timeout=timeout_seconds)

    result_queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

    def worker() -> None:
        try:
            result_queue.put(("result", request.urlopen(req, timeout=timeout)))
        except Exception as exc:
            result_queue.put(("error", exc))

    thread = threading.Thread(target=worker, name="model-http-deadline", daemon=True)
    thread.start()
    try:
        kind, value = result_queue.get(timeout=timeout)
    except queue.Empty as exc:
        raise TimeoutError(f"model HTTP request deadline exceeded after {timeout:g}s") from exc
    if kind == "error":
        raise value
    return value
