"""Traveler itinerary routes for the dashboard.

``GET /api/itinerary/{user_id}`` returns the active traveler's complete
multi-modal itinerary in one call - flight leg (refreshed from the Atlas
sandbox so delays are live), the original Grab pickup, the onward KTM rail
connection, and the hotel booking. This is what the dashboard renders on
initial load before any agent activity has streamed in.
"""

from __future__ import annotations

import logging

from datetime import timedelta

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
from app.services.agent_engine import (
    _BUSINESS_GRAB_TIER,
    _FAMILY_GRAB_TIER,
    _HOTEL_LOBBY_BUFFER_MIN,
    _LAST_MILE_ALIGHT_BUFFER_MIN,
    _RAIL_LASTMILE_MIN_BY_ROUTE,
    _RAIL_LASTMILE_MIN_DEFAULT,
    _RAIL_RIDE_MIN_BY_ROUTE,
    _RAIL_RIDE_MIN_DEFAULT,
    _normalize_traveler_type,
    get_latest_plan,
)
from app.services.atlas_service import atlas_service
from app.services.traveler_prefs import effective_backend_traveler_type

logger = logging.getLogger("nextleg.itinerary")

router = APIRouter(prefix="/api/itinerary", tags=["itinerary"])


def _effective_persona(user: User) -> str:
    """Canonical persona for the traveler: Settings override wins over DB."""

    override = effective_backend_traveler_type()
    return _normalize_traveler_type(override or user.traveler_type)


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

    # Ordered, assigned ground segments. Before any repair run, PREVIEW a
    # single coherent persona-appropriate default chain (never every raw
    # candidate booking at once - see the branch below for why); afterwards
    # the latest transit plan decides which mode actually carries the
    # traveler so the frontend receives exactly the active chain: ONE
    # Executive Grab segment for business travelers, or TWO segments (KTM
    # train + last-mile standard Grab) for students. The hotel ETA is the
    # arrival_time of the final segment.
    plan = get_latest_plan(pnr)
    hotel_name = hotel.hotel_name if hotel is not None else ""
    persona = _effective_persona(user)
    ground_legs: list[TransitSegment] = []

    if plan is None and grab and ktm:
        # No disruption/re-plan has run yet. The seed data deliberately
        # holds BOTH a Grab ride and a KTM ticket as candidate bookings for
        # the mode optimizer to choose between during an actual disruption
        # - listing both as "the current plan" before any optimization has
        # run would show a traveler apparently booked a taxi AND a train to
        # the same destination, which nobody actually does. Preview
        # exactly one persona-appropriate default chain instead.
        if persona == "student":
            # Strictly two sequential legs: KTM train first, then the
            # standard last-mile Grab from KL Sentral - never a Grab
            # straight from KLIA. Times follow the same buffer model the
            # transit engine uses when rebooking so the chain stays
            # chronological.
            route = (ktm["origin"], ktm["destination"])
            rail_arrival = ktm["departure_time"] + timedelta(
                minutes=_RAIL_RIDE_MIN_BY_ROUTE.get(route, _RAIL_RIDE_MIN_DEFAULT)
            )
            last_mile_pickup = rail_arrival + timedelta(
                minutes=_LAST_MILE_ALIGHT_BUFFER_MIN
            )
            last_mile_arrival = last_mile_pickup + timedelta(
                minutes=_RAIL_LASTMILE_MIN_BY_ROUTE.get(
                    route, _RAIL_LASTMILE_MIN_DEFAULT
                )
            )
            ground_legs.append(
                TransitSegment(
                    mode="KTM",
                    origin=ktm["origin"],
                    destination=ktm["destination"],
                    time=ktm["departure_time"],
                    arrival_time=rail_arrival,
                    service_tier=ktm["ticket_class"],
                    detail=f"Train {ktm['train_number']} - student concession fare",
                )
            )
            ground_legs.append(
                TransitSegment(
                    mode="GRAB",
                    origin=ktm["destination"],
                    destination=hotel_name or "the hotel",
                    time=last_mile_pickup,
                    arrival_time=last_mile_arrival + timedelta(
                        minutes=_HOTEL_LOBBY_BUFFER_MIN
                    ),
                    service_tier="STANDARD",
                    detail="Standard Grab - last-mile connection from KL Sentral",
                    last_mile=True,
                )
            )
        else:
            # business / family / leisure: ONE coherent door-to-door Grab
            # leg, tiered to the persona. Rail is only ever a
            # disruption-time optimization exception for these personas
            # (business explicitly bypasses it; family/leisure simply have
            # no reason to prefer it as a default) - never the
            # pre-disruption baseline.
            tier = {"business": _BUSINESS_GRAB_TIER, "family": _FAMILY_GRAB_TIER}.get(
                persona, "STANDARD"
            )
            tier_label = {"EXECUTIVE": "Executive", "STANDARD": "Standard"}.get(
                tier, tier
            )
            detail = f"{tier_label} Grab - door-to-door airport pickup"
            if persona == "business":
                detail += " (standard rail bypassed for business travelers)"
            ground_legs.append(
                TransitSegment(
                    mode="GRAB",
                    origin=grab["pickup_location"],
                    destination=hotel_name,
                    time=grab["pickup_time"],
                    arrival_time=None,
                    service_tier=tier,
                    detail=detail,
                )
            )
    else:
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
                plan is not None
                and plan.mode_optimized
                and plan.selected_mode == "GRAB"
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
