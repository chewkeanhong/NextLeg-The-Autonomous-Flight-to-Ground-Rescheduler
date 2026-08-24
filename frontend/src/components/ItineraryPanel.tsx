import type { ReactNode } from "react";
import type { Itinerary } from "../types";
import type { ItinerarySnapshot } from "../lib/deriveItinerary";
import { applyOffset, toClock } from "../lib/time";
import { TRAVELER_TYPE_META, useUser } from "../context/UserContext";
import { StatusBadge, TripStatusBadge } from "./StatusBadge";

interface ItineraryPanelProps {
  /** Multi-modal itinerary fetched from GET /api/itinerary/{user_id}. */
  base: Itinerary | null;
  /** Live updates folded in from the agent event stream. */
  snapshot: ItinerarySnapshot;
  loading: boolean;
  error: string | null;
}

/** A labelled leg row inside the itinerary timeline. */
function LegRow({
  icon,
  title,
  subtitle,
  time,
  originalTime,
  accent,
  badge,
}: {
  icon: string;
  title: string;
  subtitle: string;
  time: ReactNode;
  /** Pre-reschedule time, rendered struck-through once the leg changes. */
  originalTime?: ReactNode;
  accent: string;
  badge?: ReactNode;
}) {
  return (
    <div className="flex items-start gap-3">
      <div
        className={`mt-0.5 flex h-8 w-8 shrink-0 items-center justify-center rounded-lg text-sm ${accent}`}
      >
        {icon}
      </div>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <p className="truncate text-sm font-medium text-slate-100">{title}</p>
          {badge}
        </div>
        <p className="truncate text-xs text-slate-400">{subtitle}</p>
      </div>
      <div className="shrink-0 text-right font-mono text-sm text-slate-100">
        {originalTime != null && (
          <span className="mr-2 text-xs text-slate-500 line-through">
            {originalTime}
          </span>
        )}
        {time}
      </div>
    </div>
  );
}

function Pill({
  tone,
  children,
}: {
  tone: "amber" | "emerald" | "rose" | "sky";
  children: ReactNode;
}) {
  const tones = {
    amber: "bg-amber-500/15 text-amber-300",
    emerald: "bg-emerald-500/15 text-emerald-300",
    rose: "bg-rose-500/15 text-rose-300",
    sky: "bg-sky-500/15 text-sky-300",
  };
  return (
    <span
      className={`rounded px-1.5 py-0.5 text-[10px] font-semibold ${tones[tone]}`}
    >
      {children}
    </span>
  );
}

