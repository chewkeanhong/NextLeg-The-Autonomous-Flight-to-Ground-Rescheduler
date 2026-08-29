"""Autonomous environment simulator + APScheduler background worker.

This module is what makes NextLeg truly autonomous: instead of waiting for a
human to press "simulate disruption", a background job drives the single
active demo trip (``ATLASKL1``) through a scripted, two-stage story - no
manual trigger, no tab to switch:

    Stage 1 (~STAGE1_DELAY_SECONDS after connect): a deterministic delay on
    the inbound leg (SQ322, LHR->SIN) misses the already-booked onward
    connection (TR474, SIN->SZB). FlightRebookingAgent autonomously rebooks
    it through the REAL, live Atlas Sandbox API (search -> verify -> order ->
    pay) onto OD817 - a genuine Sandbox order, not simulated. The rebooking
    is then PERSISTED (see agent_engine._persist_rebooked_flight): the trip's
    tracked flight permanently becomes OD817 from then on, so the dashboard's
    Live Itinerary panel picks it up on its next fetch.

    Stage 2 (~STAGE2_DELAY_AFTER_STAGE1_SECONDS after stage 1 actually
    finishes - not a fixed clock time, since the real Atlas order/pay call
    can take 60-90s and a fixed delay would race it): a second, independent
    delay lands on OD817 itself. There is no connecting flight left to miss,
    so this is an ordinary ground-transit + hotel reschedule, exactly like
    every other Malaysia fixture, for whichever traveler profile is active.

Every reasoning step is published to the shared :data:`event_bus`, so the
frontend watching ``/api/ws/trip-stream/{pnr}`` sees the agent think in real
time - both stages land on the SAME trip stream, one continuous trace.

Design notes:
    * Both stages target exactly ONE trip (ATLASKL1) - no candidate lists,
      no random trip selection, no second PNR/tab.
    * Stage 1 uses a fixed delay/cause (not random) so the missed
      connection - and the real Atlas rebooking it triggers - happens every
      run, deterministically, never left to a probability roll. Stage 2
      rolls a genuinely random delay/cause, same as a classic weather event.
    * The booking is disrupted at most once per process lifetime via this
      auto-flow (tracked in :data:`DISRUPTED_PNRS`); :func:`reset_demo_trip`
      clears that so RESET replays the whole two-stage story again.
    * A SEPARATE, purely manual escape hatch (``POST /api/simulate
      /environment`` -> :func:`run_environment_scan`) still exists for an
      on-demand extra disruption outside the scripted flow; it is never
      auto-armed, so it can never race the two-stage sequence.
    * Neither stage ever raises into the scheduler: all failures are logged
      and surfaced as ALERT events on the trip stream.
"""

from __future__ import annotations

import asyncio
import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger
from sqlalchemy import select

from app.config import settings
from app.database import async_session_factory
from app.models.db_models import FlightBooking, HotelBooking, User
from app.services import mock_store
from app.services.agent_engine import clear_latest_plan, run_trip_agent_loop
from app.services.atlas_service import atlas_service
from app.services.event_bus import event_bus
from app.services.hospitality_agent import hospitality_agent
from app.services.approval_gate import ApprovalSuperseded, approval_gate
from app.services.traveler_prefs import (
    effective_backend_traveler_type,
    get_prefs,
)

logger = logging.getLogger("nextleg.environment")

AGENT_NAME = "EnvironmentSimulator"

#: The single active demo trip; both stages target this one booking
#: exclusively.
ACTIVE_TRIP_PNR = "ATLASKL1"

#: Malaysia Time (UTC+8) - matches app/services/mock_store.py and
#: seed_db.py's own _MYT, used here only to reset the DB row back to its
#: seeded SQ322 state (see reset_demo_trip).
_MYT = timezone(timedelta(hours=8))

