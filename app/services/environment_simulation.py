"""Autonomous environment simulator + APScheduler background worker.

This module is what makes NextLeg truly autonomous: instead of waiting for a
human to press "simulate disruption", an :class:`AsyncIOScheduler` job wakes
every ``SIMULATION_SCAN_INTERVAL_SECONDS`` and scans active
:class:`~app.models.db_models.FlightBooking` records. For each eligible flight
it runs the *environmental reasoning* step - selecting a plausible disruption
cause, computing a new ETA (45-120 minutes late), persisting it to SQLite and
mirroring it into the Atlas sandbox - before handing the trip off to the agent
pipeline:

    EnvironmentSimulator -> DisruptionMonitorAgent -> TransitCalculatorAgent
                         -> ExecutionOrchestratorAgent -> HospitalityAgent

Every reasoning step is published to the shared :data:`event_bus`, so the
frontend watching ``/api/ws/trip-stream/{pnr}`` sees the agent think in real
time.

Design notes:
    * Each booking is disrupted at most once per process lifetime (tracked in
      :data:`DISRUPTED_PNRS`), so repeated scans stay quiet after the demo
      flights have been healed.
    * A per-scan probability gate keeps the simulation organic; the manual
      trigger endpoint bypasses it for deterministic demos.
    * The job never raises into the scheduler: all failures are logged and
      surfaced as ALERT events on the trip stream.
"""

from __future__ import annotations

import logging
import random
from datetime import datetime, timedelta, timezone
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import async_session_factory
from app.models.db_models import FlightBooking, HotelBooking
from app.services import mock_store
from app.services.agent_engine import run_trip_agent_loop
from app.services.atlas_service import atlas_service
from app.services.event_bus import event_bus
from app.services.hospitality_agent import hospitality_agent
from app.services.approval_gate import ApprovalSuperseded
from app.services.traveler_prefs import (
    effective_backend_traveler_type,
    get_prefs,
)

logger = logging.getLogger("nextleg.environment")

AGENT_NAME = "EnvironmentSimulator"
JOB_ID = "environment-scan"

#: Plausible disruption causes surfaced during environmental reasoning.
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
#: stable across configuration changes.
_PINNED_DISRUPTIONS: dict[str, dict[str, Any]] = {}

