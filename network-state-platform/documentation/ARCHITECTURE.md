# Network Configuration Drift Detection Platform

**Design document — scoped to Stuart's requirement. Drift detection only.**

> **The product, in one line:**
> *"We know what the network should be (NetBox). We know what the network is (Oxidized).
> Tell us where they are different."*

## 0. Scope guardrails

**In scope**

1. NetBox = **intended state** (read via REST API).
2. Oxidized + Git = **actual state** (read the Git backups; we do not run or rebuild Oxidized).
3. A service that **compares the two states and measures configuration drift**.
4. A **simple dashboard** to answer "which devices have drift, and where?"

**Explicitly OUT of scope (future features — do not build now)**

- Grafana / Prometheus / any observability or metrics export
- Compliance engine & scoring
- AI assistant, automated remediation, change management/workflows
- Writing to devices (the platform is **read-only** end to end)

> Note: an earlier draft of this repo included compliance tables and a Prometheus
> exporter in the design. Those tables still exist in the schema but are **dormant** —
> not populated, not exposed, not on the roadmap for this phase. See §3.4.

---

## 1. System architecture

### 1.1 Data flow

```
        ┌─────────────────┐                         ┌─────────────────┐
        │     NetBox      │                         │    Oxidized     │
        │ (Intended State)│                         │  (Actual State) │
        └────────┬────────┘                         └────────┬────────┘
                 │ REST API (token, read-only)                │ writes backups
                 │                                            ▼
                 │                                    ┌─────────────────┐
                 │                                    │  Git repository │
                 │                                    │ (config history)│
                 │                                    └────────┬────────┘
                 │                                             │ GitPython (read-only)
                 ▼                                             ▼
        ╔════════════════╗                          ╔══════════════════╗
        ║  netbox-sync   ║                          ║ oxidized-reader  ║
        ║  (Phase 2)     ║                          ║   (Phase 3)      ║
        ╚═══════╤════════╝                          ╚════════╤═════════╝
                │ upsert inventory                           │ store raw config + git log
                │                                            │
                │                             ┌──────────────┘
                │                             ▼
                │                    ╔══════════════════╗
                │                    ║  parser-engine   ║  raw config text
                │                    ║   (Phase 4)      ║  → canonical JSON
                │                    ╚════════╤═════════╝
                ▼                             ▼
        ┌───────────────────────────────────────────────────────────┐
        │                    PostgreSQL                              │
        │  inventory · configs · intended_state · parsed_state ·     │
        │  drift_events · sync_runs · users/audit                    │
        └───────────────────────────┬───────────────────────────────┘
                                     │
                            ╔════════╧═════════╗
                            ║   drift-engine   ║  diff intended vs actual
                            ║    (Phase 5)     ║  → drift_events
                            ╚════════╤═════════╝
                                     │
                    ┌────────────────┴────────────────┐
                    │        FastAPI  (/api/v1)        │  read-only + POST /sync
                    │   /devices  /drift  /sync        │
                    └────────────────┬─────────────────┘
                                     │ REST/JSON
                            ┌────────┴─────────┐
                            │  React dashboard │  device list · drift detail
                            │    (Phase 6)     │
                            └──────────────────┘
```

### 1.2 The key idea — one canonical model, then diff

You cannot compare "NetBox JSON" against "Nokia SR Linux config text" directly. Both
sides are normalized into **one vendor-neutral schema**, keyed by device → section → object,
and the drift engine diffs the two trees:

```
canonical = {
  "device": "PE01",
  "hostname": "PE01",
  "interfaces": {
    "ethernet-1/1": {"admin": "up", "description": "to-PE02",
                     "ipv4": ["10.0.0.1/30"], "vlan": null, "vrf": "default"}
  }
}
```

- **Intended** canonical → built from the NetBox cache (`intended-state builder`, part of Phase 5).
- **Actual** canonical → produced by `parser-engine` from the Oxidized config text (Phase 4).
- **drift-engine** diffs intended vs actual per section → `drift_events`.

Adding a vendor = adding a parser plugin behind a common `BaseParser` interface, never
touching the engine.

### 1.4 What counts as intent

A canonical field set to `None` on the **intended** side means NetBox expresses no
opinion, and the drift engine skips it. Without this rule every attribute NetBox does
not model (VLAN, VRF, …) would register as drift on every interface, burying the real
findings. The platform reports drift only where NetBox is genuinely authoritative.

Interfaces flagged `mgmt_only` in NetBox are excluded from the comparison entirely
(`DRIFT_INCLUDE_MGMT_ONLY=1` re-enables them). Out-of-band management ports are
typically DHCP-assigned: NetBox holds the observed lease while the device config has no
static address, so comparing them yields drift nobody can ever remediate. The exclusion
applies to **both** sides — dropping an interface from intent alone would simply
re-report it as "configured but undocumented".

