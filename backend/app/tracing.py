"""LangFuse Cloud tracing (TDD §10.2, ADR 0002).

Tracing is optional: with LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY empty, the
services run without it, so tests, CI and offline work need no LangFuse account.
With only one of the two set, the configuration is incomplete: the services still
start, without tracing, and log a warning.

The endpoint is LANGFUSE_HOST (default: the EU cloud). The pinned SDK prefers
LANGFUSE_BASE_URL and treats LANGFUSE_HOST as a deprecated fallback, so the host is
passed to it explicitly: LANGFUSE_HOST is the only endpoint variable CiteGuard reads,
and a stray LANGFUSE_BASE_URL cannot redirect traces elsewhere.

Each trace costs quota (Hobby plan: 50,000 units a month, one unit per trace and per
observation), so spans are added deliberately, not by default.

One audit is one trace (TDD §10.2, W3-02). The LangFuse client installs the
OpenTelemetry tracer provider, and `export_span` decides what of it is sent:

- the API's span of `POST /projects/{id}/audits` (FastAPI instrumentation), whose
  W3C context goes to the worker in the AMQP message's headers (`inject_context`
  in `Broker.publish`, `extract_context` in the worker);
- the worker's `citeguard.audit_chapter` span and one `citeguard.claim` span per
  claim (`audit_span`, `claim_span`), carrying the §10.2 attributes;
- the ADK spans of OpenInference's `GoogleADKInstrumentor` (agents, model calls
  with their token counts, tool calls);
- the MCP client's span of each `tools/call`, whose context the MCP SDK sends in
  the request's `_meta`, so the MCP server's span (exported by that server,
  `citeguard_mcp.tracing`) joins the same trace.

Every other span (other routes, `/health`, the ASGI send and receive spans, the
MCP session set-up, ADK's own duplicates, and OpenInference's `invoke_node` spans
of the deterministic nodes, whose outcome is on `citeguard.claim`) is created but
not exported. Without
keys there is no tracer provider: every span is a no-op and nothing is sent.
"""

import logging
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Annotated, Any, Final

from langfuse import Langfuse, propagate_attributes
from langfuse.span_filter import is_default_export_span
from openinference.instrumentation import using_session
from opentelemetry import propagate, trace
from opentelemetry.context import Context
from opentelemetry.sdk.trace import ReadableSpan
from opentelemetry.trace import Span, SpanKind
from pydantic import BeforeValidator, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import __version__

if TYPE_CHECKING:
    from fastapi import FastAPI
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SpanExporter

logger = logging.getLogger(__name__)

EU_CLOUD = "https://cloud.langfuse.com"

# The instrumentation scope of CiteGuard's own spans.
SCOPE: Final = "citeguard"
AUDIT_SPAN: Final = "citeguard.audit_chapter"
CLAIM_SPAN: Final = "citeguard.claim"
# The one API span that is exported: the start of an audit. Its name is FastAPI
# instrumentation's "<method> <route>".
CREATE_AUDIT_SPAN: Final = "POST /api/v1/projects/{project_id}/audits"
_FASTAPI_SCOPES: Final = (
    "opentelemetry.instrumentation.fastapi",
    "opentelemetry.instrumentation.asgi",
)
_MCP_CLIENT_SCOPE: Final = "mcp-python-sdk"
_OPENINFERENCE_SCOPE: Final = "openinference.instrumentation.google_adk"
_NODE_SPAN_PREFIX: Final = "invoke_node "

tracer = trace.get_tracer(SCOPE, __version__)


def export_span(span: ReadableSpan) -> bool:
    """Whether LangFuse receives the span (TDD §10.2, "What is exported")."""
    scope = span.instrumentation_scope.name if span.instrumentation_scope else ""
    attributes = span.attributes or {}
    if scope == SCOPE:
        return True
    if scope in _FASTAPI_SCOPES:
        return span.kind is SpanKind.SERVER and span.name == CREATE_AUDIT_SPAN
    if scope == _MCP_CLIENT_SCOPE:
        return attributes.get("mcp.method.name") == "tools/call"
    if scope.startswith(_OPENINFERENCE_SCOPE) and span.name.startswith(_NODE_SPAN_PREFIX):
        # The deterministic nodes (cache_router, …) are leaves of the workflow
        # span; their outcome is on the `citeguard.claim` span instead.
        return False
    # LangFuse's own default: the SDK's spans, OpenInference, `gen_ai.*` spans.
    return is_default_export_span(span)


