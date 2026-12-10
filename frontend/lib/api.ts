import { cookies } from "next/headers";
import { redirect } from "next/navigation";

const API_URL = process.env.API_URL ?? "http://127.0.0.1:8000";

/** The backend's address, shown to owners so they can point an agent at it. */
export const BACKEND_URL = API_URL;

/** httpOnly cookie holding the backend token. Page scripts cannot read it. */
export const SESSION_COOKIE = "session";

async function authHeaders(): Promise<Record<string, string>> {
  const token = (await cookies()).get(SESSION_COOKIE)?.value;
  return token ? { Authorization: `Token ${token}` } : {};
}

export type Status = "running" | "success" | "failed";

export type Step = {
  id: number;
  index: number;
  kind: "llm" | "tool" | "note";
  name: string;
  input: unknown;
  output: unknown;
  error: string;
  model: string;
  input_tokens: number;
  output_tokens: number;
  cost_usd: string;
  duration_ms: number;
  started_at: string;
  agent: string;
  span_id: string;
};

export type RunSummary = {
  id: string;
  project: string;
  name: string;
  status: Status;
  error: string;
  metadata: Record<string, unknown>;
  started_at: string;
  ended_at: string | null;
  step_count: number;
  total_tokens: number;
  total_cost_usd: string;
  total_duration_ms: number;
  agent: string;
  parent: string | null; // id of the run that started this one
  parent_span: string; // span_id of the step it was started from, if known
  child_count: number;
};

/** A run with its steps: one node of a multi-agent tree. */
export type RunNode = RunSummary & { input: unknown; output: unknown; steps: Step[] };

export type Explanation = {
  summary: string;
  culprit_run_id?: string | null; // absent on explanations written before sub-agents existed
  culprit_step: number | null;
  root_cause: string;
  evidence: string[];
  suggested_fix: string;
};

export type RunDetail = RunNode & {
  /** Every sub-agent run below this one, at any depth. */
  descendants: RunNode[];
  parent_run: { id: string; name: string; agent: string } | null;
  explanation: Explanation | null;
  explanation_model: string;
  explained_at: string | null;
};

export type DiffRow = { position: number; changed: string[]; a: Step | null; b: Step | null };

export type RunDiff = {
  a: RunSummary;
  b: RunSummary;
  first_divergence: number | null;
  rows: DiffRow[];
};

async function get<T>(path: string): Promise<T | null> {
  const response = await fetch(`${API_URL}/api/${path}`, {
    cache: "no-store",
    headers: await authHeaders(),
  });
  // Missing, expired or signed-out token.
  if (response.status === 401) redirect("/login");
  if (response.status === 404) return null;
  if (!response.ok) throw new Error(`API ${response.status} for ${path}`);
  return response.json();
}

export async function listRuns(filters: { status?: string; q?: string }) {
  const query = new URLSearchParams();
  if (filters.status) query.set("status", filters.status);
  if (filters.q) query.set("q", filters.q);
  const page = await get<{ count: number; results: RunSummary[] }>(`runs/?${query}`);
  return page ?? { count: 0, results: [] };
}

export const getRun = (id: string) => get<RunDetail>(`runs/${id}/`);
export const getDiff = (a: string, b: string) => get<RunDiff>(`runs/${a}/diff/${b}/`);

/** Asks the backend to have Claude explain the run. Returns an error message on failure. */
export async function requestExplanation(id: string, regenerate: boolean): Promise<string | null> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}/api/runs/${id}/explain/`, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...(await authHeaders()) },
      body: JSON.stringify({ regenerate }),
    });
  } catch {
    return "Could not reach the backend.";
  }
  if (response.status === 401) redirect("/login");
  if (response.ok) return null;
  const body = await response.json().catch(() => null);
  return body?.detail ?? `The backend returned ${response.status}.`;
}

export async function currentUser(): Promise<string | null> {
  const headers = await authHeaders();
  if (!headers.Authorization) return null;
  const response = await fetch(`${API_URL}/api/auth/me/`, { cache: "no-store", headers });
  return response.ok ? (await response.json()).username : null;
}

type TokenResult = { token: string } | { error: string };

async function postForToken(path: string, body: object, badRequest: string): Promise<TokenResult> {
  let response: Response;
  try {
    response = await fetch(`${API_URL}/api/auth/${path}/`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
  } catch {
    return { error: "Could not reach the backend." };
  }
  const data = await response.json().catch(() => null);
  if (response.ok) return { token: data.token };
  if (response.status === 429) return { error: "Too many attempts. Wait a while and try again." };
  return { error: data?.detail ?? badRequest };
}

/** Returns a token, or an error message to show on the form. */
export const signIn = (username: string, password: string) =>
  postForToken("login", { username, password }, "Wrong username or password.");

export const signUp = (username: string, password: string) =>
  postForToken("signup", { username, password }, "Could not create the account.");

export async function signOut() {
  const headers = await authHeaders();
  if (headers.Authorization) {
    await fetch(`${API_URL}/api/auth/logout/`, { method: "POST", headers }).catch(() => null);
  }
}

export async function openRunStream(id: string, after: string, signal: AbortSignal) {
  const query = new URLSearchParams({ after });
  return fetch(`${API_URL}/api/runs/${encodeURIComponent(id)}/events/?${query}`, {
    cache: "no-store",
    headers: await authHeaders(),
    signal,
  });
}

export type Member = { user_id: number; username: string; role: "owner" | "member" };

export type Project = {
  id: number;
  name: string;
  role: "owner" | "member";
  run_count: number;
  redact_on_ingest: boolean;
  api_key: string | null; // only owners receive it
  members: Member[];
};

export const listProjects = async () => (await get<Project[]>("projects/")) ?? [];

/** Sends a change to the backend. Returns an error message, or null on success. */
export async function mutate(method: "POST" | "PATCH" | "DELETE", path: string, body?: object) {
  let response: Response;
  try {
    response = await fetch(`${API_URL}/api/${path}`, {
      method,
      headers: { "Content-Type": "application/json", ...(await authHeaders()) },
      body: body ? JSON.stringify(body) : undefined,
    });
  } catch {
    return "Could not reach the backend.";
  }
  if (response.status === 401) redirect("/login");
  if (response.ok) return null;
  const data = await response.json().catch(() => null);
  return (data?.detail as string) ?? `The backend returned ${response.status}.`;
}
