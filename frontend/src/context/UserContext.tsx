import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";

/** Traveler profile classes driving agent behavior. */
export type TravelerType =
  | "standard_leisure"
  | "business_executive"
  | "student"
  | "family_trip";

/** Display metadata for every traveler profile class. */
export const TRAVELER_TYPE_META: Record<
  TravelerType,
  { label: string; icon: string; blurb: string }
> = {
  standard_leisure: {
    label: "Standard Leisure",
    icon: "🌴",
    blurb:
      "Balanced rebooking: standard rides and rail with no premium upgrades.",
  },
  business_executive: {
    label: "Business Executive",
    icon: "💼",
    blurb:
      "Bypasses standard rail for a premium executive car and skips concession pricing.",
  },
  student: {
    label: "Student",
    icon: "🎓",
    blurb:
      "Keeps rail connections and applies concession fares on rebooked tickets.",
  },
  family_trip: {
    label: "Family Trip",
    icon: "👨‍👩‍👧",
    blurb:
      "Prefers spacious rides and minimizes transfers when rebooking ground legs.",
  },
};

/** Map a backend traveler_type onto the richer frontend profile classes. */
export function mapBackendTravelerType(
  backendType: string | undefined
): TravelerType | null {
  switch (backendType) {
    case "business":
      return "business_executive";
    case "student":
      return "student";
    case "leisure":
      return "standard_leisure";
    default:
      return null;
  }
}

function isTravelerType(v: unknown): v is TravelerType {
  return (
    v === "standard_leisure" ||
    v === "business_executive" ||
    v === "student" ||
    v === "family_trip"
  );
}

/** Globally shared active-traveler configuration. */
export interface UserProfile {
  /**
   * Profile class consumed by the transit agents: drives rail bypass,
   * concession fares and vehicle tier selection during rebooking.
   */
  travelerType: TravelerType;
  /**
   * Cost-bounded autonomy budget (MYR): the maximum hotel late-arrival
   * penalty the Hospitality Agent may approve without pausing for a human.
   */
  autoApproveLimit: number;
}

/** Pending "Transportation Rescheduled" notice raised by a Settings save. */
export interface TransportNotice {
  /** Monotonic id so every new save re-arms the dashboard modal. */
  id: number;
  /** Display label of the newly saved traveler profile. */
  profileLabel: string;
}

interface UserContextValue {
  profile: UserProfile;
  /** Replace the active configuration (persisted to localStorage). */
  saveProfile: (next: UserProfile) => void;
  /**
   * True once the traveler clicked "Acknowledge" on the disruption modal
   * (session-only). The Live Itinerary then shows only the active, assigned
   * transportation instead of bypassed/closed/skipped candidates.
   */
  hasAcknowledgedReschedule: boolean;
  setHasAcknowledgedReschedule: (value: boolean) => void;
  /**
   * True once the itinerary has been rescheduled by the agents — set when
   * the disruption or the profile-change reschedule notice is acknowledged.
   * A profile change in Settings resets it together with the acknowledgement
   * flag, so the new persona's legs render unfiltered again.
   */
  isRescheduled: boolean;
  markRescheduled: () => void;
  /** Notice pending on the dashboard after a profile change in Settings. */
  transportNotice: TransportNotice | null;
  raiseTransportNotice: (profileLabel: string) => void;
  dismissTransportNotice: () => void;
}

export const DEFAULT_PROFILE: UserProfile = {
  travelerType: "business_executive",
  autoApproveLimit: 50,
};

const STORAGE_KEY = "nextleg.user-profile";

function loadStoredProfile(): UserProfile {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    if (!raw) return DEFAULT_PROFILE;
    const parsed = JSON.parse(raw) as Partial<UserProfile>;
    return {
      // Tolerate legacy values ("business") persisted before the four-class
      // model by routing them through the backend mapping.
      travelerType: isTravelerType(parsed.travelerType)
        ? parsed.travelerType
        : mapBackendTravelerType(
            typeof parsed.travelerType === "string"
              ? parsed.travelerType
              : undefined
          ) ?? DEFAULT_PROFILE.travelerType,
      autoApproveLimit:
        typeof parsed.autoApproveLimit === "number" &&
        Number.isFinite(parsed.autoApproveLimit)
          ? parsed.autoApproveLimit
          : DEFAULT_PROFILE.autoApproveLimit,
    };
  } catch {
    // Corrupt storage falls back to the defaults rather than crashing boot.
    return DEFAULT_PROFILE;
  }
}

const UserContext = createContext<UserContextValue | null>(null);

/** Provides the active traveler's profile to every route. */
export function UserProvider({ children }: { children: React.ReactNode }) {
  const [profile, setProfile] = useState<UserProfile>(loadStoredProfile);
  // Session-only UX state: acknowledgement flag + pending reschedule notice.
  const [hasAcknowledgedReschedule, setHasAcknowledgedReschedule] =
    useState(false);
  const [isRescheduled, setIsRescheduled] = useState(false);
  const [transportNotice, setTransportNotice] = useState<TransportNotice | null>(
    null
  );
  const noticeSeq = useRef(0);

  // Persist configuration so a page reload keeps the traveler's choices.
  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify(profile));
    } catch {
      // Storage may be unavailable (private mode); state still works in-memory.
    }
  }, [profile]);

  const saveProfile = useCallback((next: UserProfile) => setProfile(next), []);

  const markRescheduled = useCallback(() => setIsRescheduled(true), []);

  const raiseTransportNotice = useCallback((profileLabel: string) => {
    noticeSeq.current += 1;
    setTransportNotice({ id: noticeSeq.current, profileLabel });
  }, []);
  const dismissTransportNotice = useCallback(
    () => setTransportNotice(null),
    []
  );

  const value = useMemo(
    () => ({
      profile,
      saveProfile,
      hasAcknowledgedReschedule,
      setHasAcknowledgedReschedule,
      isRescheduled,
      markRescheduled,
      transportNotice,
      raiseTransportNotice,
      dismissTransportNotice,
    }),
    [
      profile,
      saveProfile,
      hasAcknowledgedReschedule,
      isRescheduled,
      markRescheduled,
      transportNotice,
      raiseTransportNotice,
      dismissTransportNotice,
    ]
  );

  return <UserContext.Provider value={value}>{children}</UserContext.Provider>;
}

/** Access the global traveler profile; must be used inside UserProvider. */
export function useUser(): UserContextValue {
  const ctx = useContext(UserContext);
  if (!ctx) throw new Error("useUser must be used within a <UserProvider>");
  return ctx;
}