# --- Stage 1: deterministic missed-connection rebooking --------------------
STAGE1_DELAY_SECONDS = 5
#: SQ322's 155-minute buffer before TR474's 12:05 departure needs > 95
#: minutes of delay to miss (95-minute MIN_CONNECTION_MINUTES cutoff); 100
#: comfortably clears that every run. See mock_store.py's ATLASKL1 fixture.
STAGE1_DELAY_MINUTES = 100
STAGE1_CAUSE = "Late inbound connection at Singapore Changi"
STAGE_JOB_ID = "environment-two-stage-demo"

# --- Stage 2: ordinary (random) ground-transit disruption ------------------
#: Anchored to stage 1's COMPLETION, not to page-connect - the real Atlas
#: order/pay call reliably takes 60-90s, so a fixed clock-time trigger would
#: race it.
STAGE2_DELAY_AFTER_STAGE1_SECONDS = 30

#: Plausible disruption causes surfaced during environmental reasoning
#: (stage 2, and the manual /api/simulate/environment trigger).
DISRUPTION_CAUSES: tuple[str, ...] = (
    "Severe thunderstorm detected over destination",
    "ATC ground stop issued for arrival airport",
    "Late inbound aircraft rotation",
    "Technical inspection required before departure",
    "Runway congestion at origin airport",
)

#: PNRs already disrupted in this process - never re-disrupted on later scans.
DISRUPTED_PNRS: set[str] = set()

#: The disruption (delay + cause) pinned per PNR for the process lifetime.
#: Settings-driven re-plans re-emit the SAME disruption: everyone rides the
#: same flight, so its delay cannot change just because the traveler profile
#: or the autonomy budget did. This keeps the dashboard's late-arrival time
#: stable across configuration changes. Stage 2 explicitly clears its own
#: PNR's pin before running, so it rolls a genuinely new delay instead of
#: replaying stage 1's.
_PINNED_DISRUPTIONS: dict[str, dict[str, Any]] = {}

#: Whether the two-stage sequence has been armed for the CURRENT eligible
#: window (cold boot, or since the last reset). Deliberately NOT set at
#: process boot - see arm_on_first_connect.
_stage_armed = False

#: The background scheduler singleton, started from the FastAPI lifespan.
scheduler = AsyncIOScheduler(timezone="UTC")


def _fmt(dt: datetime) -> str:
    """Short HH:MM label for thought traces."""

    return dt.strftime("%H:%M")


# ---------------------------------------------------------------------------
# Environmental reasoning
# ---------------------------------------------------------------------------


