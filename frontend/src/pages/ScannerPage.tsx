import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { api, errorText } from "../api";
import type { Preset } from "../api";
import { Card, ReceptionLine, SignalBars, Status, TransmissionTable } from "../components/common";
import { formatFrequency, parseFrequency } from "../format";
import { useLive } from "../live";

const KEYPAD = ["1", "2", "3", "4", "5", "6", "7", "8", "9", ".", "0", "E"];

export default function ScannerPage() {
  const { scanner, state, feed, listening, listen, keepDays } = useLive();
  const online = state?.online === true;
  const [error, setError] = useState<string | null>(null);
  const [sending, setSending] = useState(false);

  const send = useCallback(async (action: string, value?: string | number) => {
    setSending(true);
    setError(null);
    try {
      await api.post("/api/command", { action, value });
    } catch (e) {
      setError(errorText(e));
    } finally {
      setSending(false);
    }
  }, []);

  const display = state?.display ?? [];
  const keys = scanner?.keys ?? {};
  const busy = Boolean(state?.busy);

  return (
    <div className="scanner-layout">
      <Card
        title={
          <span className="row gap-s">
            {scanner?.name ?? "Scanner"}
            <Status ok={online}>{online ? "Online" : state ? "Offline" : "Connecting"}</Status>
          </span>
        }
        actions={
          scanner?.audio && online ? (
            <button className="primary" onClick={() => void listen(!listening)}>
              {listening ? "Stop audio" : "Listen live"}
            </button>
          ) : null
        }
      >
        <div className={`lcd ${state?.squelch_open ? "open" : ""}`} aria-label="Scanner display">
          {(display.length ? display : ["", "", "", "", ""]).map((line, i) => (
            <div key={i} className="lcd-line">
              {line || " "}
            </div>
          ))}
        </div>
        <div className="rx-summary">
          <div className={`tx-led ${state?.squelch_open ? "on" : ""}`} title="Squelch open" />
          <ReceptionLine state={state} />
          <SignalBars rssi={state?.squelch_open ? state?.rssi : null} />
        </div>
        {busy && <div className="notice small">{state?.busy}… the scanner is in program mode.</div>}
        {state?.reception?.nac && <div className="muted small">P25 NAC {state.reception.nac}</div>}

        <fieldset className="controls" disabled={!online || sending || busy}>
          <div className="row gap-s wrap">
            <button className="big" onClick={() => void send("scan")}>
              Scan
            </button>
            <button className="big" onClick={() => void send("hold")}>
              Hold
            </button>
            <button className="big" onClick={() => void send("lockout")} title="Lock out the current channel (L/O)">
              L/O
            </button>
          </div>
          <div className="panel-grid">
            <div className="keypad">
              {KEYPAD.map((k) => (
                <button key={k} onClick={() => void send("key", k)} title={keys[k]}>
                  {k}
                </button>
              ))}
            </div>
            <div className="keypad side">
              <button onClick={() => void send("key", "M")}>Menu</button>
              <button onClick={() => void send("key", "F")}>Func</button>
              <button onClick={() => void send("key", "<")} aria-label="Turn left">
                ◀
              </button>
              <button onClick={() => void send("key", "^")}>Push</button>
              <button onClick={() => void send("key", ">")} aria-label="Turn right">
                ▶
              </button>
            </div>
          </div>
          <Level label="Volume" value={state?.volume} max={scanner?.volume_max ?? 15} onCommit={(v) => void send("volume", v)} />
          <Level label="Squelch" value={state?.squelch} max={scanner?.squelch_max ?? 15} onCommit={(v) => void send("squelch", v)} />
          <TuneForm onTune={(hz) => void send("tune", hz)} />
        </fieldset>
        {error && <div className="error">{error}</div>}
        {scanner && (
          <p className="muted small">
            {scanner.simulated ? "Simulated scanner" : `${scanner.model ?? "Scanner"} on ${scanner.port} at ${scanner.baud} baud`}
            {scanner.firmware && ` · firmware ${scanner.firmware}`}
            {!scanner.audio && " · no audio input configured"}
          </p>
        )}
      </Card>

      <div className="stack">
        <Presets disabled={!online || sending || busy} onTune={(hz) => void send("tune", hz)} />
        <Card title="Transmissions">
          <TransmissionTable rows={feed.slice(0, 100)} />
          {keepDays > 0 && <p className="muted small">The log keeps {keepDays} days.</p>}
        </Card>
      </div>
    </div>
  );
}

