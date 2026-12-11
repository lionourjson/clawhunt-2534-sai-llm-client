"""Schema-checked招商 AI completion through the platform model gateway only."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable

from jsonschema import Draft202012Validator

from .error_codes import GW_REJECTED, PARSE_ERROR, SCHEMA_INVALID, TIMEOUT, UPSTREAM_ERROR
from .gateway import Gateway, GatewayError, GatewayResponse, HTTPGateway

CALL_TIMEOUT_SECONDS = 60
SCHEMA_RETRIES = 2
UPSTREAM_RETRIES = 2


@dataclass
class LLMResult:
    status: str
    data: Any = None
    error_code: str | None = None
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: int = 0
    attempts: int = 0
    errors: list[str] = field(default_factory=list)


class LLMClient:
    def __init__(
        self,
        schemas: dict[str, dict[str, Any]],
        gateway: Gateway | None = None,
        *,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.schemas = schemas
        self.gateway = gateway or HTTPGateway()
        self.sleep = sleep

    def generate(
        self,
        *,
        messages: list[dict[str, str]],
        schema_ref: str,
        task_id: str,
        task_type: str,
        org_id: str,
        site_id: str,
    ) -> LLMResult:
        if schema_ref not in self.schemas:
            raise KeyError(f"unknown schema_ref: {schema_ref}")
        schema = self.schemas[schema_ref]
        conversation = list(messages)
        result = LLMResult(status="failed")
        started = time.monotonic()
        schema_failures = 0
        upstream_failures = 0
        while True:
            payload = {
                "messages": list(conversation),
                "schema_ref": schema_ref,
                "task_id": task_id,
                "task_type": task_type,
                "org_id": org_id,
                "site_id": site_id,
            }
            result.attempts += 1
            try:
                response = self.gateway.complete(payload=payload, timeout=CALL_TIMEOUT_SECONDS)
                if response.status_code in (429, 503):
                    result.error_code = GW_REJECTED
                    return self._finish(result, started)
                if response.status_code >= 500:
                    raise GatewayError(f"gateway HTTP {response.status_code}", response.status_code)
                result.tokens_in += response.tokens_in
                result.tokens_out += response.tokens_out
            except TimeoutError:
                result.error_code = TIMEOUT
                return self._finish(result, started)
            except GatewayError as exc:
                if exc.status_code in (429, 503):
                    result.error_code = GW_REJECTED
                    return self._finish(result, started)
                if exc.status_code is not None and not 500 <= exc.status_code <= 599:
                    result.error_code = UPSTREAM_ERROR
                    return self._finish(result, started)
                upstream_failures += 1
                if upstream_failures <= UPSTREAM_RETRIES:
                    self.sleep(float(2 ** (upstream_failures - 1)))
                    continue
                result.error_code = UPSTREAM_ERROR
                return self._finish(result, started)
            raw = response.body
            try:
                data = json.loads(raw) if isinstance(raw, str) else raw
            except (json.JSONDecodeError, TypeError):
                result.error_code = PARSE_ERROR
                return self._finish(result, started)
            errors = sorted(Draft202012Validator(schema).iter_errors(data), key=lambda error: list(map(str, error.absolute_path)))
            if errors:
                paths = ["/" + "/".join(str(part) for part in error.absolute_path) for error in errors]
                result.errors.extend(paths)
                schema_failures += 1
                if schema_failures <= SCHEMA_RETRIES:
                    conversation.append({
                        "role": "assistant",
                        "content": json.dumps(data, ensure_ascii=False),
                    })
                    conversation.append({
                        "role": "user",
                        "content": "请修正输出以符合 schema。校验错误路径：" + ", ".join(paths),
                    })
                    continue
                result.error_code = SCHEMA_INVALID
                return self._finish(result, started)
            result.status = "succeeded"
            result.data = data
            result.error_code = None
            return self._finish(result, started)

    @staticmethod
    def _finish(result: LLMResult, started: float) -> LLMResult:
        result.latency_ms = max(0, int((time.monotonic() - started) * 1000))
        return result
