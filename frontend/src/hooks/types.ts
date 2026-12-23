export type ProgressEvent = {
  stage: string;
  progress: number;
  status: string;
  index_status: string | null;
  done: boolean;
};

export type Source = {
  source_type?: string;
  chunk_id: string;
  meeting_id: string;
  content: string;
  meeting_name: string;
  speaker_id: string | null;
  start_time: number | null;
  end_time: number | null;
  audio_task_id?: string;
  task_id?: string;
  line_start?: number;
  line_end?: number;
};

export type AudioLocation = { taskId: string; start?: number; line?: number; segmentIndex?: number };

export type Answer = {
  status: string;
  answer: string;
  sources: Source[];
  message?: string;
  evidence_reason?: string | null;
  effective_question?: string;
  turn_id?: string;
  created_at?: number;
};

export type Turn = {
  turn_id: string;
  meeting_id: string;
  meeting_ids?: string[] | null;
  task_id?: string | null;
  question: string;
  status: string;
  answer: string;
  sources: Source[];
  evidence_reason?: string | null;
  effective_question?: string;
  created_at: number;
  message?: string;
};

export type RecentTask = {
  task_id: string;
  meeting_id: string;
  status: string;
  stage: string;
  progress: number;
  index_status: string | null;
  error?: string | null;
  created_at: number;
  updated_at: number;
};

export type Meeting = {
  meeting_id: string;
  meeting_name: string;
  status?: string;
  updated_at?: string;
  archived?: boolean;
  starred?: boolean;
  tags?: string[];
};

export type ActionItem = {
  item_id: string;
  meeting_id: string;
  title: string;
  owner: string;
  due_date: string;
  status: string;
  source_segments: number[];
  source_task_id?: string | null;
  group_id?: string;
  created_at: number;
  updated_at: number;
};

export type ActionCounts = { total: number; pending: number; in_progress: number; done: number; overdue: number };

export type ActionSummary = {
  totals: ActionCounts;
  owners: (ActionCounts & { owner: string })[];
  meetings: (ActionCounts & { meeting_id: string })[];
  linked_groups: (ActionCounts & { group_id: string; title: string; meeting_ids: string[] })[];
};

export type ActionEventValues = Pick<ActionItem, "title" | "owner" | "due_date" | "status" | "group_id">;

export type ActionProgress = {
  items: ActionItem[];
  counts?: { total: number; pending: number; in_progress: number; done: number };
  events: {
    event_id: string;
    item_id: string;
    status: string;
    note: string;
    change_kind: string;
    created_at: number;
    details?: { actor: string; before: ActionEventValues | null; after: ActionEventValues | null } | null;
  }[];
};

export type SavedSession = {
  token: string;
  access: "account" | "token";
  authName: string;
  scoped: boolean;
};
