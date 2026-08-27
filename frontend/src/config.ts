// Runtime configuration for talking to the backend.
//
// In dev we rely on Vite's proxy (see vite.config.ts), so REST calls use a
// relative base ("") and the WebSocket uses the current page origin. Both can
// be overridden with env vars for a deployed build.

/** Base URL for REST calls. Empty string => same-origin (proxied in dev). */
export const API_BASE: string = import.meta.env.VITE_API_BASE ?? "";

/**
 * The active traveler (relational DB user id) whose itinerary the dashboard
 * renders on load. Defaults to the first seeded traveler (Aiman Hafiz).
 */
export const ACTIVE_USER_ID: number = Number(
  import.meta.env.VITE_USER_ID ?? 1
);

/**
 * The trip / PNR this dashboard is monitoring. Defaults to the active
 * traveler's flight; when the itinerary fetch succeeds the app switches the
 * stream over to the itinerary's own trip_id.
 */
export const TRIP_ID: string = import.meta.env.VITE_TRIP_ID ?? "ATLASKL1";

/**
 * True when VITE_TRIP_ID was explicitly set. DashboardPage uses this to stop
 * the itinerary fetch's trip_id from snapping the stream back to the active
 * user's own PNR - e.g. to watch a sandbox-only demo trip (like
 * ATLASNRT1, which has no relational-DB user/itinerary) that has no
 * itinerary of its own.
 */
export const TRIP_ID_OVERRIDDEN: boolean = Boolean(import.meta.env.VITE_TRIP_ID);

/**
 * Build the absolute WebSocket URL for a trip stream.
 * Honors VITE_WS_BASE when provided, otherwise derives ws(s)://<origin>.
 */
export function buildWsUrl(tripId: string): string {
  const explicit = import.meta.env.VITE_WS_BASE as string | undefined;
  const base =
    explicit ??
    `${window.location.protocol === "https:" ? "wss" : "ws"}://${
      window.location.host
    }`;
  return `${base}/api/ws/trip-stream/${encodeURIComponent(tripId)}`;
}
