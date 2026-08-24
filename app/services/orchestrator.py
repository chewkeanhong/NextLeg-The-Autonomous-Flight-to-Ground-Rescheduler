"""The core multi-agent orchestrator.

When the Atlas sandbox reports a flight delay beyond the configured threshold,
:meth:`Orchestrator.handle_flight_disruption` fans out to the downstream ground
providers *concurrently* (Grab + KTM) via real async HTTP calls, then folds the
individual outcomes into one unified :class:`TripHealSummary`.

Design notes:
    * Each provider call is an independent "agent" coroutine. We gather them
      with :func:`asyncio.gather` so total latency is bounded by the slowest
      provider, not their sum.
    * A single provider failure never aborts the others: failures are captured
      as ``FAILED`` legs and reflected in the summary's ``final_status``.
    * The new pickup/departure times are derived from the flight's updated ETA
      plus a small ground buffer, mirroring how a real assistant would rebook.
"""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta
from typing import Any

import httpx

from app.config import settings
from app.models.flight import FlightStatus, FlightStatusResponse
from app.models.tripheal import GroundLegResult, TripHealSummary
from app.services import mock_store
from app.services.atlas_service import atlas_service

# Minutes of buffer between the flight's new arrival and each ground leg. Grab
# picks up shortly after arrival; the passenger needs a little longer to reach
# the rail platform.
_GRAB_BUFFER_MIN = 30
_KTM_BUFFER_MIN = 120


