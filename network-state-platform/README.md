# Network Configuration Drift Detection Platform

Compares **NetBox** (intended state) against **Oxidized + Git** (actual state) and
measures **configuration drift** — *"we know what the network should be, we know what it
is; tell us where they differ."* It **consumes** existing tools; it does not replace them.

Scope is drift detection only. Grafana/observability, compliance scoring, AI, and
remediation are **out of scope / future** — see [`documentation/ARCHITECTURE.md`](documentation/ARCHITECTURE.md).

## Quick start

```bash
cp .env.example .env          # then edit secrets: SECRET_KEY, POSTGRES_PASSWORD,
                              # NETBOX_TOKEN, INITIAL_ADMIN_PASSWORD
docker compose up -d --build  # postgres, redis, api, worker, beat, frontend
```

The api container waits for Postgres and applies Alembic migrations on startup, so a
fresh `docker compose up` yields a working stack with no manual step. Then:

```bash
# The API requires authentication; log in as the bootstrapped admin.
TOKEN=$(curl -s -X POST http://localhost:8081/api/v1/auth/token \
        -d "username=admin&password=$INITIAL_ADMIN_PASSWORD" | jq -r .access_token)

curl -X POST http://localhost:8081/api/v1/sync -H "Authorization: Bearer $TOKEN" \
     -H 'Content-Type: application/json' -d '{"type":"all"}'
open http://localhost:5173      # the drift dashboard — sign in with the same account
```

On first boot the API seeds the `viewer`/`operator`/`admin` roles and one admin account
from `INITIAL_ADMIN_PASSWORD`. **Change that password after first login**, then clear
the variable — it is only ever used when the database has no users at all.

Swagger at http://localhost:8081/docs has an **Authorize** button wired to the same
login, so the API is explorable without hand-crafting headers.

`{"type":"all"}` runs the pipeline as an ordered chain — **netbox → oxidized → parse →
drift** — because each stage consumes the previous stage's output. celery-beat runs the
same chain hourly via the single `nsmp.sync.pipeline` task.

## Ports

| Service | URL |
|---------|-----|
| Dashboard | http://localhost:5173 |
| API + Swagger | http://localhost:8081/docs |
| Postgres | localhost:5433 |

## How it fits together

```
NetBox ──► netbox-sync ──► inventory cache ──┐
                                             ├──► drift-engine ──► drift_events ──► dashboard
Oxidized/Git ──► oxidized-reader ──► configs ─┘
                        └──► parser-engine ──► parsed_state (canonical actual)
```

Both sides are normalized into one vendor-neutral canonical schema, then diffed.
Adding a vendor means adding a parser plugin behind `BaseParser` — the drift engine
never learns a vendor-specific fact.

## Development

```bash
make install     # venv + dev dependencies + pre-commit hooks
make check       # lint, type check, unit tests — the same gates CI runs
make test-all    # everything, including tests that need Postgres
make help        # all targets
```

Tests run **inside a production-identical image** (`docker compose run --rm tests`),
not the host venv: it has the same Python and the same pinned dependencies as
production. This is not incidental — pinned SQLAlchemy does not import on Python 3.14,
so a host venv can silently disagree with what actually ships.

125 tests:

| Suite | Covers |
|-------|--------|
| `tests/unit` | Oxidized Git integration, SR Linux parser (both capture formats), drift diff, auth primitives |
| `tests/api` | RBAC matrix (every route × every role), auth and user administration, audit logging |
| `tests/integration` | Drift lifecycle against real PostgreSQL — upsert, resolve, reopen, ack survival |

API and integration tests run the real app against a real database, each in a
transaction that is rolled back. Celery dispatch is stubbed, so running the suite never
triggers real syncs against a live lab.

## Operations

See [`documentation/RUNBOOK.md`](documentation/RUNBOOK.md) for deploy, upgrade,
rollback, diagnosis, backup/restore and data-retention procedures.

## Status (Stuart's phases)