def _empty_is_none(value: Any) -> Any:
    # Compose passes unset optional variables as "" (`${LANGFUSE_PUBLIC_KEY:-}`).
    return None if isinstance(value, str) and not value.strip() else value


OptionalSecret = Annotated[SecretStr | None, BeforeValidator(_empty_is_none)]


class TracingSettings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    langfuse_host: Annotated[str, BeforeValidator(lambda v: _empty_is_none(v) or EU_CLOUD)] = (
        EU_CLOUD
    )
    langfuse_public_key: OptionalSecret = None
    langfuse_secret_key: OptionalSecret = None
    # The deployment, shown as the LangFuse environment ("development", "production").
    environment: str = "development"

    @property
    def configured(self) -> bool:
        return self.langfuse_public_key is not None and self.langfuse_secret_key is not None

    @property
    def incomplete(self) -> bool:
        return (self.langfuse_public_key is None) != (self.langfuse_secret_key is None)


@dataclass(frozen=True)
class Tracing:
    client: Langfuse
    host: str

    def trace_url(self, trace_id: str) -> str | None:
        """The trace's page in LangFuse. The first call asks LangFuse for the
        project's ID (blocking); the client keeps it."""
        try:
            return self.client.get_trace_url(trace_id=trace_id)
        except Exception:  # a convenience: the report is served without it
            logger.warning("could not build the LangFuse trace URL", exc_info=True)
            return None


def start_tracing(
    settings: TracingSettings | None = None,
    *,
    should_export_span: Callable[[ReadableSpan], bool] = export_span,
    span_exporter: "SpanExporter | None" = None,
    tracer_provider: "TracerProvider | None" = None,
) -> Tracing | None:
    """A LangFuse client when both keys are set; otherwise None, and nothing is sent.

    The client registers its tracer provider globally when none is registered,
    so the instrumentations and the MCP SDK export through it. Tests pass their
    own exporter and provider."""
    settings = settings or TracingSettings()
    if settings.incomplete:
        logger.warning(
            "LangFuse tracing is off: set both LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY, "
            "or neither"
        )
        return None
    if not settings.configured:
        logger.info("LangFuse tracing is off (no keys configured)")
        return None
    assert settings.langfuse_public_key and settings.langfuse_secret_key
    host = settings.langfuse_host.rstrip("/")
    options: dict[str, Any] = {}
    if span_exporter is not None:
        options["span_exporter"] = span_exporter
    if tracer_provider is not None:
        options["tracer_provider"] = tracer_provider
    client = Langfuse(
        public_key=settings.langfuse_public_key.get_secret_value(),
        secret_key=settings.langfuse_secret_key.get_secret_value(),
        base_url=host,
        environment=settings.environment,
        release=__version__,
        should_export_span=should_export_span,
        **options,
    )
    logger.info("LangFuse tracing is on (%s)", host)
    return Tracing(client=client, host=host)


def require_tracing(settings: TracingSettings | None = None) -> Tracing | None:
    """`start_tracing` for a service's start-up: with keys set, LangFuse must
    accept them, or the service stops (TDD §10.2: a benchmark run without traces
    has no token or latency data)."""
    tracing = start_tracing(settings)
    if tracing is None:
        return None
    try:
        accepted = tracing.client.auth_check()
    except Exception as error:  # the SDK raises its own API and network errors
        status = getattr(error, "status_code", None)
        reason = f"answered HTTP {status}" if status else f"is unreachable ({type(error).__name__})"
        raise SystemExit(f"LangFuse at {tracing.host} {reason}; {_CHECK_KEYS}") from None
    if not accepted:
        raise SystemExit(f"LangFuse at {tracing.host} refused the client; {_CHECK_KEYS}")
    return tracing


_CHECK_KEYS: Final = "check LANGFUSE_HOST, LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY"


# --- instrumentation -------------------------------------------------------------