### 1.5 Capture format for SR Linux

Oxidized captures SR Linux as `info from running | as json`, not the native
curly-brace tree, because of a collision with Oxidized's banner handling. SR Linux's
`login-banner` is multi-line ASCII art that the device also presents as its SSH banner;
Oxidized strips the banner by cutting to its **last** occurrence in the stream, which
lands on the copy embedded in the config. Measured on r1, a 2249-line config was stored
as 247 lines — the whole `acl` section, every `interface` block, and most of `system`
were discarded. JSON renders the banner as one escaped string, so the raw art never
appears and there is nothing to match.

`SrLinuxParser` auto-detects the format and parses both, so the native-format configs
already in the Git history remain readable and re-parseable.

### 1.3 Runtime containers (Docker Compose)

`postgres` · `redis` (Celery broker) · `api` (FastAPI/uvicorn) · `worker` (Celery — runs
netbox-sync, oxidized-reader, parser, drift as scheduled/triggered tasks) · `beat` (Celery
scheduler) · `frontend` (nginx serving the React build).

---

## 2. Technology selection & justification

| Layer | Choice | Why |
|-------|--------|-----|
| API framework | **FastAPI** | Async, native OpenAPI/Swagger, Pydantic validation |
| Language | **Python 3.12** | The netauto ecosystem (pynetbox, GitPython, TTP) is Python |
| Database | **PostgreSQL 16** | Relational integrity for inventory + **JSONB** for canonical state |
| Broker / scheduler | **Redis + Celery + celery-beat** | Retriable, scheduled, idempotent sync jobs |
| NetBox client | **pynetbox** | Official, typed, handles pagination/auth; read-only token |
| Git access | **GitPython** | Read Oxidized repo: latest config, history, diffs |
| Config parsing | **TTP + regex plugins** | Lightweight, template-driven; per-vendor plugin (SR Linux first) |
| ORM / migrations | **SQLAlchemy 2.0 (async) + Alembic** | Versioned schema, async, pairs with FastAPI |
| Frontend | **React + Vite + TypeScript** | Simple typed SPA; typed client from OpenAPI |
| UI data | **TanStack Query** | Server-state caching for a read-heavy dashboard |
| Packaging | **Docker Compose** | One-command deploy; env-var driven |
| Testing | **pytest + httpx** | Parser unit tests, drift-diff unit tests, API tests |

> Deliberately **not** chosen for this phase: Prometheus client, Grafana, Batfish,
> NAPALM (device writes), Keycloak. All belong to out-of-scope future features.

---

## 3. Database design (PostgreSQL)

### 3.1 Logical groups (in scope)

- **Inventory cache** (mirror of NetBox): `sites, device_roles, platforms, devices, interfaces, ip_addresses, vlans, vrfs`
- **Actual state**: `configs, config_history, parsed_state`
- **Intended state**: `intended_state`
- **Product output**: `drift_events`
- **Ops & security**: `sync_runs, users, roles, user_roles, audit_logs`

### 3.2 Core tables (abbreviated; all have `id PK`, `created_at`, `updated_at`)

```
sites          (netbox_id UQ, name, slug, status)
device_roles   (netbox_id UQ, name, slug)
platforms      (netbox_id UQ, name, slug, parser_key)   -- parser_key → parser plugin
devices        (netbox_id UQ, name, site_id FK, role_id FK, platform_id FK,
                primary_ip, status, serial, model, last_synced_at)
interfaces     (netbox_id, device_id FK, name, type, enabled, description, mgmt_only)
ip_addresses   (netbox_id, address, interface_id FK, vrf_id FK, status)
vlans          (netbox_id UQ, vid, name, site_id FK, status)
vrfs           (netbox_id UQ, name, rd)

configs        (device_id FK, collected_at, git_commit, source='oxidized',
                config_text, sha256, backup_status)      -- one row per collected version
config_history (device_id FK, git_commit, committed_at, author, message, diff_summary)
parsed_state   (device_id FK, config_id FK, section, data JSONB, parsed_at)   -- ACTUAL canonical
intended_state (device_id FK, section, data JSONB, generated_at)             -- INTENDED canonical

drift_events   (device_id FK, run_id FK, category, object_key, field,
                expected, actual, severity, status, reason,
                first_detected, last_seen, resolved_at)

sync_runs      (type ENUM(netbox,oxidized,parse,drift,all),
                started_at, finished_at, status, stats JSONB, error)
users          (username UQ, email, hashed_password, is_active)
roles          (name UQ)                        -- admin, operator, viewer
user_roles     (user_id FK, role_id FK)
audit_logs     (user_id FK, action, resource_type, resource_id, ip, at, detail JSONB)
```

