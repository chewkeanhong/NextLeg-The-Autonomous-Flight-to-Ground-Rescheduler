"""Hospitality Agent – autonomous late check-in negotiator.

This agent is triggered when a flight delay pushes a traveler's arrival past
their hotel's original check-in time. It:

1. Queries the relational DB for the hotel booking and linked user/flight.
2. Computes the minimum financial penalty (hours * hourly_rate) against a
   sequentially projected hotel arrival: the arrival of the FINAL ground
   leg from the latest transit plan plus a small lobby walking buffer
   (never the original check-in plus the flight delay).
3. Applies cost-bounded autonomy: penalties within the traveler's
   ``auto_approve_limit`` read from the SQLite user record are
   auto-approved (the database value is the strict threshold - no
   fallback); anything above pauses the agent on an ``asyncio.Event``
   and emits a ``REQUIRES_HUMAN_APPROVAL`` stream event until a human calls
   ``POST /api/agent/approve-penalty``.
4. Determines whether the new ETA exceeds the no-show deadline (escalation).
5. Constructs a professional JSON message payload for the hotel receptionist.
6. Dispatches that payload to a mock hotel notification API.

The agent minimizes traveler cost while guaranteeing the room is held.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.db_models import FlightBooking, HotelBooking, User
from app.models.schemas import (
    HotelMessagePayload,
    MockHotelResponse,
    NegotiationOutcome,
    NegotiationResult,
    PenaltyBreakdown,
)
from app.services import ai_reasoning
from app.services.approval_gate import ApprovalSuperseded, approval_gate
from app.services.agent_engine import get_latest_plan
from app.services.event_bus import event_bus

logger = logging.getLogger("nextleg.hospitality_agent")

# Malaysia Time: the hotel-facing message is rendered in the property's local
# timezone even though all persisted datetimes are normalized to UTC.
_MYT = timezone(timedelta(hours=8), name="MYT")

# Immigration buffer (minutes) between touchdown and the start of the ground
# transit chain; used only for the fallback projection when no transit plan
# exists yet.
_IMMIGRATION_BUFFER_MIN = 30

# Walking buffer (minutes) from stepping out of the final ground vehicle to
# the hotel lobby; mirrors the agent engine so the fallback projection lands
# at the same place as plan.hotel_eta.
_HOTEL_LOBBY_BUFFER_MIN = 10


def _as_aware(value: datetime) -> datetime:
    """Coerce a possibly-naive datetime to an aware one (assuming UTC).

    Clients may post a naive ISO-8601 ETA. Persisted columns always come back
    UTC-aware, so normalizing here keeps every comparison well-defined.
    """

    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _fmt_local(value: datetime) -> str:
    """Format an aware datetime in Malaysia Time for the hotel message."""

    return value.astimezone(_MYT).strftime("%Y-%m-%d %H:%M MYT")


class HospitalityAgent:
    """Autonomous agent that negotiates late check-ins with hotels."""

    def __init__(self, internal_base_url: str | None = None) -> None:
        self._base_url = (internal_base_url or settings.INTERNAL_BASE_URL).rstrip("/")

    async def negotiate_late_checkin(
        self,
        session: AsyncSession,
        hotel_booking_id: int,
        new_flight_eta: datetime,
    ) -> NegotiationResult:
        """Core negotiation logic.

        Args:
            session: Active async DB session.
            hotel_booking_id: PK of the hotel booking to negotiate for.
            new_flight_eta: The disrupted flight's updated arrival time.

        The autonomy threshold is the active user's ``auto_approve_limit``
        queried from the SQLite database - no compiled fallback or default.

        Returns:
            A :class:`NegotiationResult` containing the outcome, penalty
            breakdown, and the message payload dispatched to the hotel.

        Raises:
            ValueError: If the hotel booking or linked user/flight is not found.
        """

        # ------------------------------------------------------------------
        # 1) Fetch the hotel booking and associated user + flight records.
        # ------------------------------------------------------------------
        new_flight_eta = _as_aware(new_flight_eta)

        # A newer negotiation for this booking supersedes any execution still
        # paused on a human approval from a previous run (e.g. the traveler
        # saved a new budget and the trip was re-planned): the stale run
        # aborts quietly instead of lingering on the gate.
        approval_gate.supersede(hotel_booking_id)

        hotel = await session.get(HotelBooking, hotel_booking_id)
        if hotel is None:
            raise ValueError(
                f"HotelBooking with id={hotel_booking_id} not found."
            )

        user = await session.get(User, hotel.user_id)
        if user is None:
            raise ValueError(
                f"User with id={hotel.user_id} linked to hotel booking not found."
            )

        # Retrieve the first flight for this user (the inbound leg).
        flight_result = await session.execute(
            select(FlightBooking).where(FlightBooking.user_id == user.id).limit(1)
        )
        flight: FlightBooking | None = flight_result.scalar_one_or_none()
        flight_pnr = flight.pnr if flight else "UNKNOWN"

        # The hotel cares about when the guest reaches the PROPERTY, not when
        # the flight lands. The new hotel ETA is STRICTLY the arrival time of
        # the FINAL item in the ground-legs chain plus a small lobby walking
        # buffer - the transit engine publishes that exact projection as
        # ``plan.hotel_eta``, so trust it directly instead of re-deriving
        # from the original check-in plus the flight delay.
        plan = get_latest_plan(flight_pnr)
        if plan is not None and plan.hotel_eta is not None:
            expected_arrival = plan.hotel_eta
        else:
            # No transit plan yet: project the originally planned ground
            # chain (check-in minus flight arrival) onto the new ETA, and
            # add the lobby buffer so the projection ends at the lobby door.
            planned_ground = (
                hotel.original_check_in - flight.scheduled_arrival
                if flight is not None
                else timedelta(0)
            )
            ground_transit = max(
                planned_ground - timedelta(minutes=_IMMIGRATION_BUFFER_MIN),
                timedelta(0),
            )
            expected_arrival = (
                new_flight_eta
                + timedelta(minutes=_IMMIGRATION_BUFFER_MIN)
                + ground_transit
                + timedelta(minutes=_HOTEL_LOBBY_BUFFER_MIN)
            )

        # ------------------------------------------------------------------
        # 2) Cost Logic: compute the penalty.
        # ------------------------------------------------------------------
        penalty = self._compute_penalty(
            original_check_in=hotel.original_check_in,
            new_eta=expected_arrival,
            hourly_rate=hotel.hourly_late_penalty,
            no_show_deadline=hotel.no_show_deadline,
        )

        # ------------------------------------------------------------------
        # 2b) Cost-bounded autonomy: evaluate the penalty against the
        #     traveler's auto_approve_limit read from the SQLite user
        #     record. The database value is the strict threshold - there is
        #     no hardcoded fallback or default variable.
        # ------------------------------------------------------------------
        approval_mode = await self._evaluate_autonomy(
            trip_id=flight_pnr,
            hotel_booking_id=hotel_booking_id,
            hotel_name=hotel.hotel_name,
            guest_name=user.name,
            penalty=penalty,
            auto_approve_limit=user.auto_approve_limit,
        )

        # ------------------------------------------------------------------
        # 3) Determine outcome: APPROVED vs ESCALATED.
        # ------------------------------------------------------------------
        if penalty.exceeds_no_show_deadline:
            outcome = NegotiationOutcome.ESCALATED
            escalation_note = (
                f"URGENT: Guest {user.name} (PNR {flight_pnr}) will reach the "
                f"hotel around {_fmt_local(expected_arrival)} which is PAST the "
                f"no-show deadline of {_fmt_local(hotel.no_show_deadline)}. "
                "Immediate human intervention required to prevent automatic "
                "cancellation."
            )
        else:
            outcome = NegotiationOutcome.APPROVED
            escalation_note = None

        # ------------------------------------------------------------------
        # 4) Build the professional hotel message payload. The deterministic
        #    template is computed first as the guaranteed fallback; a live
        #    Qwen (Alibaba Cloud DashScope) call then tries to draft the same
        #    message in natural prose from the *same* penalty numbers - the
        #    model only ever rewords a decision the negotiation logic above
        #    already made, never the fee or outcome itself.
        # ------------------------------------------------------------------
        message_body = self._compose_message(
            guest_name=user.name,
            flight_pnr=flight_pnr,
            hotel_name=hotel.hotel_name,
            original_check_in=hotel.original_check_in,
            new_eta=new_flight_eta,
            expected_arrival=expected_arrival,
            penalty=penalty,
            outcome=outcome,
        )
        ai_message = await ai_reasoning.generate_hotel_message(
            {
                "guest_name": user.name,
                "flight_pnr": flight_pnr,
                "hotel_name": hotel.hotel_name,
                "original_check_in": original_check_in.isoformat()
                if (original_check_in := hotel.original_check_in)
                else None,
                "new_eta": new_flight_eta.isoformat(),
                "expected_arrival": expected_arrival.isoformat(),
                "hours_late": penalty.hours_late,
                "hourly_rate_myr": penalty.hourly_rate_myr,
                "total_penalty_myr": penalty.total_penalty_myr,
                "currency": "MYR",
                "outcome": outcome.value,
                "escalated": outcome == NegotiationOutcome.ESCALATED,
            }
        )
        if ai_message:
            message_body = ai_message
            await event_bus.publish(
                flight_pnr, "HospitalityAgent", "EXECUTE",
                "Hotel message drafted live by Qwen (Alibaba Cloud DashScope) "
                "from the negotiated penalty figures.",
                {"type": "AI_DRAFTED", "provider": "dashscope-qwen"},
            )

        hotel_message = HotelMessagePayload(
            to=hotel.contact_email,
            subject=f"Late Check-In Notification – PNR {flight_pnr}",
            guest_name=user.name,
            flight_pnr=flight_pnr,
            original_check_in=hotel.original_check_in,
            new_eta=new_flight_eta,
            penalty_authorization=penalty,
            room_hold_guarantee=True,
            message=message_body,
        )

        # ------------------------------------------------------------------
        # 5) Dispatch the payload to the mock hotel notification API.
        # ------------------------------------------------------------------
        await self._send_to_hotel(hotel_message)

        logger.info(
            "Hospitality negotiation complete: hotel_booking=%d outcome=%s penalty=MYR%.2f",
            hotel_booking_id,
            outcome.value,
            penalty.total_penalty_myr,
        )

        return NegotiationResult(
            outcome=outcome,
            hotel_booking_id=hotel_booking_id,
            hotel_name=hotel.hotel_name,
            guest_name=user.name,
            penalty=penalty,
            hotel_message=hotel_message,
            escalation_note=escalation_note,
            approval_mode=approval_mode,
        )

    async def _evaluate_autonomy(
        self,
        *,
        trip_id: str,
        hotel_booking_id: int,
        hotel_name: str,
        guest_name: str,
        penalty: PenaltyBreakdown,
        auto_approve_limit: float,
    ) -> str:
        """Cost-bounded autonomy check for a computed penalty.

        ``auto_approve_limit`` is the active user's budget queried from the
        SQLite database; it is used as-is (if the database value is 100,
        the threshold is strictly 100).

        Returns the approval mode that authorized the spend:

        * ``AUTO`` – penalty is within the traveler's database-stored
          ``auto_approve_limit``; the action is logged and the negotiation
          proceeds without interruption.
        * ``HUMAN_APPROVED`` – penalty exceeds the limit; the agent emits a
          ``REQUIRES_HUMAN_APPROVAL`` event and pauses on an
          :class:`asyncio.Event` until ``POST /api/agent/approve-penalty``
          releases it.
        """

        limit = float(auto_approve_limit)
        cost = penalty.total_penalty_myr

        if cost <= limit:
            await event_bus.publish(
                trip_id,
                "HospitalityAgent",
                "EXECUTE",
                f"Penalty MYR {cost:.2f} is within the MYR {limit:.2f} "
                f"auto-approve limit stored for {guest_name} in the "
                "traveler database - auto-approved without human review.",
                {"type": "AUTO_APPROVED", "penalty_amount": cost,
                 "hotel_name": hotel_name, "limit": limit,
                 "limit_source": "USER_DB"},
            )
            logger.info(
                "Autonomy check: MYR %.2f <= MYR %.2f limit -> AUTO (hotel_booking=%d)",
                cost, limit, hotel_booking_id,
            )
            return "AUTO"

        # Over budget: pause execution and escalate to a human.
        await event_bus.publish(
            trip_id,
            "HospitalityAgent",
            "ALERT",
            f"Penalty MYR {cost:.2f} exceeds the MYR {limit:.2f} "
            f"auto-approve limit stored for {guest_name} in the traveler "
            f"database - pausing execution and requesting human approval "
            f"from {hotel_name}.",
            {
                "type": "REQUIRES_HUMAN_APPROVAL",
                "penalty_amount": cost,
                "hotel_name": hotel_name,
                "hotel_booking_id": hotel_booking_id,
                "currency": "MYR",
                "limit": limit,
                "limit_source": "USER_DB",
            },
        )
        logger.info(
            "Autonomy check: MYR %.2f > MYR %.2f limit -> awaiting human "
            "approval (hotel_booking=%d)",
            cost, limit, hotel_booking_id,
        )

        gate = approval_gate.request_approval(
            hotel_booking_id,
            trip_id=trip_id,
            hotel_name=hotel_name,
            penalty_amount=cost,
            currency="MYR",
            limit=limit,
        )
        await gate.event.wait()  # Paused until the human approves.
        if gate.superseded:
            # Woken by a newer negotiation, not by a human decision.
            raise ApprovalSuperseded(
                f"Negotiation for hotel booking {hotel_booking_id} was "
                "superseded by a newer run."
            )

        await event_bus.publish(
            trip_id,
            "HospitalityAgent",
            "EXECUTE",
            f"Human approval received for MYR {cost:.2f} - resuming "
            f"negotiation with {hotel_name}.",
            {"type": "HUMAN_APPROVED", "penalty_amount": cost,
             "hotel_name": hotel_name},
        )
        return "HUMAN_APPROVED"

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_penalty(
        *,
        original_check_in: datetime,
        new_eta: datetime,
        hourly_rate: float,
        no_show_deadline: datetime,
    ) -> PenaltyBreakdown:
        """Calculate the minimum penalty and check deadline breach."""

        delta = new_eta - original_check_in
        hours_late = max(delta.total_seconds() / 3600, 0.0)
        # Round up to the nearest hour (hotels charge in whole/half hours).
        hours_late_rounded = math.ceil(hours_late * 2) / 2  # nearest 0.5h
        total = round(hours_late_rounded * hourly_rate, 2)
        exceeds = new_eta > no_show_deadline

        return PenaltyBreakdown(
            hours_late=hours_late_rounded,
            hourly_rate_myr=hourly_rate,
            total_penalty_myr=total,
            exceeds_no_show_deadline=exceeds,
        )

    @staticmethod
    def _compose_message(
        *,
        guest_name: str,
        flight_pnr: str,
        hotel_name: str,
        original_check_in: datetime,
        new_eta: datetime,
        expected_arrival: datetime,
        penalty: PenaltyBreakdown,
        outcome: NegotiationOutcome,
    ) -> str:
        """Compose a professional notification message for the hotel."""

        urgency = (
            "URGENT ESCALATION"
            if outcome == NegotiationOutcome.ESCALATED
            else "NOTIFICATION"
        )

        # An ETA at or before the original check-in incurs no fee, so the
        # message must not "authorize" a zero-value payment.
        if penalty.hours_late <= 0:
            headline = "ARRIVAL TIME UPDATE"
            cost_lines = (
                f"  • Delay:             none – guest arrives on or before "
                "the original check-in time\n"
                f"  • Applicable Fee:    MYR 0.00 (no late fee due)\n\n"
            )
            authorization = (
                "No late check-in fee is payable. We simply ask that the "
                "reservation remain active as booked.\n\n"
            )
        else:
            headline = f"{urgency}: LATE CHECK-IN"
            cost_lines = (
                f"  • Delay:             {penalty.hours_late:.1f} hour(s)\n"
                f"  • Computed Penalty:  MYR {penalty.total_penalty_myr:.2f} "
                f"({penalty.hours_late:.1f}h × MYR {penalty.hourly_rate_myr:.2f}/h)\n\n"
            )
            authorization = (
                f"We hereby authorize payment of the late check-in fee of "
                f"MYR {penalty.total_penalty_myr:.2f} to guarantee the room is held.\n\n"
            )

        return (
            f"--- {headline} ---\n\n"
            f"Dear Front Desk Team at {hotel_name},\n\n"
            f"This is an automated notification from NextLeg Travel AI on behalf of "
            f"our guest, {guest_name}.\n\n"
            f"Due to a verified flight delay (PNR: {flight_pnr}), the guest's "
            f"arrival has been rescheduled.\n\n"
            f"  • Original Check-In: {_fmt_local(original_check_in)}\n"
            f"  • Updated Flight ETA: {_fmt_local(new_eta)}\n"
            f"  • Expected at hotel: {_fmt_local(expected_arrival)}\n"
            f"{cost_lines}"
            f"{authorization}"
            f"Please confirm the reservation remains active. If further action is "
            f"required, kindly respond to this channel.\n\n"
            f"Regards,\n"
            f"NextLeg Hospitality Agent (Autonomous)\n"
            f"Reference: {flight_pnr}"
        )

    async def _send_to_hotel(self, payload: HotelMessagePayload) -> MockHotelResponse:
        """POST the message payload to the mock hotel notification API."""

        async with httpx.AsyncClient(
            base_url=self._base_url,
            timeout=settings.DOWNSTREAM_TIMEOUT_SECONDS,
            # Loopback call: never route through a system/corporate proxy.
            trust_env=False,
        ) as client:
            resp = await client.post(
                "/api/mock/hotel/notify",
                json=payload.model_dump(mode="json"),
            )
            resp.raise_for_status()
            return MockHotelResponse(**resp.json())


#: Shared agent instance used by the router.
hospitality_agent = HospitalityAgent()
