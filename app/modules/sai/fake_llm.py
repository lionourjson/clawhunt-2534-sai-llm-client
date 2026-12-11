"""Reusable scripted FakeLLM that runs through the same gateway interface."""

from __future__ import annotations

from collections import deque
from typing import Any

from .gateway import GatewayError, GatewayResponse


class FakeLLM:
    """Steps may be JSON values, raw text, or behavior mappings.

    Behaviors: {"kind": "timeout"}, {"kind": "network_error"},
    {"kind": "http", "status": 500|429|503},
    {"kind": "response", "body": ..., "tokens_in": 1, "tokens_out": 2}.
    """

    def __init__(self, steps: list[Any]):
        self.steps = deque(steps)
        self.calls: list[dict[str, Any]] = []
        self.timeouts: list[float] = []

    def complete(self, *, payload: dict[str, Any], timeout: float) -> GatewayResponse:
        self.calls.append(payload)
        self.timeouts.append(timeout)
        if not self.steps:
            raise AssertionError("FakeLLM has no scripted response left")
        step = self.steps.popleft()
        if isinstance(step, dict) and "kind" in step:
            kind = step["kind"]
            if kind == "timeout":
                raise TimeoutError("simulated gateway timeout")
            if kind == "network_error":
                raise GatewayError("simulated network failure")
            if kind == "http":
                raise GatewayError(f"simulated HTTP {step['status']}", step["status"])
            if kind == "response":
                return GatewayResponse(200, step.get("body"), step.get("tokens_in", 0), step.get("tokens_out", 0))
            raise ValueError(f"unknown FakeLLM behavior: {kind}")
        return GatewayResponse(200, step)
