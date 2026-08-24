"""Atlas Flight Sandbox integration helper.

In a production build this module would wrap the Atlas Flight Booking Skill /
Sandbox API (auth, PNR lookup, status webhooks). For the hackathon foundation it
speaks to an in-memory sandbox (:mod:`app.services.mock_store`) using the same
call shapes the real integration would expose, so swapping in the live client
later is a localized change.

Responsibilities:
    * Resolve a PNR to a normalized :class:`FlightStatusResponse`.
    * Simulate a disruption (e.g. delay 10:00 -> 12:30) by mutating stored ETAs.
    * Provide a polling / webhook simulation used to detect status changes.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
from typing import Any

from app.models.flight import FlightStatus, FlightStatusResponse
from app.services import mock_store


class FlightNotFoundError(KeyError):
    """Raised when a PNR is not present in the sandbox."""


def _minutes_between(earlier: datetime, later: datetime) -> int:
    """Return the non-negative whole-minute gap between two aware datetimes."""

    delta = (later - earlier).total_seconds() / 60.0
    return max(0, int(round(delta)))


class AtlasService:
    """Thin async facade over the Atlas (mock) sandbox."""

    def _require_trip(self, pnr: str) -> dict[str, Any]:
        """Fetch the raw trip record or raise :class:`FlightNotFoundError`."""

        trip = mock_store.TRIPS.get(pnr)
        if trip is None:
            raise FlightNotFoundError(f"No flight found for PNR '{pnr}'.")
        return trip

    def _to_status_response(self, flight: dict[str, Any]) -> FlightStatusResponse:
        """Map a stored flight dict to a normalized response model."""

        delay = _minutes_between(
            flight["scheduled_arrival"], flight["estimated_arrival"]
        )
        return FlightStatusResponse(
            pnr=flight["pnr"],
            flight_number=flight["flight_number"],
            origin=flight["origin"],
            destination=flight["destination"],
            status=FlightStatus(flight["status"]),
            scheduled_departure=flight["scheduled_departure"],
            estimated_departure=flight["estimated_departure"],
            scheduled_arrival=flight["scheduled_arrival"],
            estimated_arrival=flight["estimated_arrival"],
            delay_minutes=delay,
        )

    async def get_flight_status(self, pnr: str) -> FlightStatusResponse:
        """Return the current normalized status for ``pnr``.

        Simulates a small amount of network latency so callers exercise the
        async path realistically.
        """

        trip = self._require_trip(pnr)
        await asyncio.sleep(0)  # yield to the event loop (mock I/O boundary)
        return self._to_status_response(trip["flight"])

    async def simulate_delay(
        self, pnr: str, new_eta: datetime | None = None
    ) -> FlightStatusResponse:
        """Inject a delay for ``pnr`` and return the updated status.

        If ``new_eta`` is provided the flight's estimated arrival is moved to it
        (and the estimated departure shifted by the same amount). When omitted,
        the currently stored ETA is re-evaluated so an already-seeded delay can
        be replayed. The status flips to ``DELAYED`` whenever the arrival slips.
        """

        trip = self._require_trip(pnr)
        flight = trip["flight"]

        if new_eta is not None:
            shift = new_eta - flight["estimated_arrival"]
            flight["estimated_arrival"] = new_eta
            flight["estimated_departure"] = flight["estimated_departure"] + shift

        delay = _minutes_between(
            flight["scheduled_arrival"], flight["estimated_arrival"]
        )
        flight["status"] = (
            FlightStatus.DELAYED.value if delay > 0 else FlightStatus.ON_TIME.value
        )
        await asyncio.sleep(0)
        return self._to_status_response(flight)

    async def poll_flight_status(
        self,
        pnr: str,
        *,
        attempts: int = 1,
        interval_seconds: float = 0.0,
    ) -> FlightStatusResponse:
        """Polling / webhook simulation for flight status changes.

        Mimics a webhook consumer that repeatedly checks the sandbox until a
        change is observed or ``attempts`` is exhausted. Returns as soon as the
        flight is no longer ``ON_TIME`` (i.e. a disruption was detected), else
        returns the last observed status.

        Args:
            pnr: Booking reference to watch.
            attempts: Maximum number of polls (>= 1).
            interval_seconds: Delay between polls; kept small/zero for tests.
        """

        attempts = max(1, attempts)
        last: FlightStatusResponse | None = None
        for i in range(attempts):
            last = await self.get_flight_status(pnr)
            if last.status is not FlightStatus.ON_TIME:
                return last
            if i < attempts - 1 and interval_seconds > 0:
                await asyncio.sleep(interval_seconds)
        assert last is not None  # loop runs at least once
        return last


#: Shared service instance used by the routers and orchestrator.
atlas_service = AtlasService()
