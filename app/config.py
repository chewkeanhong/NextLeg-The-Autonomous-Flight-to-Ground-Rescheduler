"""Runtime configuration for the NextLeg service.

Values are sourced from environment variables so the same image can run in the
local sandbox or a cloud deployment. We intentionally avoid a hard dependency on
``pydantic-settings`` to keep the requirement surface small (fastapi, uvicorn,
httpx, pydantic only).
"""

from __future__ import annotations

import os


class Settings:
    """Immutable-ish application settings resolved from the environment."""

    #: Human-readable service name surfaced in the OpenAPI docs.
    APP_NAME: str = os.getenv("NEXTLEG_APP_NAME", "NextLeg Orchestrator")

    #: Semantic version reported by the health endpoint.
    APP_VERSION: str = os.getenv("NEXTLEG_APP_VERSION", "0.1.0")

    #: Base URL the orchestrator uses to reach its own mock transit endpoints.
    #: When triggering the Grab/KTM rebooking "agents" we make real async HTTP
    #: calls, so this must point at the running server (default: local uvicorn).
    INTERNAL_BASE_URL: str = os.getenv(
        "NEXTLEG_INTERNAL_BASE_URL", "http://127.0.0.1:8000"
    )

    #: A flight delay strictly greater than this many minutes triggers an
    #: autonomous ground-transit repair.
    DELAY_THRESHOLD_MINUTES: int = int(
        os.getenv("NEXTLEG_DELAY_THRESHOLD_MINUTES", "30")
    )

    #: Timeout (seconds) applied to each downstream async HTTP call.
    DOWNSTREAM_TIMEOUT_SECONDS: float = float(
        os.getenv("NEXTLEG_DOWNSTREAM_TIMEOUT_SECONDS", "10")
    )

    # ------------------------------------------------------------------
    # Cost-bounded autonomy (human-in-the-loop trust system)
    # ------------------------------------------------------------------

    #: Maximum late check-in penalty (MYR) the Hospitality Agent may approve
    #: autonomously. Anything above this pauses the agent and escalates to a
    #: human via the REQUIRES_HUMAN_APPROVAL stream event.
    AUTONOMY_PENALTY_LIMIT_MYR: float = float(
        os.getenv("NEXTLEG_AUTONOMY_PENALTY_LIMIT_MYR", "50")
    )

    # ------------------------------------------------------------------
    # Autonomous environment simulator (APScheduler background worker)
    # ------------------------------------------------------------------

    #: Enable the autonomous disruption simulator on application startup.
    SIMULATION_ENABLED: bool = os.getenv(
        "NEXTLEG_SIMULATION_ENABLED", "true"
    ).lower() in {"1", "true", "yes", "on"}

    #: Interval (seconds) between environment scans of active FlightBookings.
    SIMULATION_SCAN_INTERVAL_SECONDS: int = int(
        os.getenv("NEXTLEG_SIMULATION_SCAN_INTERVAL_SECONDS", "60")
    )

    #: Delay (seconds) after startup before the first (forced) scan fires.
    #: Gives demos a clean, on-time dashboard before the first disruption.
    SIMULATION_FIRST_SCAN_DELAY_SECONDS: int = int(
        os.getenv("NEXTLEG_SIMULATION_FIRST_SCAN_DELAY_SECONDS", "30")
    )

    #: Probability that an eligible booking is disrupted on any given scan.
    #: Kept below 1.0 so scans visibly "reason" before acting during demos.
    SIMULATION_DISRUPTION_PROBABILITY: float = float(
        os.getenv("NEXTLEG_SIMULATION_DISRUPTION_PROBABILITY", "0.6")
    )

    #: Watched trip PNR. The demo ships a single trip and the environment
    #: simulator targets it directly (see ACTIVE_TRIP_PNR in
    #: environment_simulation.py); kept as env config for parity with the
    #: frontend's watched TRIP_ID.
    SIMULATION_FIRST_PNR: str = os.getenv(
        "NEXTLEG_SIMULATION_FIRST_PNR", "ATLASKL1"
    )

    #: Range (minutes) for the randomly generated arrival delay.
    SIMULATION_DELAY_MIN_MINUTES: int = int(
        os.getenv("NEXTLEG_SIMULATION_DELAY_MIN_MINUTES", "45")
    )
    SIMULATION_DELAY_MAX_MINUTES: int = int(
        os.getenv("NEXTLEG_SIMULATION_DELAY_MAX_MINUTES", "120")
    )

    # ------------------------------------------------------------------
    # Atlas Flight Booking CLI (real, live Atlas API integration)
    # ------------------------------------------------------------------
    # When a disruption is severe enough to break a passenger's onward flight
    # connection, the FlightRebookingAgent shells out to the real
    # `atlas-flight` CLI (search -> verify -> order create -> pay) instead of
    # the in-memory sandbox used for ground-transit legs. This is genuine,
    # live Atlas API traffic - not a mock.

    #: Executable name/path for the Atlas Flight Booking CLI. Defaults to
    #: relying on PATH (``uv tool install atlas-flight-booking`` puts it
    #: there). Override with an absolute path if the CLI is not on PATH for
    #: the process running uvicorn.
    ATLAS_FLIGHT_CLI_PATH: str = os.getenv("NEXTLEG_ATLAS_FLIGHT_CLI_PATH", "atlas-flight")

    #: Timeout (seconds) for a single Atlas CLI invocation. ``order pay`` can
    #: itself poll ticketing status for up to 120s per the CLI contract, so
    #: this stays generous; the call runs off the event loop thread
    #: (asyncio.to_thread) so a slow call never blocks other requests.
    ATLAS_CLI_TIMEOUT_SECONDS: float = float(
        os.getenv("NEXTLEG_ATLAS_CLI_TIMEOUT_SECONDS", "150")
    )

    #: Master switch for the live Atlas rebooking capability. When the CLI is
    #: missing, unauthorized, or this is False, the FlightRebookingAgent
    #: degrades to an ALERT event instead of raising - a demo never crashes
    #: because Atlas access is unavailable at that moment.
    ATLAS_LIVE_BOOKING_ENABLED: bool = os.getenv(
        "NEXTLEG_ATLAS_LIVE_BOOKING_ENABLED", "true"
    ).lower() in {"1", "true", "yes", "on"}

    #: Safety rail: the FlightRebookingAgent forces the CLI onto this
    #: environment before every autonomous search/order/pay sequence, no
    #: matter what the CLI was last left on. An autonomous agent must never
    #: be able to spend real money without a human in the loop, so this
    #: stays "sandbox" - it is intentionally not read from the environment.
    ATLAS_AUTONOMOUS_BOOKING_ENVIRONMENT: str = "sandbox"

    #: Minimum connection time (minutes) a passenger needs at the connecting
    #: airport. If the disrupted arrival leaves less than this before a
    #: booked onward flight's departure, the connection is considered missed
    #: and the FlightRebookingAgent searches for a replacement.
    MIN_CONNECTION_MINUTES: int = int(
        os.getenv("NEXTLEG_MIN_CONNECTION_MINUTES", "60")
    )

    # ------------------------------------------------------------------
    # Alibaba Cloud DashScope (Qwen) - genuine LLM reasoning
    # ------------------------------------------------------------------
    # Used to generate passenger-facing explanations and the hotel late
    # check-in message. Optional: when no API key is configured (or the call
    # fails), every caller falls back to the existing deterministic
    # f-string templates, so the app never depends on it to function.

    #: DashScope API key. Get one from the Alibaba Cloud Model Studio
    #: console (free tier / hackathon credits). Leave unset to run without
    #: live LLM reasoning.
    DASHSCOPE_API_KEY: str = os.getenv("NEXTLEG_DASHSCOPE_API_KEY", "")

    #: OpenAI-compatible DashScope endpoint. Use the CN base URL
    #: (https://dashscope.aliyuncs.com/compatible-mode/v1) instead if your
    #: key was issued in the China region.
    DASHSCOPE_BASE_URL: str = os.getenv(
        "NEXTLEG_DASHSCOPE_BASE_URL",
        "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    )

    #: Qwen model id used for reasoning calls.
    DASHSCOPE_MODEL: str = os.getenv("NEXTLEG_DASHSCOPE_MODEL", "qwen-plus")

    #: Timeout (seconds) for a single DashScope call.
    DASHSCOPE_TIMEOUT_SECONDS: float = float(
        os.getenv("NEXTLEG_DASHSCOPE_TIMEOUT_SECONDS", "20")
    )

    @property
    def AI_REASONING_ENABLED(self) -> bool:
        """True once a DashScope key is configured."""

        return bool(self.DASHSCOPE_API_KEY)

    # ------------------------------------------------------------------
    # Ground-transit routing (real driving distance/duration)
    # ------------------------------------------------------------------
    # Used only for the road (Grab) legs of a ground-transit plan - see
    # app/services/routing.py for why the KTM rail legs deliberately do not
    # use this. The public OSRM demo server needs no API key.

    #: Master switch. When False, every routing call short-circuits to
    #: `None` and callers fall back to their fixed-buffer estimate - the
    #: same degrade path a network failure would take.
    GROUND_ROUTING_ENABLED: bool = os.getenv(
        "NEXTLEG_GROUND_ROUTING_ENABLED", "true"
    ).lower() in {"1", "true", "yes", "on"}

    #: Timeout (seconds) for a single OSRM request.
    GROUND_ROUTING_TIMEOUT_SECONDS: float = float(
        os.getenv("NEXTLEG_GROUND_ROUTING_TIMEOUT_SECONDS", "8")
    )


#: Singleton settings instance imported across the app.
settings = Settings()
