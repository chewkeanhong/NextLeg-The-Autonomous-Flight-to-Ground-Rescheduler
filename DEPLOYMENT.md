# Deploying NextLeg on Alibaba Cloud

This is a deployment **scaffold**, written and validated locally (Docker
build config, env wiring) but not yet deployed against a live Alibaba Cloud
account by this repo — the account/credential decision was still pending
when this was written. Follow it once you have an Alibaba Cloud account
provisioned (the hackathon rules promise credits to approved participants).

## Why ECS, not Function Compute

NextLeg's backend holds two pieces of in-process state that don't fit a
request-scoped serverless function:

* an **in-memory pub/sub event bus** (`app/services/event_bus.py`) that
  WebSocket/SSE clients subscribe to for live agent traces, and
* an **APScheduler background job** (`app/services/environment_simulation.py`)
  that runs continuously, not in response to a request.

Both need a long-lived process. **ECS** (or Alibaba Cloud's **Simple
Application Server**, a cheaper/simpler ECS variant good for a hackathon
demo) is the honest fit; Function Compute would require re-architecting the
event bus onto a real broker and the scheduler onto Function Compute's own
cron trigger, which is out of scope here.

## Layout

| Component | Alibaba Cloud service | Why |
|---|---|---|
| FastAPI backend (this `Dockerfile`) | **ECS** (or Simple Application Server), Docker | Long-lived process, WebSocket support, background scheduler |
| Frontend static build (`frontend/dist`) | **OSS** static website hosting, optionally fronted by **CDN** | Pure static assets after `npm run build`; no server-side rendering needed |
| SQLite demo DB | ECS local disk (mounted volume) | Matches the current single-process design; swap for **ApsaraDB RDS** if you outgrow SQLite |
| LLM reasoning | **DashScope** (Model Studio) | Already wired in `app/services/ai_reasoning.py` — just needs an API key |

## Backend: ECS + Docker

1. Provision an ECS instance (Ubuntu 22.04 or similar), install Docker.
2. Copy this repo to the instance (or build the image in CI and push to
   Alibaba Cloud's **Container Registry (ACR)**, then pull on the instance).
3. One-time, interactive: authorize the Atlas CLI *on that instance* so its
   session is available to the container —
   ```bash
   pip install uv
   uv tool install atlas-flight-booking
   atlas-flight auth login   # opens a URL; complete it in a browser
   atlas-flight doctor --json  # confirms the CLI's config directory
   ```
   Mount that config directory into the container alongside `/app/data` (see
   the `Dockerfile`'s comment — the exact path depends on the CLI's Linux
   config-dir convention, which is worth confirming with `doctor` rather
   than assumed).
4. Build and run:
   ```bash
   docker build -t nextleg-backend .
   docker run -d --name nextleg \
     -p 8000:8000 \
     -v /srv/nextleg/data:/app/data \
     -v /root/.local/share/atlas-flight-booking:/root/.local/share/atlas-flight-booking \
     -e NEXTLEG_DASHSCOPE_API_KEY=sk-... \
     -e NEXTLEG_SIMULATION_ENABLED=true \
     nextleg-backend
   ```
5. Open the ECS security group's inbound rule for port 8000 (or put it
   behind Alibaba Cloud's **SLB**/**ALB** with TLS termination for a real
   URL).

## Frontend: OSS static hosting

```bash
cd frontend
# Point the build at the deployed backend instead of the Vite dev proxy.
echo "VITE_API_BASE=https://<your-ecs-domain-or-ip>:8000" >> .env
echo "VITE_WS_BASE=wss://<your-ecs-domain-or-ip>:8000" >> .env
npm install
npm run build   # outputs frontend/dist
```

Upload `frontend/dist` to an OSS bucket with static website hosting enabled
(index document `index.html`), optionally in front of Alibaba Cloud CDN for
TLS + caching.

## Environment variables

See `.env.example` at the repo root for the full list (Atlas CLI path/
timeout, `NEXTLEG_ATLAS_LIVE_BOOKING_ENABLED`, DashScope key/model/base URL,
simulation toggles). Nothing here is required for the app to boot — every
live-integration setting degrades to a safe fallback when unset.
