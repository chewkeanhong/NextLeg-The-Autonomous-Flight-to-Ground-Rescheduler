"""Real-time agent thought-trace streaming endpoints.

Two transports are offered over the same :data:`event_bus`:

* WebSocket  ``/api/ws/trip-stream/{trip_id}``  - the primary bidirectional
  channel for the frontend.
* SSE (GET)  ``/api/events/trip-stream/{trip_id}`` - a curl-friendly fallback
  using ``text/event-stream``.

Both replay any buffered history first, then forward live events until the
terminal ``DONE`` phase (or the client disconnects).
"""

from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse

from app.services.environment_simulation import arm_on_first_connect
from app.services.event_bus import PHASE_DONE, TripEvent, event_bus

logger = logging.getLogger("nextleg.events")

router = APIRouter(prefix="/api", tags=["events"])

# How long to wait on the queue before re-checking client liveness (SSE).
_POLL_TIMEOUT_SECONDS = 15.0


def _as_json(event: TripEvent) -> str:
    """Serialize an event to a compact JSON string (datetimes -> ISO)."""

    return event.model_dump_json()


@router.websocket("/ws/trip-stream/{trip_id}")
async def trip_stream_ws(websocket: WebSocket, trip_id: str) -> None:
    """Stream agent thought traces for ``trip_id`` over a WebSocket."""

    await websocket.accept()
    queue = event_bus.subscribe(trip_id)
    logger.info("WebSocket subscribed to trip=%s", trip_id)
    # A viewer is now actually watching: start (or confirm already-started)
    # the countdown to the first forced disruption from THIS moment, not
    # from whenever the backend process happened to boot. No-op for any
    # trip but the single active demo one, or once already armed/disrupted.
    arm_on_first_connect(trip_id)
    finished = False
    try:
        # 1) Replay buffered history so late-joining clients see the full trace.
        #    A replayed DONE must NOT close the socket: the client would just
        #    reconnect and re-replay forever. Only a *live* DONE terminates.
        for event in event_bus.get_history(trip_id):
            await websocket.send_text(_as_json(event))

        # Tell the client the replay is over so it can stop tagging incoming
        # frames as replayed (replayed disruptions never raise the modal).
        await websocket.send_text('{"control": "REPLAY_END"}')

        # 2) Forward live events until the loop signals completion.
        while not finished:
            event = await queue.get()
            await websocket.send_text(_as_json(event))
            if event.phase == PHASE_DONE:
                break
    except WebSocketDisconnect:
        logger.info("WebSocket client disconnected from trip=%s", trip_id)
    finally:
        event_bus.unsubscribe(trip_id, queue)
        try:
            await websocket.close()
        except RuntimeError:  # pragma: no cover - already closed
            pass


@router.get("/events/trip-stream/{trip_id}", summary="SSE agent trace stream")
async def trip_stream_sse(trip_id: str, request: Request) -> StreamingResponse:
    """Stream agent thought traces for ``trip_id`` as Server-Sent Events."""

    async def event_generator():
        queue = event_bus.subscribe(trip_id)
        logger.info("SSE subscribed to trip=%s", trip_id)
        arm_on_first_connect(trip_id)
        finished = False
        try:
            # Replay buffered history first.
            for event in event_bus.get_history(trip_id):
                yield f"event: {event.phase}\ndata: {_as_json(event)}\n\n"
                if event.phase == PHASE_DONE:
                    finished = True

            # Then live events, polling so we can detect client disconnects.
            while not finished:
                if await request.is_disconnected():
                    break
                try:
                    event = await asyncio.wait_for(
                        queue.get(), timeout=_POLL_TIMEOUT_SECONDS
                    )
                except asyncio.TimeoutError:
                    # Heartbeat comment keeps intermediaries from timing out.
                    yield ": keep-alive\n\n"
                    continue
                yield f"event: {event.phase}\ndata: {_as_json(event)}\n\n"
                if event.phase == PHASE_DONE:
                    break
        finally:
            event_bus.unsubscribe(trip_id, queue)

    headers = {
        "Cache-Control": "no-cache",
        "Connection": "keep-alive",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(
        event_generator(), media_type="text/event-stream", headers=headers
    )
