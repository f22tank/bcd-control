export function formatFrequency(hz: number | null | undefined): string {
  if (!hz) return "—";
  return `${(hz / 1_000_000).toFixed(4)} MHz`;
}

/** Parse "154.43", "154.4300 MHz" or "154430000" into Hz; null if not a frequency. */
export function parseFrequency(text: string): number | null {
  const t = text.trim().toLowerCase().replace(/\s*mhz$/, "");
  if (!/^\d+(\.\d+)?$/.test(t)) return null;
  const n = Number(t);
  const hz = n < 10_000 ? Math.round(n * 1_000_000) : Math.round(n);
  return hz >= 25_000_000 && hz <= 1_300_000_000 ? hz : null;
}

export function formatDuration(s: number | null | undefined): string {
  if (s == null) return "live";
  if (s < 60) return `${s.toFixed(1)} s`;
  const m = Math.floor(s / 60);
  return `${m}m ${Math.round(s - m * 60)}s`;
}

export function formatTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  const today = new Date().toDateString() === d.toDateString();
  return today ? d.toLocaleTimeString() : d.toLocaleString();
}

export function formatAgo(iso: string | null | undefined, now = Date.now()): string {
  if (!iso) return "never";
  const s = Math.max(0, Math.round((now - new Date(iso).getTime()) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.floor(s / 60)}m ago`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ago`;
  return `${Math.floor(s / 86400)}d ago`;
}

export function formatMhz(hz: number | null | undefined): string {
  return hz ? (hz / 1_000_000).toFixed(3) : "—";
}

export function formatBytes(n: number | null | undefined): string {
  if (n == null) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  let v = n;
  while (v >= 1024 && i < units.length - 1) {
    v /= 1024;
    i++;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export function formatUptime(s: number | undefined): string {
  if (s == null) return "—";
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  return d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m`;
}

/** What to call a transmission or reception in one line. */
export function describe(t: {
  channel?: string | null;
  talkgroup?: string | null;
  frequency_hz?: number | null;
  tg?: { alpha_tag: string } | null;
}): string {
  if (t.channel) return t.channel;
  if (t.tg?.alpha_tag) return t.tg.alpha_tag;
  if (t.talkgroup) return `TG ${t.talkgroup}`;
  return formatFrequency(t.frequency_hz);
}
