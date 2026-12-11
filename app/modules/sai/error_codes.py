"""Stable errors exposed by the SAI model client."""

PARSE_ERROR = "PARSE_ERROR"
SCHEMA_INVALID = "SCHEMA_INVALID"
UPSTREAM_ERROR = "UPSTREAM_ERROR"
GW_REJECTED = "GW_REJECTED"
TIMEOUT = "TIMEOUT"

ERROR_CODES = {
    PARSE_ERROR: "Gateway response was not valid JSON.",
    SCHEMA_INVALID: "Output remained invalid after schema correction retries.",
    UPSTREAM_ERROR: "Gateway network or 5xx failure persisted after retries.",
    GW_REJECTED: "Gateway rejected the request with HTTP 429 or 503.",
    TIMEOUT: "A gateway call exceeded its 60 second timeout.",
}