async def simulate_environment_disruption(
    booking: FlightBooking,
    *,
    delay_minutes: int | None = None,
    cause: str | None = None,
) -> dict[str, Any]:
    """Reason about the environment and inject a delay for ``booking``.

    Picks a random disruption cause and a 45-120 minute delay (unless pinned
    by the caller, or explicit ``delay_minutes``/``cause`` are given - see
    stage 1's deterministic trigger), updates the SQLite record, mirrors the
    new ETA into the Atlas sandbox, and publishes the full reasoning trace to
    the event bus.

    Returns:
        A summary dict with ``pnr``, ``cause``, ``delay_minutes``,
        ``new_eta`` and ``previous_eta``.
    """

    pnr = booking.pnr
    pinned = _PINNED_DISRUPTIONS.get(pnr)
    if pinned is not None:
        # A re-plan of an already-disrupted flight replays the original
        # disruption verbatim (same flight, same delay, same cause).
        delay = pinned["delay_minutes"]
        selected_cause = pinned["cause"]
    else:
        delay = delay_minutes if delay_minutes is not None else random.randint(
            settings.SIMULATION_DELAY_MIN_MINUTES,
            settings.SIMULATION_DELAY_MAX_MINUTES,
        )
        selected_cause = cause or random.choice(DISRUPTION_CAUSES)
        _PINNED_DISRUPTIONS[pnr] = {
            "delay_minutes": delay,
            "cause": selected_cause,
        }

    previous_eta = booking.scheduled_arrival
    new_eta = previous_eta + timedelta(minutes=delay)

    # -- Environmental reasoning trace --------------------------------------
    await event_bus.publish(
        pnr, AGENT_NAME, "MONITOR",
        f"Environmental scan: monitoring flight {booking.flight_number} "
        f"({booking.origin} -> {booking.destination}, PNR {pnr}).",
        {"origin": booking.origin, "destination": booking.destination},
    )
    await event_bus.publish(
        pnr, AGENT_NAME, "MONITOR",
        f"Disruption detected: {selected_cause}.",
        {"cause": selected_cause},
    )
    await event_bus.publish(
        pnr, AGENT_NAME, "CALCULATE",
        f"Calculating new ETA: {_fmt(previous_eta)} + {delay} min delay "
        f"-> {_fmt(new_eta)}.",
        {"previous_eta": previous_eta.isoformat(),
         "new_eta": new_eta.isoformat(),
         "delay_minutes": delay},
    )
    # Typed escalation signal: dashboards key off this payload to raise the
    # emergency disruption overlay while the autonomous reschedule runs.
    await event_bus.publish(
        pnr, AGENT_NAME, "ALERT",
        f"Disruption confirmed on {booking.flight_number}: {selected_cause}. "
        f"New ETA {_fmt(new_eta)} (+{delay} min) - autonomous reschedule of "
        "all ground connections in progress.",
        {"type": "DISRUPTION_DETECTED",
         "flight_number": booking.flight_number,
         "cause": selected_cause,
         "delay_minutes": delay,
         "previous_eta": previous_eta.isoformat(),
         "new_eta": new_eta.isoformat()},
    )

    # -- Persist the disruption to SQLite ------------------------------------
    async with async_session_factory() as session:
        row = await session.get(FlightBooking, booking.id)
        if row is not None:
            row.current_status = "DELAYED"
            await session.commit()

    # -- Mirror into the Atlas sandbox so the agent loop sees it -------------
    if pnr in mock_store.TRIPS:
        await atlas_service.simulate_delay(pnr, new_eta)

    DISRUPTED_PNRS.add(pnr)

    await event_bus.publish(
        pnr, AGENT_NAME, "EXECUTE",
        f"Flight status updated to DELAYED in itinerary database. "
        f"Handing off to DisruptionMonitorAgent.",
        {"pnr": pnr, "delay_minutes": delay},
    )

    logger.info(
        "Environment disruption injected: pnr=%s cause=%r delay=%s min",
        pnr, selected_cause, delay,
    )
    return {
        "pnr": pnr,
        "cause": selected_cause,
        "delay_minutes": delay,
        "previous_eta": previous_eta,
        "new_eta": new_eta,
    }


# ---------------------------------------------------------------------------
# Orchestration handoff
# ---------------------------------------------------------------------------


async def _run_hospitality_handoff(
    pnr: str,
    new_eta: datetime,
) -> None:
    """Invoke the HospitalityAgent for the disrupted flight's hotel booking.

    Failures are contained: a failed hotel negotiation is surfaced as an ALERT
    event and never aborts the rest of the trip repair.
    """

    try:
        async with async_session_factory() as session:
            result = await session.execute(
                select(FlightBooking).where(FlightBooking.pnr == pnr)
            )
            flight = result.scalar_one_or_none()
            if flight is None:
                return

            hotels = await session.execute(
                select(HotelBooking).where(HotelBooking.user_id == flight.user_id)
            )
            for hotel in hotels.scalars().all():
                await event_bus.publish(
                    pnr, "HospitalityAgent", "EXECUTE",
                    f"Triggering Hospitality Agent for {hotel.hotel_name} "
                    f"(new ETA {_fmt(new_eta)}).",
                    {"hotel_booking_id": hotel.id, "hotel_name": hotel.hotel_name},
                )
                negotiation = await hospitality_agent.negotiate_late_checkin(
                    session, hotel.id, new_eta
                )
                await event_bus.publish(
                    pnr, "HospitalityAgent", "EXECUTE",
                    f"Hotel negotiation {negotiation.outcome.value}: "
                    f"{negotiation.hotel_name} holds the room "
                    f"(fee MYR {negotiation.penalty.total_penalty_myr:.2f}).",
                    {
                        "outcome": negotiation.outcome.value,
                        "hotel_name": negotiation.hotel_name,
                        "penalty_myr": negotiation.penalty.total_penalty_myr,
                        "escalated": negotiation.escalation_note is not None,
                    },
                )
                if negotiation.escalation_note:
                    await event_bus.publish(
                        pnr, "HospitalityAgent", "ALERT",
                        negotiation.escalation_note,
                        {"hotel_booking_id": hotel.id},
                    )
    except ApprovalSuperseded:
        # A newer configuration run took over this negotiation; not an error.
        logger.info(
            "Hospitality handoff for pnr=%s superseded by a newer run.", pnr
        )
    except Exception as exc:  # noqa: BLE001 - contain background-job errors
        logger.exception("Hospitality handoff failed for pnr=%s", pnr)
        await event_bus.publish(
            pnr, "HospitalityAgent", "ALERT",
            f"Hospitality negotiation failed: {exc}",
            {"error": str(exc)},
        )


