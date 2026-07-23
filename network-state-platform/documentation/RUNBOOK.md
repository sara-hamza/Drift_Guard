# Operations Runbook

How to deploy, upgrade, diagnose and recover the drift platform. Written for whoever is
on call, not for whoever wrote it.

Design intent lives in [`ARCHITECTURE.md`](ARCHITECTURE.md); this file is operational.

---

## 1. Deploy

```bash
cp .env.example .env      # then set every secret — see §2
make up                   # build and start all six services
make ps                   # all services should reach (healthy)
```

The `api` container waits for Postgres and applies Alembic migrations before serving,
so a fresh deploy needs no manual migration step. It is also the **only** service that
migrates — `worker` and `beat` deliberately do not, so three containers cannot race the
same `alembic upgrade`.

On first boot the API seeds the `viewer`/`operator`/`admin` roles and one admin account
from `INITIAL_ADMIN_PASSWORD`.

| Service | Purpose | Exposed |
|---------|---------|---------|
| `frontend` | Dashboard (nginx, proxies `/api`) | 5173 |
| `api` | FastAPI, owns migrations | 8081 |
| `worker` | Celery — runs the sync pipeline | – |
| `beat` | Celery scheduler — hourly pipeline | – |
| `postgres` | Platform database | 5433 |
| `redis` | Celery broker | – |

---

## 2. Secrets

| Variable | Notes |
|----------|-------|
| `SECRET_KEY` | JWT signing key. **≥32 chars, random.** Rotating it invalidates every live session. |
| `POSTGRES_PASSWORD` | Must match `DATABASE_URL`. |
| `NETBOX_TOKEN` | Must be a **read-only** NetBox token. |
| `INITIAL_ADMIN_PASSWORD` | First-run only. Change the password after first login, then clear this. |

In production the API **refuses to start** if `SECRET_KEY` is missing, a placeholder, or
shorter than 32 characters, or if `NETBOX_TOKEN` is unset. That is deliberate: running
with a default signing key means every token the platform issues is forgeable.

Generate a key with `openssl rand -hex 32`.

`.env` is gitignored. So is `oxidized/config/config`, which holds device SSH
credentials — copy `config.example` to `config` and fill it in on the host.

---

## 3. Upgrade

```bash
git pull
make up                   # rebuild and restart; migrations run automatically
make ps                   # confirm health
make test                 # optional: verify against the running database
```

Migrations run inside the `api` container's entrypoint. Alembic is idempotent, so a
restart on an already-current database is a no-op.

**Rollback.** Redeploy the previous image tag. If the bad release included a migration,
downgrade *before* starting the old code, because the old code will not understand the
new schema:

```bash
docker compose exec api alembic downgrade -1
```

Check what would run first with `docker compose exec api alembic history`.

### Known upgrade steps

* **Moving to the non-root image.** The `nsmp-oxicache` volume was previously written by
  root and is unreadable by uid 10001. The reader recovers from most bad caches on its
  own, but it cannot delete root-owned files. Recreate the volume once — it holds only a
  disposable clone:
  ```bash
  docker compose rm -sf api worker beat
  docker volume rm nsmp_nsmp-oxicache
  docker compose up -d
  ```

---

## 4. Routine operations

```bash
make token                                  # print an admin bearer token
NSMP_TOKEN=$(make -s token) make sync       # trigger the full pipeline
make logs                                   # tail everything
make shell                                  # psql on the platform database
```

The pipeline is an **ordered chain** — `netbox → oxidized → parse → drift` — because
each stage consumes the previous stage's output. Never trigger the stages individually
in parallel; `{"type":"all"}` and the hourly `nsmp.sync.pipeline` task both chain them.

---

## 5. Diagnosis

Every request carries an `X-Request-ID`, returned to the caller and present on every log
line it produced. When a user reports a failure, ask for that id:

```bash
docker compose logs api | grep <request-id>
```

Logs are JSON per line outside development (`ENVIRONMENT=development` gives plain text).

Sync outcomes are recorded in `sync_runs` — always check there first:

```bash
curl -s http://localhost:8081/api/v1/sync/runs -H "Authorization: Bearer $NSMP_TOKEN" | jq
```

### Symptoms

