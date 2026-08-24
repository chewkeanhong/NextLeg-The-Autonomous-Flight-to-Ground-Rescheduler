"""In-memory traveler configuration set from the dashboard Settings page.

The Settings page posts the active traveler profile (profile class + hotel
penalty autonomy budget); the autonomous pipeline consults these overrides on
every run so the demo reflects the configured behavior without a restart.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class TravelerPrefs:
    """Latest configuration saved from the dashboard (None = not configured)."""

    traveler_type: str | None = None
    auto_approve_limit: float | None = None


_prefs = TravelerPrefs()

#: Map the frontend profile classes onto backend traveler_type semantics.
#: family_trip stays distinct so the agents can apply family-specific rules
#: (spacious ride tier, transfer-averse mode selection).
_BACKEND_TYPE_BY_PROFILE = {
    "standard_leisure": "standard",
    "business_executive": "business",
    "student": "student",
    "family_trip": "family_trip",
}


def update_prefs(
    *,
    traveler_type: str | None = None,
    auto_approve_limit: float | None = None,
) -> TravelerPrefs:
    """Apply a partial configuration update and return the effective prefs."""

    if traveler_type is not None:
        _prefs.traveler_type = traveler_type
    if auto_approve_limit is not None:
        _prefs.auto_approve_limit = auto_approve_limit
    return _prefs


def get_prefs() -> TravelerPrefs:
    """Current effective configuration (never None object, fields may be)."""

    return _prefs


def effective_backend_traveler_type() -> str | None:
    """Backend traveler_type for the configured profile, or None if unset."""

    if _prefs.traveler_type is None:
        return None
    return _BACKEND_TYPE_BY_PROFILE.get(_prefs.traveler_type, "standard")