async def run_disruption_pipeline(
    booking: FlightBooking,
    *,
    delay_minutes: int | None = None,
    cause: str | None = None,
) -> dict[str, Any]:
    """Full autonomous pipeline for one disrupted booking.

    Environment reasoning -> transit repair loop (DisruptionMonitor ->
    TransitCalculator -> ExecutionOrchestrator, with FlightRebookingAgent
    ahead of them when a connecting flight is at risk) -> HospitalityAgent.
    Publishes a terminal DONE event so streaming clients close cleanly.
    """

    pnr = booking.pnr
    disruption = await simulate_environment_disruption(
        booking, delay_minutes=delay_minutes, cause=cause
    )

    # Transit cascade: monitor -> (maybe rebook) -> calculate -> execute.
    # Suppress the loop's terminal DONE so the stream stays open for the
    # hospitality handoff; this pipeline emits its own DONE at the end.
    trip_state = await run_trip_agent_loop(
        pnr,
        publish_done=False,
        traveler_type=effective_backend_traveler_type(),
    )

    # Hotel protection: negotiate late check-in / escalate past no-show.
    # The autonomy threshold is the user's auto_approve_limit queried from
    # SQLite inside the HospitalityAgent itself. When the connection was
    # actually missed and live-rebooked (see agent_engine.run_trip_agent_loop
    # 's flight-swap), the passenger's REAL hotel arrival is governed by the
    # rebooked flight - e.g. OD817 landing SZB at 21:00 - not the original
    # inbound leg's arrival (e.g. SQ322 landing SIN at 11:30). Negotiate off
    # whichever one actually determines when Aiman reaches the hotel.
    rebooking = trip_state.flight_rebooking
    hotel_eta = (
        rebooking.new_arrival
        if rebooking is not None
        and rebooking.outcome == "BOOKED"
        and rebooking.new_arrival is not None
        else disruption["new_eta"]
    )
    await _run_hospitality_handoff(pnr, hotel_eta)

    await event_bus.publish(
        pnr, AGENT_NAME, "DONE",
        f"Autonomous disruption response complete for {pnr}: trip status "
        f"{trip_state.final_status}.",
        {
            "final_status": trip_state.final_status,
            "cause": disruption["cause"],
            "delay_minutes": disruption["delay_minutes"],
        },
    )
    return disruption