| Symptom | Likely cause | Action |
|---------|--------------|--------|
| `/health` reports `database: down` | Postgres down or credentials wrong | `docker compose ps postgres`, check `DATABASE_URL` |
| All API calls return 401 | No users exist, or `SECRET_KEY` changed | Check `INITIAL_ADMIN_PASSWORD` bootstrap log line; a changed key invalidates all sessions |
| API returns 403 for a real user | Role missing | `GET /auth/me` shows their effective roles |
| `netbox` run failed | Token invalid/expired, or NetBox unreachable | Error text is in `sync_runs.error` |
| `oxidized` run failed | Repo path wrong, or cache unreadable | Check `OXIDIZED_DATA_DIR` mount; see the volume step in §3 |
| `parse` reports `unsupported` | Platform has no parser plugin | Check `platforms.parser_key` matches a registered parser |
| `drift` reports `not_parsed` | Parse stage did not run or found no config | Re-run the full chain in order |
| Every interface shows drift | Intended state built while the device had no parsed config | Run the full pipeline; never run `drift` alone against empty `parsed_state` |
| Drift appears on `mgmt0` | Management IP is DHCP but NetBox holds a lease | Expected — `mgmt_only` interfaces are excluded by default; do not enable `DRIFT_INCLUDE_MGMT_ONLY` unless mgmt is statically configured |
| Backups truncated / missing interfaces | Oxidized capturing native format | The SR Linux model must capture `info from running \| as json`; see `oxidized/config/model/srlinux.rb` |
| Worker idle, tasks queued | Worker down or Redis unreachable | `docker compose ps worker redis` |

### Failure containment

* A failed task retries 3× with exponential backoff and jitter, then gives up and
  records the error on the `sync_runs` row.
* Tasks are killed at 30 min (soft) / 35 min (hard).
* Audit logging never fails a request — if it breaks, the request still succeeds and the
  error is logged. **A silent audit gap is therefore possible**; if the audit trail
  matters for a period, confirm rows exist rather than assuming.

---

## 6. Backup and restore

The platform database is the only stateful component that is **not** reconstructible.
Everything else can be rebuilt: inventory re-syncs from NetBox, configs re-read from the
Oxidized Git repo. What is *not* reconstructible is drift history (`drift_events`,
including `first_detected` and operator acknowledgements), `audit_logs`, and users.

```bash
# Back up (run from the compose directory)
docker compose exec -T postgres pg_dump -U nsmp -Fc nsmp > nsmp-$(date +%F).dump

# Restore into an empty database
docker compose exec -T postgres pg_restore -U nsmp -d nsmp --clean --if-exists < nsmp-YYYY-MM-DD.dump
```

Back up **Oxidized's `configs.git`** separately — it is the source of truth for
configuration history and the platform only caches the latest versions.

Restore drill: restore into a scratch database and run
`SELECT count(*) FROM drift_events;` before trusting a backup.

---

## 7. Data growth

Nothing prunes automatically. Two tables grow without bound:

* **`configs.config_text`** — full configuration text per collected version. Dominated by
  device count × change rate. Git retains full history regardless, so old rows here are
  a cache, not the record.
* **`audit_logs`** — one row per mutating request.

Check size before it becomes a problem:

```sql
SELECT relname, pg_size_pretty(pg_total_relation_size(relid)) AS size
FROM pg_catalog.pg_statio_user_tables ORDER BY pg_total_relation_size(relid) DESC LIMIT 10;
```

Trim old config versions while keeping the newest per device:

```sql
DELETE FROM configs c
WHERE c.collected_at < now() - interval '180 days'
  AND c.id NOT IN (SELECT DISTINCT ON (device_id) id FROM configs ORDER BY device_id, collected_at DESC);
```

Retention for `audit_logs` is a compliance decision — agree the period before deleting,
and prefer archiving to deletion.

---

## 8. Security posture

* All application containers run as uid 10001 with **all Linux capabilities dropped** and
  `no-new-privileges`. Postgres, Redis and nginx get back only the few capabilities their
  entrypoints genuinely need.
* The platform is **read-only end to end**: the NetBox token is read-only, the Oxidized
  repo is bind-mounted `:ro`, and no code path writes to a device.
* Every mutating request is recorded in `audit_logs`, including denied (401/403)
  attempts and failed logins with the attempted username.
* Users with audit history cannot be deleted, only deactivated — deleting them would
  break the trail.

**Not implemented** (deliberately out of scope for this phase): TLS termination, rate
limiting, account lockout, token refresh/revocation, and OIDC. Terminate TLS at a
reverse proxy in front of `frontend`, and add HSTS there.
