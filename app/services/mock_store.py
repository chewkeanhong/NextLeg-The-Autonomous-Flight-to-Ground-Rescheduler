"""In-memory seed data for the sandbox.

Each entry represents a *trip*: an Atlas flight leg plus the downstream ground
bookings (a Grab ride and a KTM rail ticket) that depend on the flight's arrival
time. The orchestrator repairs these ground legs when the flight is disrupted.

This module is the single source of truth for mock state and is safe to mutate
at runtime (e.g. when simulating a delay). It intentionally uses plain dicts so
it reads like the fixture data it is.
"""

from __future__ import annotations

import copy
from datetime import datetime, timedelta, timezone
from typing import Any

# Fixed timezones used by the fixtures (JST for the flight/Grab, MYT for KTM;
# MYT's UTC+8 offset also covers Singapore/SGT for the SIN/SZB fixture).
# Named so agent_engine's %Z-based trace formatting renders "JST"/"MYT"
# instead of a generic "UTC+09:00"/"UTC+08:00" fallback.
_JST = timezone(timedelta(hours=9), name="JST")
_MYT = timezone(timedelta(hours=8), name="MYT")


def _seed_trips() -> dict[str, dict[str, Any]]:
    """Build the initial trip fixtures.

    Returns a fresh copy each time it is called so tests can reset state.
    """

    return {
        # Primary happy-path fixture: a flight that we will delay in demos.
        "ATLAS7X": {
            # Passenger profile + preferences consumed by the agent engine.
            "passenger": {
                "passenger_id": "PAX-1001",
                "name": "A. Traveler",
                "contact": "a.traveler@example.com",
                "student": True,
                "luggage_count": 2,
            },
            "flight": {
                "pnr": "ATLAS7X",
                "flight_number": "MM304",
                "origin": "NRT",
                "destination": "KIX",
                "status": "ON_TIME",
                "scheduled_departure": datetime(2026, 9, 4, 8, 30, tzinfo=_JST),
                "estimated_departure": datetime(2026, 9, 4, 8, 30, tzinfo=_JST),
                "scheduled_arrival": datetime(2026, 9, 4, 10, 5, tzinfo=_JST),
                "estimated_arrival": datetime(2026, 9, 4, 10, 5, tzinfo=_JST),
            },
            # Downstream Grab ride timed to the *original* arrival.
            "grab": {
                "ride_booking_id": "GRAB-88213",
                "pickup_time": datetime(2026, 9, 4, 10, 35, tzinfo=_JST),
                "pickup_location": "KIX Terminal 1 Arrivals",
                "passenger_name": "A. Traveler",
            },
            # Downstream KTM rail ticket timed to the original arrival.
            "ktm": {
                "ticket_id": "KTM-55127",
                "train_number": "ETS9202",
                "ticket_class": "PLATINUM",
                "origin": "KL Sentral",
                "destination": "Gemas",
                "departure_time": datetime(2026, 9, 4, 12, 0, tzinfo=_MYT),
                "passenger_name": "A. Traveler",
                "passenger_count": 1,
            },
        },
        # Secondary fixture with only a Grab leg (no rail), to exercise the
        # partial / single-provider path.
        "ATLAS9Z": {
            "passenger": {
                "passenger_id": "PAX-2044",
                "name": "B. Traveler",
                "contact": "b.traveler@example.com",
                "student": False,
                "luggage_count": 1,
            },
            "flight": {
                "pnr": "ATLAS9Z",
                "flight_number": "9C6217",
                "origin": "PVG",
                "destination": "NRT",
                "status": "ON_TIME",
                "scheduled_departure": datetime(2026, 9, 4, 14, 55, tzinfo=_JST),
                "estimated_departure": datetime(2026, 9, 4, 14, 55, tzinfo=_JST),
                "scheduled_arrival": datetime(2026, 9, 4, 19, 0, tzinfo=_JST),
                "estimated_arrival": datetime(2026, 9, 4, 19, 0, tzinfo=_JST),
            },
            "grab": {
                "ride_booking_id": "GRAB-42088",
                "pickup_time": datetime(2026, 9, 4, 19, 30, tzinfo=_JST),
                "pickup_location": "NRT Terminal 2 Arrivals",
                "passenger_name": "B. Traveler",
            },
            "ktm": None,
        },
        # ------------------------------------------------------------------
        # Malaysia fixtures: these PNRs mirror the relational DB seed
        # (seed_db.py) so the background environment simulator can disrupt a
        # DB FlightBooking and hand it straight to the agent loop.
        #
        # Full end-to-end storyline, ONE passenger, ONE PNR, two chronological
        # stages (see environment_simulation.py):
        #
        #   Stage 1 (~5s after connect): SQ322 (LHR->SIN) delayed just enough
        #   to miss the already-booked onward TR474 (SIN->SZB).
        #   FlightRebookingAgent autonomously rebooks it through the REAL,
        #   live Atlas Sandbox API (search -> verify -> order -> pay) onto
        #   OD817 - a genuine Sandbox order, not simulated. The rebooking is
        #   then PERSISTED (see agent_engine._persist_rebooked_flight): this
        #   fixture's "flight" and the DB FlightBooking row both permanently
        #   become OD817 from then on, and "connecting_flight" is cleared -
        #   the Live Itinerary panel now shows the OD817 plan.
        #
        #   Stage 2 (~30s after stage 1 completes): a second, independent
        #   (weather) delay lands on OD817 itself. No further flight
        #   rebooking (there is no connecting_flight left to miss) - just the
        #   ordinary ground-transit + hotel reschedule, exactly like every
        #   other Malaysia fixture, for whichever traveler profile is active.
        #
        # SIN->SZB (not SIN->KUL) because that's the route Atlas Sandbox
        # genuinely serves - confirmed via a live `atlas-flight search` call
        # (SIN->KUL returns INTERNAL_ERROR in Sandbox; SIN->SZB does not).
        # Every REAL Atlas API call this project makes is confined to that
        # one SIN->SZB search/verify/order/pay in stage 1.
        # ------------------------------------------------------------------
        "ATLASKL1": {
            "passenger": {
                "passenger_id": "PAX-3001",
                "name": "Aiman Hafiz",
                "contact": "aiman.hafiz@corpmail.my",
                "student": False,
                "luggage_count": 1,
            },
            # The inbound long-haul leg stage 1 disrupts. Permanently
            # replaced by OD817 once the rebooking is confirmed (see
            # agent_engine._persist_rebooked_flight).
            "flight": {
                "pnr": "ATLASKL1",
                "flight_number": "SQ322",
                "origin": "LHR",
                "destination": "SIN",
                "status": "ON_TIME",
                "scheduled_departure": datetime(2026, 9, 3, 16, 35, tzinfo=_MYT),
                "estimated_departure": datetime(2026, 9, 3, 16, 35, tzinfo=_MYT),
                "scheduled_arrival": datetime(2026, 9, 4, 9, 30, tzinfo=_MYT),
                "estimated_arrival": datetime(2026, 9, 4, 9, 30, tzinfo=_MYT),
            },
            # Ground transit as originally booked, assuming TR474 lands on
            # time (13:10) - TransitCalculatorAgent overwrites both once
            # stage 1's rebooking actually runs, so these are PRE-disruption
            # placeholder times only (also what the dashboard's initial,
            # undisrupted "Live Itinerary" view shows).
            "grab": {
                "ride_booking_id": "GRAB-KL101",
                "pickup_time": datetime(2026, 9, 4, 13, 50, tzinfo=_MYT),
                "pickup_location": "Subang Airport (SZB) Arrivals Hall",
                "passenger_name": "Aiman Hafiz",
            },
            # Onward rail option. Unlike KLIA, Subang Airport has no direct
            # airport rail link, so the KTM leg boards after a short
            # transfer to the nearest KTM Komuter station (Subang Jaya), not
            # "at the airport" itself: TransitCalculatorAgent has no
            # KLIA-style short-walk special case for "Subang Jaya", so it
            # correctly applies the standard (longer) transfer buffer for
            # this origin. After a disruption the transit mode optimizer
            # weighs this against the door-to-door Grab ride and books only
            # the winning leg (students always keep the KTM + last-mile Grab
            # chain).
            "ktm": {
                "ticket_id": "KTM-KL110",
                "train_number": "KTM1540",
                "ticket_class": "KOMUTER",
                "origin": "Subang Jaya",
                "destination": "KL Sentral",
                "departure_time": datetime(2026, 9, 4, 13, 50, tzinfo=_MYT),
                "passenger_name": "Aiman Hafiz",
                "passenger_count": 1,
            },
            # Already-booked onward domestic flight from Singapore. Verified
            # bookable against a live Sandbox search on 2026-09-04: TR474
            # 12:05->13:10 and OD817 19:55->21:00 (both SIN->SZB, SGT == the
            # _MYT offset used for every timestamp in this trip). SQ322's
            # 09:30 arrival leaves a 155-minute buffer before TR474's 12:05
            # departure (vs. the 60-minute MIN_CONNECTION_MINUTES cutoff);
            # stage 1's fixed 100-minute delay (see STAGE1_DELAY_MINUTES in
            # environment_simulation.py) comfortably exceeds the 95-minute
            # minimum needed to break it, so the connection is missed every
            # run, deterministically (not left to a random roll). Cleared
            # once the rebooking below
            # is confirmed - see agent_engine._persist_rebooked_flight.
            "connecting_flight": {
                "booking_ref": "CXN-KL1-01",
                "flight_number": "TR474",
                "origin": "SIN",
                "destination": "SZB",
                "scheduled_departure": datetime(2026, 9, 4, 12, 5, tzinfo=_MYT),
                "passenger_display_name": "Aiman Hafiz",
            },
        },
        "ATLASKL2": {
            "passenger": {
                "passenger_id": "PAX-3002",
                "name": "Priya Nair",
                "contact": "priya.nair@student.um.edu.my",
                "student": True,
                "luggage_count": 2,
            },
            "flight": {
                "pnr": "ATLASKL2",
                "flight_number": "OD321",
                "origin": "CGK",
                "destination": "KUL",
                "status": "ON_TIME",
                "scheduled_departure": datetime(2026, 9, 5, 16, 40, tzinfo=_MYT),
                "estimated_departure": datetime(2026, 9, 5, 16, 40, tzinfo=_MYT),
                "scheduled_arrival": datetime(2026, 9, 5, 18, 30, tzinfo=_MYT),
                "estimated_arrival": datetime(2026, 9, 5, 18, 30, tzinfo=_MYT),
            },
            "grab": {
                "ride_booking_id": "GRAB-KL202",
                "pickup_time": datetime(2026, 9, 5, 19, 15, tzinfo=_MYT),
                "pickup_location": "KLIA Terminal 2 Arrivals Hall",
                "passenger_name": "Priya Nair",
            },
            # Rail leg onward to Seremban, timed off the original arrival.
            "ktm": {
                "ticket_id": "KTM-70231",
                "train_number": "KTMB1245",
                "ticket_class": "KOMUTER",
                "origin": "KL Sentral",
                "destination": "Seremban",
                "departure_time": datetime(2026, 9, 5, 21, 15, tzinfo=_MYT),
                "passenger_name": "Priya Nair",
                "passenger_count": 1,
            },
        },
    }


