"""LangFuse tracing (app/tracing.py) and the W1-04 check script. Only the live test
talks to LangFuse; the others replace the SDK client with a recorder, or record
spans with an OpenTelemetry provider of their own. One audit as one trace across
the API, RabbitMQ, the worker, the agents and the MCP servers (W3-02) is tested
end to end in `test_audit_one.py` (`test_one_audit_is_one_trace`)."""

import contextlib
import os
from collections.abc import Iterator
from typing import Any, cast

import pytest
from app import tracing, tracing_check
from app.tracing import (
    CREATE_AUDIT_SPAN,
    EU_CLOUD,
    TracingSettings,
    export_span,
    extract_context,
    require_tracing,
    start_tracing,
)
from opentelemetry import propagate
from opentelemetry.sdk.trace import ReadableSpan, TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import SpanKind

VARIABLES = ("LANGFUSE_PUBLIC_KEY", "LANGFUSE_SECRET_KEY", "LANGFUSE_HOST", "LANGFUSE_BASE_URL")


@pytest.fixture(autouse=True)
def clean_environment(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("live"):
        return  # the live test uses the real keys
    for name in VARIABLES:
        monkeypatch.delenv(name, raising=False)


class FakeSpan:
    def __init__(self, client: "FakeLangfuse", name: str, kwargs: dict[str, Any]) -> None:
        self.client, self.name, self.kwargs = client, name, kwargs
        self.output: Any = None

    def __enter__(self) -> "FakeSpan":
        self.client.current = self
        return self

    def __exit__(self, *_: object) -> None:
        self.client.current = None
        self.client.spans.append(self)

    def update(self, output: Any) -> None:
        self.output = output


class FakeApiError(Exception):
    def __init__(self, status_code: int) -> None:
        super().__init__(f"headers: {{...}}, status_code: {status_code}")
        self.status_code = status_code


class FakeLangfuse:
    instances: list["FakeLangfuse"] = []
    auth_ok = True

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.spans: list[FakeSpan] = []
        self.current: FakeSpan | None = None
        self.flushed = self.shut_down = False
        FakeLangfuse.instances.append(self)

    def auth_check(self) -> bool:
        if not FakeLangfuse.auth_ok:
            raise FakeApiError(401)
        return True

    def start_as_current_observation(self, *, name: str, **kwargs: Any) -> FakeSpan:
        return FakeSpan(self, name, kwargs)

    def get_current_trace_id(self) -> str | None:
        return "a" * 32 if self.current else None

    def get_trace_url(self, *, trace_id: str | None = None) -> str:
        return f"{self.kwargs['base_url']}/project/p1/traces/{trace_id}"

    def flush(self) -> None:
        self.flushed = True

    def shutdown(self) -> None:
        self.shut_down = True


@pytest.fixture
def fake_sdk(monkeypatch: pytest.MonkeyPatch) -> type[FakeLangfuse]:
    FakeLangfuse.instances = []
    FakeLangfuse.auth_ok = True
    monkeypatch.setattr(tracing, "Langfuse", FakeLangfuse)
    return FakeLangfuse


def keys(
    monkeypatch: pytest.MonkeyPatch, public: str = "pk-lf-test", secret: str = "sk-lf-test"
) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", public)
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", secret)


def test_without_keys_nothing_is_created(fake_sdk: type[FakeLangfuse]) -> None:
    assert start_tracing() is None
    assert fake_sdk.instances == []


@pytest.mark.parametrize("value", ["", "   "])
def test_empty_keys_count_as_unset(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse], value: str
) -> None:
    keys(monkeypatch, value, value)  # what Compose passes for `${LANGFUSE_PUBLIC_KEY:-}`
    assert start_tracing() is None
    assert fake_sdk.instances == []


def test_one_key_is_incomplete(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse], caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    assert start_tracing() is None
    assert fake_sdk.instances == []
    assert "set both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY" in caplog.text


def test_the_client_exports_through_citeguards_filter(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse]
) -> None:
    keys(monkeypatch)
    start_tracing()
    assert fake_sdk.instances[0].kwargs["should_export_span"] is export_span
    assert "span_exporter" not in fake_sdk.instances[0].kwargs, "LangFuse's own OTLP exporter"


