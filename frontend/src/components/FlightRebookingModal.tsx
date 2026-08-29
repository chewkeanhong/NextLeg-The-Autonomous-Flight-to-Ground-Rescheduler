import type { FlightRebookingDerived } from "../lib/deriveItinerary";
import { toClock } from "../lib/time";

interface FlightRebookingModalProps {
  /** The confirmed (outcome === "BOOKED") rebooking that armed the modal. */
  rebooking: FlightRebookingDerived;
  /** Dismisses the overlay; the dashboard carries on with the new flight. */
  onAcknowledge: () => void;
}

/**
 * Confirmation overlay raised the moment FlightRebookingAgent's real Atlas
 * Sandbox order actually confirms (outcome flips to "BOOKED") - a distinct,
 * celebratory beat from the emergency DisruptionModal that opened ~60-90s
 * earlier when the connection was first found to be at risk (the real
 * Atlas search/verify/order/pay call takes that long). Surfaces the order
 * number, airline PNR, and ticket number as concrete proof this is a
 * genuine Atlas Sandbox booking, not a simulated response.
 *
 * The caller gates this on the SAME `revealed` flag DisruptionModal uses
 * (only rendered once that run's disruption has been acknowledged), so the
 * two never compete for attention; z-[35] - between TransportNoticeModal
 * (z-30) and DisruptionModal/ApprovalModal (z-40/z-50) - is just the belt
 * -and-braces fallback if that ever changes.
 */
export function FlightRebookingModal({
  rebooking,
  onAcknowledge,
}: FlightRebookingModalProps) {
  return (
    <div
      className="fixed inset-0 z-[35] flex items-center justify-center bg-slate-950/70 p-4 backdrop-blur-sm"
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="rebooking-modal-title"
    >
      <div className="w-full max-w-md overflow-hidden rounded-2xl border border-sky-500/40 bg-slate-900 shadow-2xl shadow-sky-500/20">
        {/* Header */}
        <div className="border-b border-sky-500/30 bg-gradient-to-r from-sky-600/25 via-emerald-600/15 to-slate-900 px-6 py-4">
          <div className="flex items-center gap-3">
            <span className="text-2xl" aria-hidden>
              ✈️
            </span>
            <div>
              <h2
                id="rebooking-modal-title"
                className="text-base font-bold leading-snug text-slate-50"
              >
                Connecting Flight Rebooked
              </h2>
              <p className="mt-0.5 text-xs text-sky-200/90">
                Real Atlas Sandbox order confirmed — not simulated
              </p>
            </div>
          </div>
        </div>

        {/* Body */}
        <div className="space-y-3 px-6 py-5">
          <p className="text-sm font-medium leading-relaxed text-slate-200">
            Missed{" "}
            <span className="font-mono text-slate-400">
              {rebooking.connectingFlightNumber}
            </span>{" "}
            — autonomously rebooked onto{" "}
            <span className="font-mono font-semibold text-sky-300">
              {rebooking.newFlightNumber}
            </span>
            .
          </p>

          <div className="grid grid-cols-2 gap-3 rounded-xl border border-slate-800 bg-slate-950/60 p-4 text-xs">
            <div>
              <p className="text-slate-500">Departure</p>
              <p className="mt-0.5 font-mono text-sm text-slate-200">
                {toClock(rebooking.newDeparture)}
              </p>
            </div>
            <div>
              <p className="text-slate-500">Arrival</p>
              <p className="mt-0.5 font-mono text-sm text-slate-200">
                {toClock(rebooking.newArrival)}
              </p>
            </div>
            {rebooking.price != null && (
              <div className="col-span-2">
                <p className="text-slate-500">Fare</p>
                <p className="mt-0.5 font-mono text-sm">
                  <span className="text-slate-500 line-through decoration-slate-500">
                    {rebooking.currency} {rebooking.price.toFixed(2)}
                  </span>{" "}
                  <span className="font-sans font-semibold text-emerald-400">
                    Free (due to late inbound connection)
                  </span>
                </p>
              </div>
            )}
          </div>

          <p className="font-mono text-[11px] leading-relaxed text-slate-500">
            Order {rebooking.orderNo} · Airline PNR {rebooking.airlinePnr} ·
            Ticket {rebooking.ticketNumber}
          </p>
        </div>

        {/* Footer */}
        <div className="border-t border-slate-800 px-6 py-4">
          <button
            type="button"
            onClick={onAcknowledge}
            autoFocus
            className="w-full rounded-xl bg-sky-500 px-4 py-3 text-base font-bold text-slate-950 shadow-lg shadow-sky-500/30 transition hover:bg-sky-400 focus:outline-none focus:ring-2 focus:ring-sky-300/60"
          >
            Acknowledge
          </button>
          <p className="mt-2 text-center text-[11px] text-slate-500">
            Ground transit and hotel check-in are being replanned off this
            flight's actual arrival.
          </p>
        </div>
      </div>
    </div>
  );
}
