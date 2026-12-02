"""LangFuse tracing (app/tracing.py) and the W1-04 check script. Only the live test
talks to LangFuse; the others replace the SDK client with a recorder."""

import os
from typing import Any

import pytest
from app import tracing, tracing_check
from app.tracing import EU_CLOUD, TracingSettings, start_tracing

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


# --- the check script ---------------------------------------------------------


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
