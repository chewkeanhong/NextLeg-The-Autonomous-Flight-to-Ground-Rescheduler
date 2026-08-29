// Fold the agent event stream into a live itinerary snapshot.
//
// The dashboard loads the *original* itinerary from GET /api/itinerary/{id};
// this reducer tracks everything the agent cascade *changes* during a
// disruption: the delay itself, Grab/KTM reschedules (including night-fare
// and rail-closure fallbacks) and the hotel late check-in negotiation.
// Field names mirror the `data` payloads published in
// app/services/agent_engine.py, environment_simulation.py and
// hospitality_agent.py.

import type { StreamEvent } from "../hooks/useAgentStream";
import { DISRUPTION_DETECTED } from "../types";

/** The emergency disruption signal that raises the modal overlay. */
export interface DisruptionDerived {
  /** Stream-local id, used to re-arm the modal for a new disruption. */
  localId: number;
  flightNumber: string | null;
  cause: string;
  delayMinutes: number;
  previousEta: string | null;
  newEta: string | null;
  /** True when folded in from a post-connect history replay (no modal). */
  replayed: boolean;
}

export interface GrabDerived {
  /** ISO pickup / dispatch-window start, or null before any run. */
  pickup: string | null;
  failed: boolean;
  /** Vehicle class booked by the agent (EXECUTIVE for business profiles). */
  serviceTier: string | null;
  /** True when the midnight surcharge / night-fare pricing was applied. */
  nightFare: boolean;
  /** True when the mode optimizer assigned the rail leg instead. */
  skipped: boolean;
}

export interface KtmDerived {
  trainNumber: string | null;
  departure: string | null;
  /** True when rail was sold out and we fell back to an intercity coach. */
  fallback: boolean;
  coachDeparture: string | null;
  /** True when the night cutoff cancelled the rebooking entirely. */
  railClosed: boolean;
  /** NIGHT_GRAB | TRANSIT_HOTEL when the rail closure triggered a fallback. */
  nightFallback: string | null;
  /** True when a business profile bypassed standard rail. */
  bypassed: boolean;
  concessionApplied: boolean;
}

export interface HotelDerived {
  hotelName: string | null;
  /** Negotiated late fee (MYR), once the agent has computed it. */
  penaltyMyr: number | null;
  /** How the fee was authorized: within budget or by a human. */
  approvalMode: "AUTO" | "HUMAN_APPROVED" | null;
  /** True while the agent is paused awaiting human approval. */
  awaitingApproval: boolean;
  /** APPROVED | ESCALATED once the receptionist has been notified. */
  outcome: string | null;
  receptionistNotified: boolean;
  escalated: boolean;
}

/** Airport transit hotel booked during a deep-night rail closure. */
export interface TransitHotelDerived {
  hotelName: string | null;
  room: string | null;
  morningTransfer: string | null;
}

/**
 * FlightRebookingAgent's live, real Atlas Sandbox connecting-flight repair —
 * distinct from every other derived field here: this one reflects genuine
 * search/verify/order/pay calls against Atlas, not a mock provider.
 */
export interface FlightRebookingDerived {
  /** True once a missed-connection check has fired for this trip. */
  triggered: boolean;
  connectingFlightNumber: string | null;
  connectingDeparture: string | null;
  /** True while the live Atlas search/order/pay sequence is in flight. */
  searching: boolean;
  newFlightNumber: string | null;
  newDeparture: string | null;
  newArrival: string | null;
  price: number | null;
  currency: string | null;
  /** Real Atlas Sandbox identifiers - proof this is not simulated. */
  orderNo: string | null;
  airlinePnr: string | null;
  ticketNumber: string | null;
  outcome: "PENDING" | "SAFE" | "BOOKED" | "FAILED" | "UNAVAILABLE" | null;
  reason: string | null;
  /** Stream-local id of the confirming (BOOKED) event, used to re-arm the
   * success modal for a NEW rebooking (mirrors DisruptionDerived.localId). */
  localId: number | null;
  /** True when folded in from a post-connect history replay (no modal). */
  replayed: boolean;
}

