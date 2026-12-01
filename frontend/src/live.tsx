// The live connection: scanner state, transmissions, change notices and audio.
// Mounted once above the pages so audio keeps playing while you switch tabs.

import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState } from "react";
import type { ReactNode } from "react";
import { api } from "./api";
import type { Info, ScannerInfo, ScannerState, Transmission } from "./api";
import { PcmPlayer, StreamPlayer } from "./audio";
import { describe } from "./format";

const FEED_LIMIT = 200;

interface LiveValue {
  connected: boolean;
  version: string | null;
  scanner: ScannerInfo | null;
  state: ScannerState | null;
  feed: Transmission[];
  keepDays: number;
  listening: boolean;
  listen: (on: boolean) => Promise<void>;
  /** Play through the MP3 stream, which keeps playing when a phone is locked. */
  background: boolean;
  setBackground: (on: boolean) => void;
  volume: number;
  setVolume: (v: number) => void;
  player: PcmPlayer;
  /** Bumped when the server says a list changed: "backups", "programs". */
  changes: Record<string, number>;
}

const LiveContext = createContext<LiveValue | null>(null);

export function useLive(): LiveValue {
  const v = useContext(LiveContext);
  if (!v) throw new Error("useLive outside LiveProvider");
  return v;
}

export function LiveProvider({ children }: { children: ReactNode }) {
  const [connected, setConnected] = useState(false);
  const [info, setInfo] = useState<Info | null>(null);
  const [scanner, setScanner] = useState<ScannerInfo | null>(null);
  const [state, setState] = useState<ScannerState | null>(null);
  const [feed, setFeed] = useState<Transmission[]>([]);
  const [listening, setListening] = useState(false);
  const [changes, setChanges] = useState<Record<string, number>>({});
  const [volume, setVolumeState] = useState(() => Number(localStorage.getItem("bcdc.volume") ?? 0.8));
  // Phones pause web pages when locked; the MP3 stream keeps going. Default to it in the
  // installed app (home screen), where that is what you want.
  const [background, setBackgroundState] = useState(() => {
    const saved = localStorage.getItem("bcdc.background");
    return saved != null ? saved === "1" : window.matchMedia("(display-mode: standalone)").matches;
  });
  const player = useMemo(() => new PcmPlayer(), []);
  const stream = useMemo(() => new StreamPlayer(), []);
  const wsRef = useRef<WebSocket | null>(null);
  const wsListenRef = useRef(false);
  const rateRef = useRef(16000);

  useEffect(() => {
    api
      .get<Info>("/api/info")
      .then((i) => {
        setInfo(i);
        setScanner(i.scanner);
        setState((s) => s ?? i.state);
      })
      .catch(() => undefined);
    api
      .get<Transmission[]>("/api/transmissions?limit=100")
      .then((rows) => setFeed((f) => merge(f, rows)))
      .catch(() => undefined);
  }, []);

  useEffect(() => {
    let stopped = false;
    let retry = 1000;
    let timer: number | undefined;

    const connect = () => {
      const proto = location.protocol === "https:" ? "wss" : "ws";
      const ws = new WebSocket(`${proto}://${location.host}/api/ws`);
      ws.binaryType = "arraybuffer";
      wsRef.current = ws;
      ws.onopen = () => {
        setConnected(true);
        retry = 1000;
        if (wsListenRef.current) ws.send(JSON.stringify({ type: "listen", on: true }));
      };
      ws.onclose = () => {
        setConnected(false);
        if (wsRef.current === ws) wsRef.current = null;
        if (!stopped) timer = window.setTimeout(connect, (retry = Math.min(retry * 2, 15000)));
      };
      ws.onmessage = (ev) => {
        if (ev.data instanceof ArrayBuffer) {
          if (wsListenRef.current) player.push(ev.data, rateRef.current);
          return;
        }
        const msg = JSON.parse(ev.data);
        switch (msg.type) {
          case "snapshot":
            setScanner(msg.scanner);
            rateRef.current = msg.scanner.audio?.rate ?? 16000;
            setState(msg.state);
            break;
          case "state":
            setState(msg.state);
            if (msg.state.online && msg.state.model) setScanner((s) => (s && !s.model ? { ...s, model: msg.state.model } : s));
            break;
          case "transmission":
            setFeed((f) => merge(f, [msg.transmission]));
            break;
          case "changed":
            setChanges((c) => ({ ...c, [msg.topic]: (c[msg.topic] ?? 0) + 1 }));
            break;
        }
      };
    };
    connect();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      wsRef.current?.close();
    };
  }, [player]);

  const listen = useCallback(
    async (on: boolean, bg: boolean = background) => {
      // Start the MP3 stream inside the tap that asked for it: iOS only lets media start
      // playing from a user gesture.
      let viaStream = on && bg;
      if (viaStream) {
        player.stop();
        try {
          await stream.start();
          stream.setVolume(volume);
        } catch (e) {
          console.warn("live stream failed, using the low-delay player", e);
          stream.stop();
          viaStream = false;
        }
      }
      if (!viaStream) {
        stream.stop();
        if (on) {
          await player.start();
          player.setVolume(volume);
        } else {
          player.stop();
        }
      }
      const wsListen = on && !viaStream;
      wsListenRef.current = wsListen;
      setListening(on);
      wsRef.current?.send(JSON.stringify({ type: "listen", on: wsListen }));
    },
    [player, stream, volume, background],
  );

  const setBackground = useCallback(
    (on: boolean) => {
      setBackgroundState(on);
      localStorage.setItem("bcdc.background", on ? "1" : "0");
      if (listening) void listen(true, on);
    },
    [listen, listening],
  );

  // Lock-screen controls and "now playing": what the scanner is receiving.
  useEffect(() => {
    stream.onStop = () => {
      wsListenRef.current = false;
      setListening(false);
    };
    stream.onPlay = () => void listen(true, true);
  }, [stream, listen]);
  const nowPlaying = state?.reception;
  const name = scanner?.name ?? "Scanner";
  useEffect(() => {
    if (!listening) return;
    stream.setMetadata(nowPlaying ? describe(nowPlaying) : name, nowPlaying?.system ?? name);
  }, [stream, listening, nowPlaying, name]);

  const setVolume = useCallback(
    (v: number) => {
      setVolumeState(v);
      localStorage.setItem("bcdc.volume", String(v));
      player.setVolume(v);
      stream.setVolume(v);
    },
    [player, stream],
  );

  const value: LiveValue = {
    connected,
    version: info?.version ?? null,
    scanner,
    state,
    feed,
    keepDays: info?.keep_days ?? 30,
    listening,
    listen,
    background,
    setBackground,
    volume,
    setVolume,
    player,
    changes,
  };
  return <LiveContext.Provider value={value}>{children}</LiveContext.Provider>;
}

function merge(current: Transmission[], incoming: Transmission[]): Transmission[] {
  const byId = new Map<number, Transmission>();
  for (const t of current) byId.set(t.id, t);
  for (const t of incoming) byId.set(t.id, t);
  return [...byId.values()].sort((a, b) => b.id - a.id).slice(0, FEED_LIMIT);
}
