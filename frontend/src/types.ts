// Shared types mirroring the NextLeg FastAPI backend contracts.

/** Flight lifecycle states reported by the Atlas sandbox. */
export type FlightStatus =
  | "ON_TIME"
  | "DELAYED"
  | "CANCELLED"
  | "BOARDING"
  | "DEPARTED";

/** Agent event phases streamed over the WebSocket. */
export type EventPhase =
  | "MONITOR"
  | "CALCULATE"
  | "EXECUTE"
  | "ALERT"
  | "INFO"
  | "DONE";

/** GET /api/flights/{pnr}/status */
export interface FlightStatusResponse {
  pnr: string;
  flight_number: string;
  origin: string;
  destination: string;
  status: FlightStatus;
  scheduled_departure: string;
  estimated_departure: string;
  scheduled_arrival: string;
  estimated_arrival: string;
  delay_minutes: number;
}

/** A single agent thought-trace streamed from the backend event bus. */
export interface TripEvent {
  trip_id: string;
  seq: number;
  timestamp: string;
  agent: string;
  phase: EventPhase;
  message: string;
  data: Record<string, unknown>;
}

/** POST /api/simulate/disruption request body. */
export interface SimulateDisruptionRequest {
  pnr: string;
  delay_minutes: number;
  force_ktm_soldout?: boolean;
  wait?: boolean;
}

/** Ack returned when the loop is dispatched in the background (wait=false). */
export interface SimulationAck {
  trip_id: string;
  delay_minutes: number;
  accepted: boolean;
  stream_ws: string;
  stream_sse: string;
  message: string;
}

/** Connection lifecycle of the agent WebSocket stream. */
export type ConnectionStatus =
  | "idle"
  | "connecting"
  | "open"
  | "closed"
  | "error";

/**
 * Cost-bounded autonomy: emitted by the Hospitality Agent when a penalty
 * exceeds its budget and the agent pauses for a human decision.
 */
export const REQUIRES_HUMAN_APPROVAL = "REQUIRES_HUMAN_APPROVAL" as const;

export interface HumanApprovalRequest {
  type: typeof REQUIRES_HUMAN_APPROVAL;
  penalty_amount: number;
  hotel_name: string;
  hotel_booking_id: number;
  currency?: string;
  limit?: number;
}

/** POST /api/agent/approve-penalty request body. */
export interface ApprovePenaltyRequest {
  hotel_booking_id: number;
}

/** POST /api/agent/approve-penalty response body. */
export interface ApprovePenaltyResponse {
  approved: boolean;
  hotel_booking_id: number;
  message: string;
}

// ---------------------------------------------------------------------------
// Traveler itinerary (GET /api/itinerary/{user_id})
// ---------------------------------------------------------------------------

/** Traveler profile attached to the itinerary. */
export interface TravelerInfo {
  id: number;
  name: string;
  contact_email: string;
  traveler_type: "business" | "student" | "leisure" | string;
}

/** Flight leg with live status mirrored from the Atlas sandbox. */
export interface ItineraryFlight {
  pnr: string;
  flight_number: string;
  origin: string;
  destination: string;
  status: FlightStatus;
  scheduled_departure: string | null;
  scheduled_arrival: string;
  estimated_arrival: string;
  delay_minutes: number;
}

/** Original ride-hailing leg timed off the flight arrival. */
export interface ItineraryGrab {
  booking_id: string;
  pickup_time: string;
  pickup_location: string;
}

/** Original onward rail leg timed off the flight arrival. */
export interface ItineraryKtm {
  ticket_id: string;
  train_number: string;
  ticket_class: string;
  origin: string;
  destination: string;
  departure_time: string;
}

/** Accommodation reservation with its late-arrival penalty rules. */
export interface ItineraryHotel {
  booking_id: number;
  hotel_name: string;
  original_check_in: string;
  no_show_deadline: string;
  hourly_late_penalty: number;
  currency: string;
}

/**
 * One ordered ground-transit segment of the KLIA -> hotel journey
 * (backend TransitSegment). Ground transit is returned as an array
 * (`ground_legs`): business travelers get ONE Executive Grab segment,
 * students get TWO segments (KTM train + last-mile standard Grab); the
 * hotel ETA is the arrival_time of the final segment.
 */
export interface TransitSegment {
  /** GRAB | KTM. */
  mode: string;
  /** Segment start (pickup point/station). */
  origin: string;
  /** Segment end (station/hotel). */
  destination: string;
  /** Pickup time (Grab) or departure time (rail). */
  time: string;
  /** Projected arrival at this segment's destination (hotel ETA on the final leg). */
  arrival_time: string | null;
  /** Vehicle/service class: EXECUTIVE / STANDARD / ticket class. */
  service_tier: string;
  /** Human-readable note for the segment. */
  detail: string;
  /** True for the appended station -> hotel connection. */
  last_mile: boolean;
}

/** One traveler's complete multi-modal itinerary. */
export interface Itinerary {
  traveler: TravelerInfo;
  trip_id: string;
  flight: ItineraryFlight;
  grab: ItineraryGrab | null;
  ktm: ItineraryKtm | null;
  hotel: ItineraryHotel | null;
  /** Assigned ground-transit segments in journey order. */
  ground_legs: TransitSegment[];
}

// ---------------------------------------------------------------------------
// Emergency disruption events
// ---------------------------------------------------------------------------

/**
 * Emitted by the environment simulator the moment an autonomous delay is
 * injected. Dashboards raise the emergency reschedule overlay on this type.
 */
export const DISRUPTION_DETECTED = "DISRUPTION_DETECTED" as const;

export interface DisruptionEvent {
  type: typeof DISRUPTION_DETECTED;
  flight_number: string;
  cause: string;
  delay_minutes: number;
  previous_eta: string;
  new_eta: string;
}
