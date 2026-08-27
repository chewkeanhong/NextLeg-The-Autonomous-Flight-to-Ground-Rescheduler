"""Agent state & memory schema for the NextLeg decision engine.

:class:`PassengerTripState` is the single mutable "working memory" object the
autonomous agents read from and write to during a disruption. It bundles the
passenger profile, the monitored flight leg, the downstream ground bookings, and
an append-only :class:`AgentAction` log that records every autonomous decision
(with a timestamp and human-readable reasoning) for full auditability.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.flight import FlightStatus


def _utcnow() -> datetime:
    """Timezone-aware UTC now (module-local so it is easy to monkeypatch)."""

    return datetime.now(timezone.utc)


class PassengerProfile(BaseModel):
    """Traveler identity and preferences relevant to rebooking decisions."""

    passenger_id: str = Field(..., description="Stable passenger identifier.")
    name: str = Field(..., description="Passenger display name.")
    contact: str = Field(..., description="Email/phone used for alerts.")
    student: bool = Field(
        False, description="Student status (may unlock concession fares)."
    )
    luggage_count: int = Field(
        0, ge=0, description="Checked bags; drives the baggage-claim buffer."
    )


class FlightLegState(BaseModel):
    """The monitored flight leg and its current disruption metrics."""

    flight_number: str
    pnr: str
    origin: str = Field("", description="Origin airport code.")
    destination: str = Field(
        "", description="Destination airport code (drives corridor rules)."
    )
    scheduled_arrival: datetime
    estimated_arrival: datetime
    delay_minutes: int = Field(0, ge=0)
    status: FlightStatus = FlightStatus.ON_TIME


class GrabBookingState(BaseModel):
    """Downstream ride-hailing booking with its scheduled pickup window."""

    booking_id: str
    pickup_window_start: datetime
    pickup_window_end: datetime
    pickup_location: str


class KTMBookingState(BaseModel):
    """Downstream rail booking with train number, time, and fare class."""

    ticket_id: str
    train_number: str
    departure_time: datetime
    ticket_class: str
    origin: str
    destination: str


class ConnectingFlightState(BaseModel):
    """A booked onward flight the passenger must connect to at arrival.

    Distinct from the ground legs (:class:`GrabBookingState`,
    :class:`KTMBookingState`): this is a second *flight* segment. When the
    inbound delay eats into the minimum connection time,
    :class:`app.services.agent_engine.FlightRebookingAgent` autonomously
    rebooks it through the real (Sandbox) Atlas Flight Booking API rather
    than the ground-transit mock providers.
    """

    booking_ref: str = Field(..., description="Internal reference for this leg.")
    flight_number: str
    origin: str = Field(..., description="Connecting airport (== inbound arrival).")
    destination: str
    scheduled_departure: datetime
    passenger_display_name: str = "Traveler"


class FlightRebookingResult(BaseModel):
    """Outcome of an autonomous, live Atlas connecting-flight rebooking."""

    triggered: bool = Field(
        False, description="True once the missed-connection check fired."
    )
    outcome: str = Field(
        "NOT_TRIGGERED",
        description="NOT_TRIGGERED | BOOKED | UNAVAILABLE | FAILED.",
    )
    reasoning: str = ""
    new_flight_number: str | None = None
    new_departure: datetime | None = None
    new_arrival: datetime | None = None
    price: float | None = None
    currency: str | None = None
    #: Fields populated only on a real, live Atlas Sandbox booking - proof
    #: this was not a mock call.
    atlas_order_no: str | None = None
    atlas_airline_pnr: str | None = None
    atlas_ticket_number: str | None = None


class AgentAction(BaseModel):
    """A single autonomous decision recorded in the trip's action log."""

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "timestamp": "2026-09-04T02:35:11+00:00",
                "agent": "TransitCalculatorAgent",
                "action": "COMPUTE_BUFFER",
                "reasoning": (
                    "45m immigration + 30m baggage (2 bags) => ground-ready "
                    "at 13:45; earliest KTM after transfer at 15:15."
                ),
                "data": {"ground_ready": "2026-09-04T13:45:00+09:00"},
            }
        }
    )

    timestamp: datetime = Field(default_factory=_utcnow)
    agent: str = Field(..., description="Which agent made the decision.")
    action: str = Field(..., description="Machine-readable action code.")
    reasoning: str = Field(..., description="Why the agent took this action.")
    data: dict[str, Any] = Field(
        default_factory=dict, description="Structured context for the action."
    )


class PassengerTripState(BaseModel):
    """The agent's working memory for one passenger trip."""

    model_config = ConfigDict(use_enum_values=False)

    trip_id: str = Field(..., description="Correlation id (defaults to the PNR).")
    created_at: datetime = Field(default_factory=_utcnow)

    passenger: PassengerProfile
    flight: FlightLegState
    grab: GrabBookingState | None = None
    ktm: KTMBookingState | None = None
    connecting_flight: ConnectingFlightState | None = Field(
        None,
        description=(
            "Booked onward flight at the arrival airport, if any. Presence "
            "of this field is what makes FlightRebookingAgent evaluate a "
            "missed-connection rebooking through the real Atlas API."
        ),
    )
    flight_rebooking: FlightRebookingResult | None = Field(
        None, description="Result of the FlightRebookingAgent, once it runs."
    )

    action_log: list[AgentAction] = Field(
        default_factory=list,
        description="Append-only log of autonomous decisions.",
    )
    final_status: str = Field(
        "PENDING",
        description="HEALED, PARTIAL, NO_ACTION, or FAILED once the loop ends.",
    )
    passenger_notification: str | None = Field(
        None,
        description=(
            "Final passenger-facing summary. Generated live by Qwen "
            "(Alibaba Cloud DashScope) when configured, else a "
            "deterministic template - see app.services.ai_reasoning."
        ),
    )

    def log_action(
        self,
        agent: str,
        action: str,
        reasoning: str,
        data: dict[str, Any] | None = None,
    ) -> AgentAction:
        """Append an :class:`AgentAction` and return it for convenience."""

        entry = AgentAction(
            agent=agent,
            action=action,
            reasoning=reasoning,
            data=data or {},
        )
        self.action_log.append(entry)
        return entry
