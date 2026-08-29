"""Real driving distance/duration via the public OSRM routing server.

Used for the road (Grab) legs of the ground-transit plan - the door-to-door
airport pickup and the station-to-hotel last-mile connection - where actual
road distance genuinely determines travel time. Deliberately NOT used for
the KTM rail legs: a train's travel time is fixed by its schedule and
track, not road distance, so routing a "driving" profile between two rail
points would be physically meaningless; those keep their own
schedule-calibrated constants in :mod:`app.services.agent_engine`.

OSRM's `router.project-osrm.org` demo server is free and needs no API key,
but it is explicitly a public demo, not an SLA'd service: every call here
is cached in-process (these corridors don't change within a process
lifetime) and every failure mode - unknown location, network error,
timeout - degrades to ``None`` rather than raising, so callers always keep
their existing fixed-buffer fallback and a routing hiccup can never break a
reschedule.
"""

from __future__ import annotations

import logging
from typing import NamedTuple

import httpx

from app.config import settings

logger = logging.getLogger("nextleg.routing")

_OSRM_BASE_URL = "https://router.project-osrm.org/route/v1/driving"


class Coordinates(NamedTuple):
    lat: float
    lon: float


class RouteEstimate(NamedTuple):
    duration_minutes: int
    distance_km: float


# Landmark-level coordinates for the named points this demo's ground-transit
# corridors touch - adequate for realistic duration estimates, not
# turn-by-turn navigation to a specific building entrance.
KNOWN_POINTS: dict[str, Coordinates] = {
    "KLIA": Coordinates(2.7456, 101.7099),
    "SZB": Coordinates(3.1319, 101.5492),  # Subang / Sultan Abdul Aziz Shah.
    "KL SENTRAL": Coordinates(3.1341, 101.6866),
    "GRAND HYATT KUALA LUMPUR": Coordinates(3.1575, 101.7126),
    "SEREMBAN": Coordinates(2.7297, 101.9381),
}

# Free-text/IATA aliases that resolve onto a KNOWN_POINTS key.
_ALIASES: dict[str, str] = {
    "KUL": "KLIA",  # Kuala Lumpur International's IATA code is the airport.
    "SUBANG AIRPORT": "SZB",
}


def _normalize(name: str) -> str | None:
    """Resolve a free-text location string onto a :data:`KNOWN_POINTS` key.

    Handles both exact names ("KL Sentral") and the longer descriptive
    strings used elsewhere in the app ("KLIA Terminal 1 Arrivals Hall"
    resolves to "KLIA" via substring match).
    """

    upper = name.strip().upper()
    upper = _ALIASES.get(upper, upper)
    if upper in KNOWN_POINTS:
        return upper
    for key in KNOWN_POINTS:
        if key in upper:
            return key
    return None


# In-process cache keyed by normalized (origin, destination).
_cache: dict[tuple[str, str], RouteEstimate | None] = {}


async def estimate_drive(origin_name: str, destination_name: str) -> RouteEstimate | None:
    """Real driving duration/distance between two known named points.

    Returns ``None`` (never raises) when routing is disabled, either point
    is not in :data:`KNOWN_POINTS`, or the OSRM call fails/times out -
    callers must keep a fixed-buffer fallback for exactly that reason.
    """

    if not settings.GROUND_ROUTING_ENABLED:
        return None

    origin_key = _normalize(origin_name)
    destination_key = _normalize(destination_name)
    if origin_key is None or destination_key is None:
        return None

    cache_key = (origin_key, destination_key)
    if cache_key in _cache:
        return _cache[cache_key]

    origin = KNOWN_POINTS[origin_key]
    destination = KNOWN_POINTS[destination_key]
    url = (
        f"{_OSRM_BASE_URL}/{origin.lon},{origin.lat};"
        f"{destination.lon},{destination.lat}"
    )
    try:
        async with httpx.AsyncClient(
            timeout=settings.GROUND_ROUTING_TIMEOUT_SECONDS,
            # Direct call to the public OSRM server: never route through a
            # system/corporate proxy that happens to be set in the
            # deployment environment.
            trust_env=False,
        ) as client:
            resp = await client.get(url, params={"overview": "false"})
            resp.raise_for_status()
            data = resp.json()
        route = data["routes"][0]
        estimate = RouteEstimate(
            duration_minutes=max(1, round(route["duration"] / 60)),
            distance_km=round(route["distance"] / 1000, 1),
        )
    except (httpx.HTTPError, KeyError, IndexError, ValueError) as exc:
        logger.info(
            "OSRM routing unavailable for %s -> %s: %s",
            origin_key, destination_key, exc,
        )
        _cache[cache_key] = None
        return None

    logger.info(
        "OSRM route %s -> %s: %.1f km, %d min.",
        origin_key, destination_key, estimate.distance_km, estimate.duration_minutes,
    )
    _cache[cache_key] = estimate
    return estimate