async def replan_trip(pnr: str) -> dict[str, Any]:
    """Re-run the full disruption pipeline for ``pnr`` with saved prefs.

    Used by the Settings page: after the traveler changes their profile or
    autonomy budget, the trip is re-planned (a fresh disruption trace is
    emitted so dashboards raise the emergency overlay again) and ground
    transit + hotel check-in are adjusted to the new configuration.
    """

    async with async_session_factory() as session:
        result = await session.execute(
            select(FlightBooking).where(FlightBooking.pnr == pnr)
        )
        booking = result.scalar_one_or_none()
        owner = (
            await session.get(User, booking.user_id)
            if booking is not None
            else None
        )
    if booking is None:
        return {"replanned": False, "reason": f"no booking for pnr {pnr}"}

    prefs = get_prefs()
    limit_note = (
        f"MYR {owner.auto_approve_limit:.2f} (queried from the traveler "
        "database)"
        if owner is not None
        else "unknown"
    )
    await event_bus.publish(
        pnr, AGENT_NAME, "INFO",
        f"Configuration update received: re-planning {pnr} with profile "
        f"'{prefs.traveler_type or 'default'}' and {limit_note} hotel "
        "auto-approve limit.",
        {"traveler_type": prefs.traveler_type,
         "auto_approve_limit": (
             owner.auto_approve_limit if owner is not None else None
         )},
    )
    # Start the new plan from a clean ground-leg baseline - not whatever
    # mutations the PREVIOUS profile's plan left behind (e.g. a student
    # plan repurposing the Grab pickup location to a rail station), so
    # switching profiles repeatedly always gives deterministic, correct
    # results instead of compounding stale state across re-plans.
    mock_store.reset_ground_legs(pnr)
    disruption = await run_disruption_pipeline(booking)
    return {"replanned": True, **disruption}


# ---------------------------------------------------------------------------
# Two-stage demo: missed-connection rebooking, then weather reschedule
# ---------------------------------------------------------------------------


async def _run_two_stage_demo() -> None:
    """Stage 1, then STAGE2_DELAY_AFTER_STAGE1_SECONDS after it finishes,
    stage 2. See the module docstring for the full story and why stage 2 is
    anchored to stage 1's completion rather than a fixed clock time.
    """

    pnr = ACTIVE_TRIP_PNR
    try:
        async with async_session_factory() as session:
            result = await session.execute(
                select(FlightBooking).where(FlightBooking.pnr == pnr)
            )
            booking = result.scalar_one_or_none()
        if booking is None:
            logger.info("Two-stage demo: %s not found.", pnr)
            return

        logger.info(
            "Two-stage demo stage 1 starting for %s (+%s min, %r).",
            pnr, STAGE1_DELAY_MINUTES, STAGE1_CAUSE,
        )
        await run_disruption_pipeline(
            booking, delay_minutes=STAGE1_DELAY_MINUTES, cause=STAGE1_CAUSE
        )
        logger.info(
            "Two-stage demo stage 1 complete for %s; stage 2 in %ss.",
            pnr, STAGE2_DELAY_AFTER_STAGE1_SECONDS,
        )

        await asyncio.sleep(STAGE2_DELAY_AFTER_STAGE1_SECONDS)

        # Stage 1's rebooking may have permanently rewritten this SAME row
        # (see agent_engine._persist_rebooked_flight) - re-fetch fresh
        # rather than reusing the now-stale `booking` object.
        async with async_session_factory() as session:
            result = await session.execute(
                select(FlightBooking).where(FlightBooking.pnr == pnr)
            )
            booking2 = result.scalar_one_or_none()
        if booking2 is None:
            logger.info("Two-stage demo: %s missing before stage 2.", pnr)
            return

        # Clear stage 1's pin so stage 2 rolls a genuinely NEW (random)
        # delay/cause instead of replaying stage 1's fixed one, and start
        # ground transit from a clean baseline (same reasoning as
        # replan_trip: never compound stage 1's already-adjusted times).
        _PINNED_DISRUPTIONS.pop(pnr, None)
        mock_store.reset_ground_legs(pnr)
        await run_disruption_pipeline(booking2)
        logger.info("Two-stage demo stage 2 complete for %s.", pnr)
    except Exception:  # noqa: BLE001 - never let a background task crash silently
        logger.exception("Two-stage demo failed for %s", pnr)


