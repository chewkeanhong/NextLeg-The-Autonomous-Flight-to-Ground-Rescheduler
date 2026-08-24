"""Human-in-the-loop approval gate for cost-bounded autonomy.

When an agent computes an action whose cost exceeds its autonomy budget it
must pause and wait for a human decision. This module provides that pause
mechanism: the agent registers a pending approval (an :class:`asyncio.Event`)
keyed by the hotel booking id, ``await``s it, and the
``POST /api/agent/approve-penalty`` endpoint releases it.

Starting a newer negotiation for the same booking (e.g. the traveler saved a
new autonomy budget and the trip is re-planned) supersedes any paused
execution: its event is set so it wakes up, flagged ``superseded`` so it
aborts quietly instead of resuming a stale negotiation, and it is dropped
from the registry so a human approval can never release a stale run.

The gate is in-process and single-writer by design (hackathon sandbox), which
keeps the trust boundary explicit without needing an external queue.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field

logger = logging.getLogger("nextleg.approval_gate")


class ApprovalSuperseded(Exception):
    """Raised inside a paused execution that a newer negotiation replaced."""


@dataclass
class ApprovalEntry:
    """One paused execution awaiting a human decision."""

    event: asyncio.Event = field(default_factory=asyncio.Event)
    superseded: bool = False


class ApprovalGate:
    """Registry of paused agent executions awaiting human approval."""

    def __init__(self) -> None:
        self._pending: dict[int, ApprovalEntry] = {}

    def request_approval(self, hotel_booking_id: int) -> ApprovalEntry:
        """Register the pending approval for a hotel booking.

        Returns the :class:`ApprovalEntry` the caller must ``await``. Any
        older paused execution for the same booking is superseded first.
        """

        self.supersede(hotel_booking_id)
        entry = ApprovalEntry()
        self._pending[hotel_booking_id] = entry
        logger.info(
            "Approval gate: execution paused for hotel_booking=%d",
            hotel_booking_id,
        )
        return entry

    def supersede(self, hotel_booking_id: int) -> bool:
        """Wake and drop any paused execution for this booking.

        Used when a newer negotiation starts for the same booking: the stale
        paused run wakes up flagged as superseded and aborts quietly, and the
        registry no longer answers approvals for it. Returns ``True`` when a
        paused execution was superseded.
        """

        entry = self._pending.pop(hotel_booking_id, None)
        if entry is None:
            return False
        entry.superseded = True
        entry.event.set()
        logger.info(
            "Approval gate: paused execution for hotel_booking=%d superseded "
            "by a newer negotiation.",
            hotel_booking_id,
        )
        return True

    def approve(self, hotel_booking_id: int) -> bool:
        """Release a paused execution. Returns ``False`` when nothing waits."""

        entry = self._pending.pop(hotel_booking_id, None)
        if entry is None:
            logger.warning(
                "Approval gate: no pending approval for hotel_booking=%d",
                hotel_booking_id,
            )
            return False
        entry.event.set()
        logger.info(
            "Approval gate: human approval received for hotel_booking=%d",
            hotel_booking_id,
        )
        return True

    def is_pending(self, hotel_booking_id: int) -> bool:
        """True when an execution is currently paused for this booking."""

        return hotel_booking_id in self._pending

    def pending_ids(self) -> list[int]:
        """All hotel booking ids with paused executions."""

        return list(self._pending)


#: Shared gate used by the Hospitality Agent and the approval router.
approval_gate = ApprovalGate()
