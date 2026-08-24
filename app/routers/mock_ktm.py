"""Mock KTM (rail) rebooking endpoint.

Stands in for Malaysia's KTM rail booking API. It accepts a ticket id, route and
passenger details, then rebooks the passenger onto the next scheduled departure
at or after ``earliest_departure``.
"""

from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter

from app.models.transit import KTMRescheduleRequest, KTMRescheduleResponse
from app.services import mock_store

# Trains depart on the hour; the mock journey takes ~2h20m.
_JOURNEY_MIN = 140


def _next_train_after(earliest: datetime) -> datetime:
    """Round ``earliest`` up to the next top-of-hour departure slot."""

    if earliest.minute == 0 and earliest.second == 0 and earliest.microsecond == 0:
        return earliest
    return (earliest + timedelta(hours=1)).replace(
        minute=0, second=0, microsecond=0
    )


router = APIRouter(prefix="/api/mock/ktm", tags=["mock-ktm"])


@router.post(
    "/reschedule",
    response_model=KTMRescheduleResponse,
    summary="Rebook a KTM ticket onto the next available train",
)
async def reschedule_ktm(request: KTMRescheduleRequest) -> KTMRescheduleResponse:
    """Rebook the ticket onto the next feasible departure and confirm seats."""

    earliest = request.earliest_departure or mock_store.utcnow()
    new_departure = _next_train_after(earliest)
    new_arrival = new_departure + timedelta(minutes=_JOURNEY_MIN)
    # Deterministic service number derived from the departure slot.
    train_number = f"ETS{new_departure.strftime('%H%M')}"

    concession = (request.concession or "").upper()
    concession_applied = concession != ""
    concession_note = (
        f" {concession.title()} concession fare applied."
        if concession_applied
        else ""
    )

    return KTMRescheduleResponse(
        ticket_id=request.ticket_id,
        status="REBOOKED",
        origin=request.origin,
        destination=request.destination,
        train_number=train_number,
        new_departure_time=new_departure,
        new_arrival_time=new_arrival,
        coach="C4",
        seat="21A",
        concession_applied=concession_applied,
        message=(
            f"Ticket {request.ticket_id} rebooked for {request.passenger_count} "
            f"passenger(s) from {request.origin} to {request.destination}."
            f"{concession_note}"
        ),
    )
