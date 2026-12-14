import { useEffect, useRef, useState } from "react";
import type { ReviewData, ShotSegment } from "../types";

interface ComparisonVideoProps {
  comparison: NonNullable<ReviewData["comparison"]>;
  revision: number;
  currentTime: number;
  activeShot?: ShotSegment;
  playing: boolean;
  rate: number;
}

export function ComparisonVideo({
  comparison, revision, currentTime, activeShot, playing, rate,
}: ComparisonVideoProps) {
  const ref = useRef<HTMLVideoElement>(null);
  const [ready, setReady] = useState(false);
  const [failed, setFailed] = useState(false);
  const previous = comparison.shots.find((s) => s.id === activeShot?.id);

  useEffect(() => {
    const video = ref.current;
    if (!video || !ready) return;
    if (!previous || !activeShot) {
      video.pause();
      return;
    }
    const target = previous.out_start + currentTime - activeShot.out_start;
    const end = Math.max(previous.out_start, previous.out_end - 0.04);
    video.playbackRate = rate;
    if (Math.abs(video.currentTime - Math.min(end, target)) > (playing ? 0.2 : 0.015)) {
      video.currentTime = Math.min(end, target);
    }
    if (playing && target < end) {
      if (video.paused) void video.play().catch(() => {});
    } else {
      video.pause();
    }
  }, [previous, activeShot, playing, currentTime, rate, ready]);

  return (
    <div className="relative overflow-hidden rounded-2xl border border-slate-800 bg-black">
      <video
        ref={ref}
        src={`/video?rev=${revision}&previous=true`}
        muted
        playsInline
        controls
        onLoadedMetadata={() => setReady(true)}
        onError={() => setFailed(true)}
        className="aspect-video w-full"
      />
      <span className="pointer-events-none absolute left-2 top-2 rounded bg-slate-950/85 px-2 py-1 text-xs text-slate-200">
        前版 · {comparison.video_filename}
      </span>
      {(failed || !previous) && (
        <div className="pointer-events-none absolute inset-0 grid place-items-center bg-slate-950/90 text-sm text-slate-400">
          {failed ? "前版视频已不可用" : "新增镜头 · 前版无对应画面"}
        </div>
      )}
    </div>
  );
}
