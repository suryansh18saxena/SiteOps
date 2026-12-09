"use client";

// Standalone, reusable live log viewer. Not wired into any page yet per
// CONTRACTS.md's frontend route ownership (sitesapp owns sites/[siteId]) --
// a future feature build imports this into that page.
//
// Talks to the logstream app's browser-facing WebSocket consumer at
// ws/logs/<server_id>/<container_name>/. On connect the backend sends an
// initial "log_batch", then streams further "log_chunk" messages as the
// agent produces new lines. Sending {action: "fetch", lines, search} asks
// the backend to re-issue get_logs with new parameters (server-side
// history/search); the component also does an instant client-side filter
// of what's already buffered so typing in the search box feels immediate.

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { wsUrl } from "@/lib/api";

export interface LogViewerProps {
  serverId: string;
  containerName: string;
  /** Lines to request initially / on "Last N lines" changes. Default 200. */
  initialLines?: number;
  /** Max lines kept in the client-side buffer before older ones drop off. */
  maxBufferedLines?: number;
  className?: string;
}

type ConnectionState = "connecting" | "open" | "closed" | "error";

const LINE_OPTIONS = [100, 200, 500, 1000, 2000];
// Size of the batch the backend sends unprompted on connect.
const SERVER_DEFAULT_LINES = 200;

export default function LogViewer({
  serverId,
  containerName,
  initialLines = 200,
  maxBufferedLines = 5000,
  className,
}: LogViewerProps) {
  const [lines, setLines] = useState<string[]>([]);
  const [search, setSearch] = useState("");
  const [lineCount, setLineCount] = useState(initialLines);
  const [state, setState] = useState<ConnectionState>("connecting");
  const [errorMessage, setErrorMessage] = useState<string | null>(null);
  // Reset the connection status when the target changes (adjusted during render, not in the effect).
  const connKey = `${serverId}|${containerName}`;
  const [prevConnKey, setPrevConnKey] = useState(connKey);
  if (prevConnKey !== connKey) {
    setPrevConnKey(connKey);
    setState("connecting");
    setErrorMessage(null);
  }

  const socketRef = useRef<WebSocket | null>(null);
  const bottomRef = useRef<HTMLDivElement | null>(null);
  const autoScrollRef = useRef(true);
  // "<lines>|<search>" of the batch the server last sent / was asked for.
  const lastRequestRef = useRef<string | null>(null);

  useEffect(() => {
    let cancelled = false;

    const socket = new WebSocket(
      wsUrl(`/ws/logs/${encodeURIComponent(serverId)}/${encodeURIComponent(containerName)}/`)
    );
    socketRef.current = socket;

    socket.onopen = () => {
      if (cancelled) return;
      lastRequestRef.current = `${SERVER_DEFAULT_LINES}|`;
      setState("open");
    };

    socket.onmessage = (event: MessageEvent<string>) => {
      if (cancelled) return;
      let data: Record<string, unknown>;
      try {
        data = JSON.parse(event.data);
      } catch {
        return;
      }

      if (data.type === "log_batch") {
        const batch = Array.isArray(data.lines) ? (data.lines as string[]) : [];
        setErrorMessage(null);
        setLines(batch.slice(-maxBufferedLines));
      } else if (data.type === "log_chunk") {
        const chunk = Array.isArray(data.lines) ? (data.lines as string[]) : [];
        if (chunk.length === 0) return;
        setLines((prev) => [...prev, ...chunk].slice(-maxBufferedLines));
      } else if (data.type === "error") {
        setErrorMessage(typeof data.message === "string" ? data.message : "unknown error");
      }
    };

    socket.onerror = () => {
      if (cancelled) return;
      setState("error");
    };

    socket.onclose = () => {
      if (cancelled) return;
      setState("closed");
    };

    return () => {
      cancelled = true;
      socket.close();
      socketRef.current = null;
    };
  }, [serverId, containerName, maxBufferedLines]);

  // Re-issue get_logs when "last N lines" or the search box changes, debounced
  // so typing doesn't spam the backend / agent. Skipped when the parameters
  // match what the server already sent (its on-connect batch is 200 lines,
  // no search), so opening the viewer doesn't fetch the same batch twice.
  useEffect(() => {
    const socket = socketRef.current;
    if (!socket || socket.readyState !== WebSocket.OPEN) return;

    const term = search.trim();
    const key = `${lineCount}|${term}`;
    if (lastRequestRef.current === key) return;

    const timer = setTimeout(() => {
      if (socket.readyState !== WebSocket.OPEN) return;
      lastRequestRef.current = key;
      socket.send(
        JSON.stringify({
          action: "fetch",
          lines: lineCount,
          search: term || undefined,
        })
      );
    }, 300);

    return () => clearTimeout(timer);
  }, [lineCount, search, state]);

  const filteredLines = useMemo(() => {
    const needle = search.trim().toLowerCase();
    if (!needle) return lines;
    return lines.filter((line) => line.toLowerCase().includes(needle));
  }, [lines, search]);

  const handleScroll = useCallback((event: React.UIEvent<HTMLDivElement>) => {
    const el = event.currentTarget;
    const distanceFromBottom = el.scrollHeight - el.scrollTop - el.clientHeight;
    autoScrollRef.current = distanceFromBottom < 48;
  }, []);

  useEffect(() => {
    if (autoScrollRef.current) {
      bottomRef.current?.scrollIntoView({ block: "end" });
    }
  }, [filteredLines]);

  const stateLabel =
    state === "open" ? "Live" : state === "connecting" ? "Connecting…" : state === "closed" ? "Disconnected" : "Connection error";
  return (
    <div className={className} data-testid="log-viewer">
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <input
          type="text"
          placeholder="Filter logs…"
          aria-label="Filter logs"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          className="h-9 min-w-0 flex-1 rounded-lg border border-line-strong bg-surface-2 px-3 text-sm text-fg placeholder:text-muted outline-none focus:border-accent"
        />
        <label className="flex items-center gap-1.5 text-sm text-muted">
          Last
          <select
            value={lineCount}
            onChange={(e) => setLineCount(Number(e.target.value))}
            className="h-9 rounded-lg border border-line-strong bg-surface-2 px-2 text-sm text-fg outline-none focus:border-accent"
          >
            {LINE_OPTIONS.map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
          lines
        </label>
        <span className="inline-flex items-center gap-1.5 text-xs text-muted" role="status">
          <span
            className={`h-2 w-2 rounded-full ${state === "open" ? "bg-good" : state === "connecting" ? "bg-warning" : "bg-critical"}`}
            aria-hidden
          />
          {stateLabel}
        </span>
      </div>

      {errorMessage && <p className="mb-2 text-sm text-critical">{errorMessage}</p>}

      <div
        onScroll={handleScroll}
        className="h-96 overflow-y-auto whitespace-pre-wrap break-all rounded-lg border border-line bg-[#0a0a09] p-3 font-mono text-[12.5px] leading-relaxed text-fg-2"
      >
        {filteredLines.length === 0 ? (
          <div className="text-muted">No log lines{search ? " match your filter" : " yet"}.</div>
        ) : (
          filteredLines.map((line, idx) => <div key={idx}>{line}</div>)
        )}
        <div ref={bottomRef} />
      </div>
    </div>
  );
}