### 3.3 Design notes

- `drift_events` are **upserted** on `(device_id, category, object_key, field)`. An unchanged
  drift updates `last_seen` — it is **not** duplicated. When a device is corrected, the row
  flips `status=resolved`. This gives clean drift lifecycle without churn.
  A row that was `resolved` and drifts again **reopens** (status back to `open`,
  `resolved_at` cleared) rather than duplicating, and an operator's `ack` survives
  re-runs because only `last_seen`/`expected`/`actual` refresh.
- **GIN index** on `parsed_state.data` and `intended_state.data` for JSONB section queries.
- Raw config text lives in `configs` **and** stays in Oxidized's Git (Git remains the source
  of truth for full history); we keep the latest versions hot in PG, older ones by `git_commit`.
- Indexes: `devices(netbox_id)` unique; `drift_events(device_id, status, severity)`;
  `configs(device_id, collected_at)`.

### 3.4 Dormant tables (present but out of scope)

`compliance_policies` and `compliance_results` exist in the migration from the earlier
broader design. They are **not written to and not exposed** in this phase. Left in place
(rather than dropped) so the schema is stable; they become live only if/when compliance
is explicitly greenlit as a future feature.

---

## 4. API design (FastAPI, OpenAPI at `/docs`)

### 4.1 Conventions

- Base path `/api/v1`, JSON. Auth: `Authorization: Bearer <JWT>` (local login for this phase).
- RBAC: `viewer` (GET), `operator` (+ `POST /sync`, ack/resolve drift), `admin` (+ users).
- Pagination `?limit=&offset=`; filtering `?site=&severity=&status=&platform=`.
- Every mutating call writes an `audit_logs` row.

### 4.2 Endpoints (in scope)

| Method | Path | Role | Purpose |
|--------|------|------|---------|
| POST  | `/auth/token` | – | Local login → JWT |
| GET   | `/auth/me` | any | The caller's identity and roles |
| GET   | `/users` | admin | List accounts |
| POST  | `/users` | admin | Create an account |
| PATCH | `/users/{id}` | admin | Update password / roles / active state |
| DELETE| `/users/{id}` | admin | Delete an account (409 if it has audit history) |
| GET   | `/devices` | viewer | List devices + drift-count summary |
| GET   | `/devices/{id}` | viewer | Device detail (inventory + latest backup + drift) |
| GET   | `/devices/{id}/intended` | viewer | Canonical intended state |
| GET   | `/devices/{id}/actual` | viewer | Canonical actual (parsed) state |
| GET   | `/devices/{id}/config` | viewer | Latest raw config |
| GET   | `/devices/{id}/config/history` | viewer | Backup/commit history |
| GET   | `/devices/{id}/config/diff?from=&to=` | viewer | Diff between two commits |
| GET   | `/drift/summary` | viewer | Per-device drift counts (backs the device list) |
| GET   | `/drift` | viewer | All drift events (+ filters) |
| GET   | `/drift/{id}` | viewer | Single drift event |
| PATCH | `/drift/{id}` | operator | Acknowledge / resolve |
| POST  | `/sync` | operator | Trigger sync `{"type":"netbox\|oxidized\|drift\|all"}` |
| GET   | `/sync/runs` | viewer | Sync job status/history |
| GET   | `/health` | – | Liveness/readiness |

> Removed from the earlier design: `/compliance*` and `/metrics`. Out of scope.

### 4.3 Sample response — `GET /api/v1/drift?severity=high`

```json
{
  "count": 1,
  "results": [{
    "id": 42,
    "device": {"id": 1, "name": "PE01", "site": "Lab-DC1"},
    "category": "interface",
    "object_key": "ethernet-1/1",
    "field": "ipv4",
    "expected": "10.0.0.1/30",
    "actual":   "10.0.0.2/30",
    "severity": "high",
    "status": "open",
    "reason": "Address mismatch from intended design",
    "first_detected": "2026-07-21T09:14:00Z",
    "last_seen": "2026-07-21T10:02:00Z"
  }]
}
```

---

## 5. Development plan (Stuart's phases)

Each phase has a **Definition of Done (DoD)**. We build one component at a time.

