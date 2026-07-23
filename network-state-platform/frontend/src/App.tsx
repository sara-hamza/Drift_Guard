/**
 * Drift dashboard (Phase 6).
 *
 * Answers the product's two questions on one screen: which devices have drift
 * (the device list, worst-first) and where exactly they differ (the drift table
 * for the selected device, with the canonical intended/actual trees underneath).
 */
import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  api,
  auth,
  hasRole,
  UnauthorizedError,
  type CanonicalState,
  type DriftEvent,
  type DriftStatus,
  type DriftSummary,
  type Severity,
  type User,
} from "./api";
import Login from "./Login";

const SEVERITY_RANK: Record<Severity, number> = {
  critical: 5,
  high: 4,
  medium: 3,
  low: 2,
  info: 1,
};

function DeviceList({
  selected,
  onSelect,
}: {
  selected: number | null;
  onSelect: (id: number) => void;
}) {
  const devices = useQuery({ queryKey: ["devices"], queryFn: api.devices });
  const summary = useQuery({
    queryKey: ["drift-summary"],
    queryFn: api.driftSummary,
    refetchInterval: 15000,
  });

  if (devices.isLoading || summary.isLoading) {
    return <div className="empty">Loading devices…</div>;
  }
  if (devices.error) {
    return <div className="error">{(devices.error as Error).message}</div>;
  }

  const byId = new Map<number, DriftSummary>(
    (summary.data ?? []).map((s) => [s.device_id, s]),
  );

  // Worst drift first — the dashboard should lead with what needs attention.
  const ordered = [...(devices.data ?? [])].sort((a, b) => {
    const sa = byId.get(a.id);
    const sb = byId.get(b.id);
    const rank = (s?: DriftSummary) =>
      s?.highest_severity ? SEVERITY_RANK[s.highest_severity] : 0;
    return rank(sb) - rank(sa) || (sb?.open_count ?? 0) - (sa?.open_count ?? 0) ||
      a.name.localeCompare(b.name);
  });

  if (ordered.length === 0) {
    return <div className="empty">No devices. Run a NetBox sync.</div>;
  }

  return (
    <div>
      {ordered.map((d) => {
        const s = byId.get(d.id);
        const open = s?.open_count ?? 0;
        return (
          <button
            key={d.id}
            className={`device${selected === d.id ? " selected" : ""}`}
            onClick={() => onSelect(d.id)}
          >
            <div style={{ flex: 1 }}>
              <div className="device-name">{d.name}</div>
              <div className="device-meta">
                {d.site ?? "—"} · {d.platform ?? "—"}
              </div>
            </div>
            {open > 0 && s?.highest_severity ? (
              <span className={`badge ${s.highest_severity}`}>
                {open} {s.highest_severity}
              </span>
            ) : (
              <span className="badge clean">in sync</span>
            )}
          </button>
        );
      })}
    </div>
  );
}

function DriftRow({ event, canEdit }: { event: DriftEvent; canEdit: boolean }) {
  const qc = useQueryClient();
  const mutate = useMutation({
    mutationFn: (status: DriftStatus) => api.patchDrift(event.id, status),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["drift"] });
      qc.invalidateQueries({ queryKey: ["drift-summary"] });
    },
  });

  return (
    <tr>
      <td>
        <span className={`badge ${event.severity}`}>{event.severity}</span>
      </td>
      <td>
        <div>
          <code>{event.object_key}</code>
        </div>
        <div className="device-meta">{event.field}</div>
      </td>
      <td className="expected">
        <code>{event.expected === "" ? "(none)" : event.expected ?? "—"}</code>
      </td>
      <td className="actual">
        <code>{event.actual === "" ? "(none)" : event.actual ?? "—"}</code>
      </td>
      <td>
        <div className="reason">{event.reason}</div>
      </td>
      <td>
        <span className="status-pill">{event.status}</span>
      </td>
      <td>
        {canEdit ? (
          <div className="btn-row">
            <button
              className="btn"
              disabled={mutate.isPending || event.status === "ack"}
              onClick={() => mutate.mutate("ack")}
            >
              Ack
            </button>
            <button
              className="btn"
              disabled={mutate.isPending || event.status === "resolved"}
              onClick={() => mutate.mutate("resolved")}
            >
              Resolve
            </button>
          </div>
        ) : (
          <span className="reason">read-only</span>
        )}
      </td>
    </tr>
  );
}

function StatePanel({
  title,
  query,
}: {
  title: string;
  query: { data?: CanonicalState; error: unknown; isLoading: boolean };
}) {
  return (
    <div className="panel">
      <h2>{title}</h2>
      <div className="panel-body">
        {query.isLoading ? (
          <div className="empty">Loading…</div>
        ) : query.error ? (
          <div className="reason">{(query.error as Error).message}</div>
        ) : (
          <pre>{JSON.stringify(query.data?.sections ?? {}, null, 2)}</pre>
        )}
      </div>
    </div>
  );
}

