# NextLeg — The Autonomous Flight-to-Ground Rescheduler

**Alibaba Cloud × Atlas Agentic AI Hackathon 2026**

NextLeg is an autonomous multi-agent system that resolves the "ripple effect" of
a flight disruption end to end: it detects a delay, repairs the downstream
ground connections (ride-hailing, rail, hotel), and — when the delay is severe
enough to break a booked onward flight — autonomously rebooks that flight
through the **real, live Atlas Flight Booking API**. A model call through
**Alibaba Cloud DashScope (Qwen)** drafts the passenger- and hotel-facing
explanations from the facts the deterministic agents already decided.

## What's real vs. simulated — read this first

Hackathon judges (and future contributors) should not have to reverse-engineer
which parts of a disruption demo are live. Here's the exact boundary:

| Layer | Status | Where |
|---|---|---|
| Flight **delay detection** | **Simulated.** Atlas does not expose a live delay/IRROPS feed to hackathon participants — only search/price/order/ticketing APIs. An APScheduler job injects a plausible delay so the pipeline has something to react to. | `app/services/environment_simulation.py` |
| Ground transit repair (Grab, KTM) | Simulated against an in-process mock store with realistic call shapes, ready to swap for live provider APIs. | `app/services/mock_grab.py`, `mock_ktm.py`, `mock_store.py` |
| Hotel late-checkin negotiation | Simulated mock hotel API; the negotiation logic (autonomy budget, penalty math, escalation) is real. | `app/services/hospitality_agent.py` |
| **Connecting-flight rebooking** | **Real.** Search → verify → order → pay against Atlas's actual Sandbox environment via the authorized `atlas-flight` CLI. Produces a genuine Atlas order number, airline PNR, and ticket number. | `app/services/atlas_cli.py`, `FlightRebookingAgent` in `app/services/agent_engine.py` |
| Passenger / hotel message drafting | **Real** Qwen (Alibaba Cloud DashScope) call when `NEXTLEG_DASHSCOPE_API_KEY` is set; deterministic template fallback otherwise. The model only ever rewords a decision the deterministic agents already made — it never decides fares, routing, or penalties. | `app/services/ai_reasoning.py` |
| Ground-transit road distance/duration (Grab legs) | **Real.** Live driving time/distance from the public OSRM routing service; falls back to calibrated fixed estimates if it's unreachable. Rail legs intentionally keep fixed schedule-based timing — a train's travel time isn't road distance. | `app/services/routing.py` |

Everything in the "real" rows is exercised against Atlas's **Sandbox**
environment specifically — `FlightRebookingAgent` hard-pins the CLI to
Sandbox before every autonomous order/pay call (`settings
.ATLAS_AUTONOMOUS_BOOKING_ENVIRONMENT`), so an unattended agent can never
place a real, paid booking.

## Architecture

```
EnvironmentSimulator (injects a delay)
        │
        ▼
DisruptionMonitorAgent  ──▶  breach? ──▶ no ──▶ done
        │ yes
        ▼
FlightRebookingAgent  (real Atlas API — only if a connecting flight exists
        │                and the new arrival misses it)
        │              search → verify → order create → pay  ⇒ new PNR/ticket
        ▼
TransitCalculatorAgent  (buffers, traveler-profile routing, mode optimizer)
        ▼
ExecutionOrchestratorAgent  (concurrent Grab/KTM reschedule, fallbacks)
        ▼
HospitalityAgent  (late check-in negotiation, cost-bounded autonomy)
        ▼
ai_reasoning.generate_passenger_notification()  (Qwen, with fallback)
```

Every step publishes a human-readable trace to an in-process event bus
(`app/services/event_bus.py`), streamed live to the dashboard over WebSocket/SSE.

## The three required technologies

1. **Atlas travel APIs** — `app/services/atlas_cli.py` shells out to the real,
   authorized `atlas-flight` CLI (not the ground-transit mock) for
   `FlightRebookingAgent`'s connecting-flight recovery: real search, real
   price verification, a real Sandbox order and payment, a real ticket
   number. `GET /api/atlas/status` passes through live `atlas-flight auth
   status` so you can see the connection is genuine, not a label.
2. **Alibaba Cloud** — DashScope (Qwen) is called from
   `app/services/ai_reasoning.py` for the passenger notification and the
   hotel message; set `NEXTLEG_DASHSCOPE_API_KEY` to activate it (see
   `.env.example`). `DEPLOYMENT.md` covers hosting the backend itself on
   Alibaba Cloud ECS.
3. **Qoder** — used during development in two concrete ways: (a) Qoder's
   Sandbox-route discovery guide was what led to finding that `SIN → SZB`
   is a working Atlas Sandbox route pair after `SIN → KUL` returned
   `INTERNAL_ERROR`, which is why that route anchors every real-Atlas
   scenario in this project; (b) Qoder's built-in Qwen3.8 model AI agent
   was used as a coding assistant throughout the build.

## Getting started

### Prerequisites

