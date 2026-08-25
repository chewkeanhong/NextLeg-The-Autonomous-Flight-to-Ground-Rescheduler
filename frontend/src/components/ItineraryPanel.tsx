import type { ReactNode } from "react";
import type { Itinerary, TransitSegment } from "../types";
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

/** A ground leg resolved for rendering (segment + live-stream overlays). */
interface ResolvedGroundLeg {
  key: string;
  icon: string;
  accent: string;
  title: string;
  subtitle: string;
  time: ReactNode;
  originalTime?: ReactNode;
  badge?: ReactNode;
}

/**
 * Map the backend ``ground_legs`` array onto renderable rows, IN ORDER:
 * one Executive Grab for business travelers, the KTM train PLUS its
 * last-mile Grab for students, and so on. No vehicle is hardcoded — every
 * TransitSegment the itinerary returns becomes one sequential row. Live
 * event-stream state (failed pickup, rebooked train, rail closed, coach
 * fallback, concession fare) is layered on top of the matching segment.
 */
function resolveGroundLegs(
  base: Itinerary,
  snapshot: ItinerarySnapshot,
  filterInactiveLegs: boolean
): ResolvedGroundLeg[] {
  const { grab, ktm } = snapshot;

  const legs: TransitSegment[] =
    base.ground_legs?.length > 0
      ? base.ground_legs
      : // Legacy/degraded response without ground_legs: synthesize the
        // original booking's legs so the timeline never renders empty.
        [
          ...(base.grab
            ? [
                {
                  mode: "GRAB",
                  origin: base.grab.pickup_location,
                  destination: base.hotel?.hotel_name ?? "Hotel",
                  time: base.grab.pickup_time,
                  arrival_time: null,
                  service_tier: "STANDARD",
                  detail: "",
                  last_mile: false,
                },
              ]
            : []),
          ...(base.ktm
            ? [
                {
                  mode: "KTM",
                  origin: base.ktm.origin,
                  destination: base.ktm.destination,
                  time: base.ktm.departure_time,
                  arrival_time: null,
                  service_tier: base.ktm.ticket_class,
                  detail: "",
                  last_mile: false,
                },
              ]
            : []),
        ];

  const resolved: ResolvedGroundLeg[] = [];
  legs.forEach((leg, index) => {
    const route = `${leg.origin} → ${leg.destination}`;
    if (leg.mode === "GRAB") {
      if (leg.last_mile) {
        // Appended station -> hotel connection (e.g. the student chain).
        resolved.push({
          key: `grab-lm-${index}`,
          icon: "🚗",
          accent: "bg-emerald-500/15 text-emerald-300",
          title: `${leg.service_tier || "STANDARD"} Grab · last mile`,
          subtitle: leg.detail || route,
          time: toClock(leg.time),
          badge: <Pill tone="emerald">LAST MILE</Pill>,
        });
        return;
      }
      // Door-to-door pickup: the live reschedule state wins over the plan.
      if (filterInactiveLegs && grab.skipped) return; // optimizer assigned rail
      const time = grab.pickup ?? leg.time;
      const changed =
        grab.pickup != null && toClock(grab.pickup) !== toClock(leg.time);
      resolved.push({
        key: `grab-${index}`,
        icon: "🚗",
        accent: "bg-emerald-500/15 text-emerald-300",
        title:
          leg.service_tier === "EXECUTIVE" ? "Executive Grab" : "Grab pickup",
        subtitle: grab.failed
          ? "Reschedule failed — passenger alerted"
          : grab.nightFare
          ? "Night-fare pricing applied"
          : leg.detail || route,
        time: toClock(time),
        originalTime: changed ? toClock(leg.time) : undefined,
        badge: grab.failed ? (
          <Pill tone="rose">FAILED</Pill>
        ) : changed ? (
          <Pill tone="emerald">RESCHEDULED</Pill>
        ) : undefined,
      });
      return;
    }
    // Rail segment: live rebooking / closure / bypass wins over the plan.
    if (filterInactiveLegs && (ktm.bypassed || ktm.railClosed)) return;
    const liveTime = ktm.railClosed
      ? "CLOSED"
      : toClock(ktm.fallback ? ktm.coachDeparture : ktm.departure ?? leg.time);
    resolved.push({
      key: `ktm-${index}`,
      icon: "🚆",
      accent: "bg-sky-500/15 text-sky-300",
      title: ktm.fallback
        ? "Intercity coach (rail fallback)"
        : ktm.trainNumber
        ? `KTM train ${ktm.trainNumber}`
        : base.ktm?.train_number && base.ktm.origin === leg.origin
        ? `KTM train ${base.ktm.train_number}`
        : "KTM train",
      subtitle: ktm.fallback
        ? "Rail sold out — rebooked on coach/bus"
        : [route, leg.detail].filter(Boolean).join(" · "),
      time: liveTime,
      originalTime:
        !ktm.railClosed && liveTime !== toClock(leg.time)
          ? toClock(leg.time)
          : undefined,
      badge: ktm.fallback ? (
        <Pill tone="amber">COACH</Pill>
      ) : ktm.departure ? (
        <Pill tone="emerald">REBOOKED</Pill>
      ) : /concession/i.test(leg.detail) ? (
        <Pill tone="sky">CONCESSION</Pill>
      ) : undefined,
    });
  });
  return resolved;
}

/** Left column: the traveler's multi-modal itinerary (flight + ground + hotel). */
export function ItineraryPanel({
  base,
  snapshot,
  loading,
  error,
}: ItineraryPanelProps) {
  const { hotel, finalStatus } = snapshot;
  // The profile tag beside the traveler name tracks the active Settings
  // profile (global context), not the traveler_type seeded in the DB.
  // hasAcknowledgedReschedule turns true once the traveler confirms the
  // disruption modal: the GROUND & STAY timeline then collapses to ONLY the
  // active transportation assigned from KLIA to the hotel.
  const { profile, hasAcknowledgedReschedule } = useUser();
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

  // After acknowledgement, transit segments whose status is bypassed
  // (business rail bypass), cancelled (rail closed for the night) or
  // skipped (mode optimizer assigned the other mode) are filtered out of
  // the ground_legs array — the traveler sees exactly the legs the agents
  // assigned. Before any acknowledgement the timeline renders as normal.
  const filterInactiveLegs = hasAcknowledgedReschedule;
  const groundLegs = resolveGroundLegs(base, snapshot, filterInactiveLegs);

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

        {groundLegs.length > 0 ? (
          groundLegs.map((leg, i) => (
            <div key={leg.key}>
              <LegRow
                icon={leg.icon}
                accent={leg.accent}
                title={leg.title}
                subtitle={leg.subtitle}
                time={leg.time}
                originalTime={leg.originalTime}
                badge={leg.badge}
              />
              {i < groundLegs.length - 1 && (
                <div className="ml-4 h-4 border-l border-dashed border-slate-700" />
              )}
            </div>
          ))
        ) : (
          <p className="text-xs text-slate-500">No ground transit assigned yet.</p>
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
