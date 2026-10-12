export type Risk = "all" | "due" | "unassigned" | "expired";

export interface Domain {
  id: string;
  name: string;
  project: string;
  owner: string;
  purpose: string;
  expires_on: string;
  auto_renew: boolean | null;
  importance: "critical" | "normal" | "reserve";
  days_remaining: number;
  updated_at: string;
}

export interface Overview {
  source: "demo";
  total: number;
  due: number;
  expired: number;
  unassigned: number;
  as_of: string;
  worker_available: boolean;
}

export interface DomainPage {
  source: "demo";
  count: number;
  page: number;
  results: Domain[];
}

export interface User {
  id: number;
  username: string;
  display_name: string;
  role: string;
  role_label: string;
  all_projects: boolean;
  project_ids: string[];
  is_active: boolean;
  must_change_password: boolean;
  can_read_assets: boolean;
  can_manage_cloud: boolean;
}

export interface CloudAsset {
  id: string;
  name: string;
  account: string;
  project: string;
  project_id: string;
  owner: string;
  responsible_user_id: number | null;
  responsible_active: boolean | null;
  responsible_valid: boolean;
  purpose: string;
  importance: string;
  tags: string[];
  notes: string;
  business_version: number;
  expires_on: string | null;
  registered_on: string | null;
  auto_renew: boolean | null;
  domain_status: string;
  days_remaining: number | null;
  last_seen_at: string;
  missing_since: string | null;
  stale: boolean;
}

export interface BusinessOptions {
  projects: { id: string; name: string }[];
  people: {
    id: number;
    name: string;
    all_projects: boolean;
    project_ids: string[];
  }[];
}

export async function downloadAssets(filters: Record<string, string>) {
  const response = await fetch("/api/v1/cloud/assets/export", {
    method: "POST",
    credentials: "same-origin",
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
    body: JSON.stringify(filters),
    signal: AbortSignal.timeout(10000),
  });
  if (!response.ok) {
    if (response.status === 401)
      window.dispatchEvent(new Event("session-expired"));
    throw new ApiError(
      response.status,
      errorMessage((await response.json()).error),
    );
  }
  const url = URL.createObjectURL(await response.blob());
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = "domain-assets.csv";
  anchor.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

let csrfToken = "";
export function setCsrfToken(value: string) {
  csrfToken = value;
}

function errorMessage(value: unknown): string {
  if (typeof value === "string") return value;
  if (Array.isArray(value)) return value.map(errorMessage).join(" ");
  if (value && typeof value === "object")
    return Object.values(value).map(errorMessage).join(" ");
  return "暂时无法完成请求，请稍后重试。";
}

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

export async function mutate<T>(
  path: string,
  data: unknown = {},
  method = "POST",
): Promise<T> {
  return send<T>(path, {
    method,
    headers: { "Content-Type": "application/json", "X-CSRFToken": csrfToken },
    body: JSON.stringify(data),
  });
}

async function send<T>(path: string, options: RequestInit): Promise<T> {
  const response = await fetch(path, {
    credentials: "same-origin",
    ...options,
    signal: options.signal ?? AbortSignal.timeout(10000),
  });
  const data = await response.json().catch(() => ({}));
  if (data.csrf_token) csrfToken = data.csrf_token;
  if (!response.ok) {
    if (response.status === 401)
      window.dispatchEvent(new Event("session-expired"));
    throw new ApiError(response.status, errorMessage(data.error));
  }
  return data as T;
}

export async function request<T>(
  path: string,
  signal?: AbortSignal,
): Promise<T> {
  const timeout = AbortSignal.timeout(10000);
  return send<T>(path, {
    headers: { Accept: "application/json" },
    signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
  });
}
