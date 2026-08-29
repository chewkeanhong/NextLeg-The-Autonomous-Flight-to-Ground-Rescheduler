import { useCallback, useState } from "react";
import { approvePenalty } from "../lib/api";
import type { HumanApprovalRequest } from "../types";

interface ApprovalModalProps {
  /** The pending human-approval request (null hides the modal). */
  request: HumanApprovalRequest | null;
  /** Called after approval succeeds so the parent closes the overlay. */
  onResolved: () => void;
  /** The hotel penalty already paid from an EARLIER run on this trip (0 if
   * this is the first negotiation). HospitalityAgent always recomputes its
   * penalty as a fresh total against the original check-in time rather
   * than stacking on a prior run's fee, so `request.penalty_amount` here
   * IS the new total - the actual amount still owed is the difference. */
  priorPenaltyMyr?: number;
}

/**
 * Prominent human-in-the-loop overlay.
 *
 * Rendered whenever the Hospitality Agent pauses on a penalty above its
 * autonomy budget (REQUIRES_HUMAN_APPROVAL). "Approve & Pay" posts to
 * /api/agent/approve-penalty, which unpauses the agent so it can finalize
 * the hotel negotiation while the event stream continues in the background.
 */
export function ApprovalModal({
  request,
  onResolved,
  priorPenaltyMyr = 0,
}: ApprovalModalProps) {
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleApprove = useCallback(async () => {
    if (!request) return;
    setError(null);
    setLoading(true);
    try {
      await approvePenalty(request.hotel_booking_id);
      onResolved();
    } catch (err) {
      setError(
        err instanceof Error ? err.message : "Approval failed. Try again."
      );
    } finally {
      setLoading(false);
    }
  }, [request, onResolved]);

  if (!request) return null;

  const currency = request.currency ?? "MYR";
  const amount = request.penalty_amount.toFixed(2);
  // request.penalty_amount is always the FULL new total (see
  // HospitalityAgent._compute_penalty - computed fresh against the
  // original check-in time every run, never incrementally). So the actual
  // amount still owed is the total minus whatever was already paid.
  const topUp = Math.max(0, request.penalty_amount - priorPenaltyMyr);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-slate-950/80 p-4 backdrop-blur-sm"
      role="dialog"
      aria-modal="true"
      aria-labelledby="approval-modal-title"
    >
      <div className="w-full max-w-md rounded-2xl border border-amber-500/40 bg-slate-900 p-6 shadow-2xl shadow-amber-500/10">
        {/* Alert badge */}
        <div className="mb-4 flex items-center gap-3">
          <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-amber-500/15 text-xl">
            ⚠️
          </div>
          <div>
            <p className="text-xs font-semibold uppercase tracking-wider text-amber-400">
              Action Required
            </p>
            <h2
              id="approval-modal-title"
              className="text-lg font-bold text-slate-100"
            >
              High Penalty Detected
            </h2>
          </div>
        </div>

        {priorPenaltyMyr > 0 ? (
          <p className="text-sm leading-relaxed text-slate-300">
            <span className="font-semibold text-slate-100">
              {request.hotel_name}
            </span>{" "}
            requires topping up{" "}
            <span className="font-mono font-semibold text-amber-300">
              {currency} {topUp.toFixed(2)}
            </span>{" "}
            to bring your hotel penalty to{" "}
            <span className="font-mono font-semibold text-amber-300">
              {currency} {amount}
            </span>{" "}
            (you already paid {currency} {priorPenaltyMyr.toFixed(2)} after the
            earlier rebooking).
          </p>
        ) : (
          <p className="text-sm leading-relaxed text-slate-300">
            <span className="font-semibold text-slate-100">
              {request.hotel_name}
            </span>{" "}
            requires a{" "}
            <span className="font-mono font-semibold text-amber-300">
              {currency} {amount}
            </span>{" "}
            fee to hold your room.
          </p>
        )}

        <p className="mt-3 text-xs text-slate-500">
          This exceeds the agent's autonomous spending limit
          {request.limit != null ? (
            <>
              {" "}
              (<span className="font-mono">{currency} {request.limit.toFixed(2)}</span>)
            </>
          ) : null}
          , so the Hospitality Agent has paused and is waiting for your
          decision. Approving resumes the negotiation immediately.
        </p>

        {error && (
          <p className="mt-3 rounded-lg border border-red-500/40 bg-red-500/10 px-3 py-2 text-xs text-red-300">
            {error}
          </p>
        )}

        <div className="mt-5 flex gap-3">
          <button
            type="button"
            onClick={handleApprove}
            disabled={loading}
            className="flex-1 rounded-xl bg-amber-500 px-4 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-amber-400 disabled:cursor-not-allowed disabled:opacity-60"
          >
            {loading ? "Approving…" : "Approve & Pay"}
          </button>
          <button
            type="button"
            onClick={onResolved}
            disabled={loading}
            className="rounded-xl border border-slate-700 px-4 py-2.5 text-sm font-medium text-slate-300 transition hover:bg-slate-800 disabled:opacity-60"
          >
            Dismiss
          </button>
        </div>
      </div>
    </div>
  );
}
