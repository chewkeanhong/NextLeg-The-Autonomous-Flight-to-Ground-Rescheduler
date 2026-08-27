// Thin typed REST client for the NextLeg backend.

import { API_BASE } from "../config";
import type {
  ApprovePenaltyResponse,
  FlightStatusResponse,
  HumanApprovalRequest,
  Itinerary,
  SimulateDisruptionRequest,
  SimulationAck,
} from "../types";

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!res.ok) {
    const detail = await res.text().catch(() => res.statusText);
    throw new Error(`${res.status} ${res.statusText}: ${detail}`);
  }
  return (await res.json()) as T;
}

/** Fetch the current flight status for a PNR. */
export function getFlightStatus(pnr: string): Promise<FlightStatusResponse> {
  return request<FlightStatusResponse>(
    `/api/flights/${encodeURIComponent(pnr)}/status`
  );
}

/**
 * Fetch the active traveler's complete multi-modal itinerary (flight, Grab
 * pickup, KTM rail connection and hotel booking) for the initial dashboard
 * render.
 */
export function getItinerary(userId: number): Promise<Itinerary> {
  return request<Itinerary>(`/api/itinerary/${userId}`);
}

/**
 * Trigger the autonomous agent loop. We default to wait=false so the resulting
 * agent actions flow into the WebSocket stream in real time.
 *
 * NOTE: this is the low-level, cause-less trigger (kept for tooling). For the
 * dashboard's "Simulate Disruption" button, prefer
 * {@link triggerEnvironmentScan} - it runs the same environmental-reasoning
 * step (a cause like "Severe thunderstorm...", a randomized delay) as the
 * autonomous background scan, just on demand instead of on a timer.
 */
export function simulateDisruption(
  body: SimulateDisruptionRequest
): Promise<SimulationAck> {
  return request<SimulationAck>("/api/simulate/disruption", {
    method: "POST",
    body: JSON.stringify({ wait: false, ...body }),
  });
}

/** Response from POST /api/simulate/environment. */
export interface EnvironmentScanResult {
  disrupted: boolean;
  pnr: string | null;
  cause: string | null;
  delay_minutes: number | null;
  reason: string | null;
  stream_ws: string | null;
}

/**
 * Force-run one environment scan now (demo trigger): the same environmental
 * reasoning the autonomous background job runs on a timer - pick a cause,
 * inject a delay, hand off to the full agent cascade - but on demand, so a
 * live pitch controls exactly when the disruption fires instead of racing a
 * fixed startup delay. A no-op (``disrupted: false``) once the watched trip
 * has already been disrupted this process lifetime; restart the backend
 * (which reseeds the demo DB) for a fresh run.
 */
export function triggerEnvironmentScan(): Promise<EnvironmentScanResult> {
  return request<EnvironmentScanResult>("/api/simulate/environment", {
    method: "POST",
  });
}

/** Response from POST /api/simulate/environment/reset. */
export interface ResetDemoResult {
  reset: boolean;
  pnr: string;
  /** The re-armed scheduler forces a disruption this many seconds from now. */
  next_disruption_seconds: number;
}

/**
 * Reproduce a cold backend start without restarting it: clears the
 * disruption pin, restores ON_TIME status, forgets the cached transit plan
 * / event history, and re-arms the background scheduler so the very next
 * tick - `next_disruption_seconds` away - is a guaranteed disruption, same
 * as a fresh process boot. This is the dashboard's single "Reset" action.
 */
export function resetDemoTrip(): Promise<ResetDemoResult> {
  return request<ResetDemoResult>("/api/simulate/environment/reset", {
    method: "POST",
  });
}

/**
 * Human-in-the-loop: approve a high late check-in penalty so the paused
 * Hospitality Agent can resume and finalize the negotiation.
 */
export function approvePenalty(
  hotelBookingId: number
): Promise<ApprovePenaltyResponse> {
  return request<ApprovePenaltyResponse>("/api/agent/approve-penalty", {
    method: "POST",
    body: JSON.stringify({ hotel_booking_id: hotelBookingId }),
  });
}

/**
 * Definitive "is anything genuinely still paused for this trip?" check.
 * A REQUIRES_HUMAN_APPROVAL stream event only reaches a client that is
 * connected the moment it fires - a client that connects afterward sees it
 * only as replayed history (which must not reopen the modal, in case it
 * was already resolved) or misses it entirely (e.g. it was on the Settings
 * page when a profile change's re-plan produced it). Call this once after
 * (re)connecting to recover a request that's still genuinely open
 * regardless of how it was missed, instead of relying only on the live
 * event. Returns `null` when nothing is currently paused for this trip.
 */
export function getPendingApproval(
  tripId: string
): Promise<HumanApprovalRequest | null> {
  return request<HumanApprovalRequest | null>(
    `/api/agent/pending-approval/${encodeURIComponent(tripId)}`
  );
}

/** Ack returned by the traveler-prefs endpoint. */
export interface TravelerPrefsAck {
  traveler_type: string | null;
  auto_approve_limit: number | null;
  /** PNRs whose trips are being re-planned with the new configuration. */
  replanned_pnrs: string[];
}

/**
 * Persist the Settings page configuration (profile class + hotel penalty
 * autonomy budget) on the backend. Already-disrupted trips are re-planned
 * with the new configuration; the fresh disruption trace re-arms the
 * dashboard's emergency modal. Pass ``replan: false`` for sync-only updates
 * (e.g. the dashboard pushing its panel values on mount).
 */
export function saveTravelerPrefs(body: {
  traveler_type: string;
  auto_approve_limit: number;
  replan?: boolean;
}): Promise<TravelerPrefsAck> {
  return request<TravelerPrefsAck>("/api/simulate/traveler-prefs", {
    method: "POST",
    body: JSON.stringify(body),
  });
}
