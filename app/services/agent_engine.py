"""Autonomous multi-agent decision engine for NextLeg.

Three cooperating agents drive one disruption-repair loop:

* :class:`DisruptionMonitorAgent` - watches the Atlas sandbox flight state and
  decides whether a delay breaches the action threshold.
* :class:`TransitCalculatorAgent` - turns the new arrival time into an
  actionable ground plan (immigration + baggage buffers -> Grab pickup window
  and earliest feasible KTM departure).
* :class:`ExecutionOrchestratorAgent` - concurrently dispatches the reschedule
  requests to the downstream mock APIs, with per-provider error handling and a
  coach/bus fallback when rail rebooking is unavailable.

Every step publishes a human-readable thought trace to the
:data:`app.services.event_bus.event_bus` and records a structured
:class:`AgentAction` in the shared :class:`PassengerTripState`.
"""

from __future__ import annotations

import asyncio
import logging
import math
from datetime import datetime, time, timedelta, timezone

import httpx
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.config import settings
from app.database import async_session_factory
from app.models.agent_state import (
    ConnectingFlightState,
    FlightLegState,
    FlightRebookingResult,
    GrabBookingState,
    KTMBookingState,
    PassengerProfile,
    PassengerTripState,
)
from app.models.db_models import FlightBooking, HotelBooking, User
from app.models.flight import FlightStatus
from app.services import ai_reasoning, atlas_cli, mock_store, routing
from app.services.atlas_service import FlightNotFoundError, atlas_service
from app.services.event_bus import PHASE_DONE, event_bus

logger = logging.getLogger("nextleg.agents")

# --- Buffer model (minutes) ------------------------------------------------
# International arrival processing before the passenger is "ground-ready".
_IMMIGRATION_BUFFER_MIN = 30
# Baggage claim scales with the number of checked bags.
_BAGGAGE_BASE_MIN = 5
_BAGGAGE_PER_BAG_MIN = 5
# How long a confirmed Grab pickup window stays open.
_GRAB_WINDOW_MIN = 15
# Default transfer time from the arrivals hall to a city rail terminus
# (e.g. KL Sentral); airport rail stations are a short platform walk instead.
_RAIL_ACCESS_MIN_DEFAULT = 75
_RAIL_ACCESS_MIN_BY_ORIGIN = {"KLIA": 15}

# --- Transit mode optimizer (Grab vs KTM) ----------------------------------
# Estimated Grab fares (MYR) per vehicle class on the KLIA -> KL corridor.
_GRAB_FARE_BY_TIER: dict[str, float] = {
    "STANDARD": 68.0,
    "XL": 85.0,
    "EXECUTIVE": 98.0,
    "GrabFamily (6-Seater)": 92.0,
}
# Families travel with kids + luggage: a 6-seater GrabFamily vehicle is
# requested instead of the standard sedan.
_FAMILY_GRAB_TIER = "GrabFamily (6-Seater)"
# Families move slower through the airport (kids + luggage), so their
# airport transit buffer is extended by this many minutes.
_FAMILY_AIRPORT_TRANSFER_BUFFER_MIN = 20
# Rail ride duration + station-to-hotel last mile per route (demo model).
_RAIL_RIDE_MIN_BY_ROUTE = {("KL Sentral", "Seremban"): 140}
_RAIL_RIDE_MIN_DEFAULT = 30
_RAIL_LASTMILE_MIN_BY_ROUTE = {("KL Sentral", "Seremban"): 15}
_RAIL_LASTMILE_MIN_DEFAULT = 25
# Buffer between the train arriving at the station and the last-mile Grab
# pickup (alighting + walk to the ride-hailing point).
_LAST_MILE_ALIGHT_BUFFER_MIN = 5
# Walking buffer from stepping out of the final ground vehicle to reaching
# the hotel lobby (the hotel ETA is always the FINAL ground leg's arrival
# plus this buffer, so check-in can never precede the last segment).
_HOTEL_LOBBY_BUFFER_MIN = 10
# Full-fare airport rail ticket (MYR); concessions discount it per profile.
_RAIL_FARE_MYR = 65.0
_RAIL_FARE_FACTOR_BY_PROFILE = {"student": 0.4, "family": 0.8}
# Families price every extra transfer (luggage + kids), so rail needs a
# bigger cost advantage before it wins for a family profile.
_FAMILY_RAIL_TRANSFER_PENALTY_MYR = 40.0
# Students prioritize cheap concession rail/bus over door-to-door speed: a
# student accepts up to this much extra total cost to stay on the
# concession rail network (so the student chain is train + last-mile Grab).
_STUDENT_RAIL_PREFERENCE_MYR = 40.0

# --- Traveler-profile-driven service selection ----------------------------
# Premium vehicle class booked for business travelers (bypasses standard rail).
_BUSINESS_GRAB_TIER = "EXECUTIVE"
# Concession category applied for student travelers on rail/bus legs.
_STUDENT_CONCESSION = "STUDENT"

# Canonical traveler personas driving the routing rules; legacy aliases
# (earlier seed values / frontend profile keys) normalize onto these four.
_TRAVELER_TYPE_ALIASES: dict[str, str] = {
    "leisure": "leisure",
    "standard": "leisure",
    "standard_leisure": "leisure",
    "business": "business",
    "business_executive": "business",
    "student": "student",
    "family": "family",
    "family_trip": "family",
}


def _normalize_traveler_type(raw: str | None) -> str:
    """Map a raw traveler_type (DB value or Settings override) to a persona."""

    return _TRAVELER_TYPE_ALIASES.get((raw or "").strip().lower(), "leisure")

# --- Geographic corridor rules (context-aware night fallbacks) -------------
# Malaysia Time (UTC+8): all service-window comparisons happen in local time.
_MYT = timezone(timedelta(hours=8), name="MYT")
# Japan Standard Time (UTC+9): used by FlightRebookingAgent, whose live Atlas
# Sandbox route (NRT <-> KIX) is Japan-domestic.
_JST = timezone(timedelta(hours=9), name="JST")
# Demo business rule: real KTM Komuter service does not run 24/7 on any
# corridor, so on each (arrival airport, rail destination) pair below the
# service ceases operations for the night once the flight's new ETA passes
# this cutoff, and only resumes at _RAIL_SERVICE_RESUME the next morning.
# The closed window therefore wraps across midnight (23:30 -> 05:00).
_RAIL_NIGHT_CLOSURE_CORRIDORS: frozenset[tuple[str, str]] = frozenset(
    {
        ("KUL", "Seremban"),  # ATLASKL2: KLIA -> Seremban Komuter line.
        ("SZB", "KL Sentral"),  # ATLASKL1: Subang Jaya -> KL Sentral Komuter line.
    }
)
_RAIL_NIGHT_CUTOFF = time(23, 30)
_RAIL_SERVICE_RESUME = time(5, 0)
# Delays up to this many minutes still warrant a door-to-door night-fare Grab;
# anything longer lands the passenger deep into the night, so an airport
# transit hotel plus a next-morning transfer is the humane fallback.
_NIGHT_GRAB_MAX_DELAY_MIN = 360
# Next-morning pickup slot used when the passenger overnights at the airport.
_MORNING_TRANSFER_HOUR = 7
_MORNING_TRANSFER_MINUTE = 30


def _to_local(dt: datetime) -> datetime:
    """Convert an aware datetime to Malaysia Time for service-window checks."""

    return dt.astimezone(_MYT)


def _fmt_local(dt: datetime) -> str:
    """Short HH:MM MYT label for geographic reasoning traces."""

    return _to_local(dt).strftime("%H:%M MYT")


def _rail_night_window(local_eta: datetime) -> tuple[datetime, datetime] | None:
    """Return the closed service window containing ``local_eta``, if any.

    The Komuter line shuts at 23:30 and resumes at 05:00, so the closed window
    wraps across midnight. Comparing aware datetimes (not bare ``time`` values)
    keeps post-midnight ETAs like 01:30 correctly inside the window.
    """

    for day_offset in (0, -1):
        close = datetime.combine(
            local_eta.date() + timedelta(days=day_offset),
            _RAIL_NIGHT_CUTOFF,
            tzinfo=_MYT,
        )
        resume = (close + timedelta(days=1)).replace(
            hour=_RAIL_SERVICE_RESUME.hour, minute=_RAIL_SERVICE_RESUME.minute
        )
        if close <= local_eta < resume:
            return close, resume
    return None


def _fmt(dt: datetime) -> str:
    """Short local HH:MM label for thought traces."""

    return dt.strftime("%H:%M")


def _next_hourly_slot(earliest: datetime) -> datetime:
    """Round ``earliest`` up to the next top-of-hour rail departure slot.

    Mirrors the mock KTM provider's scheduling so the optimizer's cost
    estimate matches the departure the rail API actually confirms.
    """

    if earliest.minute == 0 and earliest.second == 0 and earliest.microsecond == 0:
        return earliest
    return (earliest + timedelta(hours=1)).replace(
        minute=0, second=0, microsecond=0
    )


class LastMileSegment(BaseModel):
    """Station -> hotel connection appended whenever the rail leg is assigned.

    The routing engine never leaves a rail passenger stranded at the station:
    the TransitCalculatorAgent appends a standard Grab ride from the rail
    arrival station (e.g. KL Sentral) to the destination hotel.
    """

    provider: str = Field("GRAB", description="Last-mile provider (ride-hailing).")
    service_tier: str = Field("STANDARD", description="Vehicle class to book.")
    origin: str = Field(..., description="Rail arrival station, e.g. KL Sentral.")
    destination: str = Field(..., description="Destination hotel name.")
    pickup_time: datetime = Field(
        ..., description="Pickup time: train arrival + alighting buffer."
    )


class TransitPlan(BaseModel):
    """The ground plan produced by :class:`TransitCalculatorAgent`."""

    ground_ready_time: datetime
    immigration_min: int
    baggage_min: int
    transfer_min: int
    grab_pickup_start: datetime
    grab_pickup_end: datetime
    ktm_earliest_departure: datetime
    reasoning: str = Field("", description="Human-readable derivation summary.")

    # Traveler-profile-driven decisions (set from User.traveler_type).
    traveler_type: str = Field(
        "leisure",
        description=(
            "Canonical traveler persona that shaped the plan: leisure | "
            "business | student | family."
        ),
    )
    airport_transfer_buffer_min: int = Field(
        0,
        description=(
            "Extra airport transit buffer applied to the family persona "
            "(slower movement with kids and luggage)."
        ),
    )
    concession_applied: bool = Field(
        False,
        description="True when a student concession fare was applied to rail/bus.",
    )
    ktm_concession: str | None = Field(
        None, description="Concession category sent to the rail provider."
    )
    rail_bypassed: bool = Field(
        False,
        description="True when standard rail was skipped for a business traveler.",
    )
    grab_service_tier: str = Field(
        "STANDARD",
        description="Grab vehicle class to book (EXECUTIVE for business travelers).",
    )

    # Geographic corridor / night-service decisions.
    rail_closed: bool = Field(
        False,
        description="True when the rail line has ceased operations for the night.",
    )
    rail_closure_reason: str = Field(
        "", description="Human-readable explanation of the rail closure."
    )
    night_fallback: str | None = Field(
        None,
        description=(
            "Night fallback strategy when rail is closed: NIGHT_GRAB "
            "(door-to-door night-fare ride) or TRANSIT_HOTEL (airport hotel "
            "plus a next-morning transfer)."
        ),
    )

    # Mode-optimizer decision (set when both booked legs were compared).
    selected_mode: str = Field(
        "GRAB",
        description="Winning onward mode (GRAB or KTM) when the optimizer ran.",
    )
    mode_optimized: bool = Field(
        False,
        description="True when Grab and KTM were compared and one was chosen.",
    )

    # Last-mile connection appended whenever the KTM train is assigned.
    last_mile: LastMileSegment | None = Field(
        None,
        description=(
            "Station -> hotel Grab connection appended because the rail "
            "leg was assigned (passengers are never stranded at the station)."
        ),
    )

    # Sequential hotel arrival projection. The hotel ETA is NEVER the
    # original check-in plus the flight delay: it is strictly the arrival
    # of the FINAL ground leg plus the lobby walking buffer.
    hotel_eta: datetime | None = Field(
        None,
        description=(
            "Projected hotel arrival: the arrival time of the FINAL ground "
            "leg (last-mile Grab for a rail chain, door-to-door Grab "
            "otherwise) plus the 10-minute lobby walking buffer. It can "
            "therefore never precede the last transport segment."
        ),
    )
    total_ground_min: int | None = Field(
        None,
        description=(
            "Total ground transit duration (minutes) between flight "
            "arrival and the hotel lobby (includes the 10-minute lobby "
            "walking buffer), excluding the 30-minute immigration buffer. "
            "The HospitalityAgent prefers plan.hotel_eta directly."
        ),
    )
    rail_arrival_time: datetime | None = Field(
        None,
        description="Train arrival at the rail station when KTM is assigned.",
    )


