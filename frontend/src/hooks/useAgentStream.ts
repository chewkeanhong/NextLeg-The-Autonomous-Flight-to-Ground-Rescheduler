import { useCallback, useEffect, useRef, useState } from "react";
import { buildWsUrl } from "../config";
import { getPendingApproval } from "../lib/api";
import type {
  ConnectionStatus,
  HumanApprovalRequest,
  TripEvent,
} from "../types";
import { REQUIRES_HUMAN_APPROVAL } from "../types";

/**
 * Local-only fields added to each event as it is ingested by the UI. The
 * backend supplies `timestamp`, but we also stamp arrival time so ordering is
 * stable even if server clocks drift.
 */
export interface StreamEvent extends TripEvent {
  /** Monotonic id local to this session (handles seq resets across runs). */
  localId: number;
  /** Client-side arrival time (ISO string). */
  receivedAt: string;
  /**
   * True when the frame arrived during the post-connect history replay.
   * Replayed disruptions must not re-trigger the emergency modal.
   */
  replayed: boolean;
}

export interface UseAgentStream {
  events: StreamEvent[];
  status: ConnectionStatus;
  /** Manually (re)open the socket. */
  connect: () => void;
  /** Clear the terminal buffer. */
  clear: () => void;
  /**
   * Set when the Hospitality Agent pauses on a penalty above its autonomy
   * budget (a REQUIRES_HUMAN_APPROVAL event). Drives the approval modal.
   */
  pendingApproval: HumanApprovalRequest | null;
  /** Clear the pending approval (after the human approved & paid). */
  resolveApproval: () => void;
}

const RECONNECT_DELAY_MS = 1500;

/**
 * Subscribe to the backend agent event stream for a given trip.
 *
 * Opens a WebSocket to `/api/ws/trip-stream/{tripId}` and appends every parsed
 * JSON message to an in-memory buffer. The backend closes the socket once a
 * loop finishes (a `DONE` phase event is emitted first); this hook transparently
 * reconnects so the next simulation run streams into the same terminal.
 */