/** Left column: the traveler's multi-modal itinerary (flight + ground + hotel). */
export function ItineraryPanel({
  base,
  snapshot,
  loading,
  error,
}: ItineraryPanelProps) {
  const { grab, ktm, hotel, finalStatus } = snapshot;
  // The profile tag beside the traveler name tracks the active Settings
  // profile (global context), not the traveler_type seeded in the DB.
  const { profile } = useUser();
  const profileLabel = TRAVELER_TYPE_META[profile.travelerType].label;

  if (!base) {
    return (
      <section className="flex h-full flex-col rounded-2xl border border-slate-800 bg-slate-900/40 p-5">
        <h2 className="mb-4 text-sm font-semibold uppercase tracking-wider text-slate-400">
          Live Itinerary
        </h2>
        <p className="text-sm text-slate-500">
          {loading
            ? "Loading traveler itinerary…"
            : error
            ? `Itinerary unavailable: ${error}`
            : "Itinerary unavailable."}
        </p>
      </section>
    );
  }

  const flight = base.flight;
  const disrupted = snapshot.disruption != null;

  // Grab: live reschedule wins over the original pickup.
  const grabTime = grab.pickup ?? base.grab?.pickup_time ?? null;
  const grabChanged = grab.pickup != null;

  // KTM: live rebooking / closure / bypass wins over the original slot.
  const ktmTime = ktm.departure ?? base.ktm?.departure_time ?? null;

  // Hotel: negotiated arrival only exists once the agent has acted; the row
  // then switches to the new check-in time (old one struck through).
  const hotelNotified = hotel.receptionistNotified;
  const hotelRescheduled =
    hotelNotified || hotel.awaitingApproval || hotel.penaltyMyr != null;
  // Project the original ground-transfer plan onto the new ETA so the
  // displayed hotel arrival stays logical (new ETA + planned transfer).
  const hotelTime = hotelRescheduled
    ? toClock(
        applyOffset(
          snapshot.disruption?.newEta ?? "",
          base.hotel?.original_check_in ?? "",
          flight.scheduled_arrival
        )
      )
    : toClock(base.hotel?.original_check_in ?? "");

  return (
    <section className="flex h-full flex-col rounded-2xl border border-slate-800 bg-slate-900/40 p-5">
      <div className="mb-4 flex items-center justify-between">
        <h2 className="text-sm font-semibold uppercase tracking-wider text-slate-400">
          Live Itinerary
        </h2>
        {finalStatus ? (
          <TripStatusBadge status={finalStatus} />
        ) : disrupted ? (
          <Pill tone="amber">RESCHEDULING</Pill>
        ) : null}
      </div>

      {/* Traveler header */}
      <div className="mb-3 flex items-center justify-between text-xs text-slate-400">
        <span>
          Traveler{" "}
          <span className="font-medium text-slate-200">
            {base.traveler.name}
          </span>{" "}
          <span className="uppercase text-slate-500">
            ({profileLabel})
          </span>
        </span>
        <span className="font-mono">{flight.pnr}</span>
      </div>

      {/* Flight header card */}
      <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-4">
        <div className="flex items-center justify-between">
          <div className="flex items-baseline gap-2">
            <span className="text-2xl font-bold tracking-tight">
              {flight.origin}
            </span>
            <span className="text-slate-500">→</span>
            <span className="text-2xl font-bold tracking-tight">
              {flight.destination}
            </span>
          </div>
          <StatusBadge status={flight.status} />
        </div>
        <div className="mt-2 flex items-center justify-between text-xs text-slate-400">
          <span>
            Flight{" "}
            <span className="font-mono text-slate-200">
              {flight.flight_number}
            </span>
          </span>
          {flight.delay_minutes > 0 && (
            <span className="font-semibold text-amber-300">
              +{flight.delay_minutes} min
            </span>
          )}
        </div>
        <div className="mt-3 grid grid-cols-2 gap-3 text-xs">
          <div>
            <p className="text-slate-500">Scheduled arrival</p>
            <p className="font-mono text-sm text-slate-300">
              {toClock(flight.scheduled_arrival)}
            </p>
          </div>
          <div>
            <p className="text-slate-500">Estimated arrival</p>
            <p
              className={`font-mono text-sm ${
                flight.delay_minutes > 0 ? "text-amber-200" : "text-slate-300"
              }`}
            >
              {toClock(flight.estimated_arrival)}
            </p>
          </div>
        </div>
      </div>

      {/* Ground + hotel timeline */}
      <div className="mt-5 space-y-4">
        <p className="text-xs font-semibold uppercase tracking-wider text-slate-500">
          Ground &amp; Stay
        </p>

        {base.grab && (
          <>
            <LegRow
              icon="🚗"
              accent="bg-emerald-500/15 text-emerald-300"
              title="Grab pickup"
              subtitle={
                grab.skipped
                  ? "Mode optimizer assigned the rail leg"
                  : grab.failed
                  ? "Reschedule failed — passenger alerted"
                  : grab.nightFare
                  ? "Night-fare pricing applied"
                  : base.grab.pickup_location
              }
              time={toClock(grabTime)}
              originalTime={
                grabChanged &&
                toClock(base.grab.pickup_time) !== toClock(grabTime)
                  ? toClock(base.grab.pickup_time)
                  : undefined
              }
              badge={
                grab.skipped ? (
                  <Pill tone="sky">RAIL CHOSEN</Pill>
                ) : grab.failed ? (
                  <Pill tone="rose">FAILED</Pill>
                ) : grabChanged ? (
                  <Pill tone="emerald">RESCHEDULED</Pill>
                ) : undefined
              }
            />
            <div className="ml-4 h-4 border-l border-dashed border-slate-700" />
          </>
        )}

        {base.ktm && (
          <>
            <LegRow
              icon="🚆"
              accent="bg-sky-500/15 text-sky-300"
              title={
                ktm.fallback
                  ? "Intercity coach (rail fallback)"
                  : ktm.trainNumber
                  ? `KTM train ${ktm.trainNumber}`
                  : `KTM train ${base.ktm.train_number}`
              }
              subtitle={
                ktm.railClosed
                  ? "Closed for the night — fallback applied"
                  : ktm.fallback
                  ? "Rail sold out — rebooked on coach/bus"
                  : `${base.ktm.origin} → ${base.ktm.destination}`
              }
              time={
                ktm.railClosed ? "CLOSED" : toClock(ktm.fallback ? ktm.coachDeparture : ktmTime)
              }
              originalTime={
                !ktm.railClosed &&
                toClock(base.ktm.departure_time) !==
                  toClock(ktm.fallback ? ktm.coachDeparture : ktmTime)
                  ? toClock(base.ktm.departure_time)
                  : undefined
              }
              badge={
                ktm.railClosed ? (
                  <Pill tone="rose">RAIL CLOSED</Pill>
                ) : ktm.bypassed ? (
                  <Pill tone="sky">BYPASSED</Pill>
                ) : ktm.fallback ? (
                  <Pill tone="amber">COACH</Pill>
                ) : ktm.departure ? (
                  <Pill tone="emerald">REBOOKED</Pill>
                ) : undefined
              }
            />
            <div className="ml-4 h-4 border-l border-dashed border-slate-700" />
          </>
        )}

        {base.hotel && (
          <LegRow
            icon="🏨"
            accent="bg-violet-500/15 text-violet-300"
            title={base.hotel.hotel_name}
            subtitle={
              hotelNotified
                ? hotel.escalated
                  ? "Escalated past no-show deadline"
                  : "Receptionist notified — room held"
                : hotel.awaitingApproval
                ? "Awaiting your penalty approval"
                : `Check-in · no-show cutoff ${toClock(base.hotel.no_show_deadline)}`
            }
            time={hotelTime}
            originalTime={
              hotelRescheduled ? toClock(base.hotel.original_check_in) : undefined
            }
            badge={
              hotel.escalated ? (
                <Pill tone="rose">ESCALATED</Pill>
              ) : hotel.awaitingApproval ? (
                <Pill tone="amber">APPROVAL</Pill>
              ) : hotelRescheduled ? (
                <Pill tone="emerald">UPDATED</Pill>
              ) : undefined
            }
          />
        )}
      </div>

      <p className="mt-auto pt-5 text-[11px] leading-relaxed text-slate-600">
        Disruptions are detected autonomously by the environment simulator —
        the itinerary self-heals and this panel updates in real time.
      </p>
    </section>
  );
}
