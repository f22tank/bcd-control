import { useCallback, useEffect, useMemo, useState } from "react";
import { api, errorText, SYSTEM_TYPES } from "../api";
import type { FrequencyChannel, FrequencyList, FrequencyListDetail, Site, Talkgroup, TrunkSystem, TrunkSystemDetail } from "../api";
import { Card, plural } from "../components/common";
import { formatAgo } from "../format";

const MODULATIONS = ["AUTO", "AM", "FM", "NFM"];
const mhz = (hz: number) => (hz / 1e6).toFixed(4).replace(/0+$/, "").replace(/\.$/, "");

export default function LibraryPage() {
  return (
    <div className="page">
      <p className="muted small intro">
        Your library holds what you can add to the scanner from the Memory tab: frequency lists become conventional systems, trunked systems
        become P25 or Motorola systems. Nothing here changes the scanner by itself.
      </p>
      <FrequencyLists />
      <TrunkSystems />
    </div>
  );
}

// ---- frequency lists ---------------------------------------------------------------------------

function FrequencyLists() {
  const [lists, setLists] = useState<FrequencyList[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [newName, setNewName] = useState("");
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api
      .get<FrequencyList[]>("/api/frequency-lists")
      .then(setLists)
      .catch(() => undefined);
  }, []);
  useEffect(load, [load]);

  const create = async () => {
    setError(null);
    try {
      const l = await api.post<FrequencyListDetail>("/api/frequency-lists", { name: newName.trim() });
      setNewName("");
      load();
      setOpen(l.id);
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <Card title="Frequency lists">
      <p className="muted small">
        Conventional channels, such as ham repeaters, aviation or businesses. Channels with the same group become one channel group on the
        scanner.
      </p>
      {lists.length === 0 ? (
        <p className="muted">No frequency lists yet.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>List</th>
                <th className="num">Channels</th>
                <th>Updated</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {lists.map((l) => (
                <tr key={l.id}>
                  <td>{l.name}</td>
                  <td className="num">{l.channels}</td>
                  <td className="small nowrap">{formatAgo(l.updated_at)}</td>
                  <td>
                    <button className="ghost small" onClick={() => setOpen(open === l.id ? null : l.id)}>
                      {open === l.id ? "Close" : "Edit"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open != null && (
        <ListEditor
          key={open}
          id={open}
          onChanged={load}
          onClosed={() => {
            setOpen(null);
            load();
          }}
        />
      )}
      <div className="stack">
        <div className="row gap-s">
          <input placeholder="New list name, e.g. HAM 2M" value={newName} maxLength={100} onChange={(e) => setNewName(e.target.value)} />
          <button disabled={!newName.trim()} onClick={() => void create()}>
            New list
          </button>
        </div>
        <ListImport lists={lists} onDone={(id) => (load(), setOpen(id))} />
      </div>
      {error && <div className="error">{error}</div>}
    </Card>
  );
}

type Row = Omit<FrequencyChannel, "id"> & { mhz: string };

function ListEditor({ id, onChanged, onClosed }: { id: number; onChanged: () => void; onClosed: () => void }) {
  const [name, setName] = useState("");
  const [rows, setRows] = useState<Row[]>([]);
  const [dirty, setDirty] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState(false);

  const apply = (d: FrequencyListDetail) => {
    setName(d.name);
    setRows(d.channel_list.map((c) => ({ ...c, mhz: mhz(c.hz) })));
    setDirty(false);
  };
  useEffect(() => {
    api
      .get<FrequencyListDetail>(`/api/frequency-lists/${id}`)
      .then(apply)
      .catch((e) => setError(errorText(e)));
  }, [id]);

  const update = (i: number, patch: Partial<Row>) => {
    setRows((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
    setDirty(true);
    setSaved(false);
  };
  const add = () => {
    const last = rows[rows.length - 1];
    setRows([
      ...rows,
      { group_name: last?.group_name ?? "", name: "", hz: 0, mhz: "", modulation: last?.modulation ?? "FM", lockout: false, priority: false, notes: "" },
    ]);
    setDirty(true);
  };

  const save = async () => {
    setError(null);
    const bad = rows.findIndex((r) => !(Number(r.mhz) >= 25 && Number(r.mhz) <= 1300));
    if (bad >= 0) return setError(`Row ${bad + 1}: the frequency must be between 25 and 1300 MHz.`);
    try {
      const d = await api.put<FrequencyListDetail>(`/api/frequency-lists/${id}`, {
        name,
        channel_list: rows.map(({ mhz: m, ...r }) => ({ ...r, hz: Math.round(Number(m) * 1e6) })),
      });
      apply(d);
      setSaved(true);
      onChanged();
    } catch (e) {
      setError(errorText(e));
    }
  };
  const del = async () => {
    if (!confirm(`Delete the list "${name}"? (Anything already programmed into the scanner stays there.)`)) return;
    await api.del(`/api/frequency-lists/${id}`);
    onClosed();
  };

  return (
    <div className="stack program-form">
      <label>
        List name
        <input
          value={name}
          maxLength={100}
          onChange={(e) => {
            setName(e.target.value);
            setDirty(true);
          }}
        />
      </label>
      <div className="table-wrap">
        <table className="small">
          <thead>
            <tr>
              <th>Group</th>
              <th>Name</th>
              <th>MHz</th>
              <th>Mode</th>
              <th>Priority</th>
              <th>L/O</th>
              <th>Notes</th>
              <th />
            </tr>
          </thead>
          <tbody>
            {rows.map((r, i) => (
              <tr key={i}>
                <td>
                  <input value={r.group_name} maxLength={64} size={12} aria-label="Group" onChange={(e) => update(i, { group_name: e.target.value })} />
                </td>
                <td>
                  <input value={r.name} maxLength={64} size={14} aria-label="Name" onChange={(e) => update(i, { name: e.target.value })} />
                </td>
                <td>
                  <input className="mono" value={r.mhz} size={10} inputMode="decimal" aria-label="MHz" onChange={(e) => update(i, { mhz: e.target.value })} />
                </td>
                <td>
                  <select value={r.modulation} aria-label="Mode" onChange={(e) => update(i, { modulation: e.target.value })}>
                    {MODULATIONS.map((m) => (
                      <option key={m}>{m}</option>
                    ))}
                  </select>
                </td>
                <td>
                  <input type="checkbox" checked={r.priority} aria-label="Priority" onChange={(e) => update(i, { priority: e.target.checked })} />
                </td>
                <td>
                  <input type="checkbox" checked={r.lockout} aria-label="Locked out" onChange={(e) => update(i, { lockout: e.target.checked })} />
                </td>
                <td>
                  <input value={r.notes} maxLength={255} size={16} aria-label="Notes" onChange={(e) => update(i, { notes: e.target.value })} />
                </td>
                <td>
                  <button
                    className="ghost small danger"
                    onClick={() => {
                      setRows(rows.filter((_, j) => j !== i));
                      setDirty(true);
                    }}
                    aria-label="Remove channel"
                  >
                    ✕
                  </button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      {rows.length === 0 && <p className="muted small">No channels yet.</p>}
      <p className="muted small">
        CTCSS/DCS tones aren't included: the BCD996XT doesn't keep tones set over its serial port. Without a tone a channel hears everything on
        its frequency; set a tone on the scanner if you need one.
      </p>
      {error && <div className="error">{error}</div>}
      <div className="row gap-s">
        <button onClick={add}>Add channel</button>
        <button className="primary" disabled={!dirty} onClick={() => void save()}>
          Save
        </button>
        {saved && !dirty && <span className="muted small">Saved.</span>}
        <button className="ghost danger" onClick={() => void del()}>
          Delete list
        </button>
      </div>
    </div>
  );
}

function ListImport({ lists, onDone }: { lists: FrequencyList[]; onDone: (id: number) => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [target, setTarget] = useState<string>("new");
  const [name, setName] = useState("");
  const [replace, setReplace] = useState(false);
  const [result, setResult] = useState<{ added: number; warnings: string[] } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!file) return;
    setError(null);
    setResult(null);
    try {
      const r = await api.post<{ list_id: number; added: number; warnings: string[] }>("/api/frequency-lists/import", {
        list_id: target === "new" ? null : Number(target),
        name: target === "new" ? name.trim() || file.name.replace(/\.csv$/i, "") : null,
        content: await file.text(),
        replace,
      });
      setResult(r);
      onDone(r.list_id);
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <fieldset className="subsection">
      <legend>Import channels from CSV</legend>
      <p className="muted small">
        A RadioReference conventional export, a CHIRP export or a spreadsheet: a header row with a Frequency column (MHz), and optionally Name or
        Alpha Tag, Mode (AM, FM, FMN/NFM), Group or Tag, and Description.
      </p>
      <div className="grid2">
        <label>
          CSV file
          <input type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
        <label>
          Into
          <select value={target} onChange={(e) => setTarget(e.target.value)}>
            <option value="new">A new list</option>
            {lists.map((l) => (
              <option key={l.id} value={l.id}>
                {l.name}
              </option>
            ))}
          </select>
        </label>
        {target === "new" ? (
          <label>
            New list name
            <input value={name} maxLength={100} placeholder={file?.name.replace(/\.csv$/i, "") ?? ""} onChange={(e) => setName(e.target.value)} />
          </label>
        ) : (
          <label className="check">
            <input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} />
            Replace the list's channels (otherwise they are added)
          </label>
        )}
      </div>
      {result && (
        <div className="notice small">
          Added {plural(result.added, "channel")}.
          {result.warnings.map((w) => (
            <div key={w} className="muted">
              {w}
            </div>
          ))}
        </div>
      )}
      {error && <div className="error">{error}</div>}
      <div>
        <button disabled={!file} onClick={() => void run()}>
          Import
        </button>
      </div>
    </fieldset>
  );
}

// ---- trunked systems ---------------------------------------------------------------------------

function TrunkSystems() {
  const [systems, setSystems] = useState<TrunkSystem[]>([]);
  const [open, setOpen] = useState<number | null>(null);
  const [newName, setNewName] = useState("");
  const [newType, setNewType] = useState("P25S");
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api
      .get<TrunkSystem[]>("/api/systems")
      .then(setSystems)
      .catch(() => undefined);
  }, []);
  useEffect(load, [load]);

  const create = async () => {
    setError(null);
    try {
      const s = await api.post<TrunkSystemDetail>("/api/systems", { name: newName.trim(), system_type: newType });
      setNewName("");
      load();
      setOpen(s.id);
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <Card title="Trunked systems">
      <p className="muted small">
        P25 Phase I and Motorola (800 MHz standard band plan) systems: their sites with frequencies, and their talkgroups. Import RadioReference's
        site and talkgroup CSV exports, or enter them by hand.
      </p>
      {systems.length === 0 ? (
        <p className="muted">No trunked systems yet.</p>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>System</th>
                <th>Type</th>
                <th className="num">Sites</th>
                <th className="num">Talkgroups</th>
                <th>Updated</th>
                <th />
              </tr>
            </thead>
            <tbody>
              {systems.map((s) => (
                <tr key={s.id}>
                  <td>{s.name}</td>
                  <td>{SYSTEM_TYPES[s.system_type]}</td>
                  <td className="num">{s.sites}</td>
                  <td className="num">{s.talkgroups}</td>
                  <td className="small nowrap">{formatAgo(s.updated_at)}</td>
                  <td>
                    <button className="ghost small" onClick={() => setOpen(open === s.id ? null : s.id)}>
                      {open === s.id ? "Close" : "Edit"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {open != null && (
        <SystemEditor
          key={open}
          id={open}
          onChanged={load}
          onClosed={() => {
            setOpen(null);
            load();
          }}
        />
      )}
      <div className="row gap-s wrap">
        <input placeholder="New system name, e.g. County P25" value={newName} maxLength={100} onChange={(e) => setNewName(e.target.value)} />
        <select value={newType} onChange={(e) => setNewType(e.target.value)} aria-label="System type">
          <option value="P25S">P25</option>
          <option value="MOT">Motorola</option>
        </select>
        <button disabled={!newName.trim()} onClick={() => void create()}>
          New system
        </button>
      </div>
      {error && <div className="error">{error}</div>}
    </Card>
  );
}

type SiteRow = Omit<Site, "frequencies"> & { freqs: string; latText: string; lonText: string; rangeText: string };

const toSiteRow = (s: Site): SiteRow => ({
  ...s,
  freqs: s.frequencies.map(mhz).join(", "),
  latText: s.lat == null ? "" : String(s.lat),
  lonText: s.lon == null ? "" : String(s.lon),
  rangeText: s.range_mi == null ? "" : String(s.range_mi),
});

const optNumber = (text: string): number | null => (text.trim() === "" ? null : Number(text));

function SystemEditor({ id, onChanged, onClosed }: { id: number; onChanged: () => void; onClosed: () => void }) {
  const [detail, setDetail] = useState<TrunkSystemDetail | null>(null);
  const [name, setName] = useState("");
  const [stype, setStype] = useState("P25S");
  const [sites, setSites] = useState<SiteRow[]>([]);
  const [tgs, setTgs] = useState<Talkgroup[]>([]);
  const [filter, setFilter] = useState("");
  const [dirty, setDirty] = useState(false);
  const [saved, setSaved] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const apply = (d: TrunkSystemDetail) => {
    setDetail(d);
    setName(d.name);
    setStype(d.system_type);
    setSites(d.site_list.map(toSiteRow));
    setTgs(d.talkgroup_list);
    setDirty(false);
  };
  const reload = useCallback(() => {
    api
      .get<TrunkSystemDetail>(`/api/systems/${id}`)
      .then(apply)
      .catch((e) => setError(errorText(e)));
  }, [id]);
  useEffect(reload, [reload]);

  const touch = () => {
    setDirty(true);
    setSaved(false);
  };
  const updateSite = (i: number, patch: Partial<SiteRow>) => {
    setSites((rs) => rs.map((r, j) => (j === i ? { ...r, ...patch } : r)));
    touch();
  };
  const updateTg = (tgid: number, patch: Partial<Talkgroup>) => {
    setTgs((rs) => rs.map((t) => (t.tgid === tgid ? { ...t, ...patch } : t)));
    touch();
  };

  const save = async () => {
    setError(null);
    const siteList = [];
    for (const [i, s] of sites.entries()) {
      const parts = s.freqs.split(/[\s,;]+/).filter(Boolean);
      const hz = parts.map((p) => Math.round(Number(p.replace(/[ca]$/i, "")) * 1e6));
      if (hz.some((h) => !(h >= 25e6 && h <= 1300e6))) return setError(`Site ${i + 1}: frequencies must be MHz between 25 and 1300, separated by commas.`);
      if (!s.name.trim()) return setError(`Site ${i + 1} needs a name.`);
      siteList.push({
        name: s.name.trim(),
        county: s.county,
        lat: optNumber(s.latText),
        lon: optNumber(s.lonText),
        range_mi: optNumber(s.rangeText),
        frequencies: hz,
      });
    }
    try {
      const d = await api.put<TrunkSystemDetail>(`/api/systems/${id}`, {
        name,
        system_type: stype,
        notes: detail?.notes ?? "",
        site_list: siteList,
        talkgroup_list: tgs,
      });
      apply(d);
      setSaved(true);
      onChanged();
    } catch (e) {
      setError(errorText(e));
    }
  };
  const del = async () => {
    if (!confirm(`Delete "${name}" from the library? (Anything already programmed into the scanner stays there.)`)) return;
    await api.del(`/api/systems/${id}`);
    onClosed();
  };

  const shown = useMemo(() => {
    const f = filter.trim().toLowerCase();
    const rows = f ? tgs.filter((t) => `${t.tgid} ${t.alpha_tag} ${t.description} ${t.category} ${t.tag}`.toLowerCase().includes(f)) : tgs;
    return rows.slice(0, 300);
  }, [tgs, filter]);
  const matching = filter.trim() ? shown.length : tgs.length;

  if (!detail) return error ? <div className="error">{error}</div> : <p className="muted">Loading…</p>;
  return (
    <div className="stack program-form">
      <div className="grid2">
        <label>
          System name
          <input
            value={name}
            maxLength={100}
            onChange={(e) => {
              setName(e.target.value);
              touch();
            }}
          />
        </label>
        <label>
          Type
          <select
            value={stype}
            onChange={(e) => {
              setStype(e.target.value);
              touch();
            }}
          >
            <option value="P25S">P25 (Phase I; Phase II talkgroups are left out)</option>
            <option value="MOT">Motorola (800 MHz standard band plan)</option>
          </select>
        </label>
      </div>

      <fieldset className="subsection">
        <legend>Sites ({sites.length})</legend>
        {sites.length > 0 && (
          <div className="table-wrap">
            <table className="small">
              <thead>
                <tr>
                  <th>Name</th>
                  <th>Frequencies (MHz)</th>
                  <th>Lat</th>
                  <th>Lon</th>
                  <th>Range (mi)</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {sites.map((s, i) => (
                  <tr key={i}>
                    <td>
                      <input value={s.name} size={14} maxLength={128} aria-label="Site name" onChange={(e) => updateSite(i, { name: e.target.value })} />
                    </td>
                    <td>
                      <input className="mono" value={s.freqs} size={36} aria-label="Frequencies" onChange={(e) => updateSite(i, { freqs: e.target.value })} />
                    </td>
                    <td>
                      <input value={s.latText} size={8} inputMode="decimal" aria-label="Latitude" onChange={(e) => updateSite(i, { latText: e.target.value })} />
                    </td>
                    <td>
                      <input value={s.lonText} size={9} inputMode="decimal" aria-label="Longitude" onChange={(e) => updateSite(i, { lonText: e.target.value })} />
                    </td>
                    <td>
                      <input value={s.rangeText} size={5} inputMode="decimal" aria-label="Range" onChange={(e) => updateSite(i, { rangeText: e.target.value })} />
                    </td>
                    <td>
                      <button
                        className="ghost small danger"
                        aria-label="Remove site"
                        onClick={() => {
                          setSites(sites.filter((_, j) => j !== i));
                          touch();
                        }}
                      >
                        ✕
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        <div>
          <button
            className="small"
            onClick={() => {
              setSites([...sites, { name: "", county: "", lat: null, lon: null, range_mi: null, freqs: "", latText: "", lonText: "", rangeText: "" }]);
              touch();
            }}
          >
            Add site
          </button>
        </div>
      </fieldset>

      <fieldset className="subsection">
        <legend>Talkgroups ({tgs.length})</legend>
        <p className="muted small">
          Mode is RadioReference's: D digital, A analog, T TDMA (left out: the scanner can't decode Phase II), E encrypted (left out), e partly
          encrypted (kept). Category decides the scanner group.
        </p>
        <div className="row gap-s wrap">
          <input placeholder="Filter talkgroups" value={filter} onChange={(e) => setFilter(e.target.value)} aria-label="Filter talkgroups" />
          <AddTalkgroup
            existing={tgs}
            onAdd={(t) => {
              setTgs([...tgs, t]);
              touch();
            }}
          />
        </div>
        {tgs.length > 0 && (
          <div className="table-wrap tall">
            <table className="small">
              <thead>
                <tr>
                  <th>TGID</th>
                  <th>Alpha tag</th>
                  <th>Mode</th>
                  <th>Category</th>
                  <th>Description</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {shown.map((t) => (
                  <tr key={t.tgid}>
                    <td className="mono">{t.tgid}</td>
                    <td>
                      <input value={t.alpha_tag} size={14} maxLength={64} aria-label="Alpha tag" onChange={(e) => updateTg(t.tgid, { alpha_tag: e.target.value })} />
                    </td>
                    <td>
                      <input value={t.mode} size={3} maxLength={8} aria-label="Mode" onChange={(e) => updateTg(t.tgid, { mode: e.target.value })} />
                    </td>
                    <td>
                      <input value={t.category} size={14} maxLength={128} aria-label="Category" onChange={(e) => updateTg(t.tgid, { category: e.target.value })} />
                    </td>
                    <td className="muted">{t.description}</td>
                    <td>
                      <button
                        className="ghost small danger"
                        aria-label={`Remove talkgroup ${t.tgid}`}
                        onClick={() => {
                          setTgs(tgs.filter((x) => x.tgid !== t.tgid));
                          touch();
                        }}
                      >
                        ✕
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {matching > shown.length && <p className="muted small">Showing the first {shown.length}; filter to find others.</p>}
      </fieldset>

      {error && <div className="error">{error}</div>}
      <div className="row gap-s">
        <button className="primary" disabled={!dirty} onClick={() => void save()}>
          Save
        </button>
        {saved && !dirty && <span className="muted small">Saved.</span>}
        <button className="ghost danger" onClick={() => void del()}>
          Delete system
        </button>
      </div>

      <SystemImport
        id={id}
        dirty={dirty}
        onDone={() => {
          reload();
          onChanged();
        }}
      />
    </div>
  );
}

function AddTalkgroup({ existing, onAdd }: { existing: Talkgroup[]; onAdd: (t: Talkgroup) => void }) {
  const [tgid, setTgid] = useState("");
  const [tag, setTag] = useState("");
  const [category, setCategory] = useState("");
  const n = Number(tgid);
  const valid = Number.isInteger(n) && n > 0 && n <= 16_777_215 && !existing.some((t) => t.tgid === n);
  return (
    <>
      <input placeholder="TGID" value={tgid} size={7} inputMode="numeric" onChange={(e) => setTgid(e.target.value)} aria-label="New talkgroup ID" />
      <input placeholder="Alpha tag" value={tag} size={12} maxLength={64} onChange={(e) => setTag(e.target.value)} aria-label="New alpha tag" />
      <input placeholder="Category" value={category} size={12} maxLength={128} onChange={(e) => setCategory(e.target.value)} aria-label="New category" />
      <button
        className="small"
        disabled={!valid}
        onClick={() => {
          onAdd({ tgid: n, alpha_tag: tag, mode: "D", description: "", tag: "", category });
          setTgid("");
          setTag("");
        }}
      >
        Add talkgroup
      </button>
    </>
  );
}

function SystemImport({ id, dirty, onDone }: { id: number; dirty: boolean; onDone: () => void }) {
  const [file, setFile] = useState<File | null>(null);
  const [replace, setReplace] = useState(false);
  const [result, setResult] = useState<{ kind: string; added: number; warnings: string[] } | null>(null);
  const [error, setError] = useState<string | null>(null);

  const run = async () => {
    if (!file) return;
    if (dirty && !confirm("Importing reloads the system and drops your unsaved changes. Import anyway?")) return;
    setError(null);
    setResult(null);
    try {
      setResult(await api.post(`/api/systems/${id}/import`, { content: await file.text(), replace }));
      onDone();
    } catch (e) {
      setError(errorText(e));
    }
  };

  return (
    <fieldset className="subsection">
      <legend>Import a RadioReference CSV</legend>
      <p className="muted small">
        A trunked system's sites export (<span className="mono">trs_sites_*.csv</span>) or talkgroups export (
        <span className="mono">trs_tg_*.csv</span>), recognised from its header. Other CSVs work too with the same column names.
      </p>
      <div className="grid2">
        <label>
          CSV file
          <input type="file" accept=".csv,text/csv" onChange={(e) => setFile(e.target.files?.[0] ?? null)} />
        </label>
        <label className="check">
          <input type="checkbox" checked={replace} onChange={(e) => setReplace(e.target.checked)} />
          Replace the system's sites or talkgroups (otherwise they are added)
        </label>
      </div>
      {result && (
        <div className="notice small">
          Added {plural(result.added, result.kind === "sites" ? "site" : "talkgroup")}.
          {result.warnings.map((w) => (
            <div key={w} className="muted">
              {w}
            </div>
          ))}
        </div>
      )}
      {error && <div className="error">{error}</div>}
      <div>
        <button disabled={!file} onClick={() => void run()}>
          Import
        </button>
      </div>
    </fieldset>
  );
}
