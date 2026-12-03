"""Tracing in the MCP servers (`citeguard_mcp.tracing`, TDD §10.2, W3-02): a tool
call joins the caller's trace through the context in the request's `_meta`, and
only tool calls are sent. No test talks to LangFuse."""

import os
from typing import Any, cast

import citeguard_mcp.tracing as mcp_tracing
import pytest
from citeguard_mcp import create_server
from citeguard_mcp.tracing import annotate, export_span, start_tracing
from fastmcp import Client, FastMCP
from fastmcp.utilities.tests import asgi_server
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.sdk.trace.sampling import Decision, Sampler, SamplingResult

TOKEN = "test-service-token"
VARIABLES = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "ENVIRONMENT")
_RECORDED = InMemorySpanExporter()
_PROVIDER: list[TracerProvider] = []


class WhileTracing(Sampler):
    """Records spans only while a test sets CITEGUARD_TEST_TRACING=1: the global
    provider outlives the test that registers it (OpenTelemetry allows one), and
    the other tests expect an untraced process. The MCP template's tests use the
    same variable, whichever registers the provider first."""

    def should_sample(
        self,
        parent_context: Any,
        trace_id: int,
        name: str,
        kind: Any = None,
        attributes: Any = None,
        *args: Any,
        **kwargs: Any,
    ) -> SamplingResult:
        if os.environ.get("CITEGUARD_TEST_TRACING") != "1":
            return SamplingResult(Decision.DROP)
        # A sampled span starts with the attributes the result carries.
        return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)

    def get_description(self) -> str:
        return "WhileTracing"


@pytest.fixture(autouse=True)
def clean_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


class FakeLangfuse:
    instances: list["FakeLangfuse"] = []
    accepts = True

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        FakeLangfuse.instances.append(self)

    def auth_check(self) -> bool:
        return FakeLangfuse.accepts


@pytest.fixture
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> type[FakeLangfuse]:
    FakeLangfuse.instances = []
    FakeLangfuse.accepts = True
    monkeypatch.setattr(mcp_tracing, "Langfuse", FakeLangfuse)
    return FakeLangfuse


def test_without_keys_the_server_is_not_traced(fake_sdk: type[FakeLangfuse]) -> None:
    assert start_tracing("1.2.3") is None
    assert fake_sdk.instances == []


@pytest.mark.parametrize("variable", ["LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY"])
def test_one_key_is_not_enough(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse], variable: str
) -> None:
    monkeypatch.setenv(variable, "set")
    assert start_tracing("1.2.3") is None
    assert fake_sdk.instances == []


def test_with_keys_tool_calls_go_to_the_configured_host(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse]
) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    monkeypatch.setenv("LANGFUSE_HOST", "https://cloud.langfuse.com/")
    assert start_tracing("1.2.3") is cast(Any, fake_sdk.instances[0])
    kwargs = fake_sdk.instances[0].kwargs
    assert kwargs["base_url"] == "https://cloud.langfuse.com"
    assert kwargs["release"] == "1.2.3" and kwargs["should_export_span"] is export_span


def test_refused_keys_stop_the_server(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse]
) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    fake_sdk.accepts = False
    with pytest.raises(SystemExit, match="refused"):
        start_tracing("1.2.3")


def recording_provider() -> TracerProvider:
    """The process's global provider (FastMCP uses the global one), recording into
    `_RECORDED`; registered once, whichever test module comes first."""
    if not _PROVIDER:
        provider = trace.get_tracer_provider()
        if not isinstance(provider, TracerProvider):
            provider = TracerProvider(sampler=WhileTracing())
            trace.set_tracer_provider(provider)
        provider.add_span_processor(SimpleSpanProcessor(_RECORDED))
        _PROVIDER.append(provider)
    return _PROVIDER[0]


def build() -> FastMCP:
    server = create_server("test-mcp", "1.2.3", TOKEN)

    @server.tool
    def rank(query: str) -> str:
        """Pretend to rank chunks."""
        annotate(rrf_top_score=0.0328, hits=1)
        return query

    return server


async def test_a_tool_call_joins_the_callers_trace(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CITEGUARD_TEST_TRACING", "1")
    provider = recording_provider()
    _RECORDED.clear()
    async with asgi_server(build()) as served:
        client = Client(served.transport(auth=TOKEN))
        async with client:
            with provider.get_tracer("citeguard").start_as_current_span("agent tool") as caller:
                await client.call_tool("rank", {"query": "71.3% recall@10"})
            await client.list_tools()
    spans = _RECORDED.get_finished_spans()
    (tool_call,) = [s for s in spans if export_span(s)]
    assert tool_call.name == "tools/call rank"
    assert tool_call.context.trace_id == caller.get_span_context().trace_id
    attributes = tool_call.attributes or {}
    assert attributes["citeguard.rrf_top_score"] == 0.0328 and attributes["citeguard.hits"] == 1
    # Listing tools is recorded but not sent.
    assert "tools/list" in {s.name for s in spans if not export_span(s)}


def test_annotate_without_tracing_is_harmless() -> None:
    annotate(lightrag_mode="hybrid")
