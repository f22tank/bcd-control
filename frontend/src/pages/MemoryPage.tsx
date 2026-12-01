import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errorText, SYSTEM_TYPES } from "../api";
import type { Backup, Counts, FrequencyList, ProgramRun, TrunkSystem, TrunkSystemDetail } from "../api";
import { Card, plural } from "../components/common";
import { formatAgo, formatFrequency, formatTime } from "../format";
import { useLive } from "../live";

const UNCATEGORISED = "Other";

const describeCounts = (c: Counts) =>
  c.channels !== undefined
    ? [plural(c.groups, "group"), plural(c.channels, "channel")].join(" · ")
    : [
        plural(c.sites, "site"),
        plural(c.frequencies, "frequency", "frequencies"),
        plural(c.groups, "group"),
        plural(c.talkgroups, "talkgroup"),
      ].join(" · ");

export default function MemoryPage({ goLibrary }: { goLibrary: () => void }) {
  const { state } = useLive();
  const online = state?.online === true;
  return (
    <div className="page">
      <Programming online={online} goLibrary={goLibrary} />
      <Backups online={online} />
    </div>
  );
}

// ---- memory reads ----------------------------------------------------------------------------

interface MemItem {
  index: number;
  name: string;
  lockout?: boolean;
  priority?: boolean;
  tgid?: string;
  hz?: number | null;
  modulation?: string;
}

interface MemGroup {
  index: number;
  name: string;
  lockout: boolean;
  channels: MemItem[];
  talkgroups: MemItem[];
}

interface MemSystem {
  index: number;
  name: string;
  type_name: string;
  lockout: boolean;
  quick_key: string;
  protected: boolean;
  sites: { index: number; name: string; lockout: boolean; frequencies: { index: number; hz: number | null }[] }[];
  groups: MemGroup[];
}

interface BackupDetail extends Backup {
  memory: { systems?: MemSystem[] };
}

