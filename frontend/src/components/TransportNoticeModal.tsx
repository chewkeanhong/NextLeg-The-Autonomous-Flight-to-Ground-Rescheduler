interface TransportNoticeModalProps {
  /** Display label of the newly saved traveler profile. */
  profileLabel: string;
  /** Dismisses the notice (the traveler pressed Acknowledge). */
  onAcknowledge: () => void;
}

/**
 * Alert overlay raised on the dashboard when the traveler changes their
 * profile class in Settings while the itinerary is already in a
 * "rescheduled" state: the agents re-optimize the KLIA -> hotel ground
 * transfer for the new profile, and this alert confirms it with a single
 * prominent Acknowledge action. Sits below the emergency overlays
 * (z-30 < DisruptionModal z-40 < ApprovalModal z-50), so an active
 * disruption is always dealt with first.
 */
export function TransportNoticeModal({
  profileLabel,
  onAcknowledge,
}: TransportNoticeModalProps) {
  return (
    <div
      className="fixed inset-0 z-30 flex items-center justify-center bg-slate-950/70 p-4 backdrop-blur-sm"
      role="alertdialog"
      aria-modal="true"
      aria-labelledby="transport-notice-title"
    >
      <div className="w-full max-w-md overflow-hidden rounded-2xl border border-sky-500/40 bg-slate-900 shadow-2xl shadow-sky-500/20">
        {/* Header */}
        <div className="border-b border-sky-500/30 bg-gradient-to-r from-sky-600/25 via-cyan-600/15 to-slate-900 px-6 py-4">
          <div className="flex items-center gap-3">
            <span className="text-2xl" aria-hidden>
              🚕
            </span>
            <div>
              <h2
                id="transport-notice-title"
                className="text-base font-bold leading-snug text-slate-50"
              >
                Transportation Rescheduled
              </h2>
              <p className="mt-0.5 text-xs text-sky-200/90">
                Profile change detected — ground transfer re-optimized
              </p>
            </div>
          </div>
        </div>

        {/* Body */}
        <div className="px-6 py-5">
          <p className="text-sm font-medium leading-relaxed text-slate-200">
            Your ground transit has been dynamically optimized for your new
            traveler profile.
          </p>
          <p className="mt-2 text-xs leading-relaxed text-slate-400">
            Active profile:{" "}
            <span className="font-semibold text-sky-300">{profileLabel}</span>{" "}
            — the agents are re-sequencing your transfer; the Live Itinerary
            will show only the transportation assigned to you.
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
            The Live Itinerary shows the exact active legs taking you from
            KLIA to the hotel.
          </p>
        </div>
      </div>
    </div>
  );
}