def test_with_keys_the_client_targets_the_eu_cloud(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse]
) -> None:
    keys(monkeypatch)
    started = start_tracing()
    assert started is not None
    (client,) = fake_sdk.instances
    assert client.kwargs["base_url"] == EU_CLOUD == "https://cloud.langfuse.com"
    assert client.kwargs["public_key"] == "pk-lf-test"
    assert client.kwargs["secret_key"] == "sk-lf-test"
    assert client.kwargs["environment"] == "development"


def test_langfuse_host_wins_over_the_sdk_variable(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse]
) -> None:
    keys(monkeypatch)
    monkeypatch.setenv("LANGFUSE_HOST", "https://us.cloud.langfuse.com/")
    monkeypatch.setenv("LANGFUSE_BASE_URL", "https://elsewhere.example")
    start_tracing()
    assert fake_sdk.instances[0].kwargs["base_url"] == "https://us.cloud.langfuse.com"


def test_empty_host_means_the_eu_cloud(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LANGFUSE_HOST", "")
    assert TracingSettings().langfuse_host == EU_CLOUD


def test_keys_are_not_shown_in_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    keys(monkeypatch, secret="sk-lf-very-secret")
    assert "sk-lf-very-secret" not in repr(TracingSettings())


# --- start-up: keys LangFuse refuses stop the service (TDD §10.2) -----------------


def test_start_up_without_keys_runs_untraced(fake_sdk: type[FakeLangfuse]) -> None:
    assert require_tracing() is None
    assert fake_sdk.instances == []


def test_start_up_with_accepted_keys_is_traced(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse]
) -> None:
    keys(monkeypatch)
    started = require_tracing()
    assert started is not None and started.client is cast(Any, fake_sdk.instances[0])


def test_start_up_with_refused_keys_stops(
    monkeypatch: pytest.MonkeyPatch, fake_sdk: type[FakeLangfuse]
) -> None:
    keys(monkeypatch, secret="sk-lf-very-secret")
    fake_sdk.auth_ok = False
    with pytest.raises(SystemExit) as stopped:
        require_tracing()
    message = str(stopped.value)
    assert "answered HTTP 401" in message and "sk-lf-very-secret" not in message


# --- what is exported ----------------------------------------------------------------


@pytest.fixture
def recorded() -> Iterator[tuple[TracerProvider, InMemorySpanExporter]]:
    """A provider of the test's own, so that nothing global is touched."""
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    yield provider, exporter
    provider.shutdown()


def span(
    recorded: tuple[TracerProvider, InMemorySpanExporter],
    scope: str,
    name: str,
    kind: SpanKind = SpanKind.INTERNAL,
    **attributes: Any,
) -> ReadableSpan:
    provider, exporter = recorded
    exporter.clear()
    with provider.get_tracer(scope).start_as_current_span(name, kind=kind, attributes=attributes):
        pass
    (finished,) = exporter.get_finished_spans()
    return finished


FASTAPI = "opentelemetry.instrumentation.fastapi"
ADK = "openinference.instrumentation.google_adk"


@pytest.mark.parametrize(
    ("scope", "name", "kind", "attributes", "sent"),
    [
        ("citeguard", "citeguard.audit_chapter", SpanKind.CONSUMER, {}, True),
        ("citeguard", "citeguard.claim", SpanKind.INTERNAL, {}, True),
        (FASTAPI, CREATE_AUDIT_SPAN, SpanKind.SERVER, {}, True),
        (FASTAPI, "GET /api/v1/audits/{run_id}/stream", SpanKind.SERVER, {}, False),
        (FASTAPI, "GET /api/v1/health/live", SpanKind.SERVER, {}, False),
        (FASTAPI, f"{CREATE_AUDIT_SPAN} http send", SpanKind.INTERNAL, {}, False),
        (ADK, "agent_run [faithfulness_judge]", SpanKind.INTERNAL, {}, True),
        (ADK, "call_llm", SpanKind.INTERNAL, {"llm.token_count.prompt": 900}, True),
        (ADK, "execute_tool search_paper_chunks", SpanKind.INTERNAL, {}, True),
        (ADK, "invoke_node cache_router", SpanKind.INTERNAL, {}, False),
        ("mcp-python-sdk", "MCP send tools/call x", SpanKind.CLIENT,
         {"mcp.method.name": "tools/call"}, True),
        ("mcp-python-sdk", "MCP send tools/list", SpanKind.CLIENT,
         {"mcp.method.name": "tools/list"}, False),
        ("mcp-python-sdk", "MCP send initialize", SpanKind.CLIENT,
         {"mcp.method.name": "initialize"}, False),
        ("sqlalchemy", "SELECT citeguard", SpanKind.CLIENT, {}, False),
        ("langfuse-sdk", "citeguard.tracing_check", SpanKind.INTERNAL, {}, True),
    ],
)  # fmt: skip
def test_only_the_audits_spans_are_exported(
    recorded: tuple[TracerProvider, InMemorySpanExporter],
    scope: str,
    name: str,
    kind: SpanKind,
    attributes: dict[str, Any],
    sent: bool,
) -> None:
    assert export_span(span(recorded, scope, name, kind, **attributes)) is sent