function Backups({ online }: { online: boolean }) {
  const { changes } = useLive();
  const [backups, setBackups] = useState<Backup[]>([]);
  const [open, setOpen] = useState<BackupDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api
      .get<Backup[]>("/api/backups")
      .then(setBackups)
      .catch(() => undefined);
  }, []);
  useEffect(load, [load, changes.backups]);
  const reading = backups.some((b) => b.status === "reading");

  const start = async () => {
    setError(null);
    if (
      !confirm(
        'Read the scanner\'s memory?\n\nThe scanner stops scanning and shows "Remote Mode" while it is read — from a few seconds to a few minutes for a full scanner. Nothing on the scanner is changed.',
      )
    )
      return;
    try {
      await api.post("/api/backups");
      load();
    } catch (e) {
      setError(errorText(e));
    }
  };

  const view = async (id: number) => {
    if (open?.id === id) return setOpen(null);
    try {
      setOpen(await api.get<BackupDetail>(`/api/backups/${id}`));
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <Card
      title="Memory backups"
      actions={
        <button className="small" disabled={!online || reading} onClick={() => void start()}>
          {reading ? "Reading…" : "Read memory"}
        </button>
      }
    >
      <p className="muted small">
        Reads the systems, sites, groups, channels and talkgroups programmed into the scanner and keeps a copy here. Read-only: nothing on the
        scanner is changed.
      </p>
      {error && <div className="error">{error}</div>}
      {backups.length === 0 ? (
        <p className="muted">No reads yet.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Read</th>
                <th>Contents</th>
                <th>Firmware</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {backups.map((b) => (
                <tr key={b.id}>
                  <td className="nowrap small">
                    {formatTime(b.created_at)}
                    <div className="muted">{formatAgo(b.created_at)}</div>
                  </td>
                  <td className="small">
                    {b.status === "reading" && <span className="badge">reading…</span>}
                    {b.status === "failed" && <span className="error-text">Failed: {b.error}</span>}
                    {b.status === "done" &&
                      [
                        plural(b.counts.systems, "system"),
                        plural(b.counts.sites, "site"),
                        plural(b.counts.groups, "group"),
                        plural(b.counts.channels, "channel"),
                        plural(b.counts.talkgroups, "talkgroup"),
                      ].join(" · ")}
                    {b.seconds != null && b.status === "done" && <span className="muted"> ({Math.round(b.seconds)} s)</span>}
                  </td>
                  <td className="small">{b.firmware}</td>
                  <td className="nowrap">
                    {b.status === "done" && (
                      <>
                        <button className="ghost small" onClick={() => void view(b.id)}>
                          {open?.id === b.id ? "Hide" : "View"}
                        </button>
                        <a className="button ghost small" href={`/api/backups/${b.id}/download`}>
                          Download
                        </a>
                      </>
                    )}
                    {b.status !== "reading" && (
                      <button
                        className="ghost small danger"
                        onClick={() => confirm("Delete this copy? (The scanner is not affected.)") && void api.del(`/api/backups/${b.id}`).then(load)}
                      >
                        Delete
                      </button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open && <MemoryTree backup={open} />}
    </Card>
  );
}

function MemoryTree({ backup }: { backup: BackupDetail }) {
  const systems = backup.memory.systems ?? [];
  if (!systems.length) return <p className="muted">The scanner has no systems programmed.</p>;
  return (
    <div className="memory-tree">
      {systems.map((s) => (
        <details key={s.index}>
          <summary>
            <strong>{s.name}</strong> <span className="muted small">{s.type_name}</span>
            {s.quick_key && s.quick_key !== "." && <span className="muted small"> · QK {s.quick_key}</span>}
            {s.lockout && <span className="badge bad">L/O</span>}
            {s.protected && <span className="badge">protected</span>}
            <span className="muted small">
              {" "}
              · {s.sites.length ? `${plural(s.sites.length, "site")} · ` : ""}
              {plural(s.groups.length, "group")}
            </span>
          </summary>
          {s.sites.map((site) => (
            <div key={site.index} className="small memory-site">
              Site <strong>{site.name}</strong>
              {site.lockout && <span className="badge bad">L/O</span>}:{" "}
              <span className="mono">{site.frequencies.map((f) => formatFrequency(f.hz).replace(" MHz", "")).join(", ") || "no frequencies"}</span>
            </div>
          ))}
          {s.groups.map((g) => (
            <details key={g.index} className="memory-group">
              <summary>
                {g.name || <span className="muted">(no name)</span>}
                {g.lockout && <span className="badge bad">L/O</span>}
                <span className="muted small"> · {g.talkgroups.length ? plural(g.talkgroups.length, "talkgroup") : plural(g.channels.length, "channel")}</span>
              </summary>
              <table className="small">
                <tbody>
                  {[...g.talkgroups, ...g.channels].map((c) => (
                    <tr key={c.index} className={c.lockout ? "muted" : ""}>
                      <td className="mono">{c.tgid ?? formatFrequency(c.hz ?? null)}</td>
                      <td>{c.name}</td>
                      <td>{c.modulation ?? ""}</td>
                      <td>
                        {c.lockout && <span className="badge bad">L/O</span>}
                        {c.priority && <span className="badge">P</span>}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </details>
          ))}
        </details>
      ))}
    </div>
  );
}

// ---- programming -----------------------------------------------------------------------------

interface Preview {
  counts: Counts;
  notes: string[];
  plan: { name: string; type: string };
}

function Programming({ online, goLibrary }: { online: boolean; goLibrary: () => void }) {
  const { changes } = useLive();
  const [runs, setRuns] = useState<ProgramRun[]>([]);
  const [editing, setEditing] = useState(false);
  const [log, setLog] = useState<{ id: number; raw: string } | null>(null);
  const load = useCallback(() => {
    api
      .get<ProgramRun[]>("/api/programs")
      .then(setRuns)
      .catch(() => undefined);
  }, []);
  useEffect(load, [load, changes.programs]);
  const running = runs.some((r) => r.status === "backing_up" || r.status === "writing");

  const showLog = async (id: number) => {
    if (log?.id === id) return setLog(null);
    const detail = await api.get<{ raw: string }>(`/api/programs/${id}`);
    setLog({ id, raw: detail.raw || "(no commands were sent)" });
  };

  return (
    <Card
      title="Program the scanner"
      actions={
        !editing && (
          <button className="small primary" disabled={!online || running} onClick={() => setEditing(true)}>
            Add a system…
          </button>
        )
      }
    >
      <p className="muted small">
        Adds a frequency list or a trunked system from your library to the scanner as a new system. Add-only: nothing already on the scanner is
        changed. The scanner's memory is read into a backup first, and the new system is read back and checked after writing; if anything
        doesn't match, it is deleted again.
      </p>
      {editing && (
        <ProgramForm
          online={online}
          goLibrary={goLibrary}
          onDone={() => {
            setEditing(false);
            load();
          }}
        />
      )}
      {runs.length > 0 && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Started</th>
                <th>System</th>
                <th>Result</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {runs.map((r) => (
                <tr key={r.id}>
                  <td className="nowrap small">
                    {formatTime(r.created_at)}
                    <div className="muted">{formatAgo(r.created_at)}</div>
                  </td>
                  <td>{r.name}</td>
                  <td className="small">
                    {r.status === "backing_up" && <span className="badge">backing up the scanner's memory…</span>}
                    {r.status === "writing" && <span className="badge">writing…</span>}
                    {r.status === "done" && (
                      <>
                        <span className="badge ok">added</span> {describeCounts(r.counts)}
                        {r.seconds != null && <span className="muted"> ({Math.round(r.seconds)} s)</span>}
                      </>
                    )}
                    {r.status === "failed" && <span className="error-text">Failed: {r.error}</span>}
                  </td>
                  <td className="nowrap">
                    {(r.status === "done" || r.status === "failed") && (
                      <button className="ghost small" onClick={() => void showLog(r.id)}>
                        {log?.id === r.id ? "Hide log" : "Log"}
                      </button>
                    )}
                    {r.backup_id != null && (
                      <a className="button ghost small" href={`/api/backups/${r.backup_id}/download`}>
                        Backup
                      </a>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {log && <pre className="raw small">{log.raw}</pre>}
    </Card>
  );
}

function ProgramForm({ online, goLibrary, onDone }: { online: boolean; goLibrary: () => void; onDone: () => void }) {
  const [systems, setSystems] = useState<TrunkSystem[] | null>(null);
  const [lists, setLists] = useState<FrequencyList[] | null>(null);
  // "s:<id>" for a trunked system, "l:<id>" for a frequency list.
  const [source, setSource] = useState("");
  const systemId = source.startsWith("s:") ? Number(source.slice(2)) : null;
  const listId = source.startsWith("l:") ? Number(source.slice(2)) : null;
  const [detail, setDetail] = useState<TrunkSystemDetail | null>(null);
  const [sites, setSites] = useState<Set<number>>(new Set());
  const [categories, setCategories] = useState<Set<string>>(new Set());
  const [name, setName] = useState("");
  const [quickKey, setQuickKey] = useState("");
  const [lockout, setLockout] = useState(false);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  useEffect(() => {
    api
      .get<TrunkSystem[]>("/api/systems")
      .then(setSystems)
      .catch((e) => setError(errorText(e)));
    api
      .get<FrequencyList[]>("/api/frequency-lists")
      .then(setLists)
      .catch((e) => setError(errorText(e)));
  }, []);
  useEffect(() => {
    const l = lists?.find((x) => x.id === listId);
    if (l) setName(l.name.slice(0, 16));
  }, [listId, lists]);
  useEffect(() => {
    setDetail(null);
    setPreview(null);
    if (systemId == null) return;
    api
      .get<TrunkSystemDetail>(`/api/systems/${systemId}`)
      .then((d) => {
        setDetail(d);
        setSites(new Set(d.site_list.length === 1 && d.site_list[0].id != null ? [d.site_list[0].id] : []));
        setCategories(new Set(d.talkgroup_list.map((t) => t.category || UNCATEGORISED)));
        setName(d.name.slice(0, 16));
      })
      .catch((e) => setError(errorText(e)));
  }, [systemId]);

  const byCategory = useMemo(() => {
    const m = new Map<string, number>();
    for (const t of detail?.talkgroup_list ?? []) m.set(t.category || UNCATEGORISED, (m.get(t.category || UNCATEGORISED) ?? 0) + 1);
    return [...m.entries()];
  }, [detail]);

  const qk = quickKey.trim() === "" ? null : Number(quickKey);
  const qkValid = qk === null || (Number.isInteger(qk) && qk >= 0 && qk <= 99);
  const body = () =>
    listId != null
      ? { list_id: listId, name, lockout, quick_key: qk }
      : { system_id: systemId, site_ids: [...sites], categories: [...categories], name, lockout, quick_key: qk };
  // Any change invalidates the preview, so what is written is always what was shown.
  const change =
    <T,>(set: (v: T) => void) =>
    (v: T) => {
      set(v);
      setPreview(null);
    };
  const toggle = <T,>(s: Set<T>, v: T) => {
    const n = new Set(s);
    if (n.has(v)) n.delete(v);
    else n.add(v);
    return n;
  };

  const doPreview = async () => {
    setError(null);
    try {
      setPreview(await api.post<Preview>("/api/programs/preview", body()));
    } catch (e) {
      setError(errorText(e));
    }
  };
  const write = async () => {
    if (!preview) return;
    if (
      !confirm(
        `Add "${preview.plan.name}" to the scanner?\n\n${describeCounts(preview.counts)}\n\nThe scanner's memory is read into a backup first. While it is read and written the scanner shows "Remote Mode" and doesn't scan, which can take a few minutes. Nothing already on the scanner is changed.`,
      )
    )
      return;
    setSending(true);
    setError(null);
    try {
      await api.post("/api/programs", body());
      onDone();
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSending(false);
    }
  };

  const empty = systems?.length === 0 && lists?.length === 0;
  return (
    <div className="stack program-form">
      {empty ? (
        <p className="muted small">
          Your library is empty. Make a frequency list or a trunked system in the{" "}
          <a
            href="#library"
            onClick={(e) => {
              e.preventDefault();
              goLibrary();
            }}
          >
            Library
          </a>{" "}
          first, then come back here.
        </p>
      ) : (
        <label>
          What to add
          <select
            value={source}
            onChange={(e) => {
              setSource(e.target.value);
              setPreview(null);
            }}
          >
            <option value="">Choose…</option>
            {(lists ?? []).length > 0 && (
              <optgroup label="Frequency lists (conventional)">
                {(lists ?? []).map((l) => (
                  <option key={l.id} value={`l:${l.id}`} disabled={l.channels === 0}>
                    {l.name} ({plural(l.channels, "channel")})
                  </option>
                ))}
              </optgroup>
            )}
            {(systems ?? []).length > 0 && (
              <optgroup label="Trunked systems">
                {(systems ?? []).map((s) => (
                  <option key={s.id} value={`s:${s.id}`} disabled={s.sites === 0}>
                    {s.name} ({SYSTEM_TYPES[s.system_type]}, {plural(s.sites, "site")}, {plural(s.talkgroups, "talkgroup")})
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </label>
      )}
      {(detail || listId != null) && (
        <div className="grid2">
          <label>
            Name on the scanner (up to 16 characters)
            <input value={name} maxLength={16} onChange={(e) => change(setName)(e.target.value)} />
          </label>
          <label>
            Quick key (0–99, optional)
            <input value={quickKey} inputMode="numeric" maxLength={2} onChange={(e) => change(setQuickKey)(e.target.value)} />
          </label>
          <label className="check">
            <input type="checkbox" checked={lockout} onChange={(e) => change(setLockout)(e.target.checked)} />
            Add it locked out (not scanned until you unlock it on the scanner)
          </label>
        </div>
      )}
      {!qkValid && <div className="error">The quick key must be a number from 0 to 99.</div>}
      {detail && (
        <>
          <fieldset className="subsection">
            <legend>
              Sites ({sites.size} of {detail.site_list.length}){" "}
              <button className="ghost small" onClick={() => change(setSites)(new Set(detail.site_list.map((s) => s.id!)))}>
                All
              </button>
              <button className="ghost small" onClick={() => change(setSites)(new Set())}>
                None
              </button>
            </legend>
            {detail.site_list.length === 0 && <p className="muted small">This system has no sites yet; add them in the Library.</p>}
            <div className="check-list">
              {detail.site_list.map((s) => (
                <label key={s.id} className="check">
                  <input type="checkbox" checked={sites.has(s.id!)} onChange={() => change(setSites)(toggle(sites, s.id!))} />
                  {s.name}
                  <span className="muted small">
                    {" "}
                    {s.county && `${s.county} · `}
                    {plural(s.frequencies.length, "frequency", "frequencies")}
                  </span>
                </label>
              ))}
            </div>
          </fieldset>
          <fieldset className="subsection">
            <legend>
              Talkgroup categories, one group each ({categories.size} of {byCategory.length}){" "}
              <button className="ghost small" onClick={() => change(setCategories)(new Set(byCategory.map(([c]) => c)))}>
                All
              </button>
              <button className="ghost small" onClick={() => change(setCategories)(new Set())}>
                None
              </button>
            </legend>
            <div className="check-list">
              {byCategory.map(([c, n]) => (
                <label key={c} className="check">
                  <input type="checkbox" checked={categories.has(c)} onChange={() => change(setCategories)(toggle(categories, c))} />
                  {c} <span className="muted small">{plural(n, "talkgroup")}</span>
                </label>
              ))}
            </div>
          </fieldset>
        </>
      )}
      {preview && (
        <div className="notice small">
          <strong>Will add:</strong> {preview.plan.name} ({SYSTEM_TYPES[preview.plan.type] ?? preview.plan.type}) · {describeCounts(preview.counts)}
          {preview.notes.map((n) => (
            <div key={n} className="muted">
              {n}
            </div>
          ))}
        </div>
      )}
      {error && <div className="error">{error}</div>}
      <div className="row gap-s">
        {(detail || listId != null) && (
          <button onClick={() => void doPreview()} disabled={!qkValid || (listId == null && sites.size === 0)}>
            Preview
          </button>
        )}
        {preview && (
          <button className="primary" disabled={!online || sending} onClick={() => void write()}>
            Write to scanner
          </button>
        )}
        <button className="ghost" onClick={onDone}>
          Cancel
        </button>
      </div>
    </div>
  );
}
