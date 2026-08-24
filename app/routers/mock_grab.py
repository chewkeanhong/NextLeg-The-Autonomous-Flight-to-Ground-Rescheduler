"""Mock Grab (ride-hailing) rescheduling endpoint.

Stands in for Grab's partner API. It accepts a ride booking id plus a new pickup
time and confirms an updated driver dispatch window centred on that time.
"""

from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter

from app.models.transit import GrabRescheduleRequest, GrabRescheduleResponse

router = APIRouter(prefix="/api/mock/grab", tags=["mock-grab"])

# Grab commits a driver within a window around the requested pickup time.
_WINDOW_LEAD_MIN = 5
_WINDOW_TRAIL_MIN = 10


@router.post(
    "/reschedule",
    response_model=GrabRescheduleResponse,
    summary="Reschedule a Grab ride to a new pickup time",
)
async def reschedule_grab(request: GrabRescheduleRequest) -> GrabRescheduleResponse:
    """Confirm an updated driver dispatch window for the given ride."""

    window_start = request.new_pickup_time - timedelta(minutes=_WINDOW_LEAD_MIN)
    window_end = request.new_pickup_time + timedelta(minutes=_WINDOW_TRAIL_MIN)
    location = request.pickup_location or "Unchanged pickup point"
    tier = (request.service_tier or "STANDARD").upper()

    tier_note = (
        f" Premium {tier.title()} vehicle assigned."
        if tier != "STANDARD"
        else ""
    )
    night_note = (
        " Night-fare pricing applied (midnight surcharge)."
        if request.night_fare
        else ""
    )

    return GrabRescheduleResponse(
        ride_booking_id=request.ride_booking_id,
        status="CONFIRMED",
        driver_dispatch_window_start=window_start,
        driver_dispatch_window_end=window_end,
        pickup_location=location,
        service_tier=tier,
        night_fare_applied=request.night_fare,
        message=(
            f"Driver dispatch re-confirmed for ride {request.ride_booking_id} "
            f"at {location}.{tier_note}{night_note}"
        ),
    )
