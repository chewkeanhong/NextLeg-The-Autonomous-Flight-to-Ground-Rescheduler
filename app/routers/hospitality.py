"""Hospitality router: mock hotel notification API + negotiation trigger.

Endpoints:
    POST /api/mock/hotel/notify  – Mock hotel receptionist (receives payloads).
    POST /api/mock/hotel/transit-stay – Mock airport transit-hotel booking.
    POST /api/hospitality/negotiate – Triggers the Hospitality Agent.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_session
from app.models.schemas import (
    HotelMessagePayload,
    MockHotelResponse,
    NegotiateCheckinRequest,
    NegotiationResult,
    TransitHotelRequest,
    TransitHotelResponse,
)
from app.services.hospitality_agent import hospitality_agent

logger = logging.getLogger("nextleg.routers.hospitality")

router = APIRouter(tags=["hospitality"])


# ---------------------------------------------------------------------------
# Mock Hotel Notification API (simulates the hotel's receiver)
# ---------------------------------------------------------------------------


@router.post(
    "/api/mock/hotel/notify",
    response_model=MockHotelResponse,
    summary="Mock hotel receptionist – receives late check-in notifications",
)
async def mock_hotel_notify(payload: HotelMessagePayload) -> MockHotelResponse:
    """Simulates a hotel front desk system acknowledging our notification.

    In production this would be replaced by a real hotel PMS integration.
    """

    logger.info(
        "Mock hotel received notification for guest=%s at hotel=%s",
        payload.guest_name,
        payload.to,
    )

    # If the ETA exceeds no-show, we still hold but flag it.
    if payload.penalty_authorization.exceeds_no_show_deadline:
        return MockHotelResponse(
            status="RECEIVED",
            message=(
                f"ESCALATION acknowledged for {payload.guest_name}. "
                "Reservation held pending manual review. "
                f"Late fee of MYR {payload.penalty_authorization.total_penalty_myr:.2f} noted."
            ),
            booking_held=True,
        )

    return MockHotelResponse(
        status="RECEIVED",
        message=(
            f"Late check-in confirmed for {payload.guest_name}. "
            f"Room held; penalty of MYR {payload.penalty_authorization.total_penalty_myr:.2f} "
            "authorized and will be charged at check-in."
        ),
        booking_held=True,
    )


@router.post(
    "/api/mock/hotel/transit-stay",
    response_model=TransitHotelResponse,
    summary="Mock airport transit-hotel booking (geographic night fallback)",
)
async def mock_transit_hotel(request: TransitHotelRequest) -> TransitHotelResponse:
    """Simulates an airport transit hotel confirming an overnight stay.

    Used by the Execution Orchestrator when a rail line has ceased operations
    for the night and the delay pushes arrival deep into the night.
    """

    logger.info(
        "Mock transit hotel booking for guest=%s at %s",
        request.passenger_name,
        request.airport,
    )

    booking_id = f"TRH-{abs(hash(request.passenger_name)) % 100000:05d}"
    return TransitHotelResponse(
        booking_id=booking_id,
        hotel_name="Sama-Sama Express KLIA (Airside Transit)",
        airport=request.airport,
        room="T-214",
        check_in=request.check_in,
        rate_per_night_myr=280.0,
        message=(
            f"Transit room confirmed for {request.passenger_name} from "
            f"{request.check_in.isoformat()}. Airside access only; no "
            "immigration clearance required."
        ),
    )


# ---------------------------------------------------------------------------
# Hospitality Agent Trigger
# ---------------------------------------------------------------------------


@router.post(
    "/api/hospitality/negotiate",
    response_model=NegotiationResult,
    summary="Trigger the Hospitality Agent to negotiate a late check-in",
)
async def negotiate_late_checkin(
    request: NegotiateCheckinRequest,
    session: AsyncSession = Depends(get_session),
) -> NegotiationResult:
    """Invoke the autonomous Hospitality Agent.

    Given a hotel booking ID and the flight's new ETA, the agent will:
    1. Calculate the minimum penalty.
    2. Escalate if the no-show deadline is breached.
    3. Dispatch a formatted notification to the hotel.
    4. Return the full negotiation result.
    """

    try:
        result = await hospitality_agent.negotiate_late_checkin(
            session=session,
            hotel_booking_id=request.hotel_booking_id,
            new_flight_eta=request.new_flight_eta,
        )
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return result