function DeviceDetail({ deviceId, canEdit }: { deviceId: number; canEdit: boolean }) {
  const [showResolved, setShowResolved] = useState(false);

  const drift = useQuery({
    queryKey: ["drift", deviceId, showResolved],
    queryFn: () =>
      api.drift(showResolved ? { device_id: deviceId } : { device_id: deviceId, status: "open" }),
    refetchInterval: 15000,
  });
  const intended = useQuery({
    queryKey: ["intended", deviceId],
    queryFn: () => api.intended(deviceId),
    retry: false,
  });
  const actual = useQuery({
    queryKey: ["actual", deviceId],
    queryFn: () => api.actual(deviceId),
    retry: false,
  });

  return (
    <div style={{ display: "grid", gap: 16 }}>
      <div className="panel">
        <h2>
          Drift
          <span className="spacer" />
        </h2>
        <div style={{ padding: "10px 14px", borderBottom: "1px solid var(--border)" }}>
          <label style={{ fontSize: 12.5, color: "var(--muted)" }}>
            <input
              type="checkbox"
              checked={showResolved}
              onChange={(e) => setShowResolved(e.target.checked)}
            />{" "}
            include acknowledged &amp; resolved
          </label>
        </div>
        {drift.isLoading ? (
          <div className="empty">Loading drift…</div>
        ) : drift.error ? (
          <div className="error">{(drift.error as Error).message}</div>
        ) : (drift.data?.results.length ?? 0) === 0 ? (
          <div className="empty">
            No drift — this device matches its intended state in NetBox.
          </div>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Severity</th>
                <th>Object / field</th>
                <th>Expected</th>
                <th>Actual</th>
                <th>Reason</th>
                <th>Status</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {drift.data!.results.map((e) => (
                <DriftRow key={e.id} event={e} canEdit={canEdit} />
              ))}
            </tbody>
          </table>
        )}
      </div>

      <div className="state-grid">
        <StatePanel title="Intended (NetBox)" query={intended} />
        <StatePanel title="Actual (Oxidized)" query={actual} />
      </div>
    </div>
  );
}

function SyncBar({ canSync }: { canSync: boolean }) {
  const qc = useQueryClient();
  const runs = useQuery({
    queryKey: ["runs"],
    queryFn: api.syncRuns,
    refetchInterval: 5000,
  });
  const trigger = useMutation({
    mutationFn: () => api.triggerSync("all"),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["runs"] }),
  });

  // A finished run means new data downstream; refresh the views that depend on it.
  const running = (runs.data ?? []).some((r) => r.status === "running");
  useEffect(() => {
    if (!running) {
      qc.invalidateQueries({ queryKey: ["drift"] });
      qc.invalidateQueries({ queryKey: ["drift-summary"] });
      qc.invalidateQueries({ queryKey: ["intended"] });
      qc.invalidateQueries({ queryKey: ["actual"] });
    }
  }, [running, qc]);

  return (
    <>
      <div className="runs">
        {(runs.data ?? []).slice(0, 5).map((r) => (
          <span key={r.id} className={`run-chip ${r.status}`}>
            {r.type}: {r.status}
          </span>
        ))}
      </div>
      {canSync && (
        <button className="btn" disabled={trigger.isPending || running} onClick={() => trigger.mutate()}>
          {running ? "Syncing…" : "Run sync"}
        </button>
      )}
    </>
  );
}

export default function App() {
  const qc = useQueryClient();
  const [selected, setSelected] = useState<number | null>(null);
  const [signedIn, setSignedIn] = useState<boolean>(() => auth.get() !== null);

  // Identity drives both the session gate and which controls are shown. `retry: false`
  // so an invalid token falls straight through to the login screen.
  const me = useQuery<User>({
    queryKey: ["me"],
    queryFn: api.me,
    enabled: signedIn,
    retry: false,
    staleTime: 60000,
  });

  // A 401 anywhere (expired or revoked token) drops the session.
  useEffect(() => {
    if (me.error instanceof UnauthorizedError) setSignedIn(false);
  }, [me.error]);

  const devices = useQuery({
    queryKey: ["devices"],
    queryFn: api.devices,
    enabled: signedIn && me.isSuccess,
  });

  // Default to the first device once the inventory loads.
  useEffect(() => {
    if (selected === null && devices.data && devices.data.length > 0) {
      setSelected(devices.data[0].id);
    }
  }, [devices.data, selected]);

  function signOut() {
    auth.clear();
    setSignedIn(false);
    setSelected(null);
    qc.clear();
  }

  if (!signedIn || me.error) {
    return (
      <Login
        onSignedIn={() => {
          setSignedIn(true);
          qc.clear();
        }}
      />
    );
  }

  const canSync = hasRole(me.data, "operator");

  return (
    <div className="app">
      <header className="topbar">
        <h1>Network Configuration Drift</h1>
        <span className="sub">NetBox (intended) vs Oxidized (actual)</span>
        <span className="spacer" />
        <SyncBar canSync={canSync} />
        <span className="whoami">
          {me.data?.username}
          {me.data?.roles.length ? <span className="role-tag">{me.data.roles.join(", ")}</span> : null}
        </span>
        <button className="btn" onClick={signOut}>
          Sign out
        </button>
      </header>

      <div className="layout">
        <div className="panel">
          <h2>Devices</h2>
          <DeviceList selected={selected} onSelect={setSelected} />
        </div>
        {selected === null ? (
          <div className="panel">
            <div className="empty">Select a device.</div>
          </div>
        ) : (
          <DeviceDetail deviceId={selected} canEdit={canSync} />
        )}
      </div>
    </div>
  );
}
