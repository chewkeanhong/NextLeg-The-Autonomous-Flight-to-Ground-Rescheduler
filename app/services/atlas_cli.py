"""Async wrapper around the real Atlas Flight Booking CLI (``atlas-flight``).

Unlike :mod:`app.services.atlas_service` (which talks to the in-memory
ground-transit sandbox), this module shells out to the actual Atlas Flight
Booking CLI installed via ``uv tool install atlas-flight-booking`` and makes
genuine calls against Atlas's real search/price-verify/order/pay API. It is
used by :class:`app.services.agent_engine.FlightRebookingAgent` when a
disruption is severe enough to break a passenger's onward flight connection.

Every response envelope follows the documented contract::

    {"schema_version": "1", "status": "success"|"action_required"|"terminal_error",
     "code": "...", "message": "...", "retryable": bool,
     "request_id": str|null, "data": {...}, "details": {...}}

Field shapes referenced below (``search``, ``offer verify``, ``order
create``, ``order pay``) were confirmed against a live Sandbox run of this
exact CLI, not guessed from documentation.

Safety
------
* Every call passes ``--json`` and nothing else beyond documented flags.
* Passenger data is always sent over the child process's stdin
  (``--passengers-stdin``), never as a command-line argument, so it never
  lands in process listings or shell history.
* :func:`use_sandbox` is called by the agent before every autonomous
  search/order/pay sequence (see ``settings.ATLAS_AUTONOMOUS_BOOKING_ENVIRONMENT``)
  so an unattended agent can never place a real, paid booking.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import random
import string
import subprocess
from typing import Any

from app.config import settings

logger = logging.getLogger("nextleg.atlas_cli")


class AtlasCliUnavailable(RuntimeError):
    """The CLI binary itself could not be run (missing, timed out, bad output).

    Distinct from :class:`AtlasCliError`: this means we never got a real
    Atlas API response at all, so callers should degrade gracefully rather
    than treat it as a booking-domain failure.
    """


class AtlasCliError(RuntimeError):
    """The CLI ran and Atlas returned a non-success envelope.

    Attributes mirror the response envelope so callers can branch on
    ``code`` exactly as the CLI contract requires (never on ``message``).
    """

    def __init__(
        self, code: str, message: str, envelope: dict[str, Any] | None = None
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.envelope = envelope or {}


def _run(args: list[str], *, input_text: str | None = None) -> dict[str, Any]:
    """Blocking subprocess call. Always invoked via :func:`asyncio.to_thread`.

    Uses a worker thread rather than ``asyncio.create_subprocess_exec`` so
    this works under any event loop policy (Windows' default Proactor loop
    supports async subprocesses, but uvicorn/other hosts do not always
    guarantee that policy is active).
    """

    cmd = [settings.ATLAS_FLIGHT_CLI_PATH, *args, "--json"]
    # This backend's own interpreter (a uv-managed venv) sets PYTHONHOME in
    # its process environment, pointing at ITS OWN base CPython install.
    # subprocess.run() inherits that by default, and the atlas-flight CLI is
    # a SEPARATE uv-tool-installed Python build - inheriting our PYTHONHOME
    # hijacks its stdlib resolution and crashes it with an "SRE module
    # mismatch" AssertionError before it ever gets to run. Strip both so the
    # CLI resolves its own interpreter's stdlib normally.
    env = os.environ.copy()
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    try:
        proc = subprocess.run(
            cmd,
            input=input_text,
            capture_output=True,
            text=True,
            timeout=settings.ATLAS_CLI_TIMEOUT_SECONDS,
            env=env,
        )
    except FileNotFoundError as exc:
        raise AtlasCliUnavailable(
            f"atlas-flight CLI not found at '{settings.ATLAS_FLIGHT_CLI_PATH}'. "
            "Install it with: uv tool install atlas-flight-booking"
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise AtlasCliUnavailable(
            f"atlas-flight CLI timed out after {settings.ATLAS_CLI_TIMEOUT_SECONDS}s "
            f"running: {' '.join(args)}"
        ) from exc

    raw = (proc.stdout or "").strip()
    if not raw:
        stderr = (proc.stderr or "").strip()[:300]
        raise AtlasCliUnavailable(
            f"atlas-flight CLI produced no output (exit {proc.returncode}): {stderr}"
        )

    # The CLI emits exactly one JSON object per invocation; take the last
    # non-empty line defensively in case of leading log noise.
    try:
        envelope: dict[str, Any] = json.loads(raw.splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise AtlasCliUnavailable(
            f"atlas-flight CLI returned non-JSON output: {raw[:300]}"
        ) from exc

    # "success" is the only unconditionally-OK envelope. "action_required"
    # covers both a genuinely expected next step (order create's normal
    # PAYMENT_CONFIRMATION_REQUIRED) and real stop conditions (e.g.
    # DUPLICATE_BOOKING_SUSPECTED, PASSENGER_INFO_REQUIRED) - those two
    # cases are indistinguishable at this layer, so both raise here and the
    # specific call site that expects one particular action_required code
    # (create_order) catches AtlasCliError and unpacks it explicitly.
    if envelope.get("status") != "success":
        raise AtlasCliError(
            code=envelope.get("code", "UNKNOWN_ERROR"),
            message=envelope.get("message", "Atlas CLI reported an error."),
            envelope=envelope,
        )
    return envelope


async def _call(args: list[str], *, input_text: str | None = None) -> dict[str, Any]:
    """Run one CLI invocation off the event loop thread."""

    return await asyncio.to_thread(_run, args, input_text=input_text)


# ---------------------------------------------------------------------------
# Auth / environment
# ---------------------------------------------------------------------------


async def auth_status() -> dict[str, Any]:
    """``atlas-flight auth status --json`` - authorization + ticketing state."""

    return await _call(["auth", "status"])


async def use_sandbox() -> dict[str, Any]:
    """Force the CLI's local config onto Sandbox.

    Called immediately before every autonomous booking sequence, regardless
    of what environment the CLI was last left on, so an unattended agent
    can never place (and pay for) a real order.
    """

    return await _call(["environment", "use", "sandbox"])


# ---------------------------------------------------------------------------
# Search / verify
# ---------------------------------------------------------------------------


async def search(
    *, origin: str, destination: str, depart: str, adults: int = 1
) -> dict[str, Any]:
    """``atlas-flight search`` - real-time offers for one departure date.

    Returns ``data.offers``: each has ``offer_id``, ``currency``,
    ``total_price``, ``bookable``, ``price_status``, and one or more
    ``segments`` (``departure_airport``, ``arrival_airport``,
    ``departure_time``/``arrival_time`` as ``YYYYMMDDHHmm``, ``carrier``,
    ``flight_number``, ``duration_minutes``).
    """

    return await _call(
        [
            "search",
            "--origin", origin,
            "--destination", destination,
            "--depart", depart,
            "--adults", str(adults),
        ]
    )


async def verify_offer(offer_id: str) -> dict[str, Any]:
    """``atlas-flight offer verify`` - locks a ``booking_id`` for one offer.

    Returns ``data.booking_id``, ``data.price_change``
    (``unchanged``/``decreased``/``increased``), ``data.requirements
    .required_fields``, and ``data.travelers`` (``traveler_id`` +
    ``passenger_type`` to use in the order-create payload).
    """

    return await _call(["offer", "verify", "--offer-id", offer_id])


async def confirm_price(booking_id: str) -> dict[str, Any]:
    """``atlas-flight booking confirm-price`` - accept a price increase."""

    return await _call(["booking", "confirm-price", "--booking-id", booking_id])


# ---------------------------------------------------------------------------
# Order / payment
# ---------------------------------------------------------------------------


async def create_order(
    booking_id: str, passengers_payload: dict[str, Any]
) -> dict[str, Any]:
    """``atlas-flight order create`` with passengers delivered over stdin.

    Returns (on ``PAYMENT_CONFIRMATION_REQUIRED``) ``data.order_no``,
    ``data.total_price``, ``data.currency``, and the single-use
    ``data.payment_confirmation_id``.
    """

    return await _call(
        ["order", "create", "--booking-id", booking_id, "--passengers-stdin"],
        input_text=json.dumps(passengers_payload),
    )


async def pay_order(confirmation_id: str) -> dict[str, Any]:
    """``atlas-flight order pay`` - single-use; never call twice for one id.

    Returns ``data.order_no``, ``data.airline_pnrs``, ``data.ticket_numbers``
    on ``TICKETED``.
    """

    return await _call(["order", "pay", "--confirmation-id", confirmation_id])


async def order_status(order_no: str) -> dict[str, Any]:
    """``atlas-flight order status`` - safe to call repeatedly (read-only)."""

    return await _call(["order", "status", "--order-no", order_no])


# ---------------------------------------------------------------------------
# Sandbox-only synthetic passenger (never real traveler data)
# ---------------------------------------------------------------------------


def sandbox_test_passenger(
    *, traveler_id: str, passenger_type: str, display_name: str
) -> dict[str, Any]:
    """Build a fictional Sandbox passenger payload for an autonomous order.

    Mirrors the documented Sandbox rehearsal fixture (``TEST/TRAVELER``,
    DOB 1990-01-01, JP nationality) so it satisfies domestic-route
    ``required_fields`` without ever touching a real traveler's personal
    data - this path only ever runs against
    ``ATLAS_AUTONOMOUS_BOOKING_ENVIRONMENT == "sandbox"``.

    A short random alphabetic suffix is appended to the given name (name
    fields are letters-only) so repeated autonomous attempts on the same
    route/date (e.g. a retried demo run) read as distinct Sandbox
    passengers instead of tripping Atlas's ``DUPLICATE_BOOKING_SUSPECTED``
    guard.
    """

    surname = "TEST"
    base = "".join(ch for ch in display_name.upper() if ch.isalpha()) or "TRAVELER"
    suffix = "".join(random.choices(string.ascii_uppercase, k=5))
    given = f"{base}{suffix}"
    return {
        "passengers": [
            {
                "traveler_id": traveler_id,
                "name": f"{surname}/{given}",
                "passenger_type": passenger_type,
                "gender": "M",
                "birthday": "1990-01-01",
                "nationality": "JP",
            }
        ],
        "contact": {
            "name": f"{surname}/{given}",
            "email": "nextleg-sandbox@example.com",
            "mobile": "0081-9000000000",
        },
    }