export function useAgentStream(tripId: string): UseAgentStream {
  const [events, setEvents] = useState<StreamEvent[]>([]);
  const [status, setStatus] = useState<ConnectionStatus>("idle");
  const [pendingApproval, setPendingApproval] =
    useState<HumanApprovalRequest | null>(null);

  const socketRef = useRef<WebSocket | null>(null);
  const reconnectTimer = useRef<number | null>(null);
  const localIdRef = useRef(0);
  // The backend closes the socket after DONE and this hook reconnects; on
  // reconnect the server replays its buffered history. Dedupe by (seq,
  // timestamp) so replayed events neither duplicate the terminal nor re-arm
  // the disruption modal after it was acknowledged.
  const seenRef = useRef<Map<string, true>>(new Map());
  // True between socket open and the server's REPLAY_END control frame.
  const replayingRef = useRef(true);
  // Guards against reconnect loops after intentional teardown (unmount).
  const disposedRef = useRef(false);

  const clear = useCallback(() => setEvents([]), []);
  const resolveApproval = useCallback(() => setPendingApproval(null), []);

  // Definitive "is anything genuinely still paused?" check - catches a
  // REQUIRES_HUMAN_APPROVAL request this client never saw live: it was on
  // a different page (e.g. Settings) when a profile-change re-plan
  // produced it, so the event only ever exists as replayed history, which
  // deliberately never reopens the modal on its own (the request it refers
  // to might already be resolved). Run once per (re)connect, after replay
  // has settled, so a genuinely open request still gets surfaced.
  const checkPendingApproval = useCallback(async () => {
    try {
      const pending = await getPendingApproval(tripId);
      if (!disposedRef.current && pending) setPendingApproval(pending);
    } catch {
      // Best-effort: if the check itself fails, we simply fall back to
      // whatever the live event stream provides - never let this break
      // the connection.
    }
  }, [tripId]);

  const appendEvent = useCallback((raw: unknown, replayed: boolean) => {
    // Tolerate malformed frames without tearing the stream down.
    if (!raw || typeof raw !== "object") return;
    const evt = raw as TripEvent;

    // Skip replayed history frames (same seq + same publish timestamp).
    const key = `${evt.seq}|${evt.timestamp}`;
    if (seenRef.current.has(key)) return;
    if (seenRef.current.size > 2000) {
      // Prune oldest keys so long sessions do not grow unbounded.
      const first = seenRef.current.keys().next().value;
      if (first !== undefined) seenRef.current.delete(first);
    }
    seenRef.current.set(key, true);

    // Cost-bounded autonomy: surface the human-approval request as a modal.
    // Replayed history must NEVER re-open the modal: the paused execution it
    // refers to may already be resolved, and approving it would 404.
    const data = evt.data as Partial<HumanApprovalRequest> | undefined;
    if (!replayed && data?.type === REQUIRES_HUMAN_APPROVAL) {
      setPendingApproval({
        type: REQUIRES_HUMAN_APPROVAL,
        penalty_amount: Number(data.penalty_amount ?? 0),
        hotel_name: String(data.hotel_name ?? "Unknown hotel"),
        hotel_booking_id: Number(data.hotel_booking_id ?? -1),
        currency: data.currency,
        limit: data.limit,
      });
    }

    // A terminal DONE means the pipeline (including any paused negotiation)
    // has completed; a stale approval modal from an earlier run must not
    // linger (e.g. a re-plan auto-approved the hotel under a new budget).
    if (evt.phase === "DONE") setPendingApproval(null);

    setEvents((prev) => [
      ...prev,
      {
        ...evt,
        localId: (localIdRef.current += 1),
        receivedAt: new Date().toISOString(),
        replayed,
      },
    ]);
  }, []);

  const connect = useCallback(() => {
    // Avoid stacking sockets.
    if (
      socketRef.current &&
      (socketRef.current.readyState === WebSocket.OPEN ||
        socketRef.current.readyState === WebSocket.CONNECTING)
    ) {
      return;
    }

    setStatus("connecting");
    const ws = new WebSocket(buildWsUrl(tripId));
    socketRef.current = ws;

    ws.onopen = () => {
      // The server replays buffered history first, then sends REPLAY_END.
      replayingRef.current = true;
      // Fallback for backends without the REPLAY_END frame: never stay
      // stuck in "replaying" (which would suppress live disruption modals).
      window.setTimeout(() => {
        replayingRef.current = false;
        void checkPendingApproval();
      }, 2000);
      setStatus("open");
    };

    ws.onmessage = (ev) => {
      try {
        const parsed = JSON.parse(ev.data as string) as {
          control?: string;
        };
        if (parsed.control === "REPLAY_END") {
          replayingRef.current = false;
          void checkPendingApproval();
          return;
        }
        appendEvent(parsed, replayingRef.current);
      } catch {
        // Ignore non-JSON keep-alive frames.
      }
    };

    ws.onerror = () => setStatus("error");

    ws.onclose = () => {
      socketRef.current = null;
      if (disposedRef.current) return;
      setStatus("closed");
      // Auto-reconnect so a fresh simulation run re-streams into the terminal.
      reconnectTimer.current = window.setTimeout(() => {
        if (!disposedRef.current) connect();
      }, RECONNECT_DELAY_MS);
    };
  }, [tripId, appendEvent, checkPendingApproval]);

  useEffect(() => {
    disposedRef.current = false;
    // A new trip starts with a clean slate (no stale approval modal).
    setPendingApproval(null);
    connect();
    return () => {
      disposedRef.current = true;
      if (reconnectTimer.current) window.clearTimeout(reconnectTimer.current);
      socketRef.current?.close();
      socketRef.current = null;
    };
    // Reconnect from scratch if the trip changes.
  }, [connect]);

  return { events, status, connect, clear, pendingApproval, resolveApproval };
}