| Phase | Component | DoD |
|-------|-----------|-----|
| **1** ✅ | **Lab**: Containerlab + SR Linux + NetBox + Oxidized | r1/r2/r3 up; NetBox populated; Oxidized backing up configs into Git |
| **2** ✅ | **netbox-sync**: pynetbox → inventory cache; Celery beat schedule; `sync_runs` | `POST /sync {"type":"netbox"}` → `devices=3` in DB |
| **3** ✅ | **oxidized-reader**: read Git repo → `configs` + `config_history` | `GET /devices/{id}/config` returns the device's real SR Linux config |
| **4** ✅ | **parser-engine**: `BaseParser` + `SrLinuxParser` → `parsed_state` canonical | unit test: sample config → expected canonical JSON |
| **5** ✅ | **drift-engine**: intended-state builder + diff → `drift_events` | change an interface IP on r1 → next run creates a HIGH drift event |
| **6** ✅ | **dashboard**: React device list + drift detail | dashboard shows the r1 drift live |
| **7** ✅ | **production packaging**: full Docker Compose (backend + frontend + db), env-var config | fresh `docker compose up` reproduces the whole stack |

**Env vars (Stuart's contract):** `NETBOX_URL`, `NETBOX_TOKEN`, `OXIDIZED_GIT_URL`, `DATABASE_URL`.
Also: `OXIDIZED_DATA_DIR` (host path bind-mounted read-only at `/data/oxidized`),
`OXIDIZED_WORK_DIR` (clone cache), `DRIFT_INCLUDE_MGMT_ONLY`, and `RUN_MIGRATIONS`/
`WAIT_FOR_DB` (container startup, set per-service in compose).

**Vendor support:** SR Linux + Junos first (Phase 4); Cisco IOS + Arista EOS later, as new
parser plugins only.

---

## 6. Security (this phase)

| Requirement | Implementation |
|-------------|----------------|
| API authentication | JWT bearer (HS256), local login at `POST /auth/token` (OAuth2 password flow) |
| Password storage | `bcrypt` with a per-password salt |
| RBAC | `viewer / operator / admin`, enforced by a FastAPI dependency at router level |
| Secrets | `NETBOX_TOKEN`, `DATABASE_URL`, `SECRET_KEY` via env / Docker secrets — never in code or images |
| Audit logging | Middleware writes `audit_logs` for every mutating request |
| Least privilege | NetBox token **read-only**; Git access **read-only**; no device-write path exists |

### 6.1 Role matrix

Roles are **hierarchical** — `admin` implies `operator` implies `viewer` — so a route
declares only the minimum role it needs.

| | `viewer` | `operator` | `admin` |
|---|---|---|---|
| `GET /devices`, `/drift`, `/sync/runs`, canonical state | ✅ | ✅ | ✅ |
| `POST /sync` (trigger a pipeline run) | ❌ | ✅ | ✅ |
| `PATCH /drift/{id}` (acknowledge / resolve) | ❌ | ✅ | ✅ |
| `/users` (create, update, delete accounts) | ❌ | ❌ | ✅ |

`/health` and `POST /auth/token` are the only unauthenticated endpoints. Everything
under `/api/v1` otherwise returns 401 without a valid token, and 403 when the token is
valid but under-privileged.

### 6.2 Design decisions

* **Roles are re-read from the database on every request**, not trusted from the JWT
  claims, so revoking a role takes effect immediately rather than at token expiry. The
  account's `is_active` flag is re-checked at the same time, so disabling a user
  invalidates their live session.
* **Auditing is middleware, not a per-route dependency**, so a newly added mutating
  endpoint is covered automatically instead of relying on the author to opt in. Denied
  attempts (401/403) are recorded too — that is precisely what the trail is for — and a
  failed login records the *attempted* username so brute-force attempts are attributable.
* **Users with audit history cannot be deleted.** `DELETE /users/{id}` returns 409 and
  directs the admin to deactivate instead; cascading the delete would destroy the
  evidence the audit table exists to preserve. Accounts that never acted can be removed.
* **Self-lockout is blocked**: an admin cannot remove their own admin role, deactivate
  themselves, or delete their own account.
* **Login failures are indistinguishable.** Unknown user, wrong password and disabled
  account all return the same 401 and message, so the endpoint cannot enumerate users.
* **First-run bootstrap** seeds the three roles and, only when the database has no users
  at all, an admin from `INITIAL_ADMIN_PASSWORD`. It never resets an existing account.

---

## 7. Repository structure

```
network-state-platform/
├── backend/            # FastAPI app: api/, core/(config,db), models/, schemas/, services/, integrations/
├── frontend/           # React + Vite + TS dashboard, nginx-served (Phase 6)
├── services/           # package placeholders; code currently lives in backend/app (modular monolith)
├── database/           # alembic migrations, seed data
├── docker/             # Dockerfiles, compose files
├── documentation/      # this file
└── tests/              # unit/, integration/, api/
```

> **Architecture note:** despite the `services/` tree, the code is built as a **modular
> monolith** inside `backend/app` (services run as Celery tasks in one worker image). This is
> the right shape for the current scope; the packages can be split into independent
> deployables later without refactoring.
</content>
</invoke>