# Latest computed plan per trip id, so API layers (e.g. the itinerary
# endpoint) can expose assigned segments such as the last-mile connection.
_LATEST_PLANS: dict[str, TransitPlan] = {}


def get_latest_plan(trip_id: str) -> TransitPlan | None:
    """Return the most recent :class:`TransitPlan` computed for ``trip_id``."""

    return _LATEST_PLANS.get(trip_id)


def clear_latest_plan(trip_id: str) -> None:
    """Forget the cached :class:`TransitPlan` for ``trip_id`` (demo reset).

    Without this, resetting a trip's flight/DB state but leaving a stale
    plan cached would make the itinerary endpoint keep reporting the
    previous run's assigned legs (e.g. last-mile segments) until a new
    disruption recomputes one.
    """

    _LATEST_PLANS.pop(trip_id, None)


# ---------------------------------------------------------------------------
# State construction
# ---------------------------------------------------------------------------


async def build_trip_state(pnr: str) -> PassengerTripState:
    """Assemble a :class:`PassengerTripState` from the sandbox for ``pnr``.

    Raises:
        FlightNotFoundError: if the PNR is unknown to the sandbox.
    """

    trip = mock_store.TRIPS.get(pnr)
    if trip is None:
        raise FlightNotFoundError(f"No flight found for PNR '{pnr}'.")

    status = await atlas_service.get_flight_status(pnr)
    passenger = PassengerProfile(**trip["passenger"])

    flight = FlightLegState(
        flight_number=status.flight_number,
        pnr=status.pnr,
        origin=trip["flight"].get("origin", ""),
        destination=trip["flight"].get("destination", ""),
        scheduled_arrival=status.scheduled_arrival,
        estimated_arrival=status.estimated_arrival,
        delay_minutes=status.delay_minutes,
        status=status.status,
    )

    grab_state: GrabBookingState | None = None
    if trip.get("grab"):
        grab = trip["grab"]
        grab_state = GrabBookingState(
            booking_id=grab["ride_booking_id"],
            pickup_window_start=grab["pickup_time"],
            pickup_window_end=grab["pickup_time"] + timedelta(minutes=_GRAB_WINDOW_MIN),
            pickup_location=grab["pickup_location"],
        )

    ktm_state: KTMBookingState | None = None
    if trip.get("ktm"):
        ktm = trip["ktm"]
        ktm_state = KTMBookingState(
            ticket_id=ktm["ticket_id"],
            train_number=ktm["train_number"],
            departure_time=ktm["departure_time"],
            ticket_class=ktm["ticket_class"],
            origin=ktm["origin"],
            destination=ktm["destination"],
        )

    connecting_state: ConnectingFlightState | None = None
    if trip.get("connecting_flight"):
        cxn = trip["connecting_flight"]
        connecting_state = ConnectingFlightState(
            booking_ref=cxn["booking_ref"],
            flight_number=cxn["flight_number"],
            origin=cxn["origin"],
            destination=cxn["destination"],
            scheduled_departure=cxn["scheduled_departure"],
            passenger_display_name=cxn.get(
                "passenger_display_name", passenger.name
            ),
        )

    return PassengerTripState(
        trip_id=pnr,
        passenger=passenger,
        flight=flight,
        grab=grab_state,
        ktm=ktm_state,
        connecting_flight=connecting_state,
    )


# ---------------------------------------------------------------------------
# Agent A: Disruption monitor
# ---------------------------------------------------------------------------


class DisruptionMonitorAgent:
    """Detects flight-delay threshold breaches from the Atlas sandbox."""

    name = "DisruptionMonitorAgent"

    def __init__(self, threshold_minutes: int | None = None) -> None:
        self.threshold = threshold_minutes or settings.DELAY_THRESHOLD_MINUTES

    async def detect(self, state: PassengerTripState) -> bool:
        """Return ``True`` when the delay is at/above the action threshold."""

        delay = state.flight.delay_minutes
        breached = (
            delay >= self.threshold
            and state.flight.status is not FlightStatus.ON_TIME
        )
        message = (
            f"Detected {delay} min delay on flight {state.flight.flight_number} "
            f"(status={state.flight.status.value})."
        )
        await event_bus.publish(state.trip_id, self.name, "MONITOR", message,
                                {"delay_minutes": delay, "threshold": self.threshold})
        state.log_action(
            self.name,
            "EVALUATE_DELAY",
            reasoning=(
                f"Delay {delay} min vs threshold {self.threshold} min -> "
                f"{'BREACH' if breached else 'within tolerance'}."
            ),
            data={"delay_minutes": delay, "breached": breached},
        )
        return breached


# ---------------------------------------------------------------------------
# Agent B: Transit calculator
# ---------------------------------------------------------------------------


