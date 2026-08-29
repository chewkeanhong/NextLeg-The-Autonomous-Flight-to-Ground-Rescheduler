import { useCallback, useState } from "react";
import { Header } from "../components/Header";
import { Toast } from "../components/Toast";
import {
  TRAVELER_TYPE_META,
  useUser,
  type TravelerType,
} from "../context/UserContext";
import { saveTravelerPrefs } from "../lib/api";

/**
 * Boundaries for the autonomy budget slider (MYR).
 *
 * Sized against what the demo actually produces: FlightRebookingAgent's
 * missed-connection rebooking (stage 1) typically negotiates a MYR 30-60
 * penalty on its own; the later independent delay (stage 2, landing on the
 * already-rebooked flight) compounds it further, commonly MYR 250-350 and
 * up to ~450 at the simulator's maximum roll. 200 (the old max) could
 * never actually reach "fully autonomous" for a stage-2 penalty - the
 * slider would top out still short of it. 500 comfortably clears that
 * ceiling, so both ends of the slider are genuinely demonstrable: low for
 * human-approval, high for auto-approve.
 */
const LIMIT_MIN = 0;
const LIMIT_MAX = 500;
const LIMIT_STEP = 25;

/** Dropdown options in display order. */
const TRAVELER_TYPE_ORDER: TravelerType[] = [
  "standard_leisure",
  "business_executive",
  "student",
  "family_trip",
];

/**
 * Traveler Profile & Settings page.
 *
 * Edits the global UserContext (traveler_type + auto-approve budget). Save
 * commits to the context, persists to localStorage and confirms with a toast;
 * the live dashboard reads the same context, so changes apply immediately.
 */
