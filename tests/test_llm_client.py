from __future__ import annotations

import ast
import io
import json
import re
import socket
from pathlib import Path
from urllib.error import HTTPError, URLError

import pytest

from app.modules.sai import gateway as gateway_mod
from app.modules.sai.error_codes import GW_REJECTED, PARSE_ERROR, SCHEMA_INVALID, TIMEOUT, UPSTREAM_ERROR
from app.modules.sai.fake_llm import FakeLLM
from app.modules.sai.gateway import HTTPGateway
from app.modules.sai.llm_client import CALL_TIMEOUT_SECONDS, LLMClient

SCHEMA = {
    "type": "object",
    "required": ["company_name", "score"],
    "properties": {"company_name": {"type": "string"}, "score": {"type": "integer"}},
    "additionalProperties": False,
}
GOOD = {"company_name": "ExampleCo", "score": 7}
META = {"task_id": "task-fake-1", "task_type": "招商线索评分", "org_id": "org-fake-1", "site_id": "site-fake-1"}


def client(fake: FakeLLM, sleeps: list[float] | None = None) -> LLMClient:
    return LLMClient({"lead-score-v1": SCHEMA}, fake, sleep=(sleeps if sleeps is not None else []).append)


def generate(instance: LLMClient):
    return instance.generate(messages=[{"role": "user", "content": "虚构线索"}], schema_ref="lead-score-v1", **META)


def test_invalid_schema_then_valid_succeeds_with_two_attempts_and_metadata():
    fake = FakeLLM([{"company_name": "ExampleCo", "score": "bad"}, GOOD])
    result = generate(client(fake))
    assert result.status == "succeeded"
    assert result.data == GOOD
    assert result.attempts == 2
    assert result.errors == ["/score"]
    assert "/score" in fake.calls[1]["messages"][-1]["content"]
    assert all({k: call[k] for k in META} == META for call in fake.calls)
    assert all(timeout == CALL_TIMEOUT_SECONDS for timeout in fake.timeouts)
    assert result.latency_ms >= 0


def test_three_invalid_outputs_fail_schema_invalid():
    fake = FakeLLM([{}, {}, {}])
    result = generate(client(fake))
    assert (result.status, result.error_code, result.attempts) == ("failed", SCHEMA_INVALID, 3)


def test_non_json_output_is_parse_error():
    result = generate(client(FakeLLM(["{definitely not JSON"])))
    assert result.error_code == PARSE_ERROR
    assert result.attempts == 1


@pytest.mark.parametrize("behavior", [[{"kind": "http", "status": 500}] * 3, [{"kind": "network_error"}] * 3])
def test_upstream_5xx_or_network_error_retries_twice(behavior):
    sleeps: list[float] = []
    fake = FakeLLM(behavior)
    result = generate(client(fake, sleeps))
    assert (result.error_code, result.attempts) == (UPSTREAM_ERROR, 3)
    assert sleeps == [1.0, 2.0]


@pytest.mark.parametrize("status", [429, 503])
def test_gateway_rejections_do_not_retry(status):
    fake = FakeLLM([{"kind": "http", "status": status}])
    result = generate(client(fake))
    assert (result.error_code, result.attempts) == (GW_REJECTED, 1)


def test_timeout_fails_without_retry_and_uses_sixty_second_timeout():
    fake = FakeLLM([{"kind": "timeout"}])
    result = generate(client(fake))
    assert (result.error_code, result.attempts) == (TIMEOUT, 1)
    assert fake.timeouts == [60]


class _DummyHTTPResponse:
    def __init__(self, body: bytes, status: int = 200):
        self._body = body
        self.status = status

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _DummyHTTPResponse:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        return False


def _http_client(sleeps: list[float] | None = None) -> LLMClient:
    gw = HTTPGateway(base_url="https://gw.example.invalid", token="test-token")
    return LLMClient({"lead-score-v1": SCHEMA}, gw, sleep=(sleeps if sleeps is not None else []).append)


def test_http_gateway_success_and_request_contract(monkeypatch: pytest.MonkeyPatch):
    captured: dict[str, object] = {}

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["auth"] = request.get_header("Authorization")
        captured["timeout"] = timeout
        captured["payload"] = json.loads(request.data.decode("utf-8"))
        body = json.dumps({"output": GOOD, "tokens_in": 120, "tokens_out": 35}).encode("utf-8")
        return _DummyHTTPResponse(body, status=200)

    monkeypatch.setattr(gateway_mod, "urlopen", fake_urlopen)
    result = generate(_http_client())
    assert result.status == "succeeded"
    assert result.data == GOOD
    assert result.tokens_in == 120
    assert result.tokens_out == 35
    assert result.attempts == 1
    assert captured["url"] == "https://gw.example.invalid/v1/chat/completions"
    assert captured["auth"] == "Bearer test-token"
    assert captured["timeout"] == CALL_TIMEOUT_SECONDS
    payload = captured["payload"]
    assert isinstance(payload, dict)
    assert {k: payload[k] for k in META} == META


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("read timed out"),
        socket.timeout("socket timed out"),
        URLError(socket.timeout("urlopen timed out")),
    ],
)
def test_http_gateway_timeout_variants_do_not_retry(monkeypatch: pytest.MonkeyPatch, exc: Exception):
    sleeps: list[float] = []

    def fake_urlopen(request, timeout):
        raise exc

    monkeypatch.setattr(gateway_mod, "urlopen", fake_urlopen)
    result = generate(_http_client(sleeps))
    assert (result.status, result.error_code, result.attempts) == ("failed", TIMEOUT, 1)
    assert sleeps == []