- [x] **Phase 1 — Lab** (Containerlab + SR Linux r1/r2/r3, NetBox, Oxidized backing up)
- [x] **Phase 2 — netbox-sync** (pynetbox → inventory cache, `POST /sync`, `sync_runs`)
- [x] **Phase 3 — oxidized-reader** (Git → `configs` + `config_history`; `/devices/{id}/config[/history|/diff]`)
- [x] **Phase 4 — parser-engine** (SR Linux → canonical JSON, `parsed_state`)
- [x] **Phase 5 — drift-engine** (intended-state builder + diff → `drift_events`)
- [x] **Phase 6 — dashboard** (React device list + drift detail)
- [x] **Phase 7 — production packaging** (backend + frontend + db compose, auto-migrations)
- [x] **Security (design §6)** — JWT auth, `viewer`/`operator`/`admin` RBAC, audit logging

_Out of scope: Prometheus/Grafana, compliance engine, AI, remediation._

### Verified end to end

Against the live lab, with the drift injected by `clab-drift-lab/inject-drift.sh`:

| Check | Result |
|-------|--------|
| Fresh `docker compose down -v && up --build` | All 6 services healthy, migrations auto-applied |
| `POST /sync {"type":"all"}` | netbox → oxidized → parse → drift, all `success` |
| Zero-drift baseline (device matches NetBox) | `0` open drift events |
| Change r1 `ethernet-1/1` to `10.0.12.5/30` | **1 HIGH** event, expected `10.0.12.1/30` vs actual `10.0.12.5/30` |
| Restore r1 to the intended address | Same event flips to `resolved` — no duplicate row |
| Dashboard at :5173 | Renders the drift live, no console errors |
| Unauthenticated `/api/v1/*` | 401 on every route; `/health` stays public |
| RBAC matrix (viewer / operator / admin) | Enforced exactly as designed — see below |
| Dashboard as a `viewer` | Drift visible; Ack/Resolve and Run sync hidden (read-only) |

### Role matrix (verified against the running API)

| | `viewer` | `operator` | `admin` |
|---|---|---|---|
| `GET /devices`, `/drift`, `/sync/runs` | 200 | 200 | 200 |
| `POST /sync` | 403 | 202 | 202 |
| `PATCH /drift/{id}` | 403 | 200 | 200 |
| `GET /users` | 403 | 403 | 200 |

Roles are hierarchical (`admin` ⊃ `operator` ⊃ `viewer`) and are re-read from the
database on every request, so revoking a role or deactivating an account takes effect
immediately rather than at token expiry.

## Lab helper scripts

These live with the lab, not the platform — the platform is read-only end to end and
never writes to a device.

| Script | Purpose |
|--------|---------|
| `clab-drift-lab/configure-lab.sh` | Apply the intended /30 design + hostnames to r1/r2/r3 |
| `clab-drift-lab/seed-netbox.py` | Seed NetBox with that same intended design |
| `clab-drift-lab/inject-drift.sh` | `inject` / `restore` a deliberate drift on r1 for the demo |

## Notable fixes made while completing the build

* **Oxidized was silently truncating every backup.** SR Linux's `login-banner` is
  multi-line ASCII art that the device also presents as its SSH banner. Oxidized strips
  the banner by cutting to its *last* occurrence, which landed on the copy embedded in
  the config — r1's 2249-line config was stored as 247 lines, losing all `interface`
  blocks. The model now captures `info from running | as json`, where the banner is a
  single escaped string and cannot collide. See `oxidized/config/model/srlinux.rb`.
* **All domain timestamps were `TIMESTAMP WITHOUT TIME ZONE`** while the services write
  timezone-aware datetimes, so `netbox-sync` failed outright under asyncpg. Migration
  `b81c3f7d2a10` widens them to `TIMESTAMPTZ`.
* **Oxidized's repo is bind-mounted from the host**, so Git rejected it for "dubious
  ownership". The backend image now marks it a safe directory.
* **`router.db` pinned mgmt IPs**, which Containerlab rotates between deploys — after a
  reboot Oxidized would back up the wrong device. It now uses container names, resolved
  by Docker DNS.
