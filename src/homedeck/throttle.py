"""Per-entity rate limiting with coalescing.

Yeelight allows 60 commands/min per connection (one connection per bulb in
HA's yeelight integration). A dial can easily produce 25+ detents per second,
so service calls for one entity are funnelled through a CoalescingThrottle:

* at most one call per ``min_interval`` seconds per key (default 1.2 s, i.e.
  <= 50/min, leaving headroom under the 60/min limit),
* while waiting, newer calls replace older ones (only the latest matters),
* the latest submitted call is always sent eventually, so the final dial
  position is never lost when turning stops.
"""
from __future__ import annotations

import asyncio
import time
import traceback
from typing import Any, Awaitable, Callable, Dict, Hashable, Optional

DEFAULT_MIN_INTERVAL = 1.2

Sender = Callable[[Any], Awaitable[Any]]


class CoalescingThrottle:
    def __init__(
        self,
        send: Sender,
        *,
        min_interval: float = DEFAULT_MIN_INTERVAL,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Awaitable[Any]] = asyncio.sleep,
    ):
        self._send = send
        self._min_interval = min_interval
        self._clock = clock
        self._sleep = sleep

        self._pending: Dict[Hashable, Any] = {}
        self._intervals: Dict[Hashable, float] = {}
        self._last_sent: Dict[Hashable, float] = {}
        self._workers: Dict[Hashable, asyncio.Task] = {}

    def submit(self, key: Hashable, payload: Any, *, min_interval: Optional[float] = None) -> None:
        """Queue ``payload`` for ``key``, replacing anything not yet sent."""
        self._pending[key] = payload
        if min_interval is not None:
            self._intervals[key] = min_interval

        worker = self._workers.get(key)
        if worker is None or worker.done():
            self._workers[key] = asyncio.get_running_loop().create_task(self._run(key))

    def pending(self, key: Hashable) -> Any:
        return self._pending.get(key)

    async def drain(self) -> None:
        """Wait until every pending payload has been sent (useful in tests and on shutdown)."""
        while True:
            workers = [w for w in self._workers.values() if not w.done()]
            if not workers:
                return
            await asyncio.gather(*workers, return_exceptions=True)

    async def _run(self, key: Hashable) -> None:
        while key in self._pending:
            interval = self._intervals.get(key, self._min_interval)
            last = self._last_sent.get(key)
            if last is not None:
                wait = last + interval - self._clock()
                if wait > 0:
                    await self._sleep(wait)

            payload = self._pending.pop(key, None)
            if payload is None:
                continue

            self._last_sent[key] = self._clock()
            try:
                await self._send(payload)
            except Exception:
                traceback.print_exc()
