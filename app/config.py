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


#: Singleton settings instance imported across the app.
settings = Settings()