def _arm_two_stage_demo(delay_seconds: float | None = None) -> None:
    """Schedule stage 1 to fire ``delay_seconds`` (default STAGE1_DELAY
    _SECONDS) from now. Stage 2 is chained internally by
    :func:`_run_two_stage_demo` itself, not scheduled here.
    """

    delay = delay_seconds if delay_seconds is not None else STAGE1_DELAY_SECONDS
    run_at = datetime.now(timezone.utc) + timedelta(seconds=delay)
    scheduler.add_job(
        _run_two_stage_demo,
        trigger=DateTrigger(run_date=run_at),
        id=STAGE_JOB_ID,
        name="Two-stage demo: missed-connection rebooking, then weather reschedule",
        max_instances=1,
        replace_existing=True,
    )


# ---------------------------------------------------------------------------
# Demo reset (dashboard "Simulate Disruption" button, re-armed)
# ---------------------------------------------------------------------------


async def reset_demo_trip() -> dict[str, Any]:
    """Restore the active demo trip to a pristine on-time state.

    Reproduces a cold process start exactly, without restarting the
    backend: on-time dashboard now, then the same scripted two-stage story
    (missed-connection rebooking, then a weather reschedule) replays from
    the top. This clears every piece of process-local state a prior run
    left behind:

    * SQLite ``FlightBooking`` reset back to the seeded inbound leg (SQ322,
      LHR->SIN, ON_TIME) - a prior run may have permanently graduated this
      row to the rebooked flight (see agent_engine._persist_rebooked_flight).
    * The in-memory Atlas sandbox (all trips, not only the active one - it's
      a single shared store and a full reset is harmless here) - this also
      restores ATLASKL1's connecting_flight, consumed by a prior rebooking.
    * The disruption pin + already-disrupted marker for this PNR.
    * The cached transit plan (else the itinerary endpoint would keep
      reporting the previous run's assigned legs).
    * Any hotel-penalty approval left paused mid-negotiation.
    * The event bus history for this trip, so a reconnecting client replays
      nothing from the previous run instead of instantly re-showing a
      "disrupted" trace for a flight that is, again, on time.

    ...and then re-arms stage 1 (:func:`_arm_two_stage_demo`) so it fires
    again in ``STAGE1_DELAY_SECONDS`` - the same guarantee a fresh boot
    gives. If ``NEXTLEG_SIMULATION_ENABLED=false`` the job is still
    (re)armed but never fires, since the scheduler itself was never started;
    the trip just stays on-time until the manual trigger endpoint is called.

    Returns a summary dict with ``reset`` (bool) and the ``pnr`` touched.
    """

    pnr = ACTIVE_TRIP_PNR

    async with async_session_factory() as session:
        result = await session.execute(
            select(FlightBooking).where(FlightBooking.pnr == pnr)
        )
        booking = result.scalar_one_or_none()
        if booking is not None:
            # Match seed_db.py's ATLASKL1 seed exactly.
            booking.flight_number = "SQ322"
            booking.origin = "LHR"
            booking.destination = "SIN"
            booking.scheduled_arrival = datetime(2026, 9, 4, 9, 30, tzinfo=_MYT)
            booking.current_status = "ON_TIME"
            await session.commit()

    mock_store.reset_store()
    DISRUPTED_PNRS.discard(pnr)
    _PINNED_DISRUPTIONS.pop(pnr, None)
    clear_latest_plan(pnr)
    for hotel_booking_id in list(approval_gate.pending_ids()):
        approval_gate.supersede(hotel_booking_id)
    event_bus.clear(pnr)
    # Arm immediately (not lazily on next connect, unlike cold boot): a
    # reset is only ever triggered from the dashboard's Reset button, which
    # means a viewer is actively looking at the page RIGHT NOW - that IS
    # the "someone is watching" moment arm_on_first_connect exists to wait
    # for at boot, so there's nothing to defer here.
    global _stage_armed
    _stage_armed = True
    _arm_two_stage_demo()

    logger.info(
        "Demo trip %s reset to a pristine on-time state; stage 1 forced in "
        "%ss.",
        pnr,
        STAGE1_DELAY_SECONDS,
    )
    return {"reset": True, "pnr": pnr}


