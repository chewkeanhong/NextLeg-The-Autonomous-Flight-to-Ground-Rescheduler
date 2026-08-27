"""Alibaba Cloud DashScope (Qwen) reasoning helper.

This is NextLeg's one genuine LLM call site: instead of every passenger-
facing message being a hand-written f-string, the final disruption summary
and the hotel late-check-in notice are composed by a live Qwen model call
through Alibaba Cloud's DashScope service, grounded strictly in the
structured facts the deterministic agents already computed.

Design principle: **the model never decides what happens, only how it is
explained.** All routing, pricing, and autonomy-budget decisions stay in the
deterministic agents (:mod:`app.services.agent_engine`,
:mod:`app.services.hospitality_agent`) so the well-tested rebooking logic is
never at the mercy of a model call. Every function here:

* Returns ``None`` (never raises) when ``settings.DASHSCOPE_API_KEY`` is
  unset or the call fails for any reason - callers always keep their
  existing deterministic template as the guaranteed fallback.
* Is given only the already-decided facts as JSON context and explicitly
  told not to invent bookings, prices, or times beyond that context.
"""

from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app.config import settings

logger = logging.getLogger("nextleg.ai_reasoning")


class AiReasoningUnavailable(RuntimeError):
    """Internal signal; every public function catches this and returns None."""


async def _chat(
    messages: list[dict[str, str]],
    *,
    max_tokens: int = 400,
    temperature: float = 0.4,
) -> str:
    """Call DashScope's OpenAI-compatible chat endpoint once."""

    if not settings.AI_REASONING_ENABLED:
        raise AiReasoningUnavailable("NEXTLEG_DASHSCOPE_API_KEY is not configured.")

    url = f"{settings.DASHSCOPE_BASE_URL.rstrip('/')}/chat/completions"
    headers = {
        "Authorization": f"Bearer {settings.DASHSCOPE_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.DASHSCOPE_MODEL,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
    }

    async with httpx.AsyncClient(
        timeout=settings.DASHSCOPE_TIMEOUT_SECONDS,
        # Direct call to Alibaba Cloud: never route through a system/corporate
        # proxy that happens to be set in the deployment environment.
        trust_env=False,
    ) as client:
        try:
            resp = await client.post(url, json=payload, headers=headers)
            resp.raise_for_status()
            data = resp.json()
        except httpx.HTTPError as exc:
            raise AiReasoningUnavailable(f"DashScope call failed: {exc}") from exc

    try:
        return str(data["choices"][0]["message"]["content"]).strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise AiReasoningUnavailable(
            f"Unexpected DashScope response shape: {data!r}"
        ) from exc


async def generate_passenger_notification(context: dict[str, Any]) -> str | None:
    """Compose the final, passenger-facing disruption summary via Qwen.

    ``context`` should hold only already-decided facts (delay cause/minutes,
    what was rebooked on which provider, the hotel outcome, any live Atlas
    flight-rebooking order) - never anything the model must guess.

    Returns ``None`` on any failure so the caller falls back to its
    deterministic summary template.
    """

    system = (
        "You are NextLeg, an autonomous travel-disruption assistant. Write a "
        "short message directly to a delayed passenger explaining what "
        "happened and what you already rebooked on their behalf. Warm but "
        "concise: 3-5 sentences, plain prose, no headers or bullet points. "
        "Use only the facts in the JSON context; never invent a booking, "
        "price, provider, or time that is not present there."
    )
    user = f"Context (JSON):\n{json.dumps(context, default=str)}"
    try:
        return await _chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=280,
            temperature=0.5,
        )
    except AiReasoningUnavailable as exc:
        logger.info("AI passenger notification unavailable, using fallback: %s", exc)
        return None


async def generate_hotel_message(context: dict[str, Any]) -> str | None:
    """Compose the late check-in notice sent to the hotel's front desk via Qwen.

    ``context`` carries the same facts
    :meth:`app.services.hospitality_agent.HospitalityAgent._compose_message`
    uses (guest, PNR, times, penalty breakdown, outcome) so the model cannot
    authorize a different fee than the deterministic negotiation already
    computed - it only writes the prose around those numbers.

    Returns ``None`` on any failure so the caller falls back to its
    deterministic message template.
    """

    system = (
        "You are NextLeg's autonomous hospitality agent, messaging a hotel's "
        "front desk on a guest's behalf about a flight-delay late check-in. "
        "Professional, concise business tone. State the original check-in "
        "time, the new expected arrival, and - only if the JSON context's "
        "penalty total is greater than zero - the exact fee you authorize to "
        "guarantee the room stays held; if the total is zero, say plainly "
        "that no late fee applies and ask only that the reservation remain "
        "active. If the context marks this as escalated/urgent, open with "
        "an urgent-escalation line. Use only the numbers and names given; "
        "never invent or alter a figure. Sign off as 'NextLeg Hospitality "
        "Agent (Autonomous)' with the PNR as reference."
    )
    user = f"Context (JSON):\n{json.dumps(context, default=str)}"
    try:
        return await _chat(
            [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            max_tokens=350,
            temperature=0.4,
        )
    except AiReasoningUnavailable as exc:
        logger.info("AI hotel message unavailable, using fallback: %s", exc)
        return None