def instrument_api(app: "FastAPI", tracer_provider: "TracerProvider | None" = None) -> None:
    """FastAPI's server spans, without the per-message ASGI spans (an SSE stream
    would make one per event). Only the start of an audit is exported."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(
        app, tracer_provider=tracer_provider, exclude_spans=["receive", "send"]
    )


def instrument_agents(tracer_provider: "TracerProvider | None" = None) -> None:
    """OpenInference's ADK instrumentation: agent, model-call (with token counts)
    and tool spans, replacing ADK's own spans. Instrumenting twice is a no-op."""
    from openinference.instrumentation.google_adk import GoogleADKInstrumentor

    GoogleADKInstrumentor().instrument(tracer_provider=tracer_provider)


def uninstrument_agents() -> None:
    from openinference.instrumentation.google_adk import GoogleADKInstrumentor

    GoogleADKInstrumentor().uninstrument()


# --- context across RabbitMQ -------------------------------------------------------


def inject_context() -> dict[str, str]:
    """The current W3C trace context (`traceparent`, `tracestate`, `baggage`) as
    AMQP message headers; empty without an active trace."""
    carrier: dict[str, str] = {}
    propagate.inject(carrier)
    return carrier


def extract_context(headers: Mapping[str, Any] | None) -> Context | None:
    """The trace context a message's headers carry, or None, so that the worker's
    span becomes a root instead of a child of nothing."""
    carrier = {k: v for k, v in (headers or {}).items() if isinstance(v, str)}
    if "traceparent" not in carrier:
        return None
    context = propagate.extract(carrier)
    if not trace.get_current_span(context).get_span_context().is_valid:
        return None
    return context


def current_trace_id() -> str | None:
    """The active trace's ID as LangFuse shows it (32 hex digits), or None when
    no trace is recorded (tracing off, or the trace was not sampled)."""
    context = trace.get_current_span().get_span_context()
    if not (context.is_valid and context.trace_flags.sampled):
        return None
    return format(context.trace_id, "032x")


# --- CiteGuard's spans -------------------------------------------------------------


@contextmanager
def trace_attributes(
    *, user_id: str | None, session_id: str, metadata: Mapping[str, str], tags: list[str]
) -> Iterator[None]:
    """LangFuse's trace attributes, set on the current span and every span started
    inside (`propagate_attributes`), and sent along as W3C baggage, so that the
    worker and the MCP servers' spans carry them as well."""
    with propagate_attributes(
        user_id=user_id,
        session_id=session_id,
        trace_name=AUDIT_SPAN,
        metadata=dict(metadata),
        tags=tags,
        as_baggage=True,
    ):
        yield


@contextmanager
def audit_span(
    *,
    audit_run_id: str,
    project_id: str,
    ablation_profile: str,
    user_id: str | None,
    parent: Context | None,
    extra_tags: Sequence[str] = (),
) -> Iterator[Span]:
    """The worker's span of one chapter audit, a child of the API's span when the
    message carried its context. Attributes per TDD §10.2; the trace is tagged
    `profile:<ablation_profile>` and with `extra_tags`."""
    attributes = {
        "audit_run_id": audit_run_id,
        "project_id": project_id,
        "ablation_profile": ablation_profile,
        "session_id": project_id,
    }
    if user_id is not None:
        attributes["user_id"] = user_id
    with (
        tracer.start_as_current_span(
            AUDIT_SPAN, context=parent, kind=SpanKind.CONSUMER, attributes=attributes
        ) as span,
        # OpenInference names the ADK session of each claim as the span's
        # session; with one in the context it keeps the project instead.
        using_session(project_id),
        trace_attributes(
            user_id=user_id,
            session_id=project_id,
            metadata={
                "audit_run_id": audit_run_id,
                "project_id": project_id,
                "ablation_profile": ablation_profile,
            },
            tags=[f"profile:{ablation_profile}", *extra_tags],
        ),
    ):
        yield span


@contextmanager
def claim_span(attributes: Mapping[str, str | int | bool]) -> Iterator[Span]:
    """One claim's workflow; its outcome is added as attributes when it ends."""
    with tracer.start_as_current_span(CLAIM_SPAN, attributes=dict(attributes)) as span:
        yield span
