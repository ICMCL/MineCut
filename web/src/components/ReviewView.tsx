import { useEffect, useMemo, useRef, useState } from "react";
import {
  AlertTriangle,
  ArrowRightToLine,
  Camera,
  CheckCircle2,
  Clock,
  Film,
  MessageSquarePlus,
  PanelsTopLeft,
  Send,
  Trash2,
} from "lucide-react";
import type { AnnotationItem, ReviewData, ShotSegment, SubtitleLine } from "../types";
import { ComparisonVideo } from "./ComparisonVideo";
import { SubtitleEditor } from "./SubtitleEditor";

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
  const s = Math.round(Math.max(0, sec) * 10) / 10;
  const m = Math.floor(s / 60);
  const rem = s - m * 60;
  return `${m}:${rem.toFixed(1).padStart(4, "0")}`;
}

export function ReviewView({ data, revision, onSubmitted }: ReviewViewProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const stopAt = useRef<number | null>(null);
  const [currentTime, setCurrentTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [rate, setRate] = useState(1);
  const [comparing, setComparing] = useState(false);
  const [onlyChanges, setOnlyChanges] = useState(false);
  const [editingSubtitles, setEditingSubtitles] = useState(false);

  const [annotations, setAnnotations] = useState<AnnotationItem[]>(
    data.existing_annotations || []
  );
  const [overallNote, setOverallNote] = useState(data.overall_note || "");

  const [startSec, setStartSec] = useState<number | null>(null);
  const [endSec, setEndSec] = useState<number | null>(null);
  const [selectedShotId, setSelectedShotId] = useState<string>("");
  const [category, setCategory] = useState<string>(CATEGORIES[0]);
  const [comment, setComment] = useState<string>("");

  const [submitting, setSubmitting] = useState(false);
  const [warnText, setWarnText] = useState<string | null>(null);

  const shots = data.shots || [];
  const { comparison, players = [], subtitles = [] } = data;
  const changed = useMemo(() => new Set(comparison?.changed_ids), [comparison]);
  const changes = useMemo(() => shots.filter((s) => changed.has(s.id)), [shots, changed]);
  const visibleShots = onlyChanges ? changes : shots;
  const visibleLines = useMemo(() => onlyChanges ? subtitles.filter((line) =>
    line.shot_id ? changed.has(line.shot_id) : changes.some((s) => line.start >= s.out_start && line.start < s.out_end)
  ) : subtitles, [onlyChanges, subtitles, changed, changes]);
  const timelineTotal = useMemo(() => {
    if (onlyChanges) return changes.reduce((sum, s) => sum + s.duration, 0) || 1;
    if (duration > 0) return duration;
    if (shots.length > 0) return shots[shots.length - 1].out_end;
    return 1;
  }, [duration, shots, onlyChanges, changes]);

  const activeShot = useMemo(
    () => visibleShots.filter((s) => currentTime >= s.out_start && currentTime < s.out_end).at(-1),
    [visibleShots, currentTime]
  );
  const targetShot = shots.find((s) => s.id === selectedShotId) || activeShot;
  const alternatives = players.filter((p) => p.mc_id && p.mc_id !== targetShot?.pov_player);

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      const tag = (e.target as HTMLElement | null)?.tagName;
      if (tag === "INPUT" || tag === "TEXTAREA" || tag === "SELECT" || e.ctrlKey || e.metaKey) return;
      const v = videoRef.current;
      if (!v) return;

      if (e.code === "Space") {
        e.preventDefault();
        if (v.paused) v.play();
        else v.pause();
      } else if (e.key === "ArrowLeft") {
        e.preventDefault();
        stopAt.current = null;
        v.currentTime = Math.max(0, v.currentTime - 1);
      } else if (e.key === "ArrowRight") {
        e.preventDefault();
        stopAt.current = null;
        v.currentTime = Math.min(v.duration || 0, v.currentTime + 1);
      } else if (e.key.toLowerCase() === "i") {
        setSelectedShotId("");
        setStartSec(Number(v.currentTime.toFixed(2)));
      } else if (e.key.toLowerCase() === "o") {
        setSelectedShotId("");
        setEndSec(Number(v.currentTime.toFixed(2)));
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, []);

  function seekTo(sec: number) {
    stopAt.current = null;
    const v = videoRef.current;
    if (v) {
      v.currentTime = Math.max(0, sec);
      setCurrentTime(Math.max(0, sec));
    }
  }

  function trackPlayback(video: HTMLVideoElement) {
    const t = video.currentTime;
    if (stopAt.current !== null && t >= stopAt.current && !video.seeking) {
      video.pause();
      seekTo(stopAt.current);
      return;
    }
    if (onlyChanges && !video.paused && !video.seeking) {
      const next = changes.find((s) => s.out_end > t);
      if (!next) {
        video.pause();
        seekTo(changes[0].out_start);
        return;
      }
      if (t < next.out_start) {
        seekTo(next.out_start);
        return;
      }
    }
    setCurrentTime(t);
  }

  function clearRange() {
    setSelectedShotId("");
    setStartSec(null);
    setEndSec(null);
  }

  function seekAnnotation(time: number) {
    if (!changes.some((s) => time >= s.out_start && time < s.out_end)) setOnlyChanges(false);
    clearRange();
    seekTo(time);
  }

  function replayLine(line: SubtitleLine) {
    seekAnnotation(line.start);
    stopAt.current = line.end;
    void videoRef.current?.play().catch(() => setWarnText("无法播放这段字幕，请检查预览视频。"));
  }

  function handleSelectShot(shot: ShotSegment) {
    seekTo(shot.out_start);
    setStartSec(Number(shot.out_start.toFixed(2)));
    setEndSec(Number(shot.out_end.toFixed(2)));
    setSelectedShotId(shot.id);
  }

  function quickAction(action: "switch_pov" | "shorten" | "remove" | "god_view", player?: string) {
    if (!targetShot) return;
    const description = {
      switch_pov: `换成 ${player} 的第一人称视角`,
      shorten: "缩短这个镜头",
      remove: "删除这个镜头",
      god_view: "切到上帝视角",
    };
    const camera = action === "switch_pov" || action === "god_view";
    const ann: AnnotationItem = {
      id: crypto.randomUUID(), start_sec: targetShot.out_start, end_sec: targetShot.out_end,
      shot_id: targetShot.id, category: camera ? CATEGORIES[1] : CATEGORIES[0],
      action, player, comment: description[action],
    };
    setAnnotations((prev) => [
      ...prev.filter((a) => a.shot_id !== targetShot.id ||
        (camera ? a.action !== "switch_pov" && a.action !== "god_view" : a.action !== action)),
      ann,
    ].sort((a, b) => a.start_sec - b.start_sec));
    setEditingSubtitles(false);
    setWarnText(null);
  }

  function editSubtitle(line: SubtitleLine, text: string, existing?: AnnotationItem) {
    const ann: AnnotationItem = {
      id: existing?.id || crypto.randomUUID(), start_sec: line.start, end_sec: line.end,
      shot_id: line.shot_id, category: CATEGORIES[2], action: "subtitle",
      source_id: line.source_id || line.id, subtitle_id: line.id || `${line.source_id}:${line.start}`,
      text, comment: text ? `「${line.text}」改为「${text}」` : `删除字幕「${line.text}」`,
    };
    setAnnotations((prev) => {
      const rest = prev.filter((a) => a.id !== ann.id);
      return text === line.text ? rest : [...rest, ann].sort((a, b) => a.start_sec - b.start_sec);
    });
    setWarnText(null);
  }

  function buildDraftAnnotation(): AnnotationItem | null {
    const text = comment.trim();
    if (!text) return null;
    const start = startSec ?? (endSec !== null ? 0 : currentTime);
    const s = Math.min(start, endSec ?? start);
    const e = Math.max(start, endSec ?? start);
    return {
      id: `ann_${Date.now().toString(36)}`,
      start_sec: Number(s.toFixed(2)),
      end_sec: Number(e.toFixed(2)),
      shot_id: selectedShotId || shots.filter((shot) => s >= shot.out_start && s < shot.out_end).at(-1)?.id,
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
    setEditingSubtitles(false);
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
          revision,
          preview_id: data.preview_id,
          overall_note: overallNote.trim(),
          annotations: finalAnnotations,
        }),
      });
      const body = await res.json();
      if (!res.ok || body.error) {
        setWarnText(body.detail || body.error || "提交失败");
      } else {
        onSubmitted();
      }
    } catch {
      setWarnText("提交失败，请检查 Studio 连接后重试。");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <div className="mx-auto max-w-7xl px-4 py-5 sm:px-6">
      {/* Header */}
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0">
          <h1 className="break-words text-lg font-semibold text-slate-100">
            {data.title || "审片与时间轴批注"}
            {data.draft && <span className="ml-2 inline-block rounded-md bg-indigo-500/20 px-2 py-0.5 text-xs text-indigo-200">
              草稿预览{data.timeline_start ? ` · 成片 ${fmtTime(data.timeline_start)} 起` : ""}
            </span>}
          </h1>
          <p className="break-words text-xs text-slate-400">
            视频：{data.video_filename} · 快捷键：<kbd className="rounded bg-slate-800 px-1.5 py-0.5">Space</kbd> 播放/暂停，
            <kbd className="rounded bg-slate-800 px-1.5 py-0.5">I</kbd>/<kbd className="rounded bg-slate-800 px-1.5 py-0.5">O</kbd> 设入出点，
            <kbd className="rounded bg-slate-800 px-1.5 py-0.5">←</kbd>/<kbd className="rounded bg-slate-800 px-1.5 py-0.5">→</kbd> ±1s
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2.5">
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
        <div className="min-w-0 space-y-4 lg:col-span-8">
          {comparison && (
            <div className="flex flex-wrap items-center gap-2 rounded-2xl border border-indigo-400/20 bg-indigo-500/10 p-3 text-xs">
              <span className="mr-auto text-indigo-200">
                较前版 · {changes.length} 处变化
                {comparison.removed_count > 0 && (
                  <span title={comparison.removed_ids?.join("、")}> · 删除 {comparison.removed_count} 镜</span>
                )}
              </span>
              {changes.length > 0 && <>
                <button className="review-chip" aria-pressed={onlyChanges} onClick={() => {
                  setOnlyChanges(!onlyChanges);
                  clearRange();
                  if (!onlyChanges) seekTo(changes[0].out_start);
                }}>只看变化</button>
                <button className="review-chip" onClick={() => {
                  clearRange();
                  seekTo((changes.find((s) => s.out_start > currentTime + 0.05) || changes[0]).out_start);
                }}>
                  下一处 <ArrowRightToLine size={13} />
                </button>
              </>}
              {comparison.available ? (
                <button className="review-chip" aria-pressed={comparing} onClick={() => setComparing(!comparing)}>
                  <PanelsTopLeft size={14} /> 对照前版
                </button>
              ) : <span className="text-slate-400">仅镜头快照可用</span>}
            </div>
          )}
          <div className={`grid items-center gap-2 ${comparing ? "sm:grid-cols-2" : ""}`}>
            <div className="relative overflow-hidden rounded-2xl border border-slate-800 bg-black">
              <video
                ref={videoRef}
                src={`/video?rev=${revision}`}
                controls
                playsInline
                onTimeUpdate={(e) => trackPlayback(e.currentTarget)}
                onPlaying={(e) => { setPlaying(true); trackPlayback(e.currentTarget); }}
                onPause={() => { setPlaying(false); stopAt.current = null; }}
                onWaiting={() => setPlaying(false)}
                onRateChange={(e) => setRate(e.currentTarget.playbackRate)}
                onLoadedMetadata={(e) => setDuration(e.currentTarget.duration || 0)}
                onError={() => setWarnText("预览不可用，请等待 Agent 更新视频。")}
                className="aspect-video w-full"
              />
              {comparing && <span className="pointer-events-none absolute left-2 top-2 rounded bg-indigo-600/90 px-2 py-1 text-xs">当前版</span>}
            </div>
            {comparing && comparison && (
              <ComparisonVideo comparison={comparison} revision={revision} playing={playing}
                currentTime={currentTime} activeShot={activeShot} rate={rate} />
            )}
          </div>

          {shots.length > 0 && (
            <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
              <div className="mb-2 flex flex-wrap items-center justify-between gap-2 text-xs text-slate-400">
                <span className="inline-flex items-center gap-1.5 font-medium text-slate-200">
                  <Film className="h-3.5 w-3.5 text-indigo-400" />
                  镜头时间轴 · 点击选中整镜
                  {changed.size > 0 && <span className="text-teal-300">● 有变化</span>}
                </span>
                <span>
                  当前：{fmtTime(currentTime)}
                  {activeShot ? ` · ${activeShot.id} (${activeShot.label})` : ""}
                </span>
              </div>

              <div className="relative flex h-14 w-full gap-1 overflow-x-auto rounded-xl bg-slate-950 p-1">
                {visibleShots.map((shot) => {
                  const pct = (shot.duration / timelineTotal) * 100;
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
                      className={`group relative flex min-w-16 flex-col justify-center overflow-hidden rounded-lg border px-2 text-left transition ${
                        isSelected
                          ? "border-amber-400 bg-amber-500/25 text-amber-100"
                          : isActive
                            ? "border-indigo-400 bg-indigo-500/30 text-white"
                            : isGod
                              ? "border-purple-500/30 bg-purple-500/15 text-purple-200 hover:bg-purple-500/25"
                              : "border-sky-500/30 bg-sky-500/15 text-sky-200 hover:bg-sky-500/25"
                      }`}
                    >
                      <span className="w-full truncate font-mono text-[11px] font-semibold">
                        {changed.has(shot.id) && <span className="mr-1 text-teal-300">●</span>}
                        {shot.id}
                      </span>
                      <span className="w-full truncate text-[10px] opacity-80">{shot.label}</span>
                    </button>
                  );
                })}
              </div>
              {targetShot && (
                <div className="mt-3 flex flex-wrap items-center gap-2 text-xs">
                  <span className="inline-flex items-center gap-1 text-slate-300">
                    <Camera size={14} className="text-indigo-400" /> {targetShot.id}
                    <span className="text-slate-400">· {targetShot.view_type === "animation" ? "动画" :
                      targetShot.view_type === "god" ? "上帝视角" : targetShot.pov_player || "第一人称"}</span>
                  </span>
                  {targetShot.view_type !== "animation" && alternatives.length > 0 && (
                    <select value="" aria-label="选择替代视角玩家"
                      className="max-w-full rounded-lg border border-indigo-400/40 bg-slate-900 px-2 py-1.5 text-indigo-200"
                      onChange={(e) => quickAction("switch_pov", e.target.value)}>
                      <option disabled value="">换玩家视角…</option>
                      {alternatives.map((p) => (
                        <option key={p.mc_id} value={p.mc_id}>
                          {p.names?.[0] && p.names[0] !== p.mc_id ? `${p.names[0]} · ${p.mc_id}` : p.mc_id}
                        </option>
                      ))}
                    </select>
                  )}
                  {targetShot.view_type !== "god" && targetShot.view_type !== "animation" && (
                    <button className="review-chip" onClick={() => quickAction("god_view")}>换上帝视角</button>
                  )}
                  <button className="review-chip" onClick={() => quickAction("shorten")}>剪短</button>
                  <button className="review-chip" onClick={() => quickAction("remove")}>删掉此镜</button>
                </div>
              )}
            </div>
          )}

          {/* Composer */}
          <div className="rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
            <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
              <button
                type="button"
                onClick={() => { setSelectedShotId(""); setStartSec(Number(currentTime.toFixed(2))); }}
                className="inline-flex items-center gap-1 rounded-lg bg-slate-800 px-2.5 py-1.5 text-slate-200 hover:bg-slate-700"
              >
                <Clock className="h-3.5 w-3.5 text-indigo-400" />
                设起点{startSec !== null && ` (${fmtTime(startSec)})`}
              </button>
              <button
                type="button"
                onClick={() => { setSelectedShotId(""); setEndSec(Number(currentTime.toFixed(2))); }}
                className="inline-flex items-center gap-1 rounded-lg bg-slate-800 px-2.5 py-1.5 text-slate-200 hover:bg-slate-700"
              >
                <Clock className="h-3.5 w-3.5 text-emerald-400" />
                设终点{endSec !== null && ` (${fmtTime(endSec)})`}
              </button>
              {(startSec !== null || endSec !== null) && (
                <span className="inline-flex items-center gap-1 rounded-lg bg-amber-500/15 px-2.5 py-1.5 font-mono text-amber-300">
                  {selectedShotId ? `镜头：${selectedShotId}` : "自选区间"}
                  <button
                    type="button"
                    aria-label="取消选定区间"
                    onClick={clearRange}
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
        <div className="flex min-w-0 flex-col gap-4 lg:col-span-4">
          <div className="flex flex-1 flex-col rounded-2xl border border-slate-800 bg-slate-900/60 p-4">
            <div className="mb-3 flex flex-wrap items-center gap-2 text-xs">
              <button className="review-chip" aria-pressed={!editingSubtitles}
                onClick={() => setEditingSubtitles(false)}>批注清单 ({annotations.length})</button>
              {subtitles.length > 0 && (
                <button className="review-chip" aria-pressed={editingSubtitles}
                  onClick={() => setEditingSubtitles(true)}>字幕校对 ({visibleLines.length})</button>
              )}
              {!editingSubtitles && annotations.length > 0 && (
                <button
                  type="button"
                  onClick={() => setAnnotations([])}
                  className="ml-auto text-xs text-slate-500 hover:text-rose-400"
                >
                  清空
                </button>
              )}
            </div>

            {editingSubtitles ? (
              <SubtitleEditor key={String(onlyChanges)} lines={visibleLines} annotations={annotations} currentTime={currentTime}
                replayLine={replayLine} fmtTime={fmtTime} onEdit={editSubtitle} />
            ) : <div className="flex-1 space-y-2.5 overflow-y-auto pr-1" style={{ maxHeight: "420px" }}>
              {annotations.length === 0 ? (
                <div className="rounded-xl border border-dashed border-slate-800 p-6 text-center text-xs text-slate-500">
                  暂无时间轴批注。点击上方镜头块或在播放器中定位时间点即可添加。
                </div>
              ) : (
                annotations.map((ann) => (
                  <div
                    key={ann.id}
                    onClick={() => seekAnnotation(ann.start_sec)}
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
                        aria-label="删除批注"
                        onClick={(e) => {
                          e.stopPropagation();
                          setAnnotations((prev) => prev.filter((x) => x.id !== ann.id));
                        }}
                        className="rounded p-1 text-slate-500 hover:bg-slate-800 hover:text-rose-400"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                    <p className="break-words text-sm leading-relaxed text-slate-200">{ann.comment}</p>
                  </div>
                ))
              )}
            </div>}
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
