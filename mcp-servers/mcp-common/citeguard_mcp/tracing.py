"""LangFuse tracing for the MCP servers (TDD §10.2, W3-02).

FastMCP opens a server span for every MCP request and joins it to the caller's
trace through the W3C context the MCP client sends in the request's `_meta`. It
uses only the OpenTelemetry API, so nothing is recorded until a tracer provider
is registered: `start_tracing` registers LangFuse's when LANGFUSE_PUBLIC_KEY and
LANGFUSE_SECRET_KEY are both set, and does nothing otherwise, so the servers
start and work without an account (tests, CI, offline work).

Only the spans of tool calls are sent (`export_span`): the session set-up, tool
listing and `/health` are not, to spare the LangFuse quota. A tool may add its
own attributes to its span with `annotate`.

This mirrors the backend's `app.tracing` (same variables, same rules: empty
values count as unset, LANGFUSE_HOST is the only endpoint variable, keys that
LangFuse refuses stop the server); the MCP servers do not depend on the backend.
"""

import logging
import os
from typing import Final

from langfuse import Langfuse
from opentelemetry import trace
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import SpanKind
from opentelemetry.util.types import AttributeValue

logger = logging.getLogger(__name__)

EU_CLOUD: Final = "https://cloud.langfuse.com"
_FASTMCP_SCOPE: Final = "fastmcp"


def export_span(span: ReadableSpan) -> bool:
    """Whether LangFuse receives the span: the server span of a tool call."""
    scope = span.instrumentation_scope.name if span.instrumentation_scope else ""
    return (
        scope == _FASTMCP_SCOPE
        and span.kind is SpanKind.SERVER
        and (span.attributes or {}).get("mcp.method.name") == "tools/call"
    )


def _variable(name: str) -> str | None:
    value = os.environ.get(name, "").strip()
    return value or None


def start_tracing(release: str) -> Langfuse | None:
    """The LangFuse client, registered as the global tracer provider, when both
    keys are set; None otherwise. Raises SystemExit when LangFuse refuses the
    keys or cannot be reached, like the backend's services."""
    public_key = _variable("LANGFUSE_PUBLIC_KEY")
    secret_key = _variable("LANGFUSE_SECRET_KEY")
    if public_key is None and secret_key is None:
        logger.info("LangFuse tracing is off (no keys configured)")
        return None
    if public_key is None or secret_key is None:
        logger.warning(
            "LangFuse tracing is off: set both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY, "
            "or neither"
        )
        return None
    host = (_variable("LANGFUSE_HOST") or EU_CLOUD).rstrip("/")
    client = Langfuse(
        public_key=public_key,
        secret_key=secret_key,
        base_url=host,
        environment=_variable("ENVIRONMENT") or "development",
        release=release,
        should_export_span=export_span,
    )
    try:
        accepted = client.auth_check()
    except Exception as error:  # the SDK raises its own API and network errors
        status = getattr(error, "status_code", None)
        reason = f"answered HTTP {status}" if status else f"is unreachable ({type(error).__name__})"
        raise SystemExit(f"LangFuse at {host} {reason}; check the LANGFUSE_* variables") from None
    if not accepted:
        raise SystemExit(f"LangFuse at {host} refused the client; check the LANGFUSE_* variables")
    logger.info("LangFuse tracing is on (%s)", host)
    return client


def annotate(**attributes: AttributeValue) -> None:
    """Adds attributes (`citeguard.rrf_top_score=0.03`) to the current tool call's
    span; a no-op without tracing."""
    trace.get_current_span().set_attributes(
        {f"citeguard.{name}": value for name, value in attributes.items()}
    )
