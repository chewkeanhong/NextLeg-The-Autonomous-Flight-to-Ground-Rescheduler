import { useCallback, useEffect, useMemo, useState } from "react";
import { Header } from "../components/Header";
import { ItineraryPanel } from "../components/ItineraryPanel";
import { AgentEventStream } from "../components/AgentEventStream";
import { ApprovalModal } from "../components/ApprovalModal";
import { DisruptionModal } from "../components/DisruptionModal";
import { FlightRebookingModal } from "../components/FlightRebookingModal";
import { TransportNoticeModal } from "../components/TransportNoticeModal";
import { RegionClocks } from "../components/RegionClocks";
import {
  TRAVELER_TYPE_META,
  useUser,
} from "../context/UserContext";
import { useAgentStream } from "../hooks/useAgentStream";
import { deriveItinerary, emptySnapshot } from "../lib/deriveItinerary";
import { getItinerary, resetDemoTrip, saveTravelerPrefs } from "../lib/api";
import { ACTIVE_USER_ID, TRIP_ID, TRIP_ID_OVERRIDDEN } from "../config";
import type { Itinerary } from "../types";

/**
 * Tab 1: the live autonomous dashboard. Layout is intentionally identical to
 * the pre-routing version — LIVE ITINERARY and AGENT EVENT STREAM sit
 * side-by-side. The page additionally consumes the global UserContext so the
 * active profile class and autonomy budget always reflect the settings page.
 */