class TransitCalculatorAgent:
    """Computes the post-disruption ground plan from arrival buffers.

    The plan is shaped by the traveler's profile (``User.traveler_type`` from
    the relational DB): students get concession fares on rail/bus, business
    travelers bypass standard rail in favor of a premium executive car.
    """

    name = "TransitCalculatorAgent"

    async def calculate(
        self,
        state: PassengerTripState,
        user: User | None = None,
        traveler_type: str | None = None,
        hotel: HotelBooking | None = None,
    ) -> TransitPlan:
        """Derive Grab pickup window and earliest KTM departure.

        Args:
            state: The trip's working memory (flight ETA, passenger, legs).
            user: The traveler's :class:`User` record from SQLite. When
                provided, ``traveler_type`` drives conditional service
                selection; when absent, a standard plan is produced.
            traveler_type: Explicit profile override (e.g. from the
                dashboard's Settings page); wins over ``user.traveler_type``.
            hotel: The traveler's hotel booking. Supplies the penalty model
                (check-in time + hourly rate) the mode optimizer uses to
                compare Grab vs KTM; without it no optimization runs.
        """

        arrival = state.flight.estimated_arrival
        bags = state.passenger.luggage_count
        baggage_min = _BAGGAGE_BASE_MIN + _BAGGAGE_PER_BAG_MIN * bags

        # Normalize the persona up-front: the family profile moves slower
        # through the airport, so its extra transit buffer shifts every
        # pickup / boarding time computed below.
        traveler_type = _normalize_traveler_type(
            traveler_type or (user.traveler_type if user else None)
        )
        family_buffer_min = (
            _FAMILY_AIRPORT_TRANSFER_BUFFER_MIN
            if traveler_type == "family"
            else 0
        )

        ground_ready = arrival + timedelta(
            minutes=_IMMIGRATION_BUFFER_MIN + baggage_min
        )
        grab_start = ground_ready + timedelta(minutes=family_buffer_min)
        grab_end = grab_start + timedelta(minutes=_GRAB_WINDOW_MIN)
        # Rail access time depends on where the rail leg boards: an airport
        # station (KLIA) is a short platform walk, while a city terminus
        # first requires a transfer from the arrivals hall.
        rail_access_min = _RAIL_ACCESS_MIN_BY_ORIGIN.get(
            state.ktm.origin if state.ktm is not None else "",
            _RAIL_ACCESS_MIN_DEFAULT,
        )
        transfer_min = rail_access_min + family_buffer_min
        ktm_earliest = ground_ready + timedelta(minutes=transfer_min)

        await event_bus.publish(
            state.trip_id,
            self.name,
            "CALCULATE",
            f"Calculating new transit window with {baggage_min}m baggage buffer "
            f"({bags} bag(s)) + {_IMMIGRATION_BUFFER_MIN}m immigration.",
            {"baggage_min": baggage_min, "immigration_min": _IMMIGRATION_BUFFER_MIN},
        )

        # -- Traveler-profile-driven service selection ----------------------
        traveler_name = user.name if user is not None else state.passenger.name
        concession_applied = False
        ktm_concession: str | None = None
        rail_bypassed = False
        grab_service_tier = "STANDARD"

        if traveler_type == "student":
            concession_applied = True
            ktm_concession = _STUDENT_CONCESSION
            await event_bus.publish(
                state.trip_id,
                self.name,
                "CALCULATE",
                "Student profile detected: Applying concession fare logic - "
                "prioritizing student concession fares on rail and bus networks.",
                {"traveler_type": traveler_type, "concession": _STUDENT_CONCESSION},
            )
            state.log_action(
                self.name,
                "APPLY_STUDENT_CONCESSION",
                reasoning=(
                    f"User '{traveler_name}' is a student; rail/bus legs will be "
                    f"booked at the {_STUDENT_CONCESSION} concession fare."
                ),
                data={"concession": _STUDENT_CONCESSION},
            )
        elif traveler_type == "business":
            rail_bypassed = True
            grab_service_tier = _BUSINESS_GRAB_TIER
            await event_bus.publish(
                state.trip_id,
                self.name,
                "CALCULATE",
                "Business profile detected: Bypassing standard rail options - "
                f"selecting premium {_BUSINESS_GRAB_TIER.title()} car for the "
                "onward journey.",
                {"traveler_type": traveler_type,
                 "grab_service_tier": _BUSINESS_GRAB_TIER,
                 "rail_bypassed": True},
            )
            state.log_action(
                self.name,
                "SELECT_BUSINESS_PREMIUM",
                reasoning=(
                    f"User '{traveler_name}' is a business traveler; standard "
                    f"rail bypassed in favor of a {_BUSINESS_GRAB_TIER} Grab ride."
                ),
                data={"grab_service_tier": _BUSINESS_GRAB_TIER,
                      "rail_bypassed": True},
            )
        elif traveler_type == "family":
            grab_service_tier = _FAMILY_GRAB_TIER
            await event_bus.publish(
                state.trip_id,
                self.name,
                "CALCULATE",
                "Family profile detected: Requesting a "
                f"{_FAMILY_GRAB_TIER} vehicle instead of a standard sedan "
                f"and adding {_FAMILY_AIRPORT_TRANSFER_BUFFER_MIN} min to "
                "the airport transit buffer (slower movement with kids and "
                "luggage).",
                {"traveler_type": traveler_type,
                 "grab_service_tier": _FAMILY_GRAB_TIER,
                 "airport_transfer_buffer_min": family_buffer_min},
            )
            state.log_action(
                self.name,
                "SELECT_FAMILY_SPACIOUS",
                reasoning=(
                    f"User '{traveler_name}' travels as a family; "
                    f"{_FAMILY_GRAB_TIER} vehicle requested and airport "
                    f"transit buffer extended by {family_buffer_min} min "
                    "(slower movement)."
                ),
                data={"grab_service_tier": _FAMILY_GRAB_TIER,
                      "airport_transfer_buffer_min": family_buffer_min},
            )
        else:  # leisure: the baseline persona
            await event_bus.publish(
                state.trip_id,
                self.name,
                "CALCULATE",
                "Leisure traveler profile (baseline): standard Grab sedan "
                "or the default rail option; no fare concessions or premium "
                "upgrades applied.",
                {"traveler_type": traveler_type},
            )

        # -- Geographic corridor rule: night rail cutoff ---------------------
        # KTM Komuter stops running for the night on these corridors; if the
        # new ETA lands after the cutoff we must not even attempt a rail
        # rebooking.
        rail_closed = False
        rail_closure_reason = ""
        night_fallback: str | None = None
        delay_min = state.flight.delay_minutes

        corridor_match = (
            state.ktm is not None
            and (state.flight.destination, state.ktm.destination)
            in _RAIL_NIGHT_CLOSURE_CORRIDORS
        )
        local_eta = _to_local(arrival)
        # Check the train's ACTUAL scheduled departure (post-transfer-buffer,
        # rounded to the next hourly slot - the real value the reschedule
        # would book), not the raw flight arrival: immigration + baggage +
        # the transfer buffer (75m by default off an airport with no
        # KLIA-style short walk) can push the earliest boardable train well
        # past midnight even when the flight itself lands before the
        # cutoff - e.g. a 22:21 arrival can still need a 01:00 train once
        # the transfer and hourly rounding are added, and that train
        # genuinely would not exist.
        rail_departure_check = (
            _to_local(_next_hourly_slot(ktm_earliest)) if corridor_match else local_eta
        )
        closed_window = (
            _rail_night_window(rail_departure_check)
            if corridor_match and not rail_bypassed
            else None
        )
        if closed_window is not None:
            window_close, window_resume = closed_window
            rail_closed = True
            # state.ktm is guaranteed non-None here (corridor_match required it).
            assert state.ktm is not None
            corridor_label = f"{state.flight.destination} -> {state.ktm.destination}"
            rail_closure_reason = (
                f"{corridor_label} corridor: the earliest boardable train "
                f"({rail_departure_check.strftime('%H:%M')} MYT) falls inside "
                "the closed service window ("
                f"{window_close.strftime('%H:%M')} - "
                f"{window_resume.strftime('%H:%M')} MYT); KTM Komuter has "
                "ceased operations for the night."
            )
            await event_bus.publish(
                state.trip_id,
                self.name,
                "CALCULATE",
                f"Geographic rule {corridor_label}: arrival {_fmt_local(arrival)} "
                "plus transfer time means the earliest boardable train would "
                f"depart {rail_departure_check.strftime('%H:%M')} MYT, inside "
                f"the closed service window ({window_close.strftime('%H:%M')} "
                f"- {window_resume.strftime('%H:%M')} MYT) - KTM Komuter to "
                f"{state.ktm.destination} has ceased operations for the night. "
                "Cancelling the rail rebooking attempt before it is dispatched.",
                {"corridor": corridor_label,
                 "local_eta": local_eta.isoformat(),
                 "rail_departure_check": rail_departure_check.isoformat(),
                 "rail_night_cutoff": _RAIL_NIGHT_CUTOFF.strftime("%H:%M"),
                 "rail_closed": True},
            )
            state.log_action(
                self.name,
                "RAIL_NIGHT_CLOSURE",
                reasoning=rail_closure_reason,
                data={"local_eta": local_eta.isoformat(),
                      "delay_minutes": delay_min},
            )

            # Fallback selection is driven by the delay duration.
            if delay_min <= _NIGHT_GRAB_MAX_DELAY_MIN:
                night_fallback = "NIGHT_GRAB"
                await event_bus.publish(
                    state.trip_id,
                    self.name,
                    "CALCULATE",
                    f"Delay of {delay_min} min is within the "
                    f"{_NIGHT_GRAB_MAX_DELAY_MIN} min night-transfer window -> "
                    "falling back to a door-to-door night-fare Grab"
                    + (f" to {hotel.hotel_name}" if hotel is not None else "")
                    + " (midnight surcharge applies).",
                    {"night_fallback": "NIGHT_GRAB",
                     "delay_minutes": delay_min},
                )
            else:
                night_fallback = "TRANSIT_HOTEL"
                # Too late to travel: overnight at an airport transit hotel and
                # move the onward Grab to the next morning.
                morning = local_eta.replace(
                    hour=_MORNING_TRANSFER_HOUR,
                    minute=_MORNING_TRANSFER_MINUTE,
                    second=0,
                    microsecond=0,
                )
                if morning <= local_eta:
                    morning += timedelta(days=1)
                grab_start = morning
                grab_end = morning + timedelta(minutes=_GRAB_WINDOW_MIN)
                await event_bus.publish(
                    state.trip_id,
                    self.name,
                    "CALCULATE",
                    f"Delay of {delay_min} min exceeds the "
                    f"{_NIGHT_GRAB_MAX_DELAY_MIN} min night-transfer window "
                    f"(deep-night arrival at {_fmt_local(arrival)}) -> booking "
                    "an airport transit hotel and moving the onward Grab to "
                    f"{morning.strftime('%H:%M')} MYT.",
                    {"night_fallback": "TRANSIT_HOTEL",
                     "delay_minutes": delay_min,
                     "morning_transfer": morning.isoformat()},
                )
            state.log_action(
                self.name,
                "NIGHT_FALLBACK_SELECTED",
                reasoning=(
                    f"Rail closed for the night; selected {night_fallback} "
                    f"based on {delay_min} min delay."
                ),
                data={"night_fallback": night_fallback,
                      "delay_minutes": delay_min},
            )

        # -- Mode optimization: assign the single best transport mode -------
        # Compares the door-to-door Grab ride against the KTM rail option on
        # fare + expected hotel late-arrival penalty (+ profile weighting) so
        # the executor books only the winning leg instead of always Grab.
        selected_mode = "GRAB"
        mode_optimized = False
        if (
            hotel is not None
            and state.grab is not None
            and state.ktm is not None
            and not rail_closed
            and not rail_bypassed
        ):
            selected_mode, mode_optimized = await self._optimize_mode(
                state,
                hotel=hotel,
                traveler_type=traveler_type,
                grab_tier=grab_service_tier,
                ktm_earliest=ktm_earliest,
                grab_start=grab_start,
                baggage_min=baggage_min,
            )

        # Students are never routed onto a door-to-door airport Grab: their
        # chain is strictly [rebooked KTM train] + [last-mile Grab from the
        # rail arrival station], regardless of what the optimizer scored (an
        # airport Grab attempt for a student is what hangs the frontend on
        # "Rescheduling...").
        if (
            traveler_type == "student"
            and state.ktm is not None
            and not rail_closed
            and selected_mode != "KTM"
        ):
            selected_mode = "KTM"
            mode_optimized = True
            await event_bus.publish(
                state.trip_id,
                self.name,
                "CALCULATE",
                "Student profile: concession rail enforced - the onward "
                "chain is strictly the rebooked KTM train followed by a "
                "last-mile Grab from the rail arrival station; a "
                "door-to-door airport Grab is never booked for students.",
                {"traveler_type": traveler_type,
                 "selected_mode": selected_mode,
                 "student_rail_enforced": True},
            )
            state.log_action(
                self.name,
                "ENFORCE_STUDENT_RAIL",
                reasoning=(
                    "Student profile: KTM + last-mile Grab enforced; "
                    "door-to-door airport Grab excluded."
                ),
                data={"selected_mode": selected_mode},
            )

        # -- Last-mile connection: never strand a rail passenger ------------
        # Whenever the KTM train is the assigned onward mode, append a
        # standard Grab leg from the rail arrival station (e.g. KL Sentral)
        # to the hotel so the journey stays door-to-door.
        last_mile: LastMileSegment | None = None
        rail_arrival_time: datetime | None = None
        student_rail_assigned = (
            traveler_type == "student"
            and state.ktm is not None
            and not rail_closed
        )
        if (
            (mode_optimized and selected_mode == "KTM") or student_rail_assigned
        ) and state.ktm is not None:
            route = (state.ktm.origin, state.ktm.destination)
            rail_departure = _next_hourly_slot(ktm_earliest)
            rail_arrival_time = rail_departure + timedelta(
                minutes=_RAIL_RIDE_MIN_BY_ROUTE.get(route, _RAIL_RIDE_MIN_DEFAULT)
            )
            last_mile_pickup = rail_arrival_time + timedelta(
                minutes=_LAST_MILE_ALIGHT_BUFFER_MIN
            )
            hotel_name = hotel.hotel_name if hotel is not None else "the hotel"
            last_mile = LastMileSegment(
                origin=state.ktm.destination,
                destination=hotel_name,
                pickup_time=last_mile_pickup,
            )
            if traveler_type == "student":
                last_mile_message = (
                    "Student profile: Added last-mile Grab connection from "
                    f"{last_mile.origin} to {hotel_name} at "
                    f"{_fmt(last_mile_pickup)} - concession rail passengers "
                    "are never left stranded at the station."
                )
            else:
                last_mile_message = (
                    f"Added last-mile Grab connection from {last_mile.origin} "
                    f"to {hotel_name} at {_fmt(last_mile_pickup)} - rail "
                    "passengers are always driven the final stretch to the "
                    "hotel."
                )
            await event_bus.publish(
                state.trip_id,
                self.name,
                "CALCULATE",
                last_mile_message,
                {"last_mile": True,
                 "provider": last_mile.provider,
                 "service_tier": last_mile.service_tier,
                 "origin": last_mile.origin,
                 "destination": last_mile.destination,
                 "pickup_time": last_mile_pickup.isoformat()},
            )
            state.log_action(
                self.name,
                "APPEND_LAST_MILE_GRAB",
                reasoning=(
                    f"KTM assigned to {last_mile.origin}; appended a "
                    f"{last_mile.service_tier} Grab from {last_mile.origin} "
                    f"to {hotel_name} at {_fmt(last_mile_pickup)} "
                    "(train arrival + alighting buffer)."
                ),
                data={"origin": last_mile.origin,
                      "destination": last_mile.destination,
                      "pickup_time": last_mile_pickup.isoformat()},
            )

        # -- Sequential hotel ETA -------------------------------------------
        # Never add the flight delay onto the original check-in time. The
        # hotel ETA is STRICTLY the arrival of the FINAL ground leg plus
        # the lobby walking buffer, so check-in can never precede the last
        # transport segment.
        hotel_eta: datetime | None = None
        if last_mile is not None and state.ktm is not None:
            # Rail assigned: the final ground item is the last-mile Grab;
            # its arrival is the pickup time plus the real (OSRM) driving
            # time from the rail station to the hotel, falling back to the
            # calibrated per-route constant when live routing is
            # unavailable for this station/hotel pair.
            route = (state.ktm.origin, state.ktm.destination)
            last_mile_min = await self._road_minutes(
                state, last_mile.origin, last_mile.destination,
                _RAIL_LASTMILE_MIN_BY_ROUTE.get(route, _RAIL_LASTMILE_MIN_DEFAULT),
            )
            hotel_eta = last_mile.pickup_time + timedelta(
                minutes=last_mile_min + _HOTEL_LOBBY_BUFFER_MIN
            )
        elif hotel is not None:
            # Door-to-door Grab: the final ground item is the airport->hotel
            # ride itself. Prefer the real (OSRM) driving time from the
            # arrival airport to the hotel; when unavailable, fall back to
            # inferring it from the originally planned ground chain (the
            # promised check-in time minus the immigration + baggage
            # buffers already baked into the pickup).
            planned_ground = (
                hotel.original_check_in - state.flight.scheduled_arrival
            )
            fallback_drive_min = max(
                int(
                    (
                        planned_ground
                        - timedelta(
                            minutes=_IMMIGRATION_BUFFER_MIN + baggage_min
                        )
                    ).total_seconds()
                    // 60
                ),
                15,
            )
            drive_min = await self._road_minutes(
                state, state.flight.destination, hotel.hotel_name,
                fallback_drive_min,
            )
            hotel_eta = grab_start + timedelta(
                minutes=drive_min + _HOTEL_LOBBY_BUFFER_MIN
            )

        total_ground_min: int | None = None
        if hotel_eta is not None:
            total_ground_min = (
                int((hotel_eta - arrival).total_seconds() // 60)
                - _IMMIGRATION_BUFFER_MIN
            )
            await event_bus.publish(
                state.trip_id,
                self.name,
                "CALCULATE",
                "Sequential hotel ETA projection: arrival time of the FINAL "
                f"ground leg + {_HOTEL_LOBBY_BUFFER_MIN}m lobby walk => "
                f"expected at the hotel {_fmt(hotel_eta)} ({total_ground_min}m "
                "total ground transit after the "
                f"{_IMMIGRATION_BUFFER_MIN}m immigration buffer; delay is "
                "NOT added to the original check-in).",
                {"hotel_eta": hotel_eta.isoformat(),
                 "total_ground_min": total_ground_min,
                 "immigration_min": _IMMIGRATION_BUFFER_MIN,
                 "lobby_buffer_min": _HOTEL_LOBBY_BUFFER_MIN},
            )
            state.log_action(
                self.name,
                "PROJECT_HOTEL_ETA",
                reasoning=(
                    f"Hotel ETA = arrival of the final ground leg + "
                    f"{_HOTEL_LOBBY_BUFFER_MIN}m lobby buffer => "
                    f"{_fmt(hotel_eta)} ({total_ground_min}m ground transit "
                    f"after arrival)."
                ),
                data={"hotel_eta": hotel_eta.isoformat(),
                      "total_ground_min": total_ground_min},
            )

        await event_bus.publish(
            state.trip_id,
            self.name,
            "CALCULATE",
            f"Ground-ready at {_fmt(ground_ready)}; Grab window "
            f"{_fmt(grab_start)}-{_fmt(grab_end)}, earliest KTM "
            f"{_fmt(ktm_earliest)}.",
            {
                "ground_ready": ground_ready.isoformat(),
                "grab_pickup_start": grab_start.isoformat(),
                "ktm_earliest_departure": ktm_earliest.isoformat(),
            },
        )

        reasoning = (
            f"arrival {_fmt(arrival)} + {_IMMIGRATION_BUFFER_MIN}m immigration "
            f"+ {baggage_min}m baggage => ground-ready {_fmt(ground_ready)}; "
            f"KTM after {transfer_min}m transfer => {_fmt(ktm_earliest)}."
        )
        if family_buffer_min:
            reasoning += (
                f" Family airport transit buffer +{family_buffer_min}m "
                "(slower movement) applied to Grab pickup and KTM boarding."
            )
        if concession_applied:
            reasoning += f" Student concession ({ktm_concession}) applied to rail/bus."
        if rail_bypassed:
            reasoning += (
                f" Rail bypassed for business traveler; "
                f"{_BUSINESS_GRAB_TIER} Grab selected."
            )
        if rail_closed:
            reasoning += f" {rail_closure_reason} Night fallback: {night_fallback}."
        if mode_optimized:
            reasoning += f" Mode optimizer selected {selected_mode}."
        if last_mile is not None:
            reasoning += (
                f" Last-mile Grab appended: {last_mile.origin} -> "
                f"{last_mile.destination} at {_fmt(last_mile.pickup_time)}."
            )
        if hotel_eta is not None:
            reasoning += (
                f" Hotel ETA (final ground leg + "
                f"{_HOTEL_LOBBY_BUFFER_MIN}m lobby buffer) => "
                f"{_fmt(hotel_eta)} ({total_ground_min}m ground transit)."
            )
        state.log_action(
            self.name,
            "COMPUTE_BUFFER",
            reasoning=reasoning,
            data={"ground_ready": ground_ready.isoformat()},
        )

        plan = TransitPlan(
            ground_ready_time=ground_ready,
            immigration_min=_IMMIGRATION_BUFFER_MIN,
            baggage_min=baggage_min,
            transfer_min=transfer_min,
            grab_pickup_start=grab_start,
            grab_pickup_end=grab_end,
            ktm_earliest_departure=ktm_earliest,
            reasoning=reasoning,
            traveler_type=traveler_type,
            airport_transfer_buffer_min=family_buffer_min,
            concession_applied=concession_applied,
            ktm_concession=ktm_concession,
            rail_bypassed=rail_bypassed,
            grab_service_tier=grab_service_tier,
            rail_closed=rail_closed,
            rail_closure_reason=rail_closure_reason,
            night_fallback=night_fallback,
            selected_mode=selected_mode,
            mode_optimized=mode_optimized,
            last_mile=last_mile,
            hotel_eta=hotel_eta,
            total_ground_min=total_ground_min,
            rail_arrival_time=rail_arrival_time,
        )
        _LATEST_PLANS[state.trip_id] = plan
        return plan

    async def _road_minutes(
        self,
        state: PassengerTripState,
        origin: str,
        destination: str,
        fallback_min: int,
    ) -> int:
        """Real driving duration (OSRM) for a road leg, or the calibrated
        fallback constant.

        Only ever used for Grab (road) legs - never the KTM rail legs,
        whose travel time is fixed by a train schedule, not road distance.
        Publishes a trace line when live routing actually succeeds so the
        event stream shows which numbers are real vs. estimated; a lookup
        miss or network failure degrades silently to ``fallback_min`` with
        no event (indistinguishable from routing being disabled).
        """

        estimate = await routing.estimate_drive(origin, destination)
        if estimate is None:
            return fallback_min
        await event_bus.publish(
            state.trip_id, self.name, "CALCULATE",
            f"Live road routing (OSRM): {origin} -> {destination} is "
            f"{estimate.distance_km:.1f} km, ~{estimate.duration_minutes} "
            "min by car - using the real driving time instead of the "
            "fixed estimate.",
            {"provider": "OSRM", "origin": origin, "destination": destination,
             "distance_km": estimate.distance_km,
             "duration_min": estimate.duration_minutes},
        )
        return estimate.duration_minutes

    async def _optimize_mode(
        self,
        state: PassengerTripState,
        *,
        hotel: HotelBooking,
        traveler_type: str,
        grab_tier: str,
        ktm_earliest: datetime,
        grab_start: datetime,
        baggage_min: int,
    ) -> tuple[str, bool]:
        """Compare the Grab and KTM options and pick the best onward mode.

        The optimizer minimizes the traveler's total disruption cost:
        estimated fare + the hotel late-arrival penalty each option would
        cause (families additionally price the extra rail transfers). Only
        the winning leg is handed to the execution orchestrator. Both
        options' hotel-arrival estimates use the SAME real-routing-aware
        formula (:meth:`_road_minutes` + the lobby buffer) that the actual
        booking flow uses afterward, so this comparison is never made on
        different math than what the traveler actually experiences.

        Returns:
            ``(selected_mode, True)`` with ``selected_mode`` one of
            ``GRAB`` / ``KTM``.
        """

        assert state.grab is not None and state.ktm is not None

        # Grab: door-to-door from the arrival airport to the hotel - real
        # (OSRM) driving time when available, else the same planned-ground
        # inference the main door-to-door branch falls back to.
        planned_ground = hotel.original_check_in - state.flight.scheduled_arrival
        fallback_drive_min = max(
            int(
                (
                    planned_ground - timedelta(minutes=_IMMIGRATION_BUFFER_MIN + baggage_min)
                ).total_seconds()
                // 60
            ),
            15,
        )
        drive_min = await self._road_minutes(
            state, state.flight.destination, hotel.hotel_name, fallback_drive_min,
        )
        grab_hotel_arrival = grab_start + timedelta(
            minutes=drive_min + _HOTEL_LOBBY_BUFFER_MIN
        )
        grab_fare = _GRAB_FARE_BY_TIER.get(
            grab_tier, _GRAB_FARE_BY_TIER["STANDARD"]
        )

        # KTM: earliest feasible departure (the rail provider rounds up to
        # the next hourly slot), then the train ride (schedule-fixed, not
        # road distance - see app.services.routing) plus the real (OSRM)
        # last-mile driving time from the rail station to the hotel.
        route = (state.ktm.origin, state.ktm.destination)
        rail_departure = _next_hourly_slot(ktm_earliest)
        rail_ride_min = _RAIL_RIDE_MIN_BY_ROUTE.get(route, _RAIL_RIDE_MIN_DEFAULT)
        rail_arrival_at_station = rail_departure + timedelta(minutes=rail_ride_min)
        last_mile_min = await self._road_minutes(
            state, state.ktm.destination, hotel.hotel_name,
            _RAIL_LASTMILE_MIN_BY_ROUTE.get(route, _RAIL_LASTMILE_MIN_DEFAULT),
        )
        rail_hotel_arrival = rail_arrival_at_station + timedelta(
            minutes=last_mile_min + _HOTEL_LOBBY_BUFFER_MIN
        )
        rail_fare = _RAIL_FARE_MYR * _RAIL_FARE_FACTOR_BY_PROFILE.get(
            traveler_type, 1.0
        )

        def _late_penalty(hotel_arrival: datetime) -> float:
            hours = max(
                (hotel_arrival - hotel.original_check_in).total_seconds() / 3600,
                0.0,
            )
            # Same whole/half-hour charging rule as the Hospitality Agent.
            return round(
                math.ceil(hours * 2) / 2 * hotel.hourly_late_penalty, 2
            )

        grab_penalty = _late_penalty(grab_hotel_arrival)
        rail_penalty = _late_penalty(rail_hotel_arrival)

        grab_score = grab_fare + grab_penalty
        rail_score = rail_fare + rail_penalty
        profile_note = ""
        if traveler_type == "family":
            rail_score += _FAMILY_RAIL_TRANSFER_PENALTY_MYR
            profile_note = (
                f" Family rail transfer penalty MYR "
                f"{_FAMILY_RAIL_TRANSFER_PENALTY_MYR:.2f} included."
            )
        if traveler_type == "student":
            # Students prioritize concession rail/bus over speed: they accept
            # a longer journey to keep the concession fare.
            rail_score -= _STUDENT_RAIL_PREFERENCE_MYR
            profile_note = (
                f" Student concession preference MYR "
                f"{_STUDENT_RAIL_PREFERENCE_MYR:.2f} applied to rail."
            )

        selected = "KTM" if rail_score < grab_score else "GRAB"
        selected_score = rail_score if selected == "KTM" else grab_score
        other_score = grab_score if selected == "KTM" else rail_score

        await event_bus.publish(
            state.trip_id,
            self.name,
            "CALCULATE",
            f"Mode optimizer comparing onward options: Grab ({grab_tier}) "
            f"door-to-door reaches the hotel ~{_fmt(grab_hotel_arrival)} -> "
            f"fare MYR {grab_fare:.2f} + late penalty MYR {grab_penalty:.2f} "
            f"= MYR {grab_score:.2f}; KTM departing {_fmt(rail_departure)} "
            f"reaches the hotel ~{_fmt(rail_hotel_arrival)} -> fare MYR "
            f"{rail_fare:.2f} + late penalty MYR {rail_penalty:.2f} = MYR "
            f"{rail_score:.2f}.",
            {
                "grab_hotel_arrival": grab_hotel_arrival.isoformat(),
                "grab_total_myr": grab_score,
                "rail_departure": rail_departure.isoformat(),
                "rail_hotel_arrival": rail_hotel_arrival.isoformat(),
                "rail_total_myr": rail_score,
            },
        )
        await event_bus.publish(
            state.trip_id,
            self.name,
            "CALCULATE",
            f"Mode optimizer decision: {selected} minimizes the total "
            f"disruption cost (MYR {selected_score:.2f} vs MYR "
            f"{other_score:.2f}) for the {traveler_type} profile - only the "
            f"{selected} leg will be rebooked.{profile_note}",
            {
                "selected_mode": selected,
                "grab_total_myr": grab_score,
                "rail_total_myr": rail_score,
            },
        )
        state.log_action(
            self.name,
            "OPTIMIZE_TRANSPORT_MODE",
            reasoning=(
                f"Selected {selected}: total MYR {selected_score:.2f} vs "
                f"MYR {other_score:.2f} (fare + expected hotel penalty)."
            ),
            data={
                "selected_mode": selected,
                "grab_total_myr": grab_score,
                "rail_total_myr": rail_score,
                "grab_hotel_arrival": grab_hotel_arrival.isoformat(),
                "rail_hotel_arrival": rail_hotel_arrival.isoformat(),
            },
        )
        return selected, True


# ---------------------------------------------------------------------------
# Agent C: Execution orchestrator
# ---------------------------------------------------------------------------


class ExecutionOrchestratorAgent:
    """Concurrently dispatches reschedule requests with fallback handling."""

    name = "ExecutionOrchestratorAgent"

    def __init__(self, base_url: str | None = None) -> None:
        self._base_url = (base_url or settings.INTERNAL_BASE_URL).rstrip("/")
        self._timeout = settings.DOWNSTREAM_TIMEOUT_SECONDS

    async def execute(
        self,
        state: PassengerTripState,
        plan: TransitPlan,
        *,
        force_ktm_soldout: bool = False,
    ) -> list[dict[str, object]]:
        """Dispatch all applicable ground legs concurrently.

        Returns a list of per-leg result dicts with keys ``provider`` and
        ``outcome`` (one of ``OK``, ``FALLBACK``, ``BYPASSED``,
        ``RAIL_CLOSED``, ``FAILED``).
        """

        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout,
            # Loopback calls to our own mock provider APIs must never be
            # routed through a system/corporate proxy (trust_env=True would
            # honor HTTP_PROXY and break the reschedule).
            trust_env=False,
        ) as client:
            tasks = []
            bypassed: list[dict[str, object]] = []
            if state.grab is not None:
                if plan.mode_optimized and plan.selected_mode == "KTM":
                    if plan.last_mile is not None:
                        # Rail chain assigned (student, or any rail-winning
                        # profile): the door-to-door airport pickup is
                        # EXCLUDED - the pre-booked Grab ride is rebooked
                        # below as the station -> hotel last-mile leg, so a
                        # Grab from KLIA is never dispatched.
                        await event_bus.publish(
                            state.trip_id, self.name, "EXECUTE",
                            "Rail chain assigned: the pre-booked Grab ride "
                            f"{state.grab.booking_id} is rebooked as the "
                            f"last-mile ride from {plan.last_mile.origin} "
                            "to the hotel; the door-to-door airport pickup "
                            "is excluded.",
                            {"provider": "GRAB", "outcome": "BYPASSED",
                             "reason": "last_mile_repurpose"},
                        )
                        state.log_action(
                            self.name, "REPURPOSE_GRAB_LAST_MILE",
                            reasoning=(
                                f"Rail assigned; Grab {state.grab.booking_id} "
                                f"rebooked from {plan.last_mile.origin} as "
                                "the last-mile leg (no airport Grab)."
                            ),
                            data={"booking_id": state.grab.booking_id},
                        )
                    else:
                        # The mode optimizer assigned the rail leg without a
                        # last-mile connection: the existing Grab booking
                        # stays untouched.
                        await event_bus.publish(
                            state.trip_id, self.name, "EXECUTE",
                            "Mode optimizer assigned the rail leg: keeping the "
                            f"pre-booked Grab ride {state.grab.booking_id} "
                            "untouched instead of rescheduling it.",
                            {"provider": "GRAB", "outcome": "BYPASSED",
                             "reason": "mode_optimizer"},
                        )
                        state.log_action(
                            self.name, "SKIP_GRAB",
                            reasoning=(
                                f"Rail selected by the mode optimizer; Grab "
                                f"{state.grab.booking_id} left untouched."
                            ),
                            data={"booking_id": state.grab.booking_id},
                        )
                    bypassed.append({"provider": "GRAB", "outcome": "BYPASSED"})
                else:
                    tasks.append(self._exec_grab(client, state, plan))
            if state.ktm is not None:
                if plan.rail_closed:
                    # Geographic night cutoff: the line is closed, so the
                    # rebooking attempt is cancelled before it is dispatched.
                    await event_bus.publish(
                        state.trip_id, self.name, "EXECUTE",
                        "Rail closed for the night: cancelling the KTM "
                        f"rebooking for ticket {state.ktm.ticket_id}; the "
                        f"{plan.night_fallback} fallback covers the onward "
                        "journey instead.",
                        {"provider": "KTM", "outcome": "RAIL_CLOSED",
                         "reason": "night_service_cutoff",
                         "night_fallback": plan.night_fallback},
                    )
                    state.log_action(
                        self.name, "CANCEL_RAIL_REBOOKING",
                        reasoning=(
                            f"Night cutoff on the KLIA -> Seremban corridor; "
                            f"ticket {state.ktm.ticket_id} not rebooked."
                        ),
                        data={"ticket_id": state.ktm.ticket_id,
                              "closure_reason": plan.rail_closure_reason},
                    )
                    bypassed.append({"provider": "KTM", "outcome": "RAIL_CLOSED"})
                    if plan.night_fallback == "TRANSIT_HOTEL":
                        tasks.append(
                            self._book_transit_hotel(client, state, plan)
                        )
                elif plan.rail_bypassed:
                    # Business travelers skip standard rail entirely; the
                    # premium executive car covers the onward journey.
                    await event_bus.publish(
                        state.trip_id, self.name, "EXECUTE",
                        "Rail bypass active: skipping KTM reschedule for "
                        f"ticket {state.ktm.ticket_id}; premium "
                        f"{plan.grab_service_tier} car covers the onward leg.",
                        {"provider": "KTM", "outcome": "BYPASSED",
                         "reason": "business_traveler"},
                    )
                    state.log_action(
                        self.name, "BYPASS_RAIL",
                        reasoning=(
                            f"Business profile: standard rail skipped; ticket "
                            f"{state.ktm.ticket_id} left untouched."
                        ),
                        data={"ticket_id": state.ktm.ticket_id},
                    )
                    bypassed.append({"provider": "KTM", "outcome": "BYPASSED"})
                elif plan.mode_optimized and plan.selected_mode == "GRAB":
                    # The mode optimizer assigned the door-to-door ride: the
                    # rail ticket stays untouched instead of being rebooked.
                    await event_bus.publish(
                        state.trip_id, self.name, "EXECUTE",
                        "Mode optimizer assigned the door-to-door Grab "
                        "ride: skipping the KTM rebooking for ticket "
                        f"{state.ktm.ticket_id}.",
                        {"provider": "KTM", "outcome": "BYPASSED",
                         "reason": "mode_optimizer"},
                    )
                    state.log_action(
                        self.name, "SKIP_RAIL",
                        reasoning=(
                            f"Grab selected by the mode optimizer; ticket "
                            f"{state.ktm.ticket_id} left untouched."
                        ),
                        data={"ticket_id": state.ktm.ticket_id},
                    )
                    bypassed.append({"provider": "KTM", "outcome": "BYPASSED"})
                else:
                    tasks.append(
                        self._exec_ktm(client, state, plan, force_ktm_soldout)
                    )
            # Last-mile connection: whenever a rail chain is assigned the
            # final ground leg (station -> hotel Grab) is booked too, so the
            # traveler is never stranded at the rail arrival station.
            if plan.last_mile is not None and state.grab is not None:
                tasks.append(self._exec_last_mile(client, state, plan))
            results = await asyncio.gather(*tasks)
        return [*bypassed, *results]

    async def _exec_grab(
        self,
        client: httpx.AsyncClient,
        state: PassengerTripState,
        plan: TransitPlan,
    ) -> dict[str, object]:
        """Reschedule the Grab ride to the newly computed pickup window."""

        assert state.grab is not None
        booking_id = state.grab.booking_id
        tier = plan.grab_service_tier
        night_fare = plan.night_fallback == "NIGHT_GRAB"
        payload = {
            "ride_booking_id": booking_id,
            "new_pickup_time": plan.grab_pickup_start.isoformat(),
            "pickup_location": state.grab.pickup_location,
            "passenger_name": state.passenger.name,
            "service_tier": tier,
            "night_fare": night_fare,
        }
        try:
            resp = await client.post("/api/mock/grab/reschedule", json=payload)
            resp.raise_for_status()
            data = resp.json()
            start = datetime.fromisoformat(data["driver_dispatch_window_start"])
            end = datetime.fromisoformat(data["driver_dispatch_window_end"])
            state.grab.pickup_window_start = start
            state.grab.pickup_window_end = end
            mock_store.TRIPS[state.trip_id]["grab"]["pickup_time"] = start

            tier_note = f" ({tier} premium tier)" if tier != "STANDARD" else ""
            night_note = (
                " Night-fare pricing applied (midnight surcharge)."
                if night_fare
                else ""
            )
            await event_bus.publish(
                state.trip_id, self.name, "EXECUTE",
                f"Rescheduling Grab to {_fmt(plan.grab_pickup_start)} for ride "
                f"{booking_id}{tier_note}.{night_note}",
                {"provider": "GRAB",
                 "new_pickup": plan.grab_pickup_start.isoformat(),
                 "service_tier": tier, "night_fare": night_fare},
            )
            state.log_action(
                self.name, "RESCHEDULE_GRAB",
                reasoning=(
                    f"Grab pickup moved to {_fmt(start)} at {tier} tier"
                    f"{' with night fare' if night_fare else ''}."
                ),
                data={"booking_id": booking_id, "raw": data},
            )
            return {"provider": "GRAB", "outcome": "OK"}
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            await event_bus.publish(
                state.trip_id, self.name, "ALERT",
                f"Grab reschedule failed for {booking_id}: {exc}. Alerting passenger.",
                {"provider": "GRAB", "error": str(exc)},
            )
            state.log_action(
                self.name, "RESCHEDULE_GRAB_FAILED",
                reasoning=f"Grab API error: {exc}",
                data={"booking_id": booking_id},
            )
            return {"provider": "GRAB", "outcome": "FAILED"}

    async def _exec_last_mile(
        self,
        client: httpx.AsyncClient,
        state: PassengerTripState,
        plan: TransitPlan,
    ) -> dict[str, object]:
        """Book the station -> hotel last-mile Grab (the final ground leg).

        Reuses the traveler's existing ride booking via the mock reschedule
        endpoint, re-routing its pickup to the rail arrival station (e.g.
        KL Sentral) at the last-mile pickup time so the rail chain ends
        door-to-door at the hotel.
        """

        assert state.grab is not None and plan.last_mile is not None
        last_mile = plan.last_mile
        booking_id = state.grab.booking_id
        payload = {
            "ride_booking_id": booking_id,
            "new_pickup_time": last_mile.pickup_time.isoformat(),
            "pickup_location": last_mile.origin,
            "passenger_name": state.passenger.name,
            "service_tier": last_mile.service_tier,
            "night_fare": False,
        }
        try:
            resp = await client.post("/api/mock/grab/reschedule", json=payload)
            resp.raise_for_status()
            data = resp.json()
            start = datetime.fromisoformat(data["driver_dispatch_window_start"])
            end = datetime.fromisoformat(data["driver_dispatch_window_end"])
            state.grab.pickup_window_start = start
            state.grab.pickup_window_end = end
            state.grab.pickup_location = last_mile.origin
            trip_grab = mock_store.TRIPS[state.trip_id]["grab"]
            trip_grab["pickup_time"] = start
            trip_grab["pickup_location"] = last_mile.origin

            await event_bus.publish(
                state.trip_id, self.name, "EXECUTE",
                f"Rebooking the last-mile Grab from {last_mile.origin} to "
                f"{last_mile.destination} at {_fmt(last_mile.pickup_time)} "
                f"(ride {booking_id}, {last_mile.service_tier} tier).",
                {"provider": "GRAB",
                 "last_mile": True,
                 "origin": last_mile.origin,
                 "destination": last_mile.destination,
                 "new_pickup": last_mile.pickup_time.isoformat(),
                 "service_tier": last_mile.service_tier},
            )
            state.log_action(
                self.name, "REBOOK_LAST_MILE_GRAB",
                reasoning=(
                    f"Last-mile Grab {booking_id} rebooked from "
                    f"{last_mile.origin} to {last_mile.destination} at "
                    f"{_fmt(last_mile.pickup_time)}."
                ),
                data={"booking_id": booking_id, "raw": data},
            )
            return {"provider": "GRAB", "outcome": "OK", "last_mile": True}
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            await event_bus.publish(
                state.trip_id, self.name, "ALERT",
                f"Last-mile Grab booking failed for {booking_id}: {exc}. "
                "Alerting passenger.",
                {"provider": "GRAB", "last_mile": True, "error": str(exc)},
            )
            state.log_action(
                self.name, "REBOOK_LAST_MILE_GRAB_FAILED",
                reasoning=f"Last-mile Grab API error: {exc}",
                data={"booking_id": booking_id},
            )
            return {"provider": "GRAB", "outcome": "FAILED", "last_mile": True}

    async def _exec_ktm(
        self,
        client: httpx.AsyncClient,
        state: PassengerTripState,
        plan: TransitPlan,
        force_ktm_soldout: bool,
    ) -> dict[str, object]:
        """Rebook the KTM ticket, falling back to coach/bus if unavailable."""

        assert state.ktm is not None
        ticket_id = state.ktm.ticket_id
        payload = {
            "ticket_id": ticket_id,
            "origin": state.ktm.origin,
            "destination": state.ktm.destination,
            "passenger_name": state.passenger.name,
            "passenger_count": 1,
            "earliest_departure": plan.ktm_earliest_departure.isoformat(),
            "ticket_class": state.ktm.ticket_class,
            "concession": plan.ktm_concession,
        }
        try:
            if force_ktm_soldout:
                # Simulated inventory failure to exercise the fallback path.
                raise httpx.HTTPStatusError(
                    "Requested class fully booked",
                    request=httpx.Request("POST", "/api/mock/ktm/reschedule"),
                    response=httpx.Response(409),
                )

            resp = await client.post("/api/mock/ktm/reschedule", json=payload)
            resp.raise_for_status()
            data = resp.json()
            if data.get("status") not in {"REBOOKED", "CONFIRMED"}:
                raise ValueError(f"Unexpected KTM status: {data.get('status')}")

            new_departure = datetime.fromisoformat(data["new_departure_time"])
            train_no = data.get("train_number", state.ktm.train_number)
            state.ktm.departure_time = new_departure
            state.ktm.train_number = train_no
            mock_store.TRIPS[state.trip_id]["ktm"]["departure_time"] = new_departure

            concession_note = (
                " (student concession fare applied)"
                if data.get("concession_applied")
                else ""
            )
            await event_bus.publish(
                state.trip_id, self.name, "EXECUTE",
                f"Rebooking KTM to train {train_no} at {_fmt(new_departure)}"
                f"{concession_note}.",
                {"provider": "KTM", "train_number": train_no,
                 "new_departure": new_departure.isoformat(),
                 "concession_applied": bool(data.get("concession_applied"))},
            )
            state.log_action(
                self.name, "REBOOK_KTM",
                reasoning=f"Rail rebooked to {train_no} at {_fmt(new_departure)}.",
                data={"ticket_id": ticket_id, "raw": data},
            )
            return {"provider": "KTM", "outcome": "OK"}
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            return await self._ktm_fallback(state, plan, ticket_id, exc)

    async def _ktm_fallback(
        self,
        state: PassengerTripState,
        plan: TransitPlan,
        ticket_id: str,
        exc: Exception,
    ) -> dict[str, object]:
        """Fallback to an intercity coach/bus and alert the passenger."""

        coach_departure = plan.ktm_earliest_departure + timedelta(minutes=30)
        concession_note = (
            " Student concession fare carried over to the bus network."
            if plan.concession_applied
            else ""
        )
        await event_bus.publish(
            state.trip_id, self.name, "ALERT",
            f"KTM ticket {ticket_id} unavailable ({exc}). Falling back to "
            f"intercity coach at {_fmt(coach_departure)}; notifying "
            f"{state.passenger.contact}.{concession_note}",
            {"provider": "KTM", "fallback": "COACH_BUS",
             "coach_departure": coach_departure.isoformat(),
             "concession_applied": plan.concession_applied},
        )
        state.log_action(
            self.name, "FALLBACK_COACH",
            reasoning=(
                f"Rail unavailable ({exc}); rebooked intercity coach at "
                f"{_fmt(coach_departure)} and alerted passenger."
            ),
            data={"ticket_id": ticket_id, "coach_departure": coach_departure.isoformat()},
        )
        return {"provider": "KTM", "outcome": "FALLBACK"}


    async def _book_transit_hotel(
        self,
        client: httpx.AsyncClient,
        state: PassengerTripState,
        plan: TransitPlan,
    ) -> dict[str, object]:
        """Book an airport transit hotel for a deep-night arrival."""

        payload = {
            "passenger_name": state.passenger.name,
            "contact": state.passenger.contact,
            "airport": state.flight.destination or "KLIA",
            "check_in": state.flight.estimated_arrival.isoformat(),
            "reason": plan.rail_closure_reason,
        }
        try:
            resp = await client.post("/api/mock/hotel/transit-stay", json=payload)
            resp.raise_for_status()
            data = resp.json()
            check_in = datetime.fromisoformat(data["check_in"])
            await event_bus.publish(
                state.trip_id, self.name, "EXECUTE",
                f"Airport transit hotel confirmed: {data.get('hotel_name')} "
                f"(room {data.get('room')}) from {_fmt(check_in)}; onward "
                f"Grab moved to {_fmt(plan.grab_pickup_start)} tomorrow.",
                {"provider": "HOTEL", "raw": data,
                 "morning_transfer": plan.grab_pickup_start.isoformat()},
            )
            state.log_action(
                self.name, "BOOK_TRANSIT_HOTEL",
                reasoning=(
                    f"Deep-night arrival; overnight at {data.get('hotel_name')} "
                    f"and onward Grab at {_fmt(plan.grab_pickup_start)}."
                ),
                data={"raw": data},
            )
            return {"provider": "HOTEL", "outcome": "OK"}
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            await event_bus.publish(
                state.trip_id, self.name, "ALERT",
                f"Transit hotel booking failed: {exc}. Alerting passenger "
                f"{state.passenger.contact}.",
                {"provider": "HOTEL", "error": str(exc)},
            )
            state.log_action(
                self.name, "BOOK_TRANSIT_HOTEL_FAILED",
                reasoning=f"Transit hotel API error: {exc}",
                data={},
            )
            return {"provider": "HOTEL", "outcome": "FAILED"}


