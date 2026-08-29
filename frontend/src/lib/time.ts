// Small date/time formatting helpers for display.

/** Format an ISO datetime to a local HH:MM label. Returns "—" when empty. */
export function toClock(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "—";
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

/** Format an ISO datetime to HH:MM:SS for the terminal gutter. */
export function toTimestamp(iso: string | null | undefined): string {
  if (!iso) return "--:--:--";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "--:--:--";
  return d.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
  });
}

/**
 * IANA timezone per IATA airport code for the regions NextLeg demos with.
 * Unknown codes fall back to UTC in :func:`clockForAirport`.
 */
export const AIRPORT_TIMEZONES: Record<string, string> = {
  SIN: "Asia/Singapore",
  KUL: "Asia/Kuala_Lumpur",
  SZB: "Asia/Kuala_Lumpur", // Subang - same zone as KUL (both UTC+8, like SIN).
  CGK: "Asia/Jakarta",
  NRT: "Asia/Tokyo",
  KIX: "Asia/Tokyo",
  PVG: "Asia/Shanghai",
};

/**
 * Shift ``targetIso`` by the planning offset ``sourceIso - baseIso``.
 *
 * Used to project the original ground-transfer plan onto a disrupted ETA:
 * e.g. planned hotel arrival = new ETA + (original check-in - scheduled
 * arrival). Returns the target unchanged when any input is missing/invalid.
 */
export function applyOffset(
  targetIso: string,
  sourceIso: string,
  baseIso: string
): string {
  const t = new Date(targetIso);
  const s = new Date(sourceIso);
  const b = new Date(baseIso);
  if ([t, s, b].some((d) => Number.isNaN(d.getTime()))) return targetIso;
  return new Date(t.getTime() + (s.getTime() - b.getTime())).toISOString();
}

/** Live wall-clock label (HH:MM:SS) for an airport's local region. */
export function regionClock(airportCode: string, now: Date): string {
  const timeZone = AIRPORT_TIMEZONES[airportCode] ?? "UTC";
  try {
    return new Intl.DateTimeFormat("en-GB", {
      timeZone,
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      hour12: false,
    }).format(now);
  } catch {
    return now.toLocaleTimeString();
  }
}
