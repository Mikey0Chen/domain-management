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
  email: string;
  role: string;
  role_label: string;
  all_projects: boolean;
  project_ids: string[];
  is_active: boolean;
  must_change_password: boolean;
  can_read_assets: boolean;
  can_manage_cloud: boolean;
  demo_enabled: boolean;
}

export interface CloudAsset {
  id: string;
  name: string;
  account: string;
  provider: string;
  provider_label: string;
  duplicate_name: boolean;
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

export interface ReminderEvent {
  kind: string;
  level_days: number | null;
  audience: string;
  backfilled: boolean;
  actor: string;
  note: string;
  occurred_at: string;
}

export interface Reminder {
  id: string;
  asset_id: string;
  domain: string;
  project: string;
  owner: string;
  responsible_valid: boolean;
  expires_on: string | null;
  cycle_expires_on: string;
  days_remaining: number | null;
  level_days: number;
  status: "open" | "acknowledged" | "closed";
  status_label: string;
  opened_at: string;
  escalated_at: string | null;
  acknowledged_at: string | null;
  acknowledged_by: string;
  closed_at: string | null;
  close_reason: string;
  version: number;
  stale: boolean;
  missing: boolean;
  renewal_status: string | null;
  renewal_id: string | null;
  events?: ReminderEvent[];
}

export interface ReminderPage {
  count: number;
  page: number;
  digest_within_days: number;
  overview: {
    open: number;
    acknowledged: number;
    escalated: number;
    within_digest: number;
    expired: number;
    in_renewal: number;
  };
  results: Reminder[];
}

export interface NotificationRule {
  levels: number[];
  digest_within_days: number;
  escalation_workdays: number;
  scan_time: string;
  include_domain_names: boolean;
  login_url: string;
  admin_recipients: string[];
  version: number;
  updated_at: string;
  updated_by: string;
}

export interface NotificationTask {
  id: string;
  kind: string;
  kind_label: string;
  status: string;
  status_label: string;
  subject: string;
  recipient_count: number;
  attempts: number;
  error: string;
  next_attempt_at: string;
  sent_at: string | null;
  created_at: string;
  requested_by: string;
}

export interface ReminderScan {
  id: string;
  scan_date: string;
  status: string;
  status_label: string;
  requested_by: string;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  stats: Record<string, number>;
  error: string;
}

export interface NotifyStatus {
  enabled: boolean;
  channel: {
    name: string;
    configured: boolean;
    checked_at: string | null;
    last_success_at: string | null;
    last_failure_at: string | null;
    last_error: string;
    consecutive_failures: number;
  };
  last_scan: ReminderScan | null;
  counts: Record<string, number>;
  tasks: NotificationTask[];
}

export interface OpsAlert {
  key: string;
  label: string;
  active: boolean;
  since: string | null;
  last_sent_at: string | null;
  last_attempt_at: string | null;
  last_error: string;
  detail: Record<string, unknown>;
}

export interface OpsStatus {
  release: { version: string; commit: string };
  worker: { last_seen: string | null; available: boolean };
  backup: {
    configured: boolean;
    state?: string;
    healthy?: boolean;
    finished_at?: string | null;
    file?: string;
    bytes?: number;
    sha256?: string;
    encrypted?: boolean;
    verified?: boolean;
    age_seconds?: number;
    error?: string;
  };
  audit: {
    sink: string;
    pending: number;
    failed: number;
    oldest_pending_seconds: number | null;
    last_delivered_at: string | null;
  };
  alerts: OpsAlert[];
  notify: Record<string, number>;
  sync: {
    enabled: boolean;
    accounts: {
      slug: string;
      enabled: boolean;
      last_success_at: string | null;
    }[];
  };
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