class Orchestrator:
    """Coordinates the autonomous flight-to-ground repair."""

    def __init__(self, base_url: str | None = None) -> None:
        # Base URL of the (mock) ground-transit APIs. Defaults to this server.
        self._base_url = (base_url or settings.INTERNAL_BASE_URL).rstrip("/")
        self._timeout = settings.DOWNSTREAM_TIMEOUT_SECONDS

    async def handle_flight_disruption(
        self,
        flight_pnr: str,
        new_eta: datetime | None = None,
    ) -> TripHealSummary:
        """Autonomously repair ground transit for a disrupted flight.

        Args:
            flight_pnr: The disrupted flight's PNR.
            new_eta: Optional newly estimated arrival time. When provided it is
                applied to the sandbox before evaluation; when omitted the
                flight's current stored ETA is used.

        Returns:
            A :class:`TripHealSummary` describing what was (or was not) repaired.
        """

        # 1) Apply / read the disruption from the Atlas sandbox.
        status = await atlas_service.simulate_delay(flight_pnr, new_eta)
        trip = mock_store.TRIPS[flight_pnr]

        repair_triggered = status.delay_minutes > settings.DELAY_THRESHOLD_MINUTES

        # 2) Short-circuit when the delay is within tolerance.
        if not repair_triggered:
            return self._build_summary(
                status=status,
                repair_triggered=False,
                ground_legs=[],
                final_status="NO_ACTION",
                notes=(
                    f"Delay of {status.delay_minutes} min is within the "
                    f"{settings.DELAY_THRESHOLD_MINUTES} min threshold; no "
                    "ground rebooking required."
                ),
            )

        # 3) Fan out to every applicable ground provider concurrently.
        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=self._timeout,
            # Loopback calls: never route through a system/corporate proxy.
            trust_env=False,
        ) as client:
            tasks = []
            if trip.get("grab"):
                tasks.append(self._reschedule_grab(client, trip["grab"], status))
            if trip.get("ktm"):
                tasks.append(self._reschedule_ktm(client, trip["ktm"], status))

            ground_legs: list[GroundLegResult] = list(
                await asyncio.gather(*tasks)
            )

        # 4) Reduce the individual outcomes into a final status.
        final_status, notes = self._summarize(ground_legs)
        return self._build_summary(
            status=status,
            repair_triggered=True,
            ground_legs=ground_legs,
            final_status=final_status,
            notes=notes,
        )

    # ------------------------------------------------------------------
    # Provider "agents"
    # ------------------------------------------------------------------

    async def _reschedule_grab(
        self,
        client: httpx.AsyncClient,
        grab: dict[str, Any],
        status: FlightStatusResponse,
    ) -> GroundLegResult:
        """Agent coroutine: move the Grab ride to just after the new ETA."""

        previous_time: datetime = grab["pickup_time"]
        new_pickup = status.estimated_arrival + timedelta(minutes=_GRAB_BUFFER_MIN)
        payload = {
            "ride_booking_id": grab["ride_booking_id"],
            "new_pickup_time": new_pickup.isoformat(),
            "pickup_location": grab.get("pickup_location"),
            "passenger_name": grab.get("passenger_name"),
        }
        try:
            resp = await client.post("/api/mock/grab/reschedule", json=payload)
            resp.raise_for_status()
            data = resp.json()
            grab["pickup_time"] = new_pickup  # persist repaired time in sandbox
            return GroundLegResult(
                provider="GRAB",
                booking_reference=grab["ride_booking_id"],
                status="CONFIRMED",
                previous_time=previous_time,
                updated_time=new_pickup,
                detail="Driver dispatch window updated to the new arrival time.",
                raw_response=data,
            )
        except (httpx.HTTPError, ValueError) as exc:
            return GroundLegResult(
                provider="GRAB",
                booking_reference=grab["ride_booking_id"],
                status="FAILED",
                previous_time=previous_time,
                updated_time=None,
                detail=f"Grab reschedule failed: {exc}",
                raw_response=None,
            )

    async def _reschedule_ktm(
        self,
        client: httpx.AsyncClient,
        ktm: dict[str, Any],
        status: FlightStatusResponse,
    ) -> GroundLegResult:
        """Agent coroutine: rebook the KTM ticket onto a later train."""

        previous_time: datetime = ktm["departure_time"]
        earliest = status.estimated_arrival + timedelta(minutes=_KTM_BUFFER_MIN)
        payload = {
            "ticket_id": ktm["ticket_id"],
            "origin": ktm["origin"],
            "destination": ktm["destination"],
            "passenger_name": ktm.get("passenger_name"),
            "passenger_count": ktm.get("passenger_count", 1),
            "earliest_departure": earliest.isoformat(),
        }
        try:
            resp = await client.post("/api/mock/ktm/reschedule", json=payload)
            resp.raise_for_status()
            data = resp.json()
            new_departure = datetime.fromisoformat(data["new_departure_time"])
            ktm["departure_time"] = new_departure  # persist repaired time
            return GroundLegResult(
                provider="KTM",
                booking_reference=ktm["ticket_id"],
                status="REBOOKED",
                previous_time=previous_time,
                updated_time=new_departure,
                detail="Rebooked onto the next feasible train after arrival.",
                raw_response=data,
            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            return GroundLegResult(
                provider="KTM",
                booking_reference=ktm["ticket_id"],
                status="FAILED",
                previous_time=previous_time,
                updated_time=None,
                detail=f"KTM reschedule failed: {exc}",
                raw_response=None,
            )

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _summarize(legs: list[GroundLegResult]) -> tuple[str, str]:
        """Derive the overall final status and a human-readable note."""

        if not legs:
            return "NO_ACTION", "No downstream ground legs were linked to this trip."

        succeeded = [leg for leg in legs if leg.status != "FAILED"]
        failed = [leg for leg in legs if leg.status == "FAILED"]

        if not failed:
            final = "HEALED"
        elif succeeded:
            final = "PARTIAL"
        else:
            final = "FAILED"

        note = (
            f"{len(succeeded)} of {len(legs)} ground legs successfully "
            "rescheduled."
        )
        if failed:
            names = ", ".join(leg.provider for leg in failed)
            note += f" Failed providers: {names}."
        return final, note

    def _build_summary(
        self,
        *,
        status: FlightStatusResponse,
        repair_triggered: bool,
        ground_legs: list[GroundLegResult],
        final_status: str,
        notes: str,
    ) -> TripHealSummary:
        """Assemble the unified TripHeal summary object."""

        return TripHealSummary(
            trip_id=status.pnr,
            generated_at=mock_store.utcnow(),
            flight_pnr=status.pnr,
            flight_number=status.flight_number,
            original_flight_status=FlightStatus(status.status),
            scheduled_arrival=status.scheduled_arrival,
            updated_eta=status.estimated_arrival,
            delay_minutes=status.delay_minutes,
            threshold_minutes=settings.DELAY_THRESHOLD_MINUTES,
            repair_triggered=repair_triggered,
            ground_legs=ground_legs,
            final_status=final_status,
            notes=notes,
        )


#: Shared orchestrator instance used by the router.
orchestrator = Orchestrator()
