/**
 * Typed client for the drift API.
 *
 * Mirrors the FastAPI response models under /api/v1. Kept hand-written and small
 * rather than generated, so the dashboard depends on exactly the fields it renders.
 */

export type Severity = "info" | "low" | "medium" | "high" | "critical";
export type DriftStatus = "open" | "ack" | "resolved";

export interface Device {
  id: number;
  netbox_id: number;
  name: string;
  status: string | null;
  primary_ip: string | null;
  model: string | null;
  site: string | null;
  role: string | null;
  platform: string | null;
  last_synced_at: string | null;
}

export interface DriftSummary {
  device_id: number;
  device_name: string;
  open_count: number;
  ack_count: number;
  resolved_count: number;
  highest_severity: Severity | null;
}

export interface DriftEvent {
  id: number;
  device: { id: number; name: string; site: string | null };
  category: string;
  object_key: string;
  field: string;
  expected: string | null;
  actual: string | null;
  severity: Severity;
  status: DriftStatus;
  reason: string | null;
  first_detected: string | null;
  last_seen: string | null;
  resolved_at: string | null;
}

export interface DriftList {
  count: number;
  results: DriftEvent[];
}

export interface CanonicalState {
  device_id: number;
  device_name: string;
  generated_at: string | null;
  sections: Record<string, Record<string, unknown>>;
}

export interface SyncRun {
  id: number;
  type: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  stats: Record<string, unknown> | null;
  error: string | null;
}

export interface User {
  id: number;
  username: string;
  email: string | null;
  is_active: boolean;
  roles: string[];
}

const BASE = "/api/v1";
const TOKEN_KEY = "nsmp.token";

/** Raised on a 401 so the app can drop the session and show the login screen. */
export class UnauthorizedError extends Error {}

export const auth = {
  get: () => localStorage.getItem(TOKEN_KEY),
  set: (token: string) => localStorage.setItem(TOKEN_KEY, token),
  clear: () => localStorage.removeItem(TOKEN_KEY),
};

/** Role hierarchy: admin implies operator implies viewer. */
const RANK: Record<string, number> = { viewer: 1, operator: 2, admin: 3 };

export function hasRole(user: User | undefined, minimum: "viewer" | "operator" | "admin") {
  if (!user) return false;
  const best = Math.max(0, ...user.roles.map((r) => RANK[r] ?? 0));
  return best >= RANK[minimum];
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const token = auth.get();
  const res = await fetch(`${BASE}${path}`, {
    ...init,
    headers: {
      "Content-Type": "application/json",
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(init?.headers ?? {}),
    },
  });
  if (res.status === 401) {
    // The token is missing, expired or revoked — stop treating the session as live.
    auth.clear();
    throw new UnauthorizedError("Session expired — please sign in again.");
  }
  if (!res.ok) {
    // Surface FastAPI's `detail` so the UI can explain *why* something is missing
    // (e.g. "run a parse sync first") instead of a bare status code.
    let detail = res.statusText;
    try {
      const body = await res.json();
      if (body?.detail) detail = body.detail;
    } catch {
      /* response had no JSON body */
    }
    throw new Error(detail);
  }
  return res.json() as Promise<T>;
}

export const api = {
  /** OAuth2 password flow: the token endpoint takes form encoding, not JSON. */
  login: async (username: string, password: string) => {
    const body = new URLSearchParams({ username, password });
    const res = await fetch(`${BASE}/auth/token`, { method: "POST", body });
    if (!res.ok) {
      throw new Error(res.status === 401 ? "Incorrect username or password" : res.statusText);
    }
    const data = (await res.json()) as { access_token: string };
    auth.set(data.access_token);
    return data;
  },
  me: () => request<User>("/auth/me"),
  devices: () => request<Device[]>("/devices"),
  driftSummary: () => request<DriftSummary[]>("/drift/summary"),
  drift: (params: { device_id?: number; status?: DriftStatus }) => {
    const q = new URLSearchParams();
    if (params.device_id != null) q.set("device_id", String(params.device_id));
    if (params.status) q.set("status", params.status);
    q.set("limit", "500");
    return request<DriftList>(`/drift?${q.toString()}`);
  },
  patchDrift: (id: number, status: DriftStatus) =>
    request<DriftEvent>(`/drift/${id}`, {
      method: "PATCH",
      body: JSON.stringify({ status }),
    }),
  intended: (deviceId: number) =>
    request<CanonicalState>(`/devices/${deviceId}/intended`),
  actual: (deviceId: number) => request<CanonicalState>(`/devices/${deviceId}/actual`),
  syncRuns: () => request<SyncRun[]>("/sync/runs?limit=8"),
  triggerSync: (type: string) =>
    request<{ dispatched: string; task_id: string }>("/sync", {
      method: "POST",
      body: JSON.stringify({ type }),
    }),
};
