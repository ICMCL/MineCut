import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  CheckCircle2,
  Clock,
  Film,
  MessageSquarePlus,
  Send,
  Trash2,
} from "lucide-react";
import type { AnnotationItem, ReviewData, ShotSegment } from "../types";

interface ReviewViewProps {
  data: ReviewData;
  revision: number;
  onSubmitted: () => void;
}

const CATEGORIES = [
  "节奏/剪辑",
  "视角/运镜",
  "字幕/语音",
  "音效/BGM",
  "画面/铭牌",
  "其他",
];

function fmtTime(sec: number): string {
  const s = Math.max(0, sec);
  const m = Math.floor(s / 60);
  const rem = s - m * 60;
  return `${m}:${rem.toFixed(1).padStart(4, "0")}`;
}

export function ReviewView({ data, revision, onSubmitted }: ReviewViewProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);

  const [annotations, setAnnotations] = useState<AnnotationItem[]>(
    data.existing_annotations || []
  );
  const [overallNote, setOverallNote] = useState(data.overall_note || "");

  const [startSec, setStartSec] = useState<number>(0);
  const [endSec, setEndSec] = useState<number>(0);
  const [selectedShotId, setSelectedShotId] = useState<string>("");
  const [category, setCategory] = useState<string>(CATEGORIES[0]);
  const [comment, setComment] = useState<string>("");

  const [submitting, setSubmitting] = useState(false);
  const [warnText, setWarnText] = useState<string | null>(null);

  useEffect(() => {
    setAnnotations(data.existing_annotations || []);
    setOverallNote(data.overall_note || "");
    setComment("");
    setSelectedShotId("");
    setWarnText(null);
  }, [revision]);

  const shots = data.shots || [];
  const timelineTotal = useMemo(() => {
    if (duration > 0) return duration;
    if (shots.length > 0) return shots[shots.length - 1].out_end;
    return 1;
  }, [duration, shots]);

  const activeShot = useMemo(
    () => shots.find((s) => currentTime >= s.out_start && currentTime < s.out_end),
    [shots, currentTime]
  );

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT") return;
      const v = videoRef.current;
      if (!v) return;

      if (e.code === "Space") {
        e.preventDefault();
        if (v.paused) v.play();
        else v.pause();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        v.currentTime = Math.max(0, v.currentTime - 1);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        v.currentTime = Math.min(v.duration || 0, v.currentTime + 1);
      } else if (e.key.toLowerCase() === "i") {
        setStartSec(Number(v.currentTime.toFixed(2)));
      } else if (e.key.toLowerCase() === "o") {
        setEndSec(Number(v.currentTime.toFixed(2)));
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  function seekTo(sec: number) {
    const v = videoRef.current;
    if (v) {
      v.currentTime = Math.max(0, sec);
      setCurrentTime(Math.max(0, sec));
    }
  }

  function handleSelectShot(shot: ShotSegment) {
    seekTo(shot.out_start);
    setStartSec(Number(shot.out_start.toFixed(2)));
    setEndSec(Number(shot.out_end.toFixed(2)));
    setSelectedShotId(shot.id);
  }

  function buildDraftAnnotation(): AnnotationItem | null {
    const text = comment.trim();
    if (!text) return null;
    const s = Math.min(startSec, endSec || startSec);
    const e = Math.max(startSec, endSec || startSec);
    return {
      id: `ann_${Date.now().toString(36)}`,
      start_sec: Number(s.toFixed(2)),
      end_sec: Number(e.toFixed(2)),
      shot_id: selectedShotId || activeShot?.id || undefined,
      category,
      comment: text,
    };
  }

  function handleAddAnnotation() {
    const draft = buildDraftAnnotation();
    if (!draft) {
      setWarnText("请先填写批注内容。");
      return;
    }
    setAnnotations((prev) => [...prev, draft].sort((a, b) => a.start_sec - b.start_sec));
    setComment("");
    setWarnText(null);
  }

  async function submitDecision(decision: "revise" | "approve") {
    let finalAnnotations = [...annotations];
    // Auto-capture unsaved comment so users never lose typed feedback
    const pendingDraft = buildDraftAnnotation();
    if (pendingDraft) {
      finalAnnotations = [...finalAnnotations, pendingDraft].sort(
        (a, b) => a.start_sec - b.start_sec
      );
      setAnnotations(finalAnnotations);
      setComment("");
    }

    if (decision === "revise" && finalAnnotations.length === 0 && !overallNote.trim()) {
      setWarnText("请至少添加一条时间轴批注或填写整体修改意见，再提交给 Agent 修改。");
      return;
    }

    setSubmitting(true);
    setWarnText(null);
    try {
      const res = await fetch("/api/submit", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          decision,
          overall_note: overallNote.trim(),
          annotations: finalAnnotations,
        }),
      });
      const body = await res.json();
      if (!res.ok || body.error) {
        setWarnText(body.error || "提交失败");
      } else {
        onSubmitted();
      }
    } catch (err) {
      setWarnText(String(err));
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-5 sm:px-6">
      {/* Header */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div>
          <h1 className="text-lg font-semibold text-slate-100">
            {data.title || "审片与时间轴批注"}
          </h1>
          <p className="text-xs text-slate-400">
            视频：{data.video_filename} · 快捷键：<kbd className="rounded bg-slate-800 px-1.5 py-0.5">Space</kbd> 播放/暂停，
            <kbd className="rounded bg-slate-800 px-1.5 py-0.5">I</kbd>/<kbd className="rounded bg-slate-800 px-1.5 py-0.5">O</kbd> 设入出点，
            <kbd className="rounded bg-slate-800 px-1.5 py-0.5">←</kbd>/<kbd className="rounded bg-slate-800 px-1.5 py-0.5">→</kbd> ±1s
          </p>
        </div>
        <div className="flex items-center gap-2.5">
          <button
            type="button"
            disabled={submitting}
            onClick={() => submitDecision("revise")}
            className="inline-flex items-center gap-2 rounded-xl bg-indigo-600 px-4 py-2 text-sm font-medium text-white shadow-lg shadow-indigo-500/20 hover:bg-indigo-500 disabled:opacity-50"
          >
            <Send className="h-4 w-4" />
            提交批注，让 Agent 修改
          </button>
          <button
            type="button"
            disabled={submitting}
            onClick={() => submitDecision("approve")}
            className="inline-flex items-center gap-2 rounded-xl bg-emerald-600 px-4 py-2 text-sm font-medium text-white shadow-lg shadow-emerald-500/20 hover:bg-emerald-500 disabled:opacity-50"
          >
            <CheckCircle2 className="h-4 w-4" />
            满意通过
          </button>
        </div>
      </div>

      {warnText && (
        <div className="mb-4 flex items-center gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-sm text-amber-300">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>{warnText}</span>
        </div>
      )}

      <div className="grid gap-5 lg:grid-cols-12">
        {/* Left: Player + Timeline Shot Track + Composer */}
        <div className="space-y-4 lg:col-span-8">
          <div className="overflow-hidden rounded-2xl border border-slate-800 bg-black">
            <video
              key={`rev-${revision}-${data.video_path}`}
              ref={videoRef}
              src={`/video?rev=${revision}`}
              controls
              onTimeUpdate={(e) => setCurrentTime(e.currentTarget.currentTime)}
              onLoadedMetadata={(e) => setDuration(e.currentTarget.duration || 0)}
              className="aspect-video w-full"
            />
          </div>

          {/* Clickable Timeline Shot Blocks synced with timeline.json */}
          {shots.length > 0 && (
            <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
              <div className="mb-2 flex items-center justify-between text-xs text-slate-400">
                <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
                  <Film className="h-3.5 w-3.5 text-indigo-400" />
                  镜头时间轴（点击任意镜头可直接定位并关联 shot_id）
                </span>
                <span>
                  当前：{fmtTime(currentTime)}
                  {activeShot ? ` · ${activeShot.id} (${activeShot.label})` : ""}
                </span>
              </div>

              <div className="relative flex h-11 w-full gap-1 overflow-hidden rounded-xl bg-slate-950 p-1">
                {shots.map((shot) => {
                  const pct = Math.max(4, (shot.duration / timelineTotal) * 100);
                  const isActive = activeShot?.id === shot.id;
                  const isSelected = selectedShotId === shot.id;
                  const isGod = shot.view_type === "god";
                  return (
                    <button
                      key={shot.id}
                      type="button"
                      onClick={() => handleSelectShot(shot)}
                      style={{ width: `${pct}%` }}
                      title={`${shot.id} | ${shot.label} (${fmtTime(shot.out_start)} - ${fmtTime(shot.out_end)})`}
                      className={`group relative flex flex-col justify-center overflow-hidden rounded-lg border px-2 text-left transition ${
                        isSelected
                          ? "border-amber-400 bg-amber-500/25 text-amber-100"
                          : isActive
                            ? "border-indigo-400 bg-indigo-500/30 text-white"
                            : isGod
                              ? "border-purple-500/30 bg-purple-500/15 text-purple-200 hover:bg-purple-500/25"
                              : "border-sky-500/30 bg-sky-500/15 text-sky-200 hover:bg-sky-500/25"
                      }`}
                    >
                      <span className="truncate font-mono text-[11px] font-semibold">
                        {shot.id}
                      </span>
                      <span className="truncate text-[10px] opacity-80">{shot.label}</span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}

          {/* Composer */}
          <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
            <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
              <button
                type="button"
                onClick={() => setStartSec(Number(currentTime.toFixed(2)))}
                className="inline-flex items-center gap-1 rounded-lg bg-slate-800 px-2.5 py-1.5 text-slate-200 hover:bg-slate-700"
              >
                <Clock className="h-3.5 w-3.5 text-indigo-400" />
                设起点 ({fmtTime(startSec)})
              </button>
              <button
                type="button"
                onClick={() => setEndSec(Number(currentTime.toFixed(2)))}
                className="inline-flex items-center gap-1 rounded-lg bg-slate-800 px-2.5 py-1.5 text-slate-200 hover:bg-slate-700"
              >
                <Clock className="h-3.5 w-3.5 text-emerald-400" />
                设终点 ({fmtTime(endSec)})
              </button>
              {selectedShotId && (
                <span className="inline-flex items-center gap-1 rounded-lg bg-amber-500/15 px-2.5 py-1.5 font-mono text-amber-300">
                  镜头：{selectedShotId}
                  <button
                    type="button"
                    onClick={() => setSelectedShotId("")}
                    className="ml-1 text-amber-200/70 hover:text-white"
                  >
                    ×
                  </button>
                </span>
              )}
            </div>

            <div className="mb-3 flex flex-wrap gap-1.5">
              {CATEGORIES.map((cat) => (
                <button
                  key={cat}
                  type="button"
                  onClick={() => setCategory(cat)}
                  className={`rounded-full px-3 py-1 text-xs transition ${
                    category === cat
                      ? "bg-indigo-500 text-white"
                      : "bg-slate-800 text-slate-300 hover:bg-slate-700"
                  }`}
                >
                  {cat}
                </button>
              ))}
            </div>

            <div className="flex gap-2">
              <textarea
                rows={2}
                value={comment}
                onChange={(e) => setComment(e.target.value)}
                placeholder="写下你的修改意见，例如：这里切到上帝视角俯拍团战、把前面无聊跑图剪掉 2 秒..."
                className="flex-1 rounded-xl border border-slate-800 bg-slate-950 p-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
              />
              <button
                type="button"
                onClick={handleAddAnnotation}
                className="inline-flex shrink-0 flex-col items-center justify-center gap-1 rounded-xl bg-slate-800 px-4 text-xs font-medium text-slate-100 ring-1 ring-slate-700 hover:bg-slate-700"
              >
                <MessageSquarePlus className="h-4 w-4 text-indigo-400" />
                添加批注
              </button>
            </div>
          </div>
        </div>

        {/* Right: Annotation List + Overall Note */}
        <div className="flex flex-col gap-4 lg:col-span-4">
          <div className="flex flex-1 flex-col rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
            <div className="mb-3 flex items-center justify-between">
              <h2 className="text-sm font-semibold text-slate-200">
                批注清单 ({annotations.length})
              </h2>
              {annotations.length > 0 && (
                <button
                  type="button"
                  onClick={() => setAnnotations([])}
                  className="text-xs text-slate-500 hover:text-rose-400"
                >
                  清空
                </button>
              )}
            </div>

            <div className="flex-1 space-y-2.5 overflow-y-auto pr-1" style={{ maxHeight: "420px" }}>
              {annotations.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-800 p-6 text-center text-xs text-slate-500">
                  暂无时间轴批注。点击上方镜头块或在播放器中定位时间点即可添加。
                </div>
              ) : (
                annotations.map((ann) => (
                  <div
                    key={ann.id}
                    onClick={() => seekTo(ann.start_sec)}
                    className="cursor-pointer rounded-xl border border-slate-800 bg-slate-950/70 p-3 transition hover:border-indigo-500/40"
                  >
                    <div className="mb-1.5 flex items-center justify-between gap-2">
                      <div className="flex flex-wrap items-center gap-1.5">
                        <span className="rounded bg-indigo-500/20 px-1.5 py-0.5 font-mono text-[11px] text-indigo-300">
                          {fmtTime(ann.start_sec)}
                          {ann.end_sec > ann.start_sec ? ` - ${fmtTime(ann.end_sec)}` : ""}
                        </span>
                        {ann.shot_id && (
                          <span className="rounded bg-amber-500/15 px-1.5 py-0.5 font-mono text-[11px] text-amber-300">
                            {ann.shot_id}
                          </span>
                        )}
                        <span className="rounded bg-slate-800 px-1.5 py-0.5 text-[11px] text-slate-300">
                          {ann.category}
                        </span>
                      </div>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          setAnnotations((prev) => prev.filter((x) => x.id !== ann.id));
                        }}
                        className="rounded p-1 text-slate-500 hover:bg-slate-800 hover:text-rose-400"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                    <p className="text-sm leading-relaxed text-slate-200">{ann.comment}</p>
                  </div>
                ))
              )}
            </div>
          </div>

          <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
            <label className="mb-2 block text-xs font-medium text-slate-300">
              整体修改建议（可选）
            </label>
            <textarea
              rows={3}
              value={overallNote}
              onChange={(e) => setOverallNote(e.target.value)}
              placeholder="例如：整体节奏再紧凑 10%，结尾加一个高光定格..."
              className="w-full rounded-xl border border-slate-800 bg-slate-950 p-2.5 text-sm text-slate-100 placeholder:text-slate-500 focus:border-indigo-500 focus:outline-none"
            />
          </div>
        </div>
      </div>
    </div>
  );
}