export function SettingsPage() {
  const {
    profile,
    saveProfile,
    raiseTransportNotice,
    setHasAcknowledgedReschedule,
    isRescheduled,
  } = useUser();

  // Local draft state so the form only commits on "Save Configuration".
  const [travelerType, setTravelerType] = useState<TravelerType>(
    profile.travelerType
  );
  const [autoApproveLimit, setAutoApproveLimit] = useState<number>(
    profile.autoApproveLimit
  );
  const [toast, setToast] = useState<string | null>(null);

  const dirty =
    travelerType !== profile.travelerType ||
    autoApproveLimit !== profile.autoApproveLimit;

  const handleSave = useCallback(async () => {
    // A profile-class change resets the reschedule lifecycle: the itinerary
    // leaves its acknowledged "rescheduled" state so the new persona's legs
    // render unfiltered, and — only when a reschedule had already happened —
    // the dashboard's "Transportation Rescheduled" alert is re-armed.
    const profileChanged = travelerType !== profile.travelerType;
    const wasRescheduled = isRescheduled;
    saveProfile({ travelerType, autoApproveLimit });
    if (profileChanged) {
      setHasAcknowledgedReschedule(false);
      if (wasRescheduled) {
        raiseTransportNotice(TRAVELER_TYPE_META[travelerType].label);
      }
    }
    // Push the configuration to the backend so the autonomous pipeline
    // (transit tiers + hotel autonomy budget) honors it; disrupted trips
    // are re-planned and the dashboard raises a fresh disruption overlay.
    try {
      const ack = await saveTravelerPrefs({
        traveler_type: travelerType,
        auto_approve_limit: autoApproveLimit,
      });
      setToast(
        ack.replanned_pnrs.length > 0
          ? "Configuration saved — disrupted trips are being re-planned."
          : "Configuration saved — agents will use the new profile."
      );
    } catch {
      setToast("Saved locally, but the backend is unreachable.");
    }
  }, [
    saveProfile,
    profile.travelerType,
    travelerType,
    autoApproveLimit,
    raiseTransportNotice,
    setHasAcknowledgedReschedule,
    isRescheduled,
  ]);

  const activeMeta = TRAVELER_TYPE_META[travelerType];

  return (
    <div className="flex h-full flex-col">
      {/* No stream is owned by this page, so the badge shows Idle. */}
      <Header connection="idle" />

      <main className="flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-3xl animate-fade-in p-5">
      {/* Page heading */}
      <div className="mb-5">
        <h2 className="text-xl font-semibold tracking-tight text-slate-100">
          Traveler Profile &amp; Settings
        </h2>
        <p className="mt-1 text-sm text-slate-500">
          Tune how the autonomous agents act on your behalf. Changes apply to
          the live dashboard immediately after saving.
        </p>
      </div>

      {/* Traveler type */}
      <section className="mb-5 rounded-2xl border border-slate-800 bg-slate-900/40 p-5">
        <div className="mb-3">
          <h3 className="text-sm font-semibold text-slate-200">
            Traveler profile
          </h3>
          <p className="text-xs text-slate-500">
            Drives profile-aware rebooking: vehicle tiers, rail bypass and
            concession fares.
          </p>
        </div>

        <label className="block">
          <span className="mb-1.5 block text-xs font-medium uppercase tracking-wider text-slate-400">
            Profile class
          </span>
          <select
            value={travelerType}
            onChange={(e) => setTravelerType(e.target.value as TravelerType)}
            className="w-full cursor-pointer rounded-xl border border-slate-700 bg-slate-800/60 px-4 py-2.5 text-sm font-medium text-slate-100 shadow-inner shadow-black/20 outline-none transition hover:border-slate-600 focus:border-brand focus:ring-2 focus:ring-brand/30"
          >
            {TRAVELER_TYPE_ORDER.map((value) => (
              <option key={value} value={value}>
                {TRAVELER_TYPE_META[value].icon} {TRAVELER_TYPE_META[value].label}
              </option>
            ))}
          </select>
        </label>

        <p className="mt-3 rounded-lg border border-brand/30 bg-brand/10 px-3 py-2 text-xs leading-relaxed text-slate-300">
          <span className="font-semibold text-brand">{activeMeta.label}:</span>{" "}
          {activeMeta.blurb}
        </p>
      </section>

      {/* Autonomy budget */}
      <section className="mb-5 rounded-2xl border border-slate-800 bg-slate-900/40 p-5">
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h3 className="text-sm font-semibold text-slate-200">
              Hotel penalty autonomy budget
            </h3>
            <p className="text-xs text-slate-500">
              Maximum late check-in penalty the Hospitality Agent may approve
              without pausing for your decision.
            </p>
          </div>
          <span className="rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-1 font-mono text-sm font-semibold text-emerald-300">
            MYR {autoApproveLimit}
          </span>
        </div>

        <input
          type="range"
          min={LIMIT_MIN}
          max={LIMIT_MAX}
          step={LIMIT_STEP}
          value={autoApproveLimit}
          onChange={(e) => setAutoApproveLimit(Number(e.target.value))}
          aria-label="Auto-approve limit in Malaysian Ringgit"
          className="w-full accent-brand"
        />
        <div className="mt-1 flex justify-between font-mono text-[11px] text-slate-500">
          <span>MYR {LIMIT_MIN} · always ask me</span>
          <span>MYR {LIMIT_MAX} · fully autonomous</span>
        </div>

        {autoApproveLimit <= LIMIT_MIN && (
          <p className="mt-3 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-xs text-amber-300">
            With a zero budget every hotel penalty requires your manual
            approval.
          </p>
        )}
      </section>

      {/* Save */}
      <div className="flex items-center justify-between">
        <p className="text-xs text-slate-500">
          {dirty
            ? "You have unsaved changes."
            : `Active profile: ${TRAVELER_TYPE_META[profile.travelerType].label} · budget MYR ${profile.autoApproveLimit}.`}
        </p>
        <button
          type="button"
          onClick={handleSave}
          disabled={!dirty}
          className="rounded-xl bg-brand px-5 py-2.5 text-sm font-semibold text-white shadow-lg shadow-brand/30 transition hover:bg-brand-dark disabled:cursor-not-allowed disabled:opacity-40"
        >
          Save Configuration
        </button>
      </div>

      <Toast message={toast} onDone={() => setToast(null)} />
        </div>
      </main>
    </div>
  );
}