export interface ItinerarySnapshot {
  disruption: DisruptionDerived | null;
  grab: GrabDerived;
  ktm: KtmDerived;
  hotel: HotelDerived;
  transitHotel: TransitHotelDerived;
  flightRebooking: FlightRebookingDerived;
  /** Count of passenger/hotel messages drafted live by Qwen (DashScope). */
  aiDraftedCount: number;
  delayMinutes: number | null;
  finalStatus: string | null;
  /** The most recently PAID hotel penalty from an EARLIER run on this trip
   * (the negotiation reached APPROVED/ESCALATED). HospitalityAgent always
   * computes its penalty fresh against the ORIGINAL check-in time, not
   * incrementally on top of a prior run - so a later run's `penaltyMyr` is
   * already the new full total, not an add-on. This field exists purely so
   * a later approval/disruption can show the actual top-up owed (new total
   * minus what's already been paid), not double-count it. */
  priorHotelPenaltyMyr: number;
}

function asString(v: unknown): string | null {
  return typeof v === "string" ? v : null;
}

function asNumber(v: unknown): number | null {
  return typeof v === "number" && Number.isFinite(v) ? v : null;
}

export const emptySnapshot = (): ItinerarySnapshot => ({
  disruption: null,
  grab: {
    pickup: null,
    failed: false,
    serviceTier: null,
    nightFare: false,
    skipped: false,
  },
  ktm: {
    trainNumber: null,
    departure: null,
    fallback: false,
    coachDeparture: null,
    railClosed: false,
    nightFallback: null,
    bypassed: false,
    concessionApplied: false,
  },
  hotel: {
    hotelName: null,
    penaltyMyr: null,
    approvalMode: null,
    awaitingApproval: false,
    outcome: null,
    receptionistNotified: false,
    escalated: false,
  },
  transitHotel: { hotelName: null, room: null, morningTransfer: null },
  flightRebooking: {
    triggered: false,
    connectingFlightNumber: null,
    connectingDeparture: null,
    searching: false,
    newFlightNumber: null,
    newDeparture: null,
    newArrival: null,
    price: null,
    currency: null,
    orderNo: null,
    airlinePnr: null,
    ticketNumber: null,
    outcome: null,
    reason: null,
    localId: null,
    replayed: false,
  },
  aiDraftedCount: 0,
  delayMinutes: null,
  finalStatus: null,
  priorHotelPenaltyMyr: 0,
});

/** True for the one INFO event every agent run (first disruption AND every
 * later re-plan) publishes as its very first line - see
 * app.services.agent_engine.run_trip_agent_loop. */
function isRunBoundary(evt: StreamEvent): boolean {
  return (
    evt.agent === "AgentEngine" &&
    evt.phase === "INFO" &&
    evt.message.includes("Autonomous trip agent loop started")
  );
}

/** Reduce the ordered event list into the latest known trip state.
 *
 * A traveler-profile change re-plans an already-disrupted trip, which
 * republishes a FULL fresh event trace onto the SAME accumulating history
 * (see useAgentStream) - so this function folds over every run that has
 * ever happened for this trip, not just the latest one. Per-run trackers
 * (ground legs, hotel negotiation, flight rebooking) are reset at each
 * run-boundary event so a flag set by an EARLIER run (e.g. "KTM bypassed"
 * from a business-profile plan) can never leak into a LATER run's derived
 * state (e.g. a student plan re-run afterward) just because that later
 * run's own events happened not to touch the same field.
 */
