import { useEffect, useState } from "react";
import { LiveProvider, useLive } from "./live";
import LibraryPage from "./pages/LibraryPage";
import MemoryPage from "./pages/MemoryPage";
import ScannerPage from "./pages/ScannerPage";
import { useTheme } from "./theme";

const TABS = [
  { id: "scanner", label: "Scanner" },
  { id: "memory", label: "Memory" },
  { id: "library", label: "Library" },
] as const;
type Tab = (typeof TABS)[number]["id"];

function currentTab(): Tab {
  const id = location.hash.replace("#", "");
  return TABS.some((t) => t.id === id) ? (id as Tab) : "scanner";
}

export default function App() {
  return (
    <LiveProvider>
      <Shell />
    </LiveProvider>
  );
}

function Shell() {
  const [tab, setTab] = useState<Tab>(currentTab);
  const [theme, toggleTheme] = useTheme();
  const { connected, scanner, state, version } = useLive();

  useEffect(() => {
    const onHash = () => setTab(currentTab());
    window.addEventListener("hashchange", onHash);
    return () => window.removeEventListener("hashchange", onHash);
  }, []);
  useEffect(() => {
    document.title = scanner?.name ? `${scanner.name} · BCD Control` : "BCD Control";
  }, [scanner?.name]);

  const go = (t: Tab) => {
    location.hash = t;
    setTab(t);
  };
  const online = connected && state?.online === true;

  return (
    <div className="app">
      <header className="appbar">
        <a
          className="brand"
          href="#scanner"
          onClick={(e) => {
            e.preventDefault();
            go("scanner");
          }}
        >
          <img src="/favicon.svg" alt="" width={28} height={28} />
          <span>BCD Control</span>
        </a>
        <nav className="tabs" aria-label="Sections">
          {TABS.map((t) => (
            <a
              key={t.id}
              href={`#${t.id}`}
              className={tab === t.id ? "active" : ""}
              aria-current={tab === t.id ? "page" : undefined}
              onClick={(e) => {
                e.preventDefault();
                go(t.id);
              }}
            >
              {t.label}
            </a>
          ))}
        </nav>
        <div className="appbar-end">
          <span className={`conn ${online ? "ok" : "bad"}`} title={connected ? (state?.error ?? "") : "No connection to the server"}>
            <span className="dot" />
            {!connected ? "Reconnecting…" : online ? "Scanner online" : "Scanner offline"}
          </span>
          <button className="ghost small" onClick={toggleTheme} aria-label={`Switch to ${theme === "dark" ? "light" : "dark"} theme`}>
            {theme === "dark" ? "☀" : "☾"}
          </button>
        </div>
      </header>
      <main className="content">
        {tab === "scanner" && <ScannerPage />}
        {tab === "memory" && <MemoryPage goLibrary={() => go("library")} />}
        {tab === "library" && <LibraryPage />}
        <footer className="muted small footer">
          BCD Control {version ?? __APP_VERSION__} · not affiliated with Uniden
        </footer>
      </main>
      <AudioDock />
    </div>
  );
}

function AudioDock() {
  const { listening, listen, volume, setVolume, background, setBackground, player, state } = useLive();
  const [level, setLevel] = useState(0);
  useEffect(() => {
    if (!listening || background) return;
    const t = window.setInterval(() => setLevel(player.level()), 100);
    return () => window.clearInterval(t);
  }, [listening, background, player]);
  if (!listening) return null;
  return (
    <div className="audio-dock">
      <button className="primary small" onClick={() => void listen(false)}>
        Stop
      </button>
      <div className="dock-info">
        <span className="dock-title">Live audio</span>
        <span className="muted small">{state?.reception ? "receiving" : "scanning"}</span>
      </div>
      {!background && (
        <div className="meter" aria-hidden>
          <div style={{ width: `${Math.min(100, level * 140)}%` }} />
        </div>
      )}
      <label className="row gap-s small">
        Volume
        <input type="range" min={0} max={1} step={0.05} value={volume} onChange={(e) => setVolume(Number(e.target.value))} aria-label="Playback volume" />
      </label>
      <label className="check small" title="Plays an MP3 stream that keeps going when a phone is locked; a second or two behind">
        <input type="checkbox" checked={background} onChange={(e) => setBackground(e.target.checked)} />
        Keep playing when locked
      </label>
    </div>
  );
}