#: Whether the forced first scan has already run this process.
_first_scan_done = False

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
    by the caller), updates the SQLite record, mirrors the new ETA into the
    Atlas sandbox, and publishes the full reasoning trace to the event bus.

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
    *,
    limit_override: float | None = None,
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
                    session, hotel.id, new_eta, limit_override=limit_override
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
    TransitCalculator -> ExecutionOrchestrator) -> HospitalityAgent. Publishes
    a terminal DONE event so streaming clients close cleanly.
    """

    pnr = booking.pnr
    disruption = await simulate_environment_disruption(
        booking, delay_minutes=delay_minutes, cause=cause
    )

    # The dashboard's Settings page can override the traveler profile and the
    # autonomy budget; the pipeline always honors the latest saved values.
    prefs = get_prefs()

    # Transit cascade: monitor -> calculate -> execute (Grab/KTM repair).
    # Suppress the loop's terminal DONE so the stream stays open for the
    # hospitality handoff; this pipeline emits its own DONE at the end.
    trip_state = await run_trip_agent_loop(
        pnr,
        publish_done=False,
        traveler_type=effective_backend_traveler_type(),
    )

    # Hotel protection: negotiate late check-in / escalate past no-show.
    await _run_hospitality_handoff(
        pnr, disruption["new_eta"], limit_override=prefs.auto_approve_limit
    )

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
    if booking is None:
        return {"replanned": False, "reason": f"no booking for pnr {pnr}"}

    prefs = get_prefs()
    limit_note = (
        f"MYR {prefs.auto_approve_limit:.2f}"
        if prefs.auto_approve_limit is not None
        else f"MYR {settings.AUTONOMY_PENALTY_LIMIT_MYR:.2f}"
    )
    await event_bus.publish(
        pnr, AGENT_NAME, "INFO",
        f"Configuration update received: re-planning {pnr} with profile "
        f"'{prefs.traveler_type or 'default'}' and {limit_note} hotel "
        "autonomy budget.",
        {"traveler_type": prefs.traveler_type,
         "auto_approve_limit": prefs.auto_approve_limit},
    )
    disruption = await run_disruption_pipeline(booking)
    return {"replanned": True, **disruption}


# ---------------------------------------------------------------------------
# Background scan job
# ---------------------------------------------------------------------------


async def run_environment_scan(
    *, force: bool = False, preferred_pnr: str | None = None
) -> dict[str, Any]:
    """Scan active FlightBookings and disrupt one when the roll passes.

    Args:
        force: When ``True`` (manual demo trigger / first startup scan) the
            probability gate is bypassed so a disruption is guaranteed if any
            flight is eligible.
        preferred_pnr: When set and eligible, this booking is disrupted
            instead of a random pick (used by the first scan so the demo
            dashboard sees its watched traveler).

    Returns:
        A summary dict: ``disrupted`` (bool), plus the disruption details
        (``pnr``, ``cause``, ``delay_minutes``) when one was injected, or an
        explanatory ``reason`` when the scan stayed quiet.
    """

    async with async_session_factory() as session:
        result = await session.execute(
            select(FlightBooking).where(FlightBooking.current_status == "ON_TIME")
        )
        candidates = [
            b for b in result.scalars().all() if b.pnr not in DISRUPTED_PNRS
        ]

    if not candidates:
        logger.info("Environment scan: no eligible flights remain.")
        return {"disrupted": False, "reason": "no eligible flights remain"}

    roll = random.random()
    if not force and roll > settings.SIMULATION_DISRUPTION_PROBABILITY:
        logger.info("Environment scan: no disruption this cycle (roll=%.2f).", roll)
        return {"disrupted": False, "reason": "probability roll did not trigger"}

    preferred = (
        next((b for b in candidates if b.pnr == preferred_pnr), None)
        if preferred_pnr
        else None
    )
    booking = preferred or random.choice(candidates)
    disruption = await run_disruption_pipeline(booking)
    return {"disrupted": True, **disruption}


async def _scan_active_flights() -> None:
    """APScheduler job: probability-gated environment scan.

    The very first scan (one interval after startup, ~1 minute) is forced and
    targets the dashboard's watched traveler so the demo reliably shows the
    disruption shortly after launch; later scans stay organic.
    """

    global _first_scan_done
    try:
        if not _first_scan_done:
            _first_scan_done = True
            await run_environment_scan(
                force=True, preferred_pnr=settings.SIMULATION_FIRST_PNR
            )
        else:
            await run_environment_scan(force=False)
    except Exception:  # noqa: BLE001 - never let a job crash the scheduler
        logger.exception("Environment scan job failed")


def start_scheduler() -> None:
    """Register the scan job and start the background scheduler.

    The first scan fires ``SIMULATION_FIRST_SCAN_DELAY_SECONDS`` after
    startup (forced, targeting the watched traveler) so demos get a clean
    on-time dashboard before the first disruption; later ticks stay
    probability-gated.
    """

    if scheduler.get_job(JOB_ID) is None:
        first_scan_at = datetime.now(timezone.utc) + timedelta(
            seconds=settings.SIMULATION_FIRST_SCAN_DELAY_SECONDS
        )
        scheduler.add_job(
            _scan_active_flights,
            trigger=IntervalTrigger(
                seconds=settings.SIMULATION_SCAN_INTERVAL_SECONDS,
                start_date=first_scan_at,
            ),
            id=JOB_ID,
            name="Autonomous environment scan",
            max_instances=1,
            coalesce=True,
        )
    scheduler.start()
    logger.info(
        "Environment simulator started: first scan in %ss, then every %ss.",
        settings.SIMULATION_FIRST_SCAN_DELAY_SECONDS,
        settings.SIMULATION_SCAN_INTERVAL_SECONDS,
    )


def shutdown_scheduler() -> None:
    """Stop the background scheduler cleanly on application shutdown."""

    if scheduler.running:
        scheduler.shutdown(wait=False)
        logger.info("Environment simulator stopped.")