export function deriveItinerary(events: StreamEvent[]): ItinerarySnapshot {
  const snap = emptySnapshot();

  for (const evt of events) {
    if (isRunBoundary(evt)) {
      // Bank the run that's about to be wiped: if its hotel negotiation
      // actually reached a paid outcome, its penalty becomes the new
      // "already paid" baseline for whatever run comes next - REPLACING,
      // not adding to, the previous baseline, since HospitalityAgent
      // recomputes each run's penalty fresh against the original check-in
      // time rather than stacking on top of the prior run's fee.
      if (snap.hotel.receptionistNotified && snap.hotel.penaltyMyr != null) {
        snap.priorHotelPenaltyMyr = snap.hotel.penaltyMyr;
      }
      const fresh = emptySnapshot();
      snap.grab = fresh.grab;
      snap.ktm = fresh.ktm;
      snap.hotel = fresh.hotel;
      snap.transitHotel = fresh.transitHotel;
      snap.flightRebooking = fresh.flightRebooking;
      snap.finalStatus = fresh.finalStatus;
      snap.delayMinutes = fresh.delayMinutes;
      // `disruption` deliberately does NOT reset here: its own
      // DISRUPTION_DETECTED event fires BEFORE this boundary marker within
      // the same run (see simulate_environment_disruption, called before
      // run_trip_agent_loop), so by the time this marker is reached the
      // current run's disruption info is already the fresh, correct value
      // - resetting it here would wipe out what this same run just set.
      //
      // finalStatus, by contrast, is a real staleness trap: it is set only
      // when THIS run's own DONE event fires. A re-plan that pauses on a
      // fresh human-approval gate (e.g. a different profile's recalculated
      // hotel penalty now exceeds the budget) has NOT reached DONE yet, so
      // without this reset the dashboard would keep showing the PREVIOUS
      // run's "HEALED" badge while simultaneously showing this run's very
      // real "awaiting approval" hotel state - two different runs' status
      // on screen at once, reading as one contradictory badge.
    }

    const data = (evt.data ?? {}) as Record<string, unknown>;
    const provider = asString(data.provider);
    const type = asString(data.type);

    // -- Emergency disruption signal (raises the modal) --------------------
    if (type === DISRUPTION_DETECTED) {
      snap.disruption = {
        localId: evt.localId,
        flightNumber: asString(data.flight_number),
        cause: asString(data.cause) ?? "Flight delay detected",
        delayMinutes: asNumber(data.delay_minutes) ?? 0,
        previousEta: asString(data.previous_eta),
        newEta: asString(data.new_eta),
        replayed: evt.replayed === true,
      };
    }

    if (evt.phase === "MONITOR" && typeof data.delay_minutes === "number") {
      snap.delayMinutes = data.delay_minutes;
    }

    // -- Grab reschedule -----------------------------------------------------
    if (provider === "GRAB") {
      if (evt.phase === "EXECUTE" && data.outcome === "BYPASSED") {
        // Mode optimizer assigned the rail leg: the ride keeps its original
        // pickup and is simply not rescheduled.
        snap.grab = { ...snap.grab, skipped: true };
      } else if (evt.phase === "EXECUTE") {
        snap.grab = {
          pickup: asString(data.new_pickup),
          failed: false,
          serviceTier: asString(data.service_tier),
          nightFare: data.night_fare === true,
          skipped: false,
        };
      } else if (evt.phase === "ALERT") {
        snap.grab = { ...snap.grab, failed: true };
      }
    }

    // -- KTM rail reschedule (incl. closure / bypass / coach fallback) ------
    if (provider === "KTM") {
      if (evt.phase === "EXECUTE" && data.outcome === "RAIL_CLOSED") {
        snap.ktm = {
          ...snap.ktm,
          railClosed: true,
          nightFallback: asString(data.night_fallback),
        };
      } else if (evt.phase === "EXECUTE" && data.outcome === "BYPASSED") {
        snap.ktm = { ...snap.ktm, bypassed: true };
      } else if (evt.phase === "EXECUTE") {
        // A genuine reschedule: rebuild the full record rather than
        // spreading over whatever this run's OWN earlier KTM events (or,
        // pre-run-boundary-reset, a previous run's) left behind - a
        // successful reschedule means none of railClosed/bypassed/
        // nightFallback apply, full stop.
        snap.ktm = {
          trainNumber: asString(data.train_number),
          departure: asString(data.new_departure),
          fallback: false,
          coachDeparture: null,
          railClosed: false,
          nightFallback: null,
          bypassed: false,
          concessionApplied: data.concession_applied === true,
        };
      } else if (evt.phase === "ALERT") {
        snap.ktm = {
          ...snap.ktm,
          fallback: true,
          coachDeparture: asString(data.coach_departure),
        };
      }
    }

    // -- FlightRebookingAgent: live, real Atlas Sandbox rebooking -----------
    if (provider === "ATLAS") {
      if (evt.phase === "MONITOR") {
        snap.flightRebooking = {
          ...snap.flightRebooking,
          triggered: true,
          searching: true,
          connectingFlightNumber: asString(data.connecting_flight),
          connectingDeparture: asString(data.scheduled_departure),
          outcome: "PENDING",
        };
      } else if (evt.phase === "CALCULATE") {
        snap.flightRebooking = {
          ...snap.flightRebooking,
          searching: true,
          price: asNumber(data.price) ?? snap.flightRebooking.price,
          currency: asString(data.currency) ?? snap.flightRebooking.currency,
        };
      } else if (evt.phase === "EXECUTE") {
        snap.flightRebooking = {
          ...snap.flightRebooking,
          searching: false,
          outcome: "BOOKED",
          newFlightNumber: asString(data.flight_number),
          newDeparture: asString(data.departure),
          newArrival: asString(data.arrival),
          orderNo: asString(data.order_no),
          airlinePnr: asString(data.airline_pnr),
          ticketNumber: asString(data.ticket_number),
          localId: evt.localId,
          replayed: evt.replayed === true,
        };
      } else if (evt.phase === "ALERT") {
        snap.flightRebooking = {
          ...snap.flightRebooking,
          searching: false,
          outcome: "FAILED",
          reason: asString(data.reason) ?? asString(data.error),
        };
      }
    }
    // Note: a connection checked and found safe (NOT_TRIGGERED) never
    // publishes a stream event at all (see FlightRebookingAgent.maybe_rebook),
    // so trips without an at-risk connection simply show no card below.

    // -- Passenger / hotel messages drafted live by Qwen (DashScope) --------
    if (type === "AI_DRAFTED") {
      snap.aiDraftedCount += 1;
    }

    // -- Airport transit hotel (deep-night fallback) -------------------------
    if (provider === "HOTEL" && evt.phase === "EXECUTE") {
      const raw = (data.raw ?? {}) as Record<string, unknown>;
      snap.transitHotel = {
        hotelName: asString(raw.hotel_name),
        room: asString(raw.room),
        morningTransfer: asString(data.morning_transfer),
      };
    }

    // -- Hospitality Agent: cost-bounded autonomy + negotiation --------------
    if (type === "AUTO_APPROVED") {
      snap.hotel = {
        ...snap.hotel,
        hotelName: asString(data.hotel_name) ?? snap.hotel.hotelName,
        penaltyMyr: asNumber(data.penalty_amount) ?? snap.hotel.penaltyMyr,
        approvalMode: "AUTO",
      };
    } else if (type === "REQUIRES_HUMAN_APPROVAL") {
      snap.hotel = {
        ...snap.hotel,
        hotelName: asString(data.hotel_name) ?? snap.hotel.hotelName,
        penaltyMyr: asNumber(data.penalty_amount) ?? snap.hotel.penaltyMyr,
        awaitingApproval: true,
      };
    } else if (type === "HUMAN_APPROVED") {
      snap.hotel = {
        ...snap.hotel,
        approvalMode: "HUMAN_APPROVED",
        awaitingApproval: false,
      };
    } else if (
      evt.agent === "HospitalityAgent" &&
      evt.phase === "EXECUTE" &&
      typeof data.outcome === "string"
    ) {
      // Negotiation result: the receptionist has been notified.
      snap.hotel = {
        ...snap.hotel,
        hotelName: asString(data.hotel_name) ?? snap.hotel.hotelName,
        penaltyMyr: asNumber(data.penalty_myr) ?? snap.hotel.penaltyMyr,
        outcome: asString(data.outcome),
        receptionistNotified: true,
        escalated: data.escalated === true,
        awaitingApproval: false,
      };
    }

    if (evt.phase === "DONE" && typeof data.final_status === "string") {
      snap.finalStatus = data.final_status;
    }
  }

  return snap;
}
