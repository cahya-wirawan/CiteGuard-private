"""A claim's workflow steps as they finish, for the telemetry drawer (W3-03).

`ClaimPipeline.run` reads the ADK events of a claim's run: each carries the
path of the node run that produced it. When that changes, the previous node
has finished, and the listener set with `listening_to_steps` is told its name
and the tokens its model calls reported. `ChapterAuditor` sets a listener per
claim that emits an `AGENT_STEP` progress event (TDD §7.2); without one, as in
the one-claim command, nothing is reported.

The listener is a context variable rather than a parameter of `run`, so the
`ClaimRunner` protocol and its stand-ins in tests stay as they are. A failing
listener is logged and never fails the claim: telemetry must not change an audit.
"""

import contextlib
import logging
from collections.abc import Awaitable, Callable, Iterator
from contextvars import ContextVar
from typing import Final, get_args

from citeguard_contracts import PipelineStep
from google.adk.events.event import Event

logger = logging.getLogger(__name__)

StepListener = Callable[[PipelineStep, int], Awaitable[None]]

REPORTED: Final[frozenset[str]] = frozenset(get_args(PipelineStep))

_listener: ContextVar[StepListener | None] = ContextVar("citeguard_step_listener", default=None)


@contextlib.contextmanager
def listening_to_steps(listener: StepListener) -> Iterator[None]:
    """Reports the steps of the claims run inside the block to `listener`."""
    token = _listener.set(listener)
    try:
        yield
    finally:
        _listener.reset(token)


def node_of(event: Event) -> str:
    """The node run that produced the event, such as `faithfulness_judge@2` (the
    judge's second run, after a failed quote check). The workflow authors the
    events of its function nodes, so the author alone does not tell them apart;
    the node's path in the workflow does (`citeguard_claim_pipeline@1/cache_router@1`)."""
    path = event.node_info.path
    return path.rsplit("/", 1)[-1] if path else event.author


def step_name(node: str) -> str:
    return node.split("@", 1)[0]


class StepTracker:
    """Turns a run's ADK events into finished steps: feed every event to
    `observe`, then call `finish` once the run is over."""

    def __init__(self, listener: StepListener | None = None) -> None:
        self.listener = listener if listener is not None else _listener.get()
        self.current: str | None = None
        self.tokens = 0

    async def observe(self, event: Event) -> None:
        if self.listener is None:
            return
        node = node_of(event)
        if node != self.current:
            await self._report()
            self.current, self.tokens = node, 0
        usage = event.usage_metadata
        if usage is not None and usage.total_token_count:
            self.tokens += usage.total_token_count

    async def finish(self) -> None:
        await self._report()
        self.current, self.tokens = None, 0

    async def _report(self) -> None:
        if self.listener is None or self.current is None:
            return
        name = step_name(self.current)
        if name not in REPORTED:
            return
        step: PipelineStep = name  # type: ignore[assignment]
        try:
            await self.listener(step, self.tokens)
        except Exception:
            logger.warning("reporting the step %s failed", step, exc_info=True)
