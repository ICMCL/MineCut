import { useCallback, useEffect, useRef, useState } from "react";
import { Clapperboard, Radio } from "lucide-react";
import type { ReviewData, StudioStateResponse } from "./types";
import { IdleView } from "./components/IdleView";
import { ReviewView } from "./components/ReviewView";

export function App() {
  const [state, setState] = useState<StudioStateResponse | null>(null);
  const [connected, setConnected] = useState<boolean>(true);
  const etag = useRef("");
  const request = useRef(0);

  const fetchState = useCallback(async () => {
    const id = ++request.current;
    try {
      const res = await fetch("/api/state", {
        cache: "no-store",
        headers: etag.current ? { "If-None-Match": etag.current } : {},
      });
      if (id !== request.current) return;
      if (res.status === 304) {
        setConnected(true);
        return;
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const next: StudioStateResponse = await res.json();
      if (id !== request.current) return;
      etag.current = res.headers.get("ETag") || "";
      setConnected(true);
      setState((prev) => {
        if (
          prev &&
          prev.mode === next.mode &&
          prev.revision === next.revision &&
          prev.data.preview_id === next.data.preview_id &&
          prev.updated_at === next.updated_at &&
          prev.message === next.message &&
          prev.submission_seq === next.submission_seq
        ) {
          return prev;
        }
        return next;
      });
    } catch {
      if (id === request.current) setConnected(false);
    }
  }, []);

  useEffect(() => {
    let stopped = false;
    let timer: number;
    async function poll() {
      await fetchState();
      if (!stopped) timer = window.setTimeout(poll, 1200);
    }
    void poll();
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [fetchState]);

  const modeBadge = state?.mode === "review" ? "审片批注" : "等待中";

  return (
    <div className="min-h-screen bg-slate-950 text-slate-100">
      {/* Top Navbar */}
      <header className="sticky top-0 z-20 border-b border-slate-800/80 bg-slate-950/90 backdrop-blur">
        <div className="mx-auto flex h-14 max-w-7xl items-center justify-between px-4 sm:px-6">
          <div className="flex items-center gap-2.5">
            <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-indigo-600/20 text-indigo-400 ring-1 ring-indigo-500/30">
              <Clapperboard className="h-4 w-4" />
            </div>
            <span className="font-semibold tracking-tight text-slate-100">MineCut Studio</span>
            <span className="rounded-full bg-slate-800 px-2.5 py-0.5 text-xs text-slate-300">
              {modeBadge}
            </span>
          </div>

          <div className="flex items-center gap-2 text-xs">
            <Radio
              className={`h-3.5 w-3.5 ${connected ? "text-emerald-400" : "text-rose-400"}`}
            />
            <span className={connected ? "text-slate-400" : "text-rose-400"}>
              {connected ? `已连接 · rev #${state?.revision ?? 0}` : "服务已断开"}
            </span>
          </div>
        </div>
      </header>

      <main>
        {!state || state.mode !== "review" ? (
          <IdleView
            message={state?.message || ""}
            updatedAt={state?.updated_at || ""}
          />
        ) : (
          <ReviewView
            key={`${state.revision}-${state.data.preview_id}-${state.updated_at}`}
            data={state.data as ReviewData}
            revision={state.revision}
            onSubmitted={fetchState}
          />
        )}
      </main>
    </div>
  );
}
