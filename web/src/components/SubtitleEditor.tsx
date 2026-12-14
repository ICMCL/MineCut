import { useMemo, useState } from "react";
import { LocateFixed, Play, RotateCcw, Search } from "lucide-react";
import type { AnnotationItem, SubtitleLine } from "../types";

interface SubtitleEditorProps {
  lines: SubtitleLine[];
  annotations: AnnotationItem[];
  currentTime: number;
  replayLine: (line: SubtitleLine) => void;
  fmtTime: (time: number) => string;
  onEdit: (line: SubtitleLine, text: string, existing?: AnnotationItem) => void;
}

const PAGE_SIZE = 30;

export function SubtitleEditor({
  lines, annotations, currentTime, replayLine, fmtTime, onEdit,
}: SubtitleEditorProps) {
  const [query, setQuery] = useState("");
  const [offset, setOffset] = useState(0);
  const edits = useMemo(
    () => new Map(annotations.filter((a) => a.action === "subtitle").map((a) => [a.subtitle_id, a])),
    [annotations]
  );
  const results = useMemo(() => {
    const needle = query.trim().toLowerCase();
    return lines.filter((line) =>
      [line.text, line.mc_id, line.nickname, line.speaker].some((v) => v?.toLowerCase().includes(needle))
    );
  }, [lines, query]);
  const visible = results.slice(offset, offset + PAGE_SIZE);

  function locateCurrent() {
    const next = results.findIndex((line) => line.end > currentTime);
    const index = next < 0 ? results.length - 1 : next;
    setOffset(Math.floor(index / PAGE_SIZE) * PAGE_SIZE);
    requestAnimationFrame(() => {
      document.getElementById(`subtitle-${index}`)?.scrollIntoView({ block: "nearest" });
    });
  }

  return (
    <div className="space-y-2.5">
      <label className="flex items-center gap-2 rounded-lg border border-slate-800 bg-slate-950 px-3 text-xs text-slate-400 focus-within:border-indigo-400">
        <Search size={14} />
        <input className="min-w-0 flex-1 py-2 outline-none" placeholder="搜索原文或玩家"
          value={query} onChange={(e) => { setQuery(e.target.value); setOffset(0); }} />
        <span>{results.length} 句</span>
      </label>
      <p className="text-xs text-slate-400">点击时间回听，直接改字即加入批注。清空文字表示删除该句。</p>
      {results.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-xs text-slate-400">
          <button type="button" className="review-chip mr-auto" onClick={locateCurrent}>
            <LocateFixed size={13} /> 定位当前句
          </button>
          {results.length > PAGE_SIZE && <>
            <button type="button" className="disabled:opacity-40" disabled={!offset}
              onClick={() => setOffset(offset - PAGE_SIZE)}>上一页</button>
            {offset / PAGE_SIZE + 1} / {Math.ceil(results.length / PAGE_SIZE)}
            <button type="button" className="disabled:opacity-40" disabled={offset + PAGE_SIZE >= results.length}
              onClick={() => setOffset(offset + PAGE_SIZE)}>下一页</button>
          </>}
        </div>
      )}
      <div key={offset} className="max-h-[440px] space-y-2 overflow-y-auto pr-1">
        {visible.map((line, index) => {
          const key = line.id || `${line.source_id}:${line.start}`;
          const edit = edits.get(key);
          const active = currentTime >= line.start && currentTime < line.end;
          return (
            <div key={key} id={`subtitle-${offset + index}`} className={`rounded-xl border p-2.5 ${
              active ? "border-indigo-400 bg-indigo-500/10" : "border-slate-800 bg-slate-950/70"
            }`}>
              <div className="mb-1.5 flex items-center justify-between gap-2 text-xs">
                <button type="button" onClick={() => replayLine(line)}
                  className="truncate text-indigo-300 hover:text-indigo-100">
                  <Play className="mr-1 inline" size={11} />
                  <span className="font-mono">{fmtTime(line.start)}</span> · {line.nickname || line.mc_id || line.speaker || "字幕"}
                </button>
                {edit && (
                  <button type="button" className="flex shrink-0 items-center gap-1 text-amber-300"
                    onClick={() => onEdit(line, line.text, edit)}>
                    <RotateCcw size={12} />还原
                  </button>
                )}
              </div>
              {edit && <p className="mb-1 break-words text-xs text-slate-500 line-through">{line.text}</p>}
              <textarea rows={2} value={edit?.text ?? line.text}
                aria-label={`校对 ${fmtTime(line.start)} 的字幕`}
                placeholder="将删除此句"
                onChange={(e) => onEdit(line, e.target.value, edit)}
                className="block w-full rounded-lg border border-slate-800 bg-slate-900 p-2 text-sm focus:border-indigo-400 focus:outline-none" />
            </div>
          );
        })}
        {!results.length && <p className="py-6 text-center text-xs text-slate-500">没有匹配的字幕</p>}
      </div>
    </div>
  );
}
