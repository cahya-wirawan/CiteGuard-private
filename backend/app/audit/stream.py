"""The progress stream of one audit run (W3-01, TDD §7.1): stored events first,
then live ones, each exactly once and in `seq` order.

The worker stores every event in `audit_events` before it publishes it
(`app/audit/events.py`), so the table is complete and RabbitMQ is only the fast
path. `relay` therefore

1. is handed a subscription that is already bound (`subscribe_progress`), so an
   event published while the stored ones are read waits in the queue;
2. yields the stored events after `after`;
3. yields a live event when its `seq` is the next one, drops one it has already
   sent, and reads the table again when one arrives early (a publish that
   failed, or one lost while RabbitMQ reconnected, leaves a gap);
4. reads the table again after `catch_up_seconds` without a live event, which
   finds events whose publish failed and notices a run that ended without a
   final event (marked `FAILED` from outside, for example);
5. ends after `RUN_COMPLETED` or `RUN_FAILED`, or when the run has ended and two
   readings of the table in a row found nothing new. (The worker marks a run
   finished just before it stores the final event, so one reading is not
   enough.)

Without a subscription (the run had already ended, or RabbitMQ is unavailable)
no live event ever arrives, so the stream is served from the table alone.
"""

import asyncio
import logging
import uuid
from collections.abc import AsyncIterator

from citeguard_contracts import (
    ProgressEvent,
    is_terminal,
    parse_progress_event,
    progress_event_from_dict,
)
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db.models import AuditRun
from app.db.repositories import AuditEventRepository
from app.messaging.progress import ProgressInbox

logger = logging.getLogger(__name__)

TERMINAL_STATUSES = frozenset({"COMPLETED", "FAILED"})
CATCH_UP_SECONDS = 10.0
# Without RabbitMQ the table is the only source, so it is read more often.
POLL_SECONDS_WITHOUT_BROKER = 2.0


async def stored_events(
    sessions: async_sessionmaker[AsyncSession], run_id: uuid.UUID, after: int
) -> tuple[list[ProgressEvent], bool]:
    """The run's stored events after `after`, and whether the run has ended. A
    session is held only for these two queries, never for the whole stream."""
    async with sessions() as session:
        rows = await AuditEventRepository(session).list_for_run(run_id, after)
        status = await session.scalar(select(AuditRun.status).where(AuditRun.id == run_id))
    events = [progress_event_from_dict(row.payload) for row in rows]
    # A run that disappeared (its project was deleted) has ended too.
    return events, status is None or status in TERMINAL_STATUSES


async def relay(
    run_id: uuid.UUID,
    sessions: async_sessionmaker[AsyncSession],
    inbox: ProgressInbox | None,
    after: int = -1,
    catch_up_seconds: float | None = None,
    poll_seconds: float | None = None,
) -> AsyncIterator[ProgressEvent]:
    catch_up = CATCH_UP_SECONDS if catch_up_seconds is None else catch_up_seconds
    poll = POLL_SECONDS_WITHOUT_BROKER if poll_seconds is None else poll_seconds
    last = after
    events, ended = await stored_events(sessions, run_id, last)
    from_table = True
    ended_quietly = False  # the last reading found the run ended and nothing new
    while True:
        fresh = [event for event in events if event.seq > last]
        for event in fresh:
            yield event
            last = event.seq
            if is_terminal(event):
                return
        if from_table:
            if ended and not fresh and ended_quietly:
                return
            ended_quietly = ended and not fresh
        if inbox is None:
            await asyncio.sleep(poll)
            body = None
        else:
            body = await inbox.get(catch_up)
        if body is None:
            events, ended = await stored_events(sessions, run_id, last)
            from_table = True
            continue
        from_table = False
        try:
            live = parse_progress_event(body)
        except ValidationError:
            logger.warning("ignoring a malformed progress event of run %s", run_id)
            events = []
            continue
        if live.run_id != run_id or live.seq <= last:
            events = []  # already sent
        elif live.seq == last + 1:
            events = [live]
        else:
            # Earlier events never arrived here; the table has them.
            stored, ended = await stored_events(sessions, run_id, last)
            events = sorted({e.seq: e for e in [*stored, live]}.values(), key=lambda e: e.seq)
