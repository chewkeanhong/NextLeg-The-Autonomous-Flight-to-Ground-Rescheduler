"""Traveler itinerary routes for the dashboard.

``GET /api/itinerary/{user_id}`` returns the active traveler's complete
multi-modal itinerary in one call - flight leg (refreshed from the Atlas
sandbox so delays are live), the original Grab pickup, the onward KTM rail
connection, and the hotel booking. This is what the dashboard renders on
initial load before any agent activity has streamed in.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, HTTPException, status
from sqlalchemy import select

from app.database import async_session_factory
from app.models.db_models import FlightBooking, HotelBooking, User
from app.models.schemas import (
    ItineraryFlight,
    ItineraryGrab,
    ItineraryHotel,
    ItineraryKtm,
    ItineraryResponse,
    TransitSegment,
    TravelerInfo,
)
from app.services import mock_store
from app.services.agent_engine import get_latest_plan
from app.services.atlas_service import atlas_service

logger = logging.getLogger("nextleg.itinerary")

router = APIRouter(prefix="/api/itinerary", tags=["itinerary"])


async def _live_flight(booking: FlightBooking) -> ItineraryFlight:
    """Build the flight leg, preferring live Atlas sandbox times.

    Falls back to the persisted schedule when the sandbox is unreachable so
    the dashboard still renders on initial load.
    """

    try:
        live = await atlas_service.get_flight_status(booking.pnr)
        return ItineraryFlight(
            pnr=live.pnr,
            flight_number=live.flight_number,
            origin=live.origin,
            destination=live.destination,
            status=(
                live.status.value if hasattr(live.status, "value") else str(live.status)
            ),
            scheduled_departure=live.scheduled_departure,
            scheduled_arrival=live.scheduled_arrival,
            estimated_arrival=live.estimated_arrival,
            delay_minutes=live.delay_minutes,
        )
    except Exception as exc:  # noqa: BLE001 - degrade to persisted schedule
        logger.warning("Atlas status unavailable for %s: %s", booking.pnr, exc)
        return ItineraryFlight(
            pnr=booking.pnr,
            flight_number=booking.flight_number,
            origin=booking.origin,
            destination=booking.destination,
            status=booking.current_status,
            scheduled_departure=None,
            scheduled_arrival=booking.scheduled_arrival,
            estimated_arrival=booking.scheduled_arrival,
            delay_minutes=0,
        )


@router.get(
    "/{user_id}",
    response_model=ItineraryResponse,
    summary="Fetch the active traveler's multi-modal itinerary",
)
async def get_itinerary(user_id: int) -> ItineraryResponse:
    """Assemble flight + Grab + KTM + hotel legs for one traveler.

    The flight and hotel bookings come from SQLite; the ground legs live in
    the sandbox trip store keyed by the flight's PNR (they are the mutable
    state the rescheduling agents repair).
    """

    async with async_session_factory() as session:
        user = await session.get(User, user_id)
        if user is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Traveler with id={user_id} not found.",
            )

        flight_result = await session.execute(
            select(FlightBooking)
            .where(FlightBooking.user_id == user_id)
            .limit(1)
        )
        booking = flight_result.scalar_one_or_none()
        if booking is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Traveler {user_id} has no flight booking.",
            )

        hotel_result = await session.execute(
            select(HotelBooking)
            .where(HotelBooking.user_id == user_id)
            .limit(1)
        )
        hotel = hotel_result.scalar_one_or_none()

    pnr = booking.pnr
    trip = mock_store.TRIPS.get(pnr, {})

    grab = trip.get("grab")
    ktm = trip.get("ktm")

    # Ordered, assigned ground segments. Before any repair run both original
    # legs are listed; afterwards the latest transit plan decides which mode
    # actually carries the traveler so the frontend receives exactly the
    # active chain: ONE Executive Grab segment for business travelers, or
    # TWO segments (KTM train + last-mile standard Grab) for students. The
    # hotel ETA is the arrival_time of the final segment.
    plan = get_latest_plan(pnr)
    hotel_name = hotel.hotel_name if hotel is not None else ""
    ground_legs: list[TransitSegment] = []
    if grab and not (
        plan is not None and plan.mode_optimized and plan.selected_mode == "KTM"
    ):
        tier = plan.grab_service_tier if plan is not None else "STANDARD"
        tier_label = {"EXECUTIVE": "Executive", "STANDARD": "Standard"}.get(
            tier, tier
        )
        ground_legs.append(
            TransitSegment(
                mode="GRAB",
                origin=grab["pickup_location"],
                destination=hotel_name,
                time=grab["pickup_time"],
                arrival_time=plan.hotel_eta if plan is not None else None,
                service_tier=tier,
                detail=f"{tier_label} Grab - door-to-door airport pickup",
            )
        )
    if (
        ktm
        and not (
            plan is not None and plan.mode_optimized and plan.selected_mode == "GRAB"
        )
        and not (
            plan is not None and (plan.rail_bypassed or plan.rail_closed)
        )
    ):
        concession_note = (
            " - student concession fare"
            if plan is not None and plan.concession_applied
            else ""
        )
        ground_legs.append(
            TransitSegment(
                mode="KTM",
                origin=ktm["origin"],
                destination=ktm["destination"],
                time=ktm["departure_time"],
                arrival_time=plan.rail_arrival_time if plan is not None else None,
                service_tier=ktm["ticket_class"],
                detail=f"Train {ktm['train_number']}{concession_note}",
            )
        )
    if plan is not None and plan.last_mile is not None:
        last_mile = plan.last_mile
        ground_legs.append(
            TransitSegment(
                mode=last_mile.provider,
                origin=last_mile.origin,
                destination=last_mile.destination,
                time=last_mile.pickup_time,
                arrival_time=plan.hotel_eta,
                service_tier=last_mile.service_tier,
                detail=(
                    f"{last_mile.service_tier.title()} Grab - last-mile "
                    "connection appended by the transit agents"
                ),
                last_mile=True,
            )
        )

    return ItineraryResponse(
        traveler=TravelerInfo(
            id=user.id,
            name=user.name,
            contact_email=user.contact_email,
            traveler_type=user.traveler_type,
        ),
        trip_id=pnr,
        flight=await _live_flight(booking),
        grab=(
            ItineraryGrab(
                booking_id=grab["ride_booking_id"],
                pickup_time=grab["pickup_time"],
                pickup_location=grab["pickup_location"],
            )
            if grab
            else None
        ),
        ktm=(
            ItineraryKtm(
                ticket_id=ktm["ticket_id"],
                train_number=ktm["train_number"],
                ticket_class=ktm["ticket_class"],
                origin=ktm["origin"],
                destination=ktm["destination"],
                departure_time=ktm["departure_time"],
            )
            if ktm
            else None
        ),
        hotel=(
            ItineraryHotel(
                booking_id=hotel.id,
                hotel_name=hotel.hotel_name,
                original_check_in=hotel.original_check_in,
                no_show_deadline=hotel.no_show_deadline,
                hourly_late_penalty=hotel.hourly_late_penalty,
            )
            if hotel
            else None
        ),
        ground_legs=ground_legs,
    )
