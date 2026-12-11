from __future__ import annotations

import ast
from pathlib import Path

import pytest

from app.modules.sai.error_codes import GW_REJECTED, PARSE_ERROR, SCHEMA_INVALID, TIMEOUT, UPSTREAM_ERROR
from app.modules.sai.fake_llm import FakeLLM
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


def test_sai_source_contains_no_direct_model_service_request_code():
    source_root = Path(__file__).parents[1] / "app" / "modules" / "sai"
    prohibited_hosts = ("api.openai.com", "generativelanguage.googleapis.com", "api.anthropic.com")
    network_names = {"requests", "httpx", "aiohttp", "urllib"}
    for path in source_root.rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        assert not any(host in text for host in prohibited_hosts), path
        tree = ast.parse(text)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert not any(alias.name.split(".")[0] in network_names and path.name != "gateway.py" for alias in node.names), path
            elif isinstance(node, ast.ImportFrom):
                assert node.module is None or node.module.split(".")[0] not in network_names or path.name == "gateway.py", path
