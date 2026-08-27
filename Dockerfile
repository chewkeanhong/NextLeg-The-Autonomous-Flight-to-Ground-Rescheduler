# NextLeg backend image — see DEPLOYMENT.md for the Alibaba Cloud ECS
# deployment this is built for (ECS was chosen over Function Compute: the
# app holds an in-process WebSocket event bus and an APScheduler background
# job, both of which need a long-lived process, not a request-scoped
# function invocation).

FROM python:3.12-slim

WORKDIR /app

# System deps: none beyond what pip needs (sqlite3 driver is pure-Python via
# aiosqlite). Keep the image lean.
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

# Real Atlas Flight Booking CLI: install via uv so FlightRebookingAgent has
# a live `atlas-flight` binary on PATH inside the container. Authorization
# itself (atlas-flight auth login) is interactive and must be done once,
# outside the container, with the resulting session mounted in — see
# DEPLOYMENT.md.
RUN pip install --no-cache-dir uv \
    && uv tool install atlas-flight-booking \
    && ln -s /root/.local/bin/atlas-flight /usr/local/bin/atlas-flight

COPY app ./app
COPY seed_db.py .

# Persisted state across restarts: the SQLite demo DB, plus the Atlas CLI's
# own auth/session files. This image does not know the CLI's exact config
# directory on Linux (it was only verified on Windows during development) -
# run `atlas-flight doctor --json` inside a running container once and mount
# whatever directory it reports, in addition to /app/data below.
RUN mkdir -p /app/data
VOLUME ["/app/data"]
ENV NEXTLEG_APP_NAME="NextLeg Orchestrator" \
    NEXTLEG_DATABASE_URL="sqlite+aiosqlite:////app/data/nextleg.db"

EXPOSE 8000

# Reseed the demo DB on boot (safe: it's a from-scratch demo fixture, not
# user data) then start the API.
CMD ["sh", "-c", "python seed_db.py && uvicorn app.main:app --host 0.0.0.0 --port 8000"]