# --- the trace context in AMQP headers ---------------------------------------------


def test_the_context_crosses_rabbitmq_in_the_headers(
    recorded: tuple[TracerProvider, InMemorySpanExporter],
) -> None:
    provider, _ = recorded
    with provider.get_tracer("citeguard").start_as_current_span("request") as request:
        headers: dict[str, str] = {}
        propagate.inject(headers)
    context = extract_context({**headers, "x-delivery-count": 2})
    assert context is not None
    with provider.get_tracer("citeguard").start_as_current_span("audit", context=context) as audit:
        pass
    assert audit.get_span_context().trace_id == request.get_span_context().trace_id
    assert tracing.inject_context() == {}, "nothing to inject outside a span"


@pytest.mark.parametrize(
    "headers", [None, {}, {"x-delivery-count": 1}, {"traceparent": "not a traceparent"}]
)
def test_a_message_without_a_context_starts_a_new_trace(headers: dict[str, Any] | None) -> None:
    assert extract_context(headers) is None


# --- the check script ---------------------------------------------------------


def test_the_audit_trace_is_tagged_with_its_profile_and_extra_tags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict[str, Any]] = []

    @contextlib.contextmanager
    def record(**attributes: Any) -> Iterator[None]:
        seen.append(attributes)
        yield

    monkeypatch.setattr(tracing, "propagate_attributes", record)
    with tracing.audit_span(
        audit_run_id="run", project_id="project", ablation_profile="mono", user_id=None,
        parent=None, extra_tags=("ablation", "ablation-run:abc"),
    ):  # fmt: skip
        pass
    with tracing.audit_span(
        audit_run_id="run", project_id="project", ablation_profile="full", user_id=None,
        parent=None,
    ):  # fmt: skip
        pass
    assert [a["tags"] for a in seen] == [
        ["profile:mono", "ablation", "ablation-run:abc"], ["profile:full"],
    ]  # fmt: skip


def test_check_without_keys_exits_cleanly(
    fake_sdk: type[FakeLangfuse], capsys: pytest.CaptureFixture[str]
) -> None:
    assert tracing_check.run() == 0
    assert "Tracing is off" in capsys.readouterr().out
    assert fake_sdk.instances == []


def test_check_with_one_key_fails(
    monkeypatch: pytest.MonkeyPatch,
    fake_sdk: type[FakeLangfuse],
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    assert tracing_check.run() == 1
    assert "must be set together" in capsys.readouterr().err


def test_check_sends_one_span_and_flushes(
    monkeypatch: pytest.MonkeyPatch,
    fake_sdk: type[FakeLangfuse],
    capsys: pytest.CaptureFixture[str],
) -> None:
    keys(monkeypatch)
    assert tracing_check.run() == 0
    (client,) = fake_sdk.instances
    (span,) = client.spans
    assert span.name == "citeguard.tracing_check"
    assert span.output == {"ok": True}
    assert client.flushed and client.shut_down
    out = capsys.readouterr().out
    assert f"Trace ID: {'a' * 32}" in out
    assert f"{EU_CLOUD}/project/p1/traces/{'a' * 32}" in out


def test_check_reports_refused_keys(
    monkeypatch: pytest.MonkeyPatch,
    fake_sdk: type[FakeLangfuse],
    capsys: pytest.CaptureFixture[str],
) -> None:
    keys(monkeypatch)
    fake_sdk.auth_ok = False
    assert tracing_check.run() == 1
    assert "refused the keys (HTTP 401)" in capsys.readouterr().err
    assert fake_sdk.instances[0].spans == []


@pytest.mark.live
def test_live_span_reaches_langfuse() -> None:
    """Run by hand with the project's keys in the environment:
    uv run pytest -m live backend/tests/test_tracing.py"""
    if not (os.environ.get("LANGFUSE_PUBLIC_KEY") and os.environ.get("LANGFUSE_SECRET_KEY")):
        pytest.skip("LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are not set")
    assert tracing_check.run() == 0