# Live, mutable trip store for the running process.
TRIPS: dict[str, dict[str, Any]] = _seed_trips()


def reset_store() -> None:
    """Restore the trip store to its seeded state (useful for tests/demos)."""

    global TRIPS
    TRIPS = _seed_trips()


def reset_ground_legs(pnr: str) -> None:
    """Restore just the grab/ktm ground-leg records for ``pnr`` to their
    seeded baseline, leaving the flight (and its injected disruption)
    untouched.

    A traveler-profile change re-plans an already-disrupted trip
    (:func:`app.services.environment_simulation.replan_trip`) by re-running
    the full agent cascade against whatever ground-leg state the PREVIOUS
    plan left behind - but that state carries real mutations, not just
    times: e.g. a student plan repurposes the Grab booking as a last-mile
    connection, overwriting its ``pickup_location`` from the airport to the
    rail station. A later re-plan for a different profile (which expects a
    door-to-door airport pickup) would silently inherit that station
    pickup location instead of the airport. Call this before re-running the
    cascade so every re-plan starts from the same clean ground-leg baseline
    regardless of which profile ran before it.
    """

    seed = _seed_trips()
    if pnr in seed and pnr in TRIPS:
        TRIPS[pnr]["grab"] = seed[pnr]["grab"]
        TRIPS[pnr]["ktm"] = seed[pnr]["ktm"]


def snapshot() -> dict[str, dict[str, Any]]:
    """Return a deep copy of the current store for safe read-only inspection."""

    return copy.deepcopy(TRIPS)


def utcnow() -> datetime:
    """Timezone-aware current UTC time (kept here so it is easy to monkeypatch)."""

    return datetime.now(timezone.utc)