export function DashboardPage() {
  const {
    profile,
    setHasAcknowledgedReschedule,
    markRescheduled,
    transportNotice,
    dismissTransportNotice,
  } = useUser();

  // The trip id starts from config and snaps to the fetched itinerary's PNR
  // so the WebSocket always tracks the active traveler's flight.
  const [tripId, setTripId] = useState<string>(TRIP_ID);
  const { events, status, clear, pendingApproval, resolveApproval } =
    useAgentStream(tripId);

  const [base, setBase] = useState<Itinerary | null>(null);
  const [baseLoading, setBaseLoading] = useState(true);
  const [baseError, setBaseError] = useState<string | null>(null);
  // Local id of the disruption the traveler has acknowledged; a NEW
  // disruption (different id) re-arms the emergency modal.
  const [acknowledgedKey, setAcknowledgedKey] = useState<number | null>(null);
  // Local id of the FlightRebookingAgent BOOKED confirmation the traveler
  // has acknowledged; a NEW confirmation (different id) re-arms the
  // rebooking-success modal.
  const [acknowledgedRebookingKey, setAcknowledgedRebookingKey] =
    useState<number | null>(null);

  // Fold the live event stream into an itinerary snapshot.
  const snapshot = useMemo(() => deriveItinerary(events), [events]);

  const loadItinerary = useCallback(async () => {
    setBaseError(null);
    setBaseLoading(true);
    try {
      const data = await getItinerary(ACTIVE_USER_ID);
      setBase(data);
      // Respect an explicit VITE_TRIP_ID override instead of always
      // snapping to the active user's own PNR.
      if (data.trip_id && !TRIP_ID_OVERRIDDEN) setTripId(data.trip_id);
    } catch (err) {
      // Non-fatal: the panel shows an "unavailable" placeholder.
      console.error("Failed to load itinerary:", err);
      setBaseError(err instanceof Error ? err.message : "request failed");
    } finally {
      setBaseLoading(false);
    }
  }, []);

  // Initial multi-modal itinerary load on mount.
  useEffect(() => {
    void loadItinerary();
  }, [loadItinerary]);

  // The backend keeps its own copy of the active configuration; push the
  // panel's values whenever they change so the autonomous pipeline (hotel
  // autonomy budget included) ALWAYS matches what the traveler sees in
  // Settings - never a hardcoded default. Sync-only: no re-plan triggered
  // (the Settings page owns the explicit Save -> re-plan flow).
  useEffect(() => {
    void saveTravelerPrefs({
      traveler_type: profile.travelerType,
      auto_approve_limit: profile.autoApproveLimit,
      replan: false,
    }).catch(() => {
      // Backend not up yet: the pipeline falls back to its compiled
      // defaults until the next successful sync.
    });
  }, [profile]);

  // When a run finishes (DONE event), refresh the itinerary snapshot so the
  // panel reflects the healed schedule persisted by the agents. While a live
  // disruption is still unacknowledged the panel must keep showing the
  // pristine (on-time) schedule, so the refetch is deferred until the
  // traveler acknowledges (``revealed`` flips and re-runs this effect).
  const last = events[events.length - 1];
  const doneKey = last?.phase === "DONE" ? last.localId : null;

  const disruption = snapshot.disruption;
  // Replayed history (page reloads after a run) must not re-raise the modal;
  // only a live DISRUPTION_DETECTED triggers the emergency overlay.
  const showEmergency =
    disruption != null &&
    !disruption.replayed &&
    acknowledgedKey !== disruption.localId;

  // A live, unacknowledged disruption keeps the left panel on the original
  // (undelayed) schedule; only after "Acknowledge & Confirm" does the
  // dashboard flip to the healed times. Replayed history shows everything.
  const disruptionActive = disruption != null && !disruption.replayed;
  const revealed =
    !disruptionActive || acknowledgedKey === disruption.localId;

  // Rebooking-success overlay: raised once FlightRebookingAgent's real
  // Atlas order actually confirms - a distinct, later beat from the
  // emergency disruption modal above (the real search/verify/order/pay
  // call takes ~60-90s). Gated on `revealed` so it never competes with an
  // still-open disruption modal for the same run; only ever shown for a
  // LIVE confirmation, never replayed history.
  const rebooking = snapshot.flightRebooking;
  const showRebookingSuccess =
    revealed &&
    rebooking.outcome === "BOOKED" &&
    !rebooking.replayed &&
    acknowledgedRebookingKey !== rebooking.localId;

  const handleAcknowledgeRebooking = useCallback(() => {
    if (rebooking.localId != null) setAcknowledgedRebookingKey(rebooking.localId);
  }, [rebooking.localId]);

  useEffect(() => {
    if (doneKey != null && revealed) void loadItinerary();
  }, [doneKey, revealed, loadItinerary]);

  const handleAcknowledge = useCallback(() => {
    if (disruption) setAcknowledgedKey(disruption.localId);
    // Global UX flag: from now on the Live Itinerary shows only the active,
    // assigned transportation (bypassed/closed/skipped legs are filtered).
    setHasAcknowledgedReschedule(true);
    markRescheduled();
  }, [disruption, setHasAcknowledgedReschedule, markRescheduled]);

  // Acknowledging the Settings-triggered reschedule alert confirms the
  // re-optimized chain: the itinerary re-enters its "rescheduled" state and
  // the panel filters back down to the newly assigned legs.
  const handleTransportNoticeAcknowledge = useCallback(() => {
    dismissTransportNotice();
    setHasAcknowledgedReschedule(true);
    markRescheduled();
  }, [dismissTransportNotice, setHasAcknowledgedReschedule, markRescheduled]);

  // "Reset Demo" button: reproduces a cold backend start without actually
  // restarting it. A fresh process always shows a clean on-time trip and
  // then a guaranteed autonomous disruption ~SIMULATION_FIRST_SCAN_DELAY_
  // SECONDS later; this button re-arms that exact same timer server-side
  // (see reset_demo_trip / _arm_scan_job) so a presenter can replay the
  // whole "clean state -> autonomous thunderstorm pop-up -> reschedule"
  // story as many times as they want. The resulting DISRUPTION_DETECTED
  // event arrives over the existing WebSocket stream on its own once the
  // timer fires - no manual re-trigger call needed here.
  const [resetting, setResetting] = useState(false);
  const [resetNote, setResetNote] = useState<string | null>(null);

  const handleReset = useCallback(async () => {
    setResetting(true);
    setResetNote(null);
    try {
      const result = await resetDemoTrip();
      // Wipe the local trace and the acknowledged/rescheduled UX flags so
      // the panel and modal behave exactly like a fresh process start.
      // clear() alone only empties the event trace - `disruption` and
      // `rebooking` are DERIVED from that trace so they correctly fall back
      // to null/empty on the next render, closing DisruptionModal and
      // FlightRebookingModal automatically. pendingApproval and
      // transportNotice are separate pieces of state that clear() never
      // touches, so a still-open ApprovalModal or TransportNoticeModal
      // would otherwise be left stuck on screen after Reset even though
      // the backend has already superseded/cleared them - close both
      // explicitly here too.
      clear();
      resolveApproval();
      dismissTransportNotice();
      setAcknowledgedKey(null);
      setAcknowledgedRebookingKey(null);
      setHasAcknowledgedReschedule(false);
      await loadItinerary();
      setResetNote(
        `Reset — next disruption fires automatically in ~${result.next_disruption_seconds}s.`
      );
    } catch (err) {
      setResetNote(
        err instanceof Error ? err.message : "Reset request failed."
      );
    } finally {
      setResetting(false);
    }
  }, [
    clear,
    resolveApproval,
    dismissTransportNotice,
    loadItinerary,
    setHasAcknowledgedReschedule,
  ]);

  return (
    <div className="flex h-full flex-col">
      <Header connection={status} />

      <main className="mx-auto flex w-full max-w-7xl flex-1 flex-col gap-5 p-5">
        {/* Status bar */}
        <div className="flex flex-col gap-3 rounded-2xl border border-slate-800 bg-slate-900/40 p-4 sm:flex-row sm:items-center sm:justify-between">
          <div>
            <p className="flex items-center gap-2 text-sm font-medium text-slate-200">
              <span className="relative flex h-2 w-2">
                <span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-emerald-400 opacity-60" />
                <span className="relative inline-flex h-2 w-2 rounded-full bg-emerald-500" />
              </span>
              Autonomous monitoring active
            </p>
            <p className="text-xs text-slate-500">
              Watching trip{" "}
              <span className="font-mono text-slate-300">{tripId}</span> · the
              environment simulator injects disruptions and agents re-sequence
              ground transit on their own.
            </p>
            {/* Active configuration straight from the global UserContext. */}
            <div className="mt-2 flex flex-wrap items-center gap-2">
              <span className="rounded-full border border-brand/40 bg-brand/10 px-2.5 py-0.5 text-[11px] font-medium text-brand">
                {TRAVELER_TYPE_META[profile.travelerType].icon}{" "}
                {TRAVELER_TYPE_META[profile.travelerType].label} profile
              </span>
              <span className="rounded-full border border-emerald-500/30 bg-emerald-500/10 px-2.5 py-0.5 font-mono text-[11px] text-emerald-300">
                Auto-approve ≤ MYR {profile.autoApproveLimit}
              </span>
            </div>
          </div>
          <div className="flex flex-col items-start gap-2 sm:items-end">
            <RegionClocks
              origin={base?.flight.origin ?? null}
              destination={base?.flight.destination ?? null}
            />
            <button
              type="button"
              onClick={handleReset}
              disabled={resetting}
              title="Reset this trip to on-time and re-arm the autonomous disruption timer — identical to a fresh start."
              className="rounded-lg border border-amber-500/40 bg-amber-500/10 px-3 py-1.5 text-xs font-semibold text-amber-300 transition hover:bg-amber-500/20 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {resetting ? "RESETTING…" : "RESET"}
            </button>
            {resetNote && (
              <p className="max-w-[220px] text-right text-[11px] text-slate-500">
                {resetNote}
              </p>
            )}
          </div>
        </div>

        {/* Two-column dashboard */}
        <div className="grid flex-1 grid-cols-1 gap-5 lg:grid-cols-2">
          <ItineraryPanel
            base={base}
            snapshot={revealed ? snapshot : emptySnapshot()}
            loading={baseLoading}
            error={baseError}
          />
          <AgentEventStream
            events={events}
            connection={status}
            onClear={clear}
          />
        </div>
      </main>

      {/* "Transportation Rescheduled" notice raised by a Settings profile
          change. Sits below the emergency overlays (z-30 vs z-40/z-50). */}
      {transportNotice != null && (
        <TransportNoticeModal
          profileLabel={transportNotice.profileLabel}
          onAcknowledge={handleTransportNoticeAcknowledge}
        />
      )}

      {/* Emergency overlay: raised on DISRUPTION_DETECTED, live before/after. */}
      {showEmergency && (
        <DisruptionModal
          disruption={disruption}
          base={base}
          snapshot={snapshot}
          onAcknowledge={handleAcknowledge}
        />
      )}

      {/* Rebooking-success overlay: raised once FlightRebookingAgent's real
          Atlas order confirms - see showRebookingSuccess above for why it's
          gated on `revealed` instead of racing the emergency overlay. */}
      {showRebookingSuccess && (
        <FlightRebookingModal
          rebooking={rebooking}
          onAcknowledge={handleAcknowledgeRebooking}
        />
      )}

      {/* Human-in-the-loop: pauses the viewer until a high penalty is approved.
          Sits above the emergency overlay (z-50 vs z-40). */}
      <ApprovalModal
        request={pendingApproval}
        onResolved={resolveApproval}
        priorPenaltyMyr={snapshot.priorHotelPenaltyMyr}
      />
    </div>
  );
}