# ---------------------------------------------------------------------------
# Agent D: Flight rebooking (real, live Atlas API - not a mock)
# ---------------------------------------------------------------------------


def _parse_atlas_ts(value: str, tzinfo: timezone) -> datetime:
    """Parse Atlas's ``YYYYMMDDHHmm`` segment timestamp into an aware datetime."""

    return datetime.strptime(value, "%Y%m%d%H%M").replace(tzinfo=tzinfo)


def _fmt_conn_tz(dt: datetime, tzinfo: timezone) -> str:
    """Short HH:MM label in the connecting flight's own local timezone.

    FlightRebookingAgent now supports more than one live-Atlas Sandbox
    route (Japan-domestic NRT/KIX at UTC+9, Singapore/Malaysia SIN/SZB at
    UTC+8), so the label is derived from the connection's own tzinfo
    (``_JST``/``_MYT`` - both constructed with ``name=`` so ``%Z`` renders
    the right abbreviation) rather than hardcoded to one region.
    Deliberately separate from the module's ``_fmt_local`` (hardcoded to
    Malaysia Time for the KLIA ground-transit corridor rules) so this
    agent's traces are never mislabeled with the wrong timezone.
    """

    return dt.astimezone(tzinfo).strftime("%H:%M %Z")


class FlightRebookingAgent:
    """Autonomously rebooks a missed onward flight connection.

    Every other agent in this module reasons over the in-memory sandbox
    (:mod:`app.services.mock_store`). This one is different: when a trip
    carries a :class:`ConnectingFlightState` and the disrupted arrival
    leaves less than ``settings.MIN_CONNECTION_MINUTES`` before it departs,
    this agent drives the real, authorized ``atlas-flight`` CLI end-to-end
    - search, verify, order, pay - against Atlas's Sandbox environment
    (:mod:`app.services.atlas_cli`), and books an actual replacement flight.

    ``settings.ATLAS_AUTONOMOUS_BOOKING_ENVIRONMENT`` is hard-pinned to
    ``"sandbox"``: this agent runs unattended, so it must never be able to
    place a real, paid order.
    """

    name = "FlightRebookingAgent"

    async def maybe_rebook(
        self, state: PassengerTripState
    ) -> FlightRebookingResult | None:
        """Evaluate the connection and rebook through Atlas if it's missed.

        Returns ``None`` when the trip has no connecting flight to protect
        (the common case - most trips are ground-only). Otherwise always
        returns a :class:`FlightRebookingResult`, storing it on ``state``.
        """

        connecting = state.connecting_flight
        if connecting is None:
            return None

        arrival = state.flight.estimated_arrival
        # Derived from the CONNECTING flight's own tzinfo (set correctly
        # per-route in mock_store: _JST for NRT/KIX, _MYT for SIN/SZB) -
        # deliberately NOT from state.flight.estimated_arrival, which for a
        # DB-tracked trip (e.g. ATLASKL1) always comes back re-tagged UTC by
        # TZDateTime (app/database.py: correct instant, but the tzinfo
        # LABEL is always UTC, never the true local offset - see its
        # docstring). Using that would mis-tag Atlas's raw HHMM offer times
        # as UTC instead of local, shifting every parsed offer by the local
        # UTC offset and corrupting the earliest-bookable-offer comparison.
        # connecting_flight is pure mock_store data and never touches the
        # DB, so its tzinfo is always the correct, original one.
        conn_tz = connecting.scheduled_departure.tzinfo or timezone.utc
        cutoff = connecting.scheduled_departure - timedelta(
            minutes=settings.MIN_CONNECTION_MINUTES
        )

        if arrival <= cutoff:
            result = FlightRebookingResult(
                triggered=False,
                outcome="NOT_TRIGGERED",
                reasoning=(
                    f"New arrival {_fmt_conn_tz(arrival, conn_tz)} still leaves "
                    f">= {settings.MIN_CONNECTION_MINUTES}m before connecting "
                    f"flight {connecting.flight_number} at "
                    f"{_fmt_conn_tz(connecting.scheduled_departure, conn_tz)}; "
                    "connection safe."
                ),
            )
            state.flight_rebooking = result
            return result

        await event_bus.publish(
            state.trip_id, self.name, "MONITOR",
            f"Connection at risk: new arrival {_fmt_conn_tz(arrival, conn_tz)} "
            f"leaves less than {settings.MIN_CONNECTION_MINUTES}m before "
            f"connecting flight {connecting.flight_number} ({connecting.origin} "
            f"-> {connecting.destination}) departing "
            f"{_fmt_conn_tz(connecting.scheduled_departure, conn_tz)}. "
            "Connection will be missed - searching Atlas for a replacement.",
            {"provider": "ATLAS",
             "connecting_flight": connecting.flight_number,
             "scheduled_departure": connecting.scheduled_departure.isoformat(),
             "new_arrival": arrival.isoformat()},
        )
        state.log_action(
            self.name, "MISSED_CONNECTION_DETECTED",
            reasoning=(
                f"Arrival {_fmt_conn_tz(arrival, conn_tz)} is after the "
                f"{settings.MIN_CONNECTION_MINUTES}m cutoff for "
                f"{connecting.flight_number} at "
                f"{_fmt_conn_tz(connecting.scheduled_departure, conn_tz)}."
            ),
            data={"scheduled_departure": connecting.scheduled_departure.isoformat()},
        )

        if not settings.ATLAS_LIVE_BOOKING_ENABLED:
            return await self._unavailable(
                state, connecting,
                "Live Atlas rebooking is disabled "
                "(NEXTLEG_ATLAS_LIVE_BOOKING_ENABLED=false).",
            )

        try:
            return await self._rebook_via_atlas(state, connecting, arrival, conn_tz)
        except atlas_cli.AtlasCliUnavailable as exc:
            return await self._unavailable(
                state, connecting, f"Atlas CLI unavailable: {exc}"
            )
        except (atlas_cli.AtlasCliError, KeyError, ValueError, IndexError) as exc:
            await event_bus.publish(
                state.trip_id, self.name, "ALERT",
                f"Live Atlas rebooking failed for connecting flight "
                f"{connecting.flight_number}: {exc}. Alerting passenger to "
                "self-manage the onward connection.",
                {"provider": "ATLAS", "error": str(exc)},
            )
            result = FlightRebookingResult(
                triggered=True, outcome="FAILED", reasoning=str(exc)
            )
            state.log_action(
                self.name, "REBOOK_FLIGHT_FAILED",
                reasoning=str(exc), data={},
            )
            state.flight_rebooking = result
            return result

    async def _unavailable(
        self,
        state: PassengerTripState,
        connecting: ConnectingFlightState,
        reason: str,
    ) -> FlightRebookingResult:
        """Degrade cleanly when live Atlas access is unavailable right now."""

        await event_bus.publish(
            state.trip_id, self.name, "ALERT",
            f"Cannot autonomously rebook connecting flight "
            f"{connecting.flight_number}: {reason} Alerting passenger to "
            "self-manage the onward connection.",
            {"provider": "ATLAS", "reason": reason},
        )
        result = FlightRebookingResult(
            triggered=True, outcome="UNAVAILABLE", reasoning=reason
        )
        state.log_action(
            self.name, "REBOOK_FLIGHT_UNAVAILABLE", reasoning=reason, data={},
        )
        state.flight_rebooking = result
        return result

    async def _rebook_via_atlas(
        self,
        state: PassengerTripState,
        connecting: ConnectingFlightState,
        arrival: datetime,
        conn_tz: timezone,
    ) -> FlightRebookingResult:
        """The live sequence: sandbox pin -> search -> verify -> order -> pay."""

        await atlas_cli.use_sandbox()
        auth = await atlas_cli.auth_status()
        if not auth.get("data", {}).get("ticketing_available"):
            raise atlas_cli.AtlasCliError(
                auth.get("code", "TICKETING_UNAVAILABLE"),
                "Atlas ticketing is not available on this account right now.",
                auth,
            )

        depart_date = arrival.astimezone(conn_tz).date().isoformat()
        search_resp = await atlas_cli.search(
            origin=connecting.origin,
            destination=connecting.destination,
            depart=depart_date,
            adults=1,
        )
        offers = search_resp.get("data", {}).get("offers", [])
        earliest_ok = arrival + timedelta(minutes=settings.MIN_CONNECTION_MINUTES)

        def _departure(offer: dict) -> datetime:
            return _parse_atlas_ts(offer["segments"][0]["departure_time"], conn_tz)

        candidates = sorted(
            (
                o for o in offers
                if o.get("bookable") and _departure(o) >= earliest_ok
            ),
            key=_departure,
        )
        if not candidates:
            raise ValueError(
                f"No bookable {connecting.origin}->{connecting.destination} "
                f"offers on {depart_date} depart after "
                f"{_fmt_conn_tz(earliest_ok, conn_tz)}."
            )
        chosen = candidates[0]
        seg_out = chosen["segments"][0]
        seg_in = chosen["segments"][-1]
        new_departure = _parse_atlas_ts(seg_out["departure_time"], conn_tz)
        new_arrival = _parse_atlas_ts(seg_in["arrival_time"], conn_tz)

        await event_bus.publish(
            state.trip_id, self.name, "CALCULATE",
            f"Live Atlas search found {len(offers)} {connecting.origin}->"
            f"{connecting.destination} offer(s) on {depart_date}; earliest "
            f"bookable replacement is {seg_out['flight_number']} departing "
            f"{_fmt_conn_tz(new_departure, conn_tz)} ({chosen['currency']} "
            f"{chosen['total_price']:.2f}).",
            {"provider": "ATLAS", "offer_id": chosen["offer_id"],
             "flight_number": seg_out["flight_number"],
             "departure": new_departure.isoformat(),
             "price": chosen["total_price"], "currency": chosen["currency"]},
        )

        verify_resp = await atlas_cli.verify_offer(chosen["offer_id"])
        vdata = verify_resp["data"]
        booking_id = vdata["booking_id"]
        if vdata.get("price_change") == "increased":
            await atlas_cli.confirm_price(booking_id)
            await event_bus.publish(
                state.trip_id, self.name, "CALCULATE",
                f"Verified price increased to {vdata['currency']} "
                f"{vdata['current_price']:.2f}; autonomously confirmed to "
                "secure the passenger's only remaining connection.",
                {"provider": "ATLAS", "current_price": vdata["current_price"]},
            )

        traveler = vdata["travelers"][0]
        passengers_payload = atlas_cli.sandbox_test_passenger(
            traveler_id=traveler["traveler_id"],
            passenger_type=traveler["passenger_type"],
            display_name=connecting.passenger_display_name,
        )
        # order create's normal, expected outcome in this flow is the
        # "action_required"/PAYMENT_CONFIRMATION_REQUIRED envelope, which
        # atlas_cli._run() raises as an AtlasCliError like any other
        # non-"success" status - unpack that one expected code here and
        # let every other code (e.g. DUPLICATE_BOOKING_SUSPECTED,
        # PASSENGER_INFO_REQUIRED) propagate as a genuine failure.
        try:
            order_resp = await atlas_cli.create_order(booking_id, passengers_payload)
            odata = order_resp["data"]  # pragma: no cover - "success" without confirmation is unexpected
        except atlas_cli.AtlasCliError as exc:
            if exc.code != "PAYMENT_CONFIRMATION_REQUIRED":
                raise
            odata = exc.envelope.get("data", {})
        if not odata.get("payment_confirmation_id"):
            raise ValueError(
                f"order create returned no payment_confirmation_id: {odata}"
            )

        pay_resp = await atlas_cli.pay_order(odata["payment_confirmation_id"])
        pdata = pay_resp["data"]

        result = FlightRebookingResult(
            triggered=True,
            outcome="BOOKED",
            reasoning=(
                f"Missed connection {connecting.flight_number}; live Atlas "
                f"Sandbox booking {odata['order_no']} confirmed onto "
                f"{seg_out['flight_number']} departing "
                f"{_fmt_conn_tz(new_departure, conn_tz)}, arriving "
                f"{_fmt_conn_tz(new_arrival, conn_tz)}."
            ),
            new_flight_number=seg_out["flight_number"],
            new_departure=new_departure,
            new_arrival=new_arrival,
            price=chosen["total_price"],
            currency=chosen["currency"],
            atlas_order_no=odata["order_no"],
            atlas_airline_pnr=(pdata.get("airline_pnrs") or [None])[0],
            atlas_ticket_number=(pdata.get("ticket_numbers") or [None])[0],
        )
        await event_bus.publish(
            state.trip_id, self.name, "EXECUTE",
            f"Live Atlas booking CONFIRMED: order {odata['order_no']}, ticket "
            f"{result.atlas_ticket_number}, onto {seg_out['flight_number']} "
            f"({connecting.origin} -> {connecting.destination}) departing "
            f"{_fmt_conn_tz(new_departure, conn_tz)}. This is a real Atlas "
            "Sandbox order, not a simulated one.",
            {"provider": "ATLAS", "order_no": odata["order_no"],
             "airline_pnr": result.atlas_airline_pnr,
             "ticket_number": result.atlas_ticket_number,
             "flight_number": seg_out["flight_number"],
             "departure": new_departure.isoformat(),
             "arrival": new_arrival.isoformat()},
        )
        state.log_action(
            self.name, "REBOOK_FLIGHT_VIA_ATLAS",
            reasoning=result.reasoning,
            data={"order_no": odata["order_no"], "raw_order": odata,
                  "raw_payment": pdata},
        )
        state.flight_rebooking = result
        return result


