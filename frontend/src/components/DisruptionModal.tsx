import type { Itinerary } from "../types";
import type {
  DisruptionDerived,
  ItinerarySnapshot,
} from "../lib/deriveItinerary";
import { applyOffset, toClock } from "../lib/time";

interface DisruptionModalProps {
  /** The disruption signal that armed the modal (null hides it). */
  disruption: DisruptionDerived | null;
  /** The original itinerary fetched on load (the "before" side). */
  base: Itinerary | null;
  /** Live agent progress (the "after" side, updates in real time). */
  snapshot: ItinerarySnapshot;
  /** Dismisses the overlay; the dashboard keeps the new schedule. */
  onAcknowledge: () => void;
}

/** Pulsing placeholder shown while an agent has not confirmed a leg yet. */
function Pending() {
  return (
    <span className="inline-flex items-center gap-1.5 text-amber-300">
      <span className="h-1.5 w-1.5 animate-ping rounded-full bg-amber-400" />
      Rescheduling…
    </span>
  );
}

function Pill({
  tone,
  children,
}: {
  tone: "red" | "amber" | "emerald" | "sky" | "slate";
  children: React.ReactNode;
}) {
  const tones: Record<string, string> = {
    red: "bg-red-500/15 text-red-300 border-red-500/30",
    amber: "bg-amber-500/15 text-amber-300 border-amber-500/30",
    emerald: "bg-emerald-500/15 text-emerald-300 border-emerald-500/30",
    sky: "bg-sky-500/15 text-sky-300 border-sky-500/30",
    slate: "bg-slate-700/40 text-slate-300 border-slate-600/50",
  };
  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide ${tones[tone]}`}
    >
      {children}
    </span>
  );
}

/** One before/after row inside the breakdown. */
function LegSection({
  icon,
  title,
  before,
  after,
  detail,
  badges,
}: {
  icon: string;
  title: string;
  before: React.ReactNode;
  after: React.ReactNode;
  detail?: React.ReactNode;
  badges?: React.ReactNode;
}) {
  return (
    <div className="rounded-xl border border-slate-800 bg-slate-950/60 p-4">
      <div className="mb-3 flex items-center justify-between gap-2">
        <p className="flex items-center gap-2 text-sm font-semibold text-slate-100">
          <span aria-hidden>{icon}</span> {title}
        </p>
        <div className="flex flex-wrap items-center gap-1.5">{badges}</div>
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wider text-slate-500">
            Original
          </p>
          <div className="mt-1 font-mono text-sm text-slate-400 line-through decoration-slate-600">
            {before}
          </div>
        </div>
        <div>
          <p className="text-[10px] font-semibold uppercase tracking-wider text-amber-400/80">
            New
          </p>
          <div className="mt-1 font-mono text-sm text-slate-100">{after}</div>
        </div>
      </div>
      {detail && <div className="mt-2 text-xs text-slate-400">{detail}</div>}
    </div>
  );
}

/**
 * Emergency reschedule overlay.
 *
 * Raised the moment a DISRUPTION_DETECTED (or high-penalty approval) event
 * arrives over the trip stream. It renders a live before/after breakdown of
 * every leg while the agents work, and "Acknowledge & Confirm" dismisses it
 * so the dashboard carries on with the healed schedule.
 */
export function DisruptionModal({
  disruption,
  base,
  snapshot,
  onAcknowledge,
}: DisruptionModalProps) {
  if (!disruption) return null;

  const { grab, ktm, hotel, transitHotel, flightRebooking } = snapshot;
  const flight = base?.flight ?? null;
  const currency = base?.hotel?.currency ?? "MYR";

  // True while FlightRebookingAgent's real Atlas search/order/pay sequence
  // is still running: the connecting flight's actual departure/arrival
  // isn't known yet, so any hotel check-in time computed from it right now
  // would just be a guess against the OLD (missed) connection's numbers.
  const rebookingInProgress =
    flightRebooking.triggered && flightRebooking.outcome === "PENDING";

  // -- Ground transit "after" state ---------------------------------------
  const grabAfter = grab.pickup ? (
    toClock(grab.pickup)
  ) : (
    <Pending />
  );
  let ktmAfter: React.ReactNode = <Pending />;
  let ktmBadges: React.ReactNode = null;
  if (ktm.railClosed) {
    ktmAfter = "Closed for the night";
    ktmBadges = <Pill tone="red">RAIL CLOSED</Pill>;
  } else if (ktm.bypassed) {
    ktmAfter = "Bypassed — premium car covers onward leg";
    ktmBadges = <Pill tone="sky">BYPASSED</Pill>;
  } else if (ktm.fallback) {
    ktmAfter = ktm.coachDeparture ? `Coach ${toClock(ktm.coachDeparture)}` : "Coach fallback";
    ktmBadges = <Pill tone="amber">COACH FALLBACK</Pill>;
  } else if (ktm.departure) {
    ktmAfter = `${ktm.trainNumber ?? "KTM"} · ${toClock(ktm.departure)}`;
    ktmBadges = <Pill tone="emerald">REBOOKED</Pill>;
  }

  // -- Hotel "after" state ---------------------------------------------------
  // Negotiated hotel arrival = new ETA + the originally planned ground
  // transfer (original check-in - scheduled arrival), keeping the timeline
  // logical (you cannot check in before the Grab drops you off).
  const hotelAfter = rebookingInProgress ? (
    <Pending />
  ) : disruption.newEta ? (
    toClock(
      applyOffset(
        disruption.newEta,
        base?.hotel?.original_check_in ?? "",
        flight?.scheduled_arrival ?? ""
      )
    )
  ) : (
    <Pending />
  );
  const receptionStatus = rebookingInProgress
    ? "Awaiting rebooked flight details…"
    : hotel.receptionistNotified
    ? hotel.escalated
      ? "Escalated past no-show deadline"
      : "Notified — room held"
    : hotel.awaitingApproval
    ? "Awaiting your payment approval"
    : "Notifying receptionist…";
  const hotelBadges = (
    <>
      {hotel.awaitingApproval && <Pill tone="amber">AWAITING APPROVAL</Pill>}
      {hotel.approvalMode === "HUMAN_APPROVED" && (
        <Pill tone="sky">HUMAN APPROVED</Pill>
      )}
      {hotel.approvalMode === "AUTO" && <Pill tone="emerald">AUTO-APPROVED</Pill>}
      {hotel.escalated && <Pill tone="red">ESCALATED</Pill>}
    </>
  );

  return (
    <div
      className="fixed inset-0 z-40 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm"
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="disruption-modal-title"
    >
      <div className="flex max-h-[92vh] w-full max-w-2xl flex-col overflow-hidden rounded-2xl border border-red-500/40 bg-slate-900 shadow-2xl shadow-red-500/20">
        {/* Emergency header */}
        <div className="border-b border-red-500/30 bg-gradient-to-r from-red-600/25 via-amber-600/20 to-slate-900 px-6 py-4">
          <div className="flex items-center gap-3">
            <span className="text-2xl" aria-hidden>
              ⚠️
            </span>
            <div>
              <h2
                id="disruption-modal-title"
                className="text-base font-bold leading-snug text-slate-50"
              >
                Travel Disruption Detected — Autonomous Reschedule in Progress
              </h2>
              <p className="mt-0.5 text-xs text-red-200/90">
                {disruption.cause}
              </p>
            </div>
          </div>
        </div>

        {/* Before / after breakdown */}
        <div className="flex-1 space-y-3 overflow-y-auto px-6 py-4">
          {/* Flight */}
          <LegSection
            icon="✈️"
            title={`Flight ${disruption.flightNumber ?? flight?.flight_number ?? ""}`}
            badges={
              <Pill tone="red">+{disruption.delayMinutes} MIN DELAY</Pill>
            }
            before={
              flight ? toClock(flight.scheduled_arrival) : toClock(disruption.previousEta)
            }
            after={disruption.newEta ? toClock(disruption.newEta) : <Pending />}
            detail={
              flight
                ? `${flight.origin} → ${flight.destination} · PNR ${flight.pnr}`
                : undefined
            }
          />

          {/* Ground transit (Grab) */}
          {base?.grab && (
            <LegSection
              icon="🚗"
              title="Ground Transit — Grab pickup"
              badges={
                <>
                  {grab.failed && <Pill tone="red">FAILED</Pill>}
                  {grab.nightFare && <Pill tone="amber">NIGHT FARE</Pill>}
                  {grab.serviceTier && grab.serviceTier !== "STANDARD" && (
                    <Pill tone="sky">{grab.serviceTier}</Pill>
                  )}
                  {grab.pickup && !grab.failed && (
                    <Pill tone="emerald">RESCHEDULED</Pill>
                  )}
                </>
              }
              before={toClock(base.grab.pickup_time)}
              after={grab.failed ? "Reschedule failed — passenger alerted" : grabAfter}
              detail={base.grab.pickup_location}
            />
          )}

          {/* Rail connection (KTM) */}
          {base?.ktm && (
            <LegSection
              icon="🚆"
              title={`Rail Connection — ${base.ktm.origin} → ${base.ktm.destination}`}
              badges={ktmBadges}
              before={`${base.ktm.train_number} · ${toClock(base.ktm.departure_time)}`}
              after={
                ktm.railClosed && transitHotel.hotelName ? (
                  `Overnight: ${transitHotel.hotelName}${
                    transitHotel.morningTransfer
                      ? ` · onward ${toClock(transitHotel.morningTransfer)}`
                      : ""
                  }`
                ) : (
                  ktmAfter
                )
              }
              detail={
                ktm.railClosed
                  ? "KTM Komuter has ceased operations for the night; the agent cancelled the rebooking and applied the fallback above."
                  : undefined
              }
            />
          )}

          {/* Hotel check-in */}
          {base?.hotel && (
            <LegSection
              icon="🏨"
              title={`Hotel Check-in — ${base.hotel.hotel_name}`}
              badges={hotelBadges}
              before={toClock(base.hotel.original_check_in)}
              after={hotelAfter}
              detail={
                <span>
                  Receptionist:{" "}
                  <span className="text-slate-200">{receptionStatus}</span>
                  {hotel.penaltyMyr != null && (
                    <>
                      {" · "}Late fee:{" "}
                      <span className="font-mono font-semibold text-amber-300">
                        {currency} {hotel.penaltyMyr.toFixed(2)}
                      </span>
                    </>
                  )}
                </span>
              }
            />
          )}
        </div>

        {/* Footer */}
        <div className="border-t border-slate-800 px-6 py-4">
          <button
            type="button"
            onClick={onAcknowledge}
            className="w-full rounded-xl bg-amber-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-amber-400"
          >
            Acknowledge &amp; Confirm
          </button>
          <p className="mt-2 text-center text-[11px] text-slate-500">
            The agents keep working in the background; the dashboard updates
            with the healed schedule automatically.
          </p>
        </div>
      </div>
    </div>
  );
}