def test_http_gateway_url_error_retries_twice_then_upstream_error(monkeypatch: pytest.MonkeyPatch):
    sleeps: list[float] = []

    def fake_urlopen(request, timeout):
        raise URLError("connection refused")

    monkeypatch.setattr(gateway_mod, "urlopen", fake_urlopen)
    result = generate(_http_client(sleeps))
    assert (result.status, result.error_code, result.attempts) == ("failed", UPSTREAM_ERROR, 3)
    assert sleeps == [1.0, 2.0]


def test_http_gateway_http_500_retries_twice_then_upstream_error(monkeypatch: pytest.MonkeyPatch):
    sleeps: list[float] = []

    def fake_urlopen(request, timeout):
        raise HTTPError(request.full_url, 500, "Internal Server Error", hdrs=None, fp=io.BytesIO(b"error"))

    monkeypatch.setattr(gateway_mod, "urlopen", fake_urlopen)
    result = generate(_http_client(sleeps))
    assert (result.status, result.error_code, result.attempts) == ("failed", UPSTREAM_ERROR, 3)
    assert sleeps == [1.0, 2.0]


@pytest.mark.parametrize("status", [429, 503])
def test_http_gateway_429_and_503_do_not_retry(monkeypatch: pytest.MonkeyPatch, status: int):
    sleeps: list[float] = []

    def fake_urlopen(request, timeout):
        raise HTTPError(request.full_url, status, "Rejected", hdrs=None, fp=io.BytesIO(b"rejected"))

    monkeypatch.setattr(gateway_mod, "urlopen", fake_urlopen)
    result = generate(_http_client(sleeps))
    assert (result.status, result.error_code, result.attempts) == ("failed", GW_REJECTED, 1)
    assert sleeps == []


def test_http_gateway_non_json_response_body_is_parse_error(monkeypatch: pytest.MonkeyPatch):
    def fake_urlopen(request, timeout):
        return _DummyHTTPResponse(b"<html>502 Bad Gateway</html>", status=200)

    monkeypatch.setattr(gateway_mod, "urlopen", fake_urlopen)
    result = generate(_http_client())
    assert (result.status, result.error_code, result.attempts) == ("failed", PARSE_ERROR, 1)


def test_sai_source_contains_no_direct_model_service_request_code():
    source_root = Path(__file__).parents[1] / "app" / "modules" / "sai"
    prohibited_hosts = ("api.openai.com", "generativelanguage.googleapis.com", "api.anthropic.com")
    network_modules = {
        "urllib",
        "http",
        "socket",
        "ssl",
        "ftplib",
        "smtplib",
        "xmlrpc",
        "requests",
        "httpx",
        "aiohttp",
        "urllib3",
        "curl_cffi",
        "pycurl",
        "websockets",
        "grpc",
        "tornado",
        "twisted",
    }
    model_sdk_modules = {
        "openai",
        "anthropic",
        "google",
        "vertexai",
        "zhipuai",
        "dashscope",
        "qianfan",
        "volcenginesdkarkruntime",
        "volcengine",
        "baichuan",
        "minimax",
        "moonshot",
        "deepseek",
        "cohere",
        "mistralai",
        "groq",
        "together",
        "replicate",
        "huggingface_hub",
        "litellm",
        "langchain",
        "langchain_openai",
        "langchain_anthropic",
        "llama_index",
        "boto3",
        "botocore",
    }
    for path in source_root.rglob("*.py"):
        raw_text = path.read_text(encoding="utf-8")
        lower_text = raw_text.lower()
        assert not any(host in lower_text for host in prohibited_hosts), path
        assert re.search(r"https?://", lower_text) is None, f"hardcoded http(s) URL in {path}"
        tree = ast.parse(raw_text)
        for node in ast.walk(tree):
            imported: list[str] = []
            if isinstance(node, ast.Import):
                imported = [alias.name.split(".")[0] for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module is not None:
                imported = [node.module.split(".")[0]]
            for mod in imported:
                assert mod not in model_sdk_modules, f"model SDK {mod} imported in {path}"
                if path.name != "gateway.py":
                    assert mod not in network_modules, f"network module {mod} imported in {path}"
