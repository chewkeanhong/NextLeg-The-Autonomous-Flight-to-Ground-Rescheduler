import type { FlightStatus } from "../types";

const FLIGHT_STATUS_STYLES: Record<FlightStatus, string> = {
  ON_TIME: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  DELAYED: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  CANCELLED: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  BOARDING: "bg-sky-500/15 text-sky-300 border-sky-500/30",
  DEPARTED: "bg-slate-500/15 text-slate-300 border-slate-500/30",
};

/** Small pill for a flight status enum. */
export function StatusBadge({ status }: { status: FlightStatus }) {
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold ${FLIGHT_STATUS_STYLES[status]}`}
    >
      {status.replace("_", " ")}
    </span>
  );
}

const TRIP_STATUS_STYLES: Record<string, string> = {
  HEALED: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
  PARTIAL: "bg-amber-500/15 text-amber-300 border-amber-500/30",
  FAILED: "bg-rose-500/15 text-rose-300 border-rose-500/30",
  NO_ACTION: "bg-slate-500/15 text-slate-300 border-slate-500/30",
};

/** Pill summarising the outcome of an agent repair loop. */
export function TripStatusBadge({ status }: { status: string }) {
  const style =
    TRIP_STATUS_STYLES[status] ??
    "bg-slate-500/15 text-slate-300 border-slate-500/30";
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2.5 py-0.5 text-xs font-semibold ${style}`}
    >
      {status.replace("_", " ")}
    </span>
  );
}
