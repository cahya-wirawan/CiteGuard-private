"""Send one test span to LangFuse and report where it went (task W1-04):

    uv run python -m app.tracing_check                      # on the host
    docker run --rm --env-file .env <backend image> python -m app.tracing_check

Exit status 0 when the span was sent, or when tracing is off because both keys are
empty (then nothing is sent). Exit status 1 when the configuration is incomplete or
LangFuse refuses the keys or cannot be reached. Costs two units of the monthly quota
(one trace, one observation). The span carries no thesis or user data.
"""

import os
import socket
import sys

from app import __version__
from app.tracing import TracingSettings, start_tracing

SPAN_NAME = "citeguard.tracing_check"


def run(settings: TracingSettings | None = None) -> int:
    settings = settings or TracingSettings()
    if settings.incomplete:
        print(
            "Tracing is misconfigured: LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY must be "
            "set together.",
            file=sys.stderr,
        )
        return 1
    tracing = start_tracing(settings)
    if tracing is None:
        print(
            "Tracing is off: LANGFUSE_PUBLIC_KEY and LANGFUSE_SECRET_KEY are empty. Nothing sent."
        )
        return 0

    client = tracing.client
    try:
        if not client.auth_check():
            raise RuntimeError("the client is not initialised")
    except Exception as error:  # the SDK raises its own API and network errors
        status = getattr(error, "status_code", None)
        reason = (
            f"refused the keys (HTTP {status})"
            if status in (401, 403)
            else f"answered HTTP {status}"
            if status
            else f"is unreachable ({error})"
        )
        print(f"LangFuse at {tracing.host} {reason}.", file=sys.stderr)
        client.shutdown()
        return 1

    in_container = os.path.exists("/.dockerenv")
    with client.start_as_current_observation(
        name=SPAN_NAME,
        as_type="span",
        input={"check": "W1-04"},
        metadata={"version": __version__, "in_container": in_container},
    ) as span:
        trace_id = client.get_current_trace_id()
        span.update(output={"ok": True})
    client.flush()
    try:
        url = client.get_trace_url(trace_id=trace_id)
    except Exception:  # the URL is a convenience; the span is already sent
        url = None
    client.shutdown()

    where = "a container" if in_container else f"host {socket.gethostname()}"
    print(f"Sent span {SPAN_NAME!r} from {where} to {tracing.host}")
    print(f"Trace ID: {trace_id}")
    if url:
        print(f"Trace:    {url}")
    return 0


def main() -> None:
    sys.exit(run())


if __name__ == "__main__":
    main()
