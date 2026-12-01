import type { ReactNode } from "react";
import type { ScannerState, Transmission } from "../api";
import { describe, formatDuration, formatFrequency, formatTime } from "../format";

export function Card({ title, actions, children }: { title?: ReactNode; actions?: ReactNode; children: ReactNode }) {
  return (
    <section className="card">
      {(title || actions) && (
        <div className="card-head">
          <h2>{title}</h2>
          <div className="row gap-s">{actions}</div>
        </div>
      )}
      {children}
    </section>
  );
}

export function Status({ ok, children }: { ok: boolean | null; children: ReactNode }) {
  return <span className={`badge ${ok === null ? "" : ok ? "ok" : "bad"}`}>{children}</span>;
}

export function SignalBars({ rssi }: { rssi: number | null | undefined }) {
  // The BCD996XT's PWR reports 0-1023; map it to 5 bars.
  const bars = rssi == null ? 0 : Math.min(5, Math.ceil(rssi / 125));
  return (
    <span className="bars" title={rssi == null ? "No signal reading" : `RSSI ${rssi}`}>
      {[1, 2, 3, 4, 5].map((i) => (
        <i key={i} className={i <= bars ? "on" : ""} style={{ height: 4 + i * 3 }} />
      ))}
    </span>
  );
}

export function ReceptionLine({ state }: { state: ScannerState | null }) {
  if (!state) return <span className="muted">No data</span>;
  if (!state.online) return <span className="error-text">{state.error ?? "Offline"}</span>;
  const rx = state.reception;
  if (!rx) return <span className="muted">Scanning…</span>;
  return (
    <span>
      <strong>{describe(rx)}</strong>
      <span className="muted">
        {" "}
        · {[rx.system, rx.group_name].filter(Boolean).join(" / ")}
        {rx.frequency_hz ? ` · ${formatFrequency(rx.frequency_hz)}` : ""}
        {rx.talkgroup && rx.channel ? ` · TG ${rx.talkgroup}` : ""}
      </span>
    </span>
  );
}

export function TransmissionTable({ rows, empty = "No transmissions yet." }: { rows: Transmission[]; empty?: string }) {
  if (!rows.length) return <p className="muted">{empty}</p>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Channel / TG</th>
            <th>System</th>
            <th>Group</th>
            <th>Frequency</th>
            <th>Mode</th>
            <th className="num">Length</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((t) => (
            <tr key={t.id} className={t.ended_at ? "" : "live-row"}>
              <td className="nowrap">{formatTime(t.started_at)}</td>
              <td>
                {describe(t)}
                {t.channel && t.talkgroup ? <span className="muted"> · {t.talkgroup}</span> : null}
              </td>
              <td>{t.system ?? "—"}</td>
              <td>{t.group_name ?? "—"}</td>
              <td className="nowrap mono">{formatFrequency(t.frequency_hz)}</td>
              <td>{t.modulation ?? "—"}</td>
              <td className="num nowrap">{formatDuration(t.duration_s)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export const plural = (n: number | undefined, word: string, many?: string) =>
  `${n ?? 0} ${n === 1 ? word : (many ?? `${word}s`)}`;