# ---------------------------------------------------------------------------
# Event loop
# ---------------------------------------------------------------------------


def _derive_final_status(results: list[dict[str, object]]) -> str:
    """Reduce per-leg outcomes into the trip's final status.

    ``BYPASSED`` legs are intentional profile-driven skips (business rail
    bypass) and ``RAIL_CLOSED`` legs are intentional night-cutoff
    cancellations, so both count as handled rather than degraded.
    """

    if not results:
        return "NO_ACTION"
    outcomes = [r["outcome"] for r in results]
    handled = [o for o in outcomes if o in {"OK", "FALLBACK", "BYPASSED", "RAIL_CLOSED"}]
    degraded = any(o not in {"OK", "BYPASSED", "RAIL_CLOSED"} for o in outcomes)
    if not handled:
        return "FAILED"
    return "HEALED" if not degraded else "PARTIAL"


async def _load_user_for_trip(trip_id: str) -> User | None:
    """Resolve the traveler's :class:`User` record from SQLite for ``trip_id``.

    The PNR links the Atlas sandbox trip to a :class:`FlightBooking`; the
    booking's owner supplies the ``traveler_type`` that drives profile-aware
    planning. Returns ``None`` when no DB record matches (e.g. legacy sandbox
    trips without a relational booking).
    """

    try:
        async with async_session_factory() as session:
            result = await session.execute(
                select(User)
                .join(FlightBooking, FlightBooking.user_id == User.id)
                .where(FlightBooking.pnr == trip_id)
                .limit(1)
            )
            return result.scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001 - planning must never crash on profile lookup
        logger.warning("Could not load user for trip %s: %s", trip_id, exc)
        return None


