"""Token-bucket rate limiting and an in-memory response cache (TDD §4.3).

Both are per process. The cache keeps successful responses for a day and "not
found" answers for an hour; it caches scholarly metadata only, never model output.
"""

import asyncio
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any


class TokenBucket:
    """`rate` requests per second on average, at most `burst` at once. Callers wait
    for a token instead of being refused."""

    def __init__(
        self,
        rate: float,
        burst: int = 1,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self.rate, self.burst = rate, burst
        self.clock, self.sleep = clock, sleep
        self.tokens = float(burst)
        self.updated = clock()
        self.lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self.lock:
            now = self.clock()
            self.tokens = min(self.burst, self.tokens + (now - self.updated) * self.rate)
            self.updated = now
            if self.tokens < 1:
                await self.sleep((1 - self.tokens) / self.rate)
                self.tokens = 1.0
                self.updated = self.clock()
            self.tokens -= 1


@dataclass
class CachedResponse:
    status: int
    body: Any


class ResponseCache:
    def __init__(
        self,
        max_entries: int = 2048,
        ttl: float = 24 * 3600,
        not_found_ttl: float = 3600,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.max_entries, self.ttl, self.not_found_ttl, self.clock = (
            max_entries,
            ttl,
            not_found_ttl,
            clock,
        )
        self.entries: OrderedDict[str, tuple[float, CachedResponse]] = OrderedDict()

    def get(self, key: str) -> CachedResponse | None:
        item = self.entries.get(key)
        if item is None:
            return None
        expires, response = item
        if self.clock() >= expires:
            del self.entries[key]
            return None
        self.entries.move_to_end(key)
        return response

    def put(self, key: str, response: CachedResponse) -> None:
        ttl = self.not_found_ttl if response.status == 404 else self.ttl
        self.entries[key] = (self.clock() + ttl, response)
        self.entries.move_to_end(key)
        while len(self.entries) > self.max_entries:
            self.entries.popitem(last=False)
