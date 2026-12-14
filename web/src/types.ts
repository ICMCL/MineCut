export type StudioMode = "idle" | "review";

export interface PlayerRecord {
  mc_id: string;
  uuid: string;
  names: string[];
}

export interface ShotSegment {
  id: string;
  label: string;
  view_type: "pov" | "god" | string;
  pov_player: string;
  note: string;
  out_start: number;
  out_end: number;
  duration: number;
}

export interface AnnotationItem {
  id: string;
  start_sec: number;
  end_sec: number;
  shot_id?: string;
  category: string;
  comment: string;
  action?: "switch_pov" | "subtitle" | "shorten" | "remove" | "god_view";
  player?: string;
  source_id?: string;
  subtitle_id?: string;
  text?: string;
}

export interface SubtitleLine {
  id?: string;
  source_id?: string;
  shot_id?: string;
  text: string;
  start: number;
  end: number;
  nickname?: string;
  mc_id?: string;
  speaker?: string;
}

export interface ReviewData {
  title: string;
  preview_id?: string;
  draft?: boolean;
  timeline_start?: number;
  video_filename: string;
  players: PlayerRecord[];
  shots: ShotSegment[];
  subtitles?: SubtitleLine[];
  comparison?: {
    video_filename: string;
    available: boolean;
    changed_ids: string[];
    removed_count: number;
    removed_ids?: string[];
    shots: Pick<ShotSegment, "id" | "out_start" | "out_end">[];
  };
  existing_annotations: AnnotationItem[];
  overall_note: string;
}

export interface StudioStateResponse {
  mode: StudioMode;
  revision: number;
  message: string;
  updated_at: string;
  submission_seq: number;
  data: ReviewData | Record<string, unknown>;
}
