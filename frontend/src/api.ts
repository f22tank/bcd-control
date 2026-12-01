// Typed client for the bcd-control REST API.

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
  ) {
    super(message);
  }
}

async function request<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(path, {
    method,
    headers: body === undefined ? {} : { "content-type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: "same-origin",
  });
  if (!res.ok) {
    let message = `${res.status} ${res.statusText}`;
    try {
      const data = await res.json();
      if (typeof data.detail === "string") message = data.detail;
      else if (Array.isArray(data.detail))
        message = data.detail.map((d: { msg: string; loc?: unknown[] }) => `${(d.loc ?? []).slice(1).join(".")}: ${d.msg}`).join("; ");
    } catch {
      /* not JSON */
    }
    throw new ApiError(res.status, message);
  }
  return (res.status === 204 ? undefined : await res.json()) as T;
}

export const api = {
  get: <T>(path: string) => request<T>("GET", path),
  post: <T>(path: string, body?: unknown) => request<T>("POST", path, body ?? {}),
  put: <T>(path: string, body: unknown) => request<T>("PUT", path, body),
  del: (path: string) => request<void>("DELETE", path),
};

export const errorText = (e: unknown) => (e instanceof ApiError ? e.message : String(e));

export interface Reception {
  frequency_hz: number | null;
  talkgroup: string | null;
  modulation: string | null;
  system: string | null;
  group_name: string | null;
  channel: string | null;
  squelch_open: boolean;
  nac: string | null;
}

export interface ScannerState {
  online: boolean;
  error: string | null;
  model?: string | null;
  reception?: Reception | null;
  squelch_open?: boolean;
  rssi?: number | null;
  display?: string[];
  /** Set while the scanner is in program mode (reading or writing its memory). */
  busy?: string | null;
  volume?: number | null;
  squelch?: number | null;
}

export interface ScannerInfo {
  name: string;
  simulated: boolean;
  model: string | null;
  firmware: string | null;
  port: string | null;
  baud: number;
  keys: Record<string, string>;
  volume_max: number;
  squelch_max: number;
  audio: { encoding: string; rate: number; channels: number } | null;
}

export interface Info {
  version: string;
  scanner: ScannerInfo;
  state: ScannerState;
  keep_days: number;
}

export interface Transmission {
  id: number;
  uid: string;
  started_at: string;
  ended_at: string | null;
  duration_s: number | null;
  frequency_hz: number | null;
  modulation: string | null;
  system: string | null;
  group_name: string | null;
  channel: string | null;
  talkgroup: string | null;
  rssi: number | null;
}

export interface Preset {
  id: number;
  name: string;
  frequency_hz: number;
}

export type Counts = Partial<Record<"systems" | "sites" | "frequencies" | "groups" | "channels" | "talkgroups", number>>;

export interface Backup {
  id: number;
  created_at: string;
  status: "reading" | "done" | "failed";
  error: string;
  model: string;
  firmware: string;
  seconds: number | null;
  counts: Counts;
}

export interface ProgramRun {
  id: number;
  created_at: string;
  source: string;
  name: string;
  status: "backing_up" | "writing" | "done" | "failed";
  error: string;
  backup_id: number | null;
  counts: Counts;
  scanner_index: number | null;
  seconds: number | null;
}

export interface FrequencyList {
  id: number;
  name: string;
  notes: string;
  channels: number;
  updated_at: string;
}

export interface FrequencyChannel {
  id?: number;
  group_name: string;
  name: string;
  hz: number;
  modulation: string;
  lockout: boolean;
  priority: boolean;
  notes: string;
}

export interface FrequencyListDetail {
  id: number;
  name: string;
  notes: string;
  updated_at: string;
  channel_list: FrequencyChannel[];
}

export interface TrunkSystem {
  id: number;
  name: string;
  system_type: "P25S" | "MOT";
  notes: string;
  updated_at: string;
  sites: number;
  talkgroups: number;
}

export interface Site {
  id?: number;
  name: string;
  county: string;
  lat: number | null;
  lon: number | null;
  range_mi: number | null;
  frequencies: number[];
}

export interface Talkgroup {
  id?: number;
  tgid: number;
  alpha_tag: string;
  mode: string;
  description: string;
  tag: string;
  category: string;
}

export interface TrunkSystemDetail {
  id: number;
  name: string;
  system_type: "P25S" | "MOT";
  notes: string;
  updated_at: string;
  site_list: Site[];
  talkgroup_list: Talkgroup[];
}

export const SYSTEM_TYPES: Record<string, string> = { P25S: "P25", MOT: "Motorola", CNV: "Conventional" };
