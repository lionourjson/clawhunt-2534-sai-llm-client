# SAI LLM Client

招商 AI 的 JSON 输出统一通过 S5-GW 接口调用，并使用注册的 JSON Schema 做校验。项目只使用虚构测试数据。

## 运行

Python 3.11+：

```powershell
python -m pip install -r requirements.txt
python -m pytest -v
```

## 配置

| 环境变量 | 用途 |
| --- | --- |
| `SAI_GW_BASE_URL` | S5-GW 基础地址；客户端向其 `/v1/chat/completions` 发起请求 |
| `SAI_GW_TOKEN` | S5-GW Bearer 凭证 |

每个网关请求均携带 `task_id`、`task_type`、`org_id`、`site_id`、`schema_ref` 和消息。每次请求超时为 60 秒。

## 错误码

| 错误码 | 含义 |
| --- | --- |
| `PARSE_ERROR` | 网关响应体或输出内容无法解析为 JSON（含非 JSON 响应体） |
| `SCHEMA_INVALID` | 首次输出及最多两次纠错后仍不符合 schema |
| `UPSTREAM_ERROR` | 网关 5xx 或非超时网络错误经两次指数退避重试后仍失败 |
| `GW_REJECTED` | 网关返回 429 或 503；不重试 |
| `TIMEOUT` | 单次网关请求超过 60 秒；立即终止不重试 |

每次调用结果记录 `tokens_in`、`tokens_out`、总耗时 `latency_ms` 和网关调用总次数 `attempts`。Schema 错误路径附加在纠错用户消息中。纠错最多额外调用两次；网关上游错误最多额外调用两次，退避间隔为 1 秒和 2 秒。

## S5-GW 对接点

`app/modules/sai/gateway.py` 中的 `HTTPGateway` 是唯一生产网络边界。当前接口桩按 JSON `output`、`tokens_in`、`tokens_out` 读取网关响应（若网关返回非 JSON 响应体，将原文交由 `LLMClient` 统一归为 `PARSE_ERROR`；超时异常统一抛出 `TimeoutError` 并立即终止不重试）；若 S5-GW 确认采用不同的 URL、请求或响应封装，只需在该适配器中映射。业务代码与 FakeLLM 均调用同一个 `Gateway.complete` 接口，不引入模型供应商 SDK，也不直连模型服务。

`FakeLLM` 接受预设 JSON、JSON 字符串、非法 JSON、`timeout`、网络错误及 HTTP 5xx/429/503 行为序列，供单元测试与其他工单复用。

## 测试结果

以下是本仓库执行 `python -m pytest -v` 的输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.14.3, pytest-8.4.0, pluggy-1.7.0
cachedir: .pytest_cache
rootdir: <repo_root>
plugins: anyio-4.16.0, asyncio-1.5.0
asyncio: mode=Mode.STRICT, debug=False, asyncio_default_fixture_loop_scope=None, asyncio_default_test_loop_scope=function
collecting ... collected 18 items

tests/test_llm_client.py::test_invalid_schema_then_valid_succeeds_with_two_attempts_and_metadata PASSED [  5%]
tests/test_llm_client.py::test_three_invalid_outputs_fail_schema_invalid PASSED [ 11%]
tests/test_llm_client.py::test_non_json_output_is_parse_error PASSED     [ 16%]
tests/test_llm_client.py::test_upstream_5xx_or_network_error_retries_twice[behavior0] PASSED [ 22%]
tests/test_llm_client.py::test_upstream_5xx_or_network_error_retries_twice[behavior1] PASSED [ 27%]
tests/test_llm_client.py::test_gateway_rejections_do_not_retry[429] PASSED [ 33%]
tests/test_llm_client.py::test_gateway_rejections_do_not_retry[503] PASSED [ 38%]
tests/test_llm_client.py::test_timeout_fails_without_retry_and_uses_sixty_second_timeout PASSED [ 44%]
tests/test_llm_client.py::test_http_gateway_success_and_request_contract PASSED [ 50%]
tests/test_llm_client.py::test_http_gateway_timeout_variants_do_not_retry[exc0] PASSED [ 55%]
tests/test_llm_client.py::test_http_gateway_timeout_variants_do_not_retry[exc1] PASSED [ 61%]
tests/test_llm_client.py::test_http_gateway_timeout_variants_do_not_retry[exc2] PASSED [ 66%]
tests/test_llm_client.py::test_http_gateway_url_error_retries_twice_then_upstream_error PASSED [ 72%]
tests/test_llm_client.py::test_http_gateway_http_500_retries_twice_then_upstream_error PASSED [ 77%]
tests/test_llm_client.py::test_http_gateway_429_and_503_do_not_retry[429] PASSED [ 83%]
tests/test_llm_client.py::test_http_gateway_429_and_503_do_not_retry[503] PASSED [ 88%]
tests/test_llm_client.py::test_http_gateway_non_json_response_body_is_parse_error PASSED [ 94%]
tests/test_llm_client.py::test_sai_source_contains_no_direct_model_service_request_code PASSED [100%]

============================== 18 passed in 0.73s ==============================
```