async def _load_hotel_for_trip(trip_id: str) -> HotelBooking | None:
    """Resolve the traveler's :class:`HotelBooking` for ``trip_id``.

    The PNR links to the owner's flight booking; the same owner's hotel
    supplies the penalty model (check-in time + hourly rate) that the mode
    optimizer uses to compare transport options. Returns ``None`` when no
    hotel record matches (legacy sandbox trips keep the legacy behavior).
    """

    try:
        async with async_session_factory() as session:
            result = await session.execute(
                select(HotelBooking)
                .join(FlightBooking, FlightBooking.user_id == HotelBooking.user_id)
                .where(FlightBooking.pnr == trip_id)
                .limit(1)
            )
            return result.scalar_one_or_none()
    except Exception as exc:  # noqa: BLE001 - planning must never crash on hotel lookup
        logger.warning("Could not load hotel for trip %s: %s", trip_id, exc)
        return None


async def _persist_rebooked_flight(
    trip_id: str,
    rebooking: FlightRebookingResult,
    connecting: ConnectingFlightState,
) -> None:
    """Permanently graduate the tracked flight to the one Atlas rebooked.

    Called once per confirmed rebooking (``rebooking.outcome == "BOOKED"``).
    Unlike the temporary swap in :func:`run_trip_agent_loop` (scoped to one
    ground-transit calculation, then restored), this permanently updates
    both the in-memory sandbox and the SQLite ``FlightBooking`` row so every
    future fetch - the dashboard's Live Itinerary panel, a later disruption
    on this same trip - sees the REBOOKED flight as the current one. The
    now-consumed ``connecting_flight`` is cleared so a later disruption on
    this trip never tries to rebook it again (there is nothing left to
    miss - it's already the current flight).
    """

    trip = mock_store.TRIPS.get(trip_id)
    if trip is not None:
        flight = trip["flight"]
        flight["flight_number"] = rebooking.new_flight_number or flight["flight_number"]
        flight["origin"] = connecting.origin
        flight["destination"] = connecting.destination
        flight["status"] = FlightStatus.ON_TIME.value
        if rebooking.new_departure is not None:
            flight["scheduled_departure"] = rebooking.new_departure
            flight["estimated_departure"] = rebooking.new_departure
        if rebooking.new_arrival is not None:
            flight["scheduled_arrival"] = rebooking.new_arrival
            flight["estimated_arrival"] = rebooking.new_arrival
        trip["connecting_flight"] = None

    try:
        async with async_session_factory() as session:
            result = await session.execute(
                select(FlightBooking).where(FlightBooking.pnr == trip_id)
            )
            booking = result.scalar_one_or_none()
            if booking is not None:
                booking.flight_number = (
                    rebooking.new_flight_number or booking.flight_number
                )
                booking.origin = connecting.origin
                booking.destination = connecting.destination
                if rebooking.new_arrival is not None:
                    booking.scheduled_arrival = rebooking.new_arrival
                booking.current_status = "ON_TIME"
                await session.commit()
    except Exception as exc:  # noqa: BLE001 - persistence must never crash the agent loop
        logger.warning(
            "Could not persist rebooked flight for trip %s: %s", trip_id, exc
        )


