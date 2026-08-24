import { useEffect, useState } from "react";
import { regionClock } from "../lib/time";

interface RegionClocksProps {
  /** Origin airport code (departure area). */
  origin: string | null;
  /** Destination airport code (arrival area). */
  destination: string | null;
}

/** One ticking wall clock for a travel region. */
function Clock({ code, label }: { code: string; label: string }) {
  const [now, setNow] = useState(() => new Date());

  useEffect(() => {
    const t = window.setInterval(() => setNow(new Date()), 1000);
    return () => window.clearInterval(t);
  }, []);

  return (
    <div className="flex items-baseline gap-2">
      <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
        {label}
      </span>
      <span className="font-mono text-sm text-slate-200">{code}</span>
      <span className="font-mono text-sm tabular-nums text-slate-100">
        {regionClock(code, now)}
      </span>
    </div>
  );
}

/**
 * Live local-time readout for the departure and destination regions,
 * rendered in the dashboard's top bar.
 */
export function RegionClocks({ origin, destination }: RegionClocksProps) {
  if (!origin || !destination) return null;
  return (
    <div className="flex items-center gap-5">
      <Clock code={origin} label="Departure" />
      <span className="h-4 w-px bg-slate-700" aria-hidden />
      <Clock code={destination} label="Destination" />
    </div>
  );
}