# ---------------------------------------------------------------------------
# Manual escape hatch: an extra, on-demand disruption outside the scripted
# two-stage flow. Never auto-armed - see the module docstring.
# ---------------------------------------------------------------------------


async def run_environment_scan(*, force: bool = False) -> dict[str, Any]:
    """On-demand disruption for the active demo trip, via the manual trigger
    endpoint only (``POST /api/simulate/environment``) - never scheduled
    automatically, so it can never race the two-stage sequence.

    Args:
        force: When ``True`` (the manual endpoint's usual call) the
            probability gate is bypassed so a disruption is guaranteed while
            the trip is still eligible.

    Returns:
        A summary dict: ``disrupted`` (bool), plus the disruption details
        (``pnr``, ``cause``, ``delay_minutes``) when one was injected, or an
        explanatory ``reason`` when the scan stayed quiet.
    """

    async with async_session_factory() as session:
        result = await session.execute(
            select(FlightBooking).where(FlightBooking.pnr == ACTIVE_TRIP_PNR)
        )
        booking = result.scalar_one_or_none()

    if booking is None:
        logger.info("Environment scan: active trip %s not found.", ACTIVE_TRIP_PNR)
        return {
            "disrupted": False,
            "reason": f"active trip {ACTIVE_TRIP_PNR} not found",
        }
    if booking.pnr in DISRUPTED_PNRS or booking.current_status != "ON_TIME":
        logger.info(
            "Environment scan: %s already disrupted/healed - staying quiet.",
            ACTIVE_TRIP_PNR,
        )
        return {
            "disrupted": False,
            "reason": f"{ACTIVE_TRIP_PNR} is no longer eligible",
        }

    roll = random.random()
    if not force and roll > settings.SIMULATION_DISRUPTION_PROBABILITY:
        logger.info("Environment scan: no disruption this cycle (roll=%.2f).", roll)
        return {"disrupted": False, "reason": "probability roll did not trigger"}

    disruption = await run_disruption_pipeline(booking)
    return {"disrupted": True, **disruption}


def start_scheduler() -> None:
    """Start the background scheduler engine.

    Deliberately does NOT arm stage 1 yet. Anchoring the "stage 1 in
    STAGE1_DELAY_SECONDS" countdown to process-boot time only works if a
    viewer opens the dashboard within that window - in practice the backend
    is very often started well before anyone actually looks (a developer
    launching it ahead of time, a demo rehearsal, this exact development
    session), so the countdown would silently expire unwatched and the
    dashboard would just show an already-disrupted flight the first time
    someone opens it - exactly the "why isn't it on-time" complaint this
    design avoids. The job is armed lazily instead, the moment a client
    first connects to the active trip's stream - see
    :func:`arm_on_first_connect`, called from the WebSocket/SSE handlers -
    so the countdown always starts from when someone is actually watching.
    """

    scheduler.start()
    logger.info(
        "Environment simulator started (armed on first client connection; "
        "then %ss until stage 1, %ss between stage 1 finishing and stage 2).",
        STAGE1_DELAY_SECONDS,
        STAGE2_DELAY_AFTER_STAGE1_SECONDS,
    )


def arm_on_first_connect(trip_id: str) -> None:
    """Start the two-stage demo the moment a viewer actually connects.

    A no-op unless ALL of: this is the single active demo trip, it hasn't
    already been armed for the current window (cold boot, or since the
    last :func:`reset_demo_trip`), and it hasn't already been disrupted.
    Safe to call on every connection (including reconnects) - only the
    first eligible call in a window does anything.
    """

    global _stage_armed
    if _stage_armed or trip_id != ACTIVE_TRIP_PNR or trip_id in DISRUPTED_PNRS:
        return
    _stage_armed = True
    _arm_two_stage_demo()
    logger.info(
        "Environment simulator armed by first client connection for %s: "
        "stage 1 forced in %ss.",
        trip_id,
        STAGE1_DELAY_SECONDS,
    )


def shutdown_scheduler() -> None:
    """Stop the background scheduler cleanly on application shutdown."""

    if scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("Environment simulator stopped.")