async def run_trip_agent_loop(
    trip_id: str,
    *,
    force_ktm_soldout: bool = False,
    publish_done: bool = True,
    traveler_type: str | None = None,
) -> PassengerTripState:
    """Run the full monitor -> calculate -> execute loop for one trip.

    The flight state is read from the Atlas sandbox as-is; inject a delay first
    (e.g. via the simulation endpoint) to trigger a repair. Publishes a terminal
    ``DONE`` event so streaming clients know the trace is complete.

    Args:
        trip_id: PNR / correlation id of the trip to repair.
        force_ktm_soldout: Exercise the coach fallback path.
        publish_done: When ``False`` the terminal ``DONE`` event is suppressed
            so callers that chain further agents (e.g. the hospitality handoff)
            keep the stream open until they emit their own ``DONE``.
    """

    await event_bus.publish(
        trip_id, "AgentEngine", "INFO",
        f"Autonomous trip agent loop started for {trip_id}.",
    )

    state = await build_trip_state(trip_id)

    # Resolve the traveler profile from SQLite so downstream agents can apply
    # type-specific rules (student concessions, business premium tiers).
    user = await _load_user_for_trip(trip_id)
    # The hotel booking supplies the penalty model the mode optimizer uses to
    # compare the Grab and KTM options (fare + expected late penalty).
    hotel = await _load_hotel_for_trip(trip_id)

    monitor = DisruptionMonitorAgent()
    calculator = TransitCalculatorAgent()
    executor = ExecutionOrchestratorAgent()
    flight_rebooker = FlightRebookingAgent()

    breached = await monitor.detect(state)
    if not breached:
        state.final_status = "NO_ACTION"
        await event_bus.publish(
            trip_id, "AgentEngine", "INFO",
            f"Delay within threshold; no ground rebooking required for {trip_id}.",
        )
        if publish_done:
            await event_bus.publish(trip_id, "AgentEngine", PHASE_DONE,
                                    "Trip agent loop complete.",
                                    {"final_status": state.final_status})
        return state

    # Flight-to-flight recovery runs first (a missed onward flight is the
    # most time-critical repair) via the real, live Atlas API. It is a no-op
    # (returns None) for the common case of a trip with no connecting flight.
    rebooking = await flight_rebooker.maybe_rebook(state)
    connecting = state.connecting_flight
    rebooking_confirmed = (
        rebooking is not None
        and rebooking.outcome == "BOOKED"
        and connecting is not None
        and rebooking.new_arrival is not None
    )

    # When the connection was actually missed and live-rebooked, ground
    # transit must be planned off the REBOOKED flight's arrival airport and
    # time (e.g. OD817 landing SZB at 21:00), not the original inbound
    # leg's (e.g. SQ322 landing SIN at 11:30) - otherwise Grab/KTM would be
    # sequenced from the wrong airport at the wrong time. TransitCalculator
    # Agent/ExecutionOrchestratorAgent only ever read state.flight, so a
    # temporary swap (restored right after planning, before any other agent
    # or the passenger notification runs) is all that's needed - no changes
    # to either agent's own logic.
    original_flight = state.flight
    if rebooking_confirmed:
        state.flight = original_flight.model_copy(
            update={
                "flight_number": rebooking.new_flight_number
                or original_flight.flight_number,
                "destination": connecting.destination,
                "scheduled_arrival": rebooking.new_arrival,
                "estimated_arrival": rebooking.new_arrival,
                "delay_minutes": 0,
                "status": FlightStatus.ON_TIME,
            }
        )

    plan = await calculator.calculate(
        state, user=user, traveler_type=traveler_type, hotel=hotel
    )
    state.flight = original_flight  # restore for notification/display/logging

    results = await executor.execute(
        state, plan, force_ktm_soldout=force_ktm_soldout
    )

    if rebooking_confirmed:
        # Permanently graduate the tracked flight to the rebooked one (mock
        # store + DB), so the Live Itinerary panel and any LATER disruption
        # on this same trip see the rebooked flight as current, and never
        # try to rebook the now-consumed connecting flight again.
        await _persist_rebooked_flight(trip_id, rebooking, connecting)

    ground_status = _derive_final_status(results)
    # Fold the flight-rebooking outcome into the trip's overall status: a
    # missed connection that was live-rebooked still counts as HEALED even
    # when there were no ground legs to repair (results == []); a missed
    # connection Atlas could not cover downgrades an otherwise-healed trip.
    if rebooking is not None and rebooking.triggered:
        if rebooking.outcome == "BOOKED":
            state.final_status = (
                "HEALED" if ground_status in {"HEALED", "NO_ACTION"} else ground_status
            )
        else:
            state.final_status = "PARTIAL" if ground_status == "HEALED" else ground_status
            if ground_status == "NO_ACTION":
                state.final_status = "PARTIAL"
    else:
        state.final_status = ground_status

    state.log_action(
        "AgentEngine", "FINALIZE",
        reasoning=f"Repair complete with status {state.final_status}.",
        data={"results": results,
              "flight_rebooking": rebooking.outcome if rebooking else None},
    )

    # Live-Qwen final passenger summary (falls back to a deterministic one
    # if DashScope is not configured or the call fails).
    state.passenger_notification = await _compose_passenger_notification(
        state, results, rebooking
    )

    if publish_done:
        await event_bus.publish(
            trip_id, "AgentEngine", PHASE_DONE,
            f"Trip agent loop complete: {state.final_status}.",
            {"final_status": state.final_status, "results": results},
        )
    return state