- Python 3.12+ and [uv](https://docs.astral.sh/uv/getting-started/installation/)
- Node.js 18+ and npm
- **Optional**, to see the real Atlas flight-rebooking agent do genuine
  Sandbox bookings instead of just the simulated ground-transit legs:
  ```powershell
  uv tool install atlas-flight-booking
  atlas-flight auth login
  ```
- **Optional**, to see passenger/hotel messages drafted live by Qwen
  instead of the deterministic templates: a DashScope API key from the
  Alibaba Cloud Model Studio console.

### Run it

```powershell
.\run.ps1
```

That's the whole setup. On first run it installs the backend (`uv`) and
frontend (`npm`) dependencies; every run after that it reseeds the demo
database fresh, starts the FastAPI backend at `http://127.0.0.1:8000`
(interactive API docs at `/docs`) and the Vite dashboard at
`http://localhost:5173`, and opens your browser to it. Press **Ctrl+C** in
that terminal to stop both servers.

```powershell
.\run.ps1 -Reinstall   # force a clean reinstall of dependencies
.\run.ps1 -NoBrowser   # don't auto-open the browser
```

### What you'll see

The dashboard opens on a clean, on-time itinerary for the single demo trip,
`ATLASKL1` (Aiman Hafiz): flight `SQ322`, London Heathrow → Singapore,
already connecting onward to Grand Hyatt Kuala Lumpur via Subang. One
continuous story then plays out on the same Live Itinerary panel and the
same Agent Event Stream — no tabs, no manual trigger:

1. **~5 seconds after your browser connects** — `SQ322` is delayed just
   enough to miss the already-booked onward connection (`TR474`,
   Singapore → Subang). `FlightRebookingAgent` autonomously rebooks it
   through the **real, live Atlas Sandbox API** — search → verify → order →
   pay — producing a genuine Sandbox order number and ticket number, onto
   `OD817` (Atlas Sandbox does not carry Kuala Lumpur Intl, `KUL` — only
   `SZB`, confirmed live via `atlas-flight search`). The dashboard's
   disruption overlay raises with the details, and the full rebooking trace
   streams into the Agent Event Stream panel.
2. **Once the rebooking lands** — the Live Itinerary panel updates to show
   the current plan: `OD817`, and ground transit (Grab / KTM) freshly
   recalculated off its actual Subang arrival — using real driving-time/
   distance from the public OSRM routing service — for whichever traveler
   profile is active, plus the hotel late-checkin negotiation against that
   real, much-later arrival time.
3. **~30 seconds after that finishes** — a second, independent disruption
   (a random cause — a thunderstorm, an ATC ground stop, a technical delay)
   lands on `OD817` itself. There's no connecting flight left to miss, so
   this is a second, ordinary ground-transit + hotel reschedule, exactly
   like the first, for all four traveler profiles.

- **RESET** (top-right of the dashboard) puts the trip back to on-time and
  re-arms the whole two-stage story, so you can replay it — real rebooking
  included — as many times as you want without restarting anything.
- **Settings** lets you switch the active traveler profile (Business
  Executive / Student / Family Trip / Standard Leisure) and the hotel
  penalty autonomy budget — each change re-plans the trip live.

### Enabling the optional live integrations

Copy `.env.example` to `.env` (or export the variables directly) to turn on:

- `NEXTLEG_DASHSCOPE_API_KEY` — live Qwen-drafted passenger/hotel messages.
- Atlas — used automatically once you've run `atlas-flight auth login`
  above; no extra configuration needed.

Everything runs correctly with neither configured — both degrade to their
deterministic fallback paths. See `.env.example` for the full settings list.

### Manual escape hatch

The two-stage story above needs no manual step, but two exist if you want
them: `POST /api/simulate/environment` (`/docs`) fires one extra, on-demand
disruption on `ATLASKL1` outside the scripted flow (never auto-armed, so it
can't race stage 1/2); `POST /api/simulate/disruption` lets you pick an
exact `delay_minutes` yourself instead of waiting for the timers.

## Project layout

```
app/
  services/
    agent_engine.py       Disruption monitor, transit calculator, execution
                           orchestrator, and FlightRebookingAgent
    atlas_service.py      Simulated flight status/delay facade (mock, documented as such)
    atlas_cli.py           Real atlas-flight CLI wrapper (search/verify/order/pay)
    ai_reasoning.py         DashScope (Qwen) reasoning, with deterministic fallback
    routing.py               Real OSRM road-distance/duration for Grab legs
    environment_simulation.py  Autonomous background disruption injector
    hospitality_agent.py    Late check-in negotiation, cost-bounded autonomy
  routers/                 FastAPI route modules (one per concern)
  models/                  Pydantic + SQLAlchemy models
frontend/                  React + TypeScript + Tailwind dashboard
.agents/skills/atlas-flight-booking/  The Atlas Flight Booking Skill definition
DEPLOYMENT.md              Alibaba Cloud deployment guide (ECS)
```

## Known limitations

* Atlas exposes no live delay/IRROPS feed to hackathon participants, so
  disruption detection is necessarily simulated (see the table above) — this
  is a platform constraint, not a shortcut taken for convenience.
* `FlightRebookingAgent`'s live route is validated against Singapore →
  Subang (`SIN`→`SZB`) — confirmed live against Sandbox search
  (`atlas-flight search --origin SIN --destination SZB ...`). Note Atlas's
  Sandbox inventory does **not** cover Kuala Lumpur Intl (`KUL`) —
  `SIN`→`KUL` searches return `INTERNAL_ERROR` — so `SZB` (Subang) is the
  real, bookable Sandbox airport for Kuala Lumpur, not `KUL`. Arbitrary
  airport pairs beyond this validated route remain untested.
* All real Atlas API calls this project makes are confined to that one
  `SIN`→`SZB` search/verify/order/pay in stage 1 of the demo. The stage-1
  delay (SQ322) and stage-2 delay (OD817 itself) are both simulated, like
  every trip's delay detection (see the table above) — a platform
  constraint (Atlas exposes no live delay/IRROPS feed), not a shortcut.
* Ground-transit and hotel provider APIs remain mocked pending access to real
  Grab/KTM/hotel partner APIs, which were out of scope for this hackathon.
