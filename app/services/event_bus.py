"""In-process publish/subscribe bus for real-time agent thought traces.

The autonomous agents publish :class:`TripEvent` records as they reason and act;
the WebSocket / SSE endpoints subscribe per ``trip_id`` and forward those events
to connected frontends in real time.

This is a lightweight, single-process bus (no external broker) which is exactly
what the sandbox/hackathon needs. Each subscriber gets its own bounded
``asyncio.Queue``; a short rolling history per trip lets a client that connects
slightly late still replay the trace from the beginning.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

logger = logging.getLogger("nextleg.events")

# Terminal phase marker: when a client sees this it may close the stream.
PHASE_DONE = "DONE"

# Cap the per-trip replay buffer so long-lived processes do not grow unbounded.
_MAX_HISTORY = 200
# Bound per-subscriber queues; drop oldest if a slow client falls behind.
_MAX_QUEUE = 500


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


class TripEvent(BaseModel):
    """A single streamed agent thought/decision trace."""

    trip_id: str
    seq: int = Field(..., description="Monotonic per-trip sequence number.")
    timestamp: datetime = Field(default_factory=_utcnow)
    agent: str = Field(..., description="Emitting agent, e.g. DisruptionMonitorAgent.")
    phase: str = Field(..., description="MONITOR|CALCULATE|EXECUTE|ALERT|INFO|DONE.")
    message: str = Field(..., description="Human-readable thought trace.")
    data: dict[str, Any] = Field(default_factory=dict)


class EventBus:
    """Fan-out event bus keyed by ``trip_id``."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[TripEvent]]] = defaultdict(set)
        self._history: dict[str, list[TripEvent]] = defaultdict(list)
        self._seq: dict[str, int] = defaultdict(int)
        self._lock = asyncio.Lock()

    async def publish(
        self,
        trip_id: str,
        agent: str,
        phase: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> TripEvent:
        """Create, record, log, and fan out a :class:`TripEvent`."""

        async with self._lock:
            self._seq[trip_id] += 1
            seq = self._seq[trip_id]

        event = TripEvent(
            trip_id=trip_id,
            seq=seq,
            agent=agent,
            phase=phase,
            message=message,
            data=data or {},
        )

        # Structured log line for server-side observability.
        logger.info(
            "trip=%s seq=%s agent=%s phase=%s :: %s",
            trip_id,
            seq,
            agent,
            phase,
            message,
        )

        # Persist to the rolling replay buffer.
        history = self._history[trip_id]
        history.append(event)
        if len(history) > _MAX_HISTORY:
            del history[: len(history) - _MAX_HISTORY]

        # Fan out to live subscribers (never block the publisher).
        for queue in list(self._subscribers.get(trip_id, ())):
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:  # pragma: no cover - slow consumer
                logger.warning("Dropping event for slow subscriber on trip=%s", trip_id)
        return event

    def subscribe(self, trip_id: str) -> asyncio.Queue[TripEvent]:
        """Register a new subscriber queue for ``trip_id``."""

        queue: asyncio.Queue[TripEvent] = asyncio.Queue(maxsize=_MAX_QUEUE)
        self._subscribers[trip_id].add(queue)
        return queue

    def unsubscribe(self, trip_id: str, queue: asyncio.Queue[TripEvent]) -> None:
        """Remove a subscriber queue; safe to call more than once."""

        subs = self._subscribers.get(trip_id)
        if subs:
            subs.discard(queue)
            if not subs:
                self._subscribers.pop(trip_id, None)

    def get_history(self, trip_id: str) -> list[TripEvent]:
        """Return a shallow copy of the buffered events for ``trip_id``."""

        return list(self._history.get(trip_id, ()))

    def clear(self, trip_id: str) -> None:
        """Forget buffered history and the sequence counter for a trip."""

        self._history.pop(trip_id, None)
        self._seq.pop(trip_id, None)


#: Shared bus used by the agent engine and the streaming routers.
event_bus = EventBus()
