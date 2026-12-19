"""Platform gateway interface stub. Production integration replaces this adapter."""

from __future__ import annotations

import json
import os
import socket
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


@dataclass
class GatewayResponse:
    status_code: int
    body: Any
    tokens_in: int = 0
    tokens_out: int = 0


class GatewayError(Exception):
    """A gateway transport failure; status_code is present for HTTP errors."""

    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


class Gateway(Protocol):
    def complete(self, *, payload: dict[str, Any], timeout: float) -> GatewayResponse: ...


class HTTPGateway:
    """Small S5-GW adapter; this is the only production network boundary."""

    def __init__(self, base_url: str | None = None, token: str | None = None):
        self.base_url = base_url if base_url is not None else os.getenv("SAI_GW_BASE_URL", "")
        self.token = token if token is not None else os.getenv("SAI_GW_TOKEN", "")

    def complete(self, *, payload: dict[str, Any], timeout: float) -> GatewayResponse:
        if not self.base_url:
            raise GatewayError("SAI_GW_BASE_URL is not configured")
        data = json.dumps(payload).encode("utf-8")
        request = Request(
            self.base_url.rstrip("/") + "/v1/chat/completions",
            data=data,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
                try:
                    parsed = json.loads(raw)
                except json.JSONDecodeError:
                    return GatewayResponse(status_code=response.status, body=raw)
                if not isinstance(parsed, dict):
                    return GatewayResponse(status_code=response.status, body=parsed)
                return GatewayResponse(
                    status_code=response.status,
                    body=parsed.get("output", parsed),
                    tokens_in=int(parsed.get("tokens_in", 0)),
                    tokens_out=int(parsed.get("tokens_out", 0)),
                )
        except HTTPError as exc:
            if exc.code in (429, 503):
                raise GatewayError(f"gateway rejected request: HTTP {exc.code}", exc.code) from exc
            if 500 <= exc.code <= 599:
                raise GatewayError(f"gateway upstream error: HTTP {exc.code}", exc.code) from exc
            raise GatewayError(f"gateway returned HTTP {exc.code}", exc.code) from exc
        except (socket.timeout, TimeoutError) as exc:
            raise TimeoutError(f"gateway request timed out: {exc}") from exc
        except URLError as exc:
            if isinstance(exc.reason, (socket.timeout, TimeoutError)):
                raise TimeoutError(f"gateway request timed out: {exc.reason}") from exc
            raise GatewayError(f"gateway network error: {exc}") from exc
        except OSError as exc:
            raise GatewayError(f"gateway network error: {exc}") from exc
