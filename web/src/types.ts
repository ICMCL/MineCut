export type StudioMode = "idle" | "review";

export interface PlayerRecord {
  mc_id: string;
  uuid: string;
  names: string[];
  avatar_path: string;
  replay_zip?: string;
  pov_video?: string;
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
}

export interface ReviewData {
  project_dir: string;
  title: string;
  video_path: string;
  video_filename: string;
  players: PlayerRecord[];
  shots: ShotSegment[];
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
