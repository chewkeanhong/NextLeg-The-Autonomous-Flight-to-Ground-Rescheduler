"""Human-in-the-loop approval gate for cost-bounded autonomy.

When an agent computes an action whose cost exceeds its autonomy budget it
must pause and wait for a human decision. This module provides that pause
mechanism: the agent registers a pending approval (an :class:`asyncio.Event`)
keyed by the hotel booking id, ``await``s it, and the
``POST /api/agent/approve-penalty`` endpoint releases it.

The gate is in-process and single-writer by design (hackathon sandbox), which
keeps the trust boundary explicit without needing an external queue.
"""

from __future__ import annotations

import asyncio
import logging

logger = logging.getLogger("nextleg.approval_gate")


class ApprovalGate:
    """Registry of paused agent executions awaiting human approval."""

    def __init__(self) -> None:
        self._pending: dict[int, asyncio.Event] = {}

    def request_approval(self, hotel_booking_id: int) -> asyncio.Event:
        """Register (or reuse) the pending approval for a hotel booking.

        Returns the :class:`asyncio.Event` the caller must ``await``. Reusing
        an existing event means concurrent negotiations for the same booking
        are all released by a single human approval.
        """

        event = self._pending.get(hotel_booking_id)
        if event is None:
            event = asyncio.Event()
            self._pending[hotel_booking_id] = event
        logger.info(
            "Approval gate: execution paused for hotel_booking=%d",
            hotel_booking_id,
        )
        return event

    def approve(self, hotel_booking_id: int) -> bool:
        """Release a paused execution. Returns ``False`` when nothing waits."""

        event = self._pending.pop(hotel_booking_id, None)
        if event is None:
            logger.warning(
                "Approval gate: no pending approval for hotel_booking=%d",
                hotel_booking_id,
            )
            return False
        event.set()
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