async def _compose_passenger_notification(
    state: PassengerTripState,
    ground_results: list[dict[str, object]],
    rebooking: FlightRebookingResult | None,
) -> str:
    """Final passenger-facing summary: live Qwen call, deterministic fallback."""

    context = {
        "passenger_name": state.passenger.name,
        "flight_number": state.flight.flight_number,
        "delay_minutes": state.flight.delay_minutes,
        "new_arrival": state.flight.estimated_arrival.isoformat(),
        "ground_results": ground_results,
        "flight_rebooking": (
            rebooking.model_dump(mode="json") if rebooking is not None else None
        ),
        "final_status": state.final_status,
    }
    ai_text = await ai_reasoning.generate_passenger_notification(context)
    if ai_text:
        await event_bus.publish(
            state.trip_id, "AgentEngine", "INFO",
            "Passenger summary drafted live by Qwen (Alibaba Cloud DashScope).",
            {"type": "AI_DRAFTED", "provider": "dashscope-qwen"},
        )
        return ai_text

    # Deterministic fallback template.
    parts = [
        f"Hi {state.passenger.name}, flight {state.flight.flight_number} is "
        f"running {state.flight.delay_minutes} minutes late "
        f"(new arrival {_fmt(state.flight.estimated_arrival)})."
    ]
    if rebooking is not None and rebooking.triggered:
        if rebooking.outcome == "BOOKED":
            parts.append(
                f"This broke your connection, so we already rebooked you onto "
                f"{rebooking.new_flight_number} departing "
                f"{_fmt(rebooking.new_departure)} (Atlas order "
                f"{rebooking.atlas_order_no})."
            )
        else:
            parts.append(
                "This broke your onward connection and we could not "
                "automatically rebook it - please contact support."
            )
    ok_legs = [r for r in ground_results if r.get("outcome") in {"OK", "FALLBACK"}]
    if ok_legs:
        providers = ", ".join(sorted({str(r["provider"]) for r in ok_legs}))
        parts.append(f"Your ground transit ({providers}) has been rescheduled.")
    return " ".join(parts)