function Level({
  label,
  value,
  max,
  onCommit,
}: {
  label: string;
  value: number | null | undefined;
  max: number;
  onCommit: (v: number) => void;
}) {
  const [draft, setDraft] = useState<number | null>(null);
  const shown = draft ?? value ?? 0;
  const commit = () => {
    if (draft != null) onCommit(draft);
    setDraft(null);
  };
  return (
    <label className="level">
      <span>{label}</span>
      <input
        type="range"
        min={0}
        max={max}
        value={shown}
        onChange={(e) => setDraft(Number(e.target.value))}
        onPointerUp={commit}
        onKeyUp={commit}
      />
      <span className="mono">{value ?? "—"}</span>
    </label>
  );
}

function TuneForm({ onTune }: { onTune: (hz: number) => void }) {
  const [text, setText] = useState("");
  const hz = parseFrequency(text);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (hz) onTune(hz);
  };
  return (
    <form className="row gap-s" onSubmit={submit}>
      <input placeholder="Frequency, e.g. 154.430" value={text} onChange={(e) => setText(e.target.value)} aria-label="Frequency in MHz" />
      <button disabled={!hz}>Tune &amp; hold</button>
    </form>
  );
}

function Presets({ disabled, onTune }: { disabled: boolean; onTune: (hz: number) => void }) {
  const [presets, setPresets] = useState<Preset[]>([]);
  const [adding, setAdding] = useState(false);
  const [name, setName] = useState("");
  const [freq, setFreq] = useState("");
  const [error, setError] = useState<string | null>(null);
  const load = () =>
    api
      .get<Preset[]>("/api/presets")
      .then(setPresets)
      .catch(() => undefined);
  useEffect(() => {
    void load();
  }, []);

  const add = async (e: FormEvent) => {
    e.preventDefault();
    const hz = parseFrequency(freq);
    if (!hz) return setError("Enter a frequency in MHz between 25 and 1300");
    try {
      await api.post("/api/presets", { name, frequency_hz: hz });
      setName("");
      setFreq("");
      setAdding(false);
      setError(null);
      void load();
    } catch (err) {
      setError(errorText(err));
    }
  };

  return (
    <Card
      title="Presets"
      actions={
        <button className="ghost small" onClick={() => setAdding(!adding)}>
          {adding ? "Cancel" : "Add"}
        </button>
      }
    >
      {adding && (
        <form className="row gap-s wrap preset-form" onSubmit={add}>
          <input placeholder="Name" value={name} onChange={(e) => setName(e.target.value)} required maxLength={64} />
          <input placeholder="MHz" value={freq} onChange={(e) => setFreq(e.target.value)} required />
          <button className="primary">Save</button>
        </form>
      )}
      {error && <div className="error">{error}</div>}
      {presets.length === 0 ? (
        <p className="muted">No presets. Add frequencies to tune with one tap.</p>
      ) : (
        <div className="presets">
          {presets.map((p) => (
            <div key={p.id} className="preset">
              <button disabled={disabled} onClick={() => onTune(p.frequency_hz)}>
                <strong>{p.name}</strong>
                <span className="mono small">{formatFrequency(p.frequency_hz)}</span>
              </button>
              <button className="ghost small" aria-label={`Delete ${p.name}`} onClick={() => void api.del(`/api/presets/${p.id}`).then(load)}>
                ✕
              </button>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}
