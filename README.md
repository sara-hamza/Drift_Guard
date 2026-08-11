# Drift Guard

**Network configuration drift detection.** Drift Guard knows what your network
*should* look like (intended state, from **NetBox**), knows what it *actually* looks
like (actual state, from **Oxidized + Git** config backups), and tells you **where the
two disagree** — per device, per config item, with history.

It **consumes** existing tools rather than replacing them. NetBox stays the source of
truth for design; Oxidized stays the config-backup collector; Drift Guard is the engine
that reconciles them and surfaces drift on a dashboard and API.

> Scope is drift *detection*. Remediation, compliance scoring, observability dashboards
> and AI are explicitly out of scope — see
> [`network-state-platform/documentation/ARCHITECTURE.md`](network-state-platform/documentation/ARCHITECTURE.md).

---

## What's in this repository

| Path | What it is |
|------|------------|
| `topology.clab.yml` | Root [Containerlab](https://containerlab.dev) topology — 3 Nokia SR Linux nodes (`r1`,`r2`,`r3`) in a triangle. |
| `clab-drift-lab/` | The lab: helper scripts to configure the devices, seed NetBox, and inject/restore a demo drift. |
| `netbox/` | Upstream `netbox-docker` deployment — the **intended-state** source of truth. *(Not committed; cloned locally — see setup.)* |
| `oxidized/` | Dockerized [Oxidized](https://github.com/ytti/oxidized) — the **actual-state** collector. SSHes to devices hourly and commits each config into `oxidized/data/configs.git`. |
| `network-state-platform/` | The Drift Guard application: FastAPI backend, Celery workers, React dashboard, Postgres. Reads both sides, normalizes them, diffs them, stores `drift_events`. |

### How it fits together

```
NetBox ────────► netbox-sync ──► inventory cache ──┐
 (intended)                                         ├─► drift-engine ─► drift_events ─► dashboard
Oxidized/Git ──► oxidized-reader ─► configs ────────┘
 (actual)              └────────► parser-engine ─► parsed_state (canonical actual)
```

Both sides are normalized into one **vendor-neutral canonical schema**, then diffed.
Adding a vendor = adding a parser plugin behind `BaseParser`; the drift engine never
learns a vendor-specific fact.

---

## Prerequisites

- **Docker** + **Docker Compose v2** (`docker compose ...`)
- **Containerlab** (`containerlab` / `clab`) — only needed to run the demo lab
- **git**, and **make** + a **Python 3.12+** venv if you want to run the dev tooling
- ~4 GB free RAM for the full stack (NetBox + platform + lab)

---

## Quick start (end to end)

The four pieces come up in order: **lab → Oxidized → NetBox → platform**. Each depends
on the one before it, so bring them up in this sequence the first time.

### 1. Deploy the lab

```bash
cd ~/SOT
sudo clab deploy -t topology.clab.yml       # creates r1/r2/r3 and the `clab` docker network
./clab-drift-lab/configure-lab.sh           # applies the intended /30 design + hostnames
```

This also creates the external Docker network `clab` that Oxidized and NetBox attach to.

### 2. Start Oxidized (actual-state collector)

```bash
cd ~/SOT/oxidized
cp config/config.example config/config      # then fill in device SSH credentials
docker compose up -d
```

Oxidized reads its device list from `config/router.db` (one `name:host` line per device),
SSHes to each on a schedule (`interval`, default hourly), and commits every config into
`data/configs.git`. Check it's collecting:

```bash
curl -s http://127.0.0.1:8888/nodes.json | jq   # per-device backup status
```

> **Note:** use `127.0.0.1`, not `localhost` — the container's web server is IPv4-only
> and `localhost` may resolve to IPv6 first.

### 3. Start NetBox (intended-state source of truth)

```bash
cd ~/SOT/netbox/netbox-docker
docker compose up -d
```

Then seed it with the same intended design the lab was configured with:

```bash
cd ~/SOT
python clab-drift-lab/seed-netbox.py        # needs NETBOX_TOKEN / NETBOX_URL
```

### 4. Start the Drift Guard platform

```bash
cd ~/SOT/network-state-platform
cp .env.example .env                        # set SECRET_KEY, POSTGRES_PASSWORD,
                                            # NETBOX_TOKEN, INITIAL_ADMIN_PASSWORD
docker compose up -d --build                # postgres, redis, api, worker, beat, frontend
```

The API waits for Postgres and applies migrations on startup — a fresh `up` yields a
working stack with no manual migration step.

### 5. Run a drift check

```bash
cd ~/SOT/network-state-platform
# Log in as the bootstrapped admin and grab a token:
TOKEN=$(curl -s -X POST http://localhost:8081/api/v1/auth/token \
        -d "username=admin&password=$INITIAL_ADMIN_PASSWORD" | jq -r .access_token)

# Run the full pipeline: netbox → oxidized → parse → drift
curl -X POST http://localhost:8081/api/v1/sync \
     -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' -d '{"type":"all"}'

open http://localhost:5173      # the drift dashboard — sign in with the same account
```

`celery-beat` re-runs that same pipeline hourly, so drift is picked up automatically
after the first manual run.

### Ports

| Service | URL |
|---------|-----|
| Drift dashboard | http://localhost:5173 |
| Platform API + Swagger | http://localhost:8081/docs |
| Oxidized web/REST | http://127.0.0.1:8888 |
| NetBox | http://localhost:8000 |
| Postgres (platform) | localhost:5433 |

---

## See drift happen (demo)

With the whole stack up, inject a deliberate change on `r1` and watch Drift Guard catch it:

```bash
cd ~/SOT
./clab-drift-lab/inject-drift.sh inject      # sets r1 ethernet-1/1 to a wrong /30 address
# trigger a sync (step 5 above) — one HIGH drift event appears on the dashboard
./clab-drift-lab/inject-drift.sh restore      # put it back; the event flips to `resolved`
```

Expected: **1 HIGH** event — intended `10.0.12.1/30` vs actual `10.0.12.5/30` — that
resolves itself (no duplicate row) once the device is restored.

---

## First-login security

On first boot the platform seeds the `viewer` / `operator` / `admin` roles and one admin
account from `INITIAL_ADMIN_PASSWORD`. **Change that password after first login, then
clear the variable** — it is only used when the database has no users at all. Every
`/api/v1/*` route requires auth; roles are hierarchical (`admin ⊃ operator ⊃ viewer`) and
re-read from the database each request, so revoking access takes effect immediately.

---

## Development

Dev tooling lives in the platform subproject:

```bash
cd ~/SOT/network-state-platform
make install     # venv + dev dependencies + pre-commit hooks
make check       # lint, type check, unit tests — the same gates CI runs
make test-all    # everything, including tests that need Postgres
make help        # all targets
```

Tests run inside a production-identical image (`docker compose run --rm tests`), not the
host venv, so pinned dependencies match what ships. See the platform's own
[`README.md`](network-state-platform/README.md) for the full test matrix, RBAC details,
and architecture notes, and
[`documentation/RUNBOOK.md`](network-state-platform/documentation/RUNBOOK.md) for deploy,
upgrade, rollback, backup/restore and diagnosis procedures.

---

## Security notes

- **Secrets are never committed.** `.env`, `oxidized/config/config` (device SSH
  credentials), and the lab's generated TLS material are `.gitignore`d. Committed
  templates (`.env.example`, `oxidized/config/config.example`) show the shape without the
  secrets — copy and fill them in locally.
- The lab uses relaxed settings on purpose (plaintext lab credentials,
  `ssh: secure: false` = no host-key check). **Do not carry those into production** — see
  the "outside the lab" guidance in the architecture doc.

---

## Layout

```
SOT/
├── topology.clab.yml              # containerlab topology (r1/r2/r3)
├── clab-drift-lab/                # lab helper scripts (configure / seed / inject drift)
├── oxidized/                      # actual-state collector (Docker + config + data repo)
│   ├── docker-compose.yml
│   ├── config/                    # config.example, router.db, srlinux model
│   └── data/                      # configs.git — collected backups (gitignored)
├── netbox/                        # intended-state SoT (netbox-docker, gitignored clone)
└── network-state-platform/        # the Drift Guard application
    ├── backend/                   # FastAPI + Celery + parsers + drift engine
    ├── frontend/                  # React dashboard
    ├── docker-compose.yml
    └── documentation/             # ARCHITECTURE.md, RUNBOOK.md
```
