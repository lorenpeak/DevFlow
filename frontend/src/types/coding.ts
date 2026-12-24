export type CodingConfig = {
  mode: 'create' | 'update';
  path: string;
  planner: 'simple' | 'llm';
  strategy: 'skeleton-first';
  executor: 'codex' | 'claude';
  max_tasks: number;
  max_attempts: number;
};

export type Source = {
  prd_version: number;
  api_doc_version: number;
  prompts_version: number;
  source_revision: string;
};
export type RunStatus = 'PENDING' | 'PLANNING' | 'RUNNING' | 'PAUSED' | 'SUCCESS' | 'FAILED' | 'CANCELED';
export type ResumeAction = 'recheck' | 'recheck_and_resume' | 'retry' | 'continue';
export type Preflight = {
  ready: boolean;
  checks: { code: string; status: 'ok' | 'warning' | 'error'; message: string }[];
};
export type RunInfo = CodingConfig & Source & {
  id: string;
  parent_run_id?: string;
  resume_action?: ResumeAction;
  start_index?: number;
  plan_pinned?: boolean;
  created_at: string;
  status: RunStatus;
  job_status: 'pending' | 'running' | 'completed' | 'failed';
  error_message?: string;
};
export type History = { runs: RunInfo[]; readiness: Source & { ready: boolean; issues: string[] } };
export type CodingTask = {
  verification_level?: 'VERIFIED' | 'BUILD_ONLY' | 'COMMAND_ONLY' | 'BASIC_ONLY' | 'NOT_RUN' | 'FAILED' | 'INHERITED';
  id: string;
  source_task_id?: string;
  verification_commands?: string[];
  preflight?: Preflight;
  diagnostic?: { code: string; message: string; stage: string; retryable: boolean };
  order_index: number;
  title: string;
  status: 'PENDING' | 'RUNNING' | 'REVIEWING' | 'PASSED' | 'FAILED' | 'SKIPPED';
  review_summary?: string;
  verification_summary?: string;
  attempts: number;
  retries: number;
};
export type GitState = {
  is_repository: boolean;
  branch?: string;
  head?: string;
  dirty: boolean;
  diff_summary: string;
  affected_files: string[];
  files_truncated: boolean;
};
export type Progress = {
  seq: number;
  event_type: string;
  created_at: string;
  task_id?: string;
  message: string;
  payload: { attempt?: number; items?: CodingTask[]; summary?: string; kind?: string; commands?: string[];
    ready?: boolean; checks?: Preflight['checks']; start_index?: number; action?: ResumeAction };
};
export type CodingRun = RunInfo & {
  tasks: CodingTask[];
  cursor: number;
  recent_events: Progress[];
  git: { before?: GitState; after?: GitState };
  report_ready: boolean;
  artifact_error?: string;
};
export type CodingFrame =
  | { type: 'snapshot' | 'done'; run: CodingRun }
  | ({ type: 'progress' } & Progress);
export type CodingReport = {
  report: string;
  coverage?: { total?: number; verified?: number };
  metrics?: { seconds?: number | null; coding_tasks?: number; first_pass?: number; retried?: number;
    recovered?: number; context_tokens_estimate?: number };
  verification_logs: {
    task_id: string;
    title: string;
    status: CodingTask['status'];
    attempts: {
      attempt: number; content: string; kind: string; executor_success?: boolean | null;
      executor_exit_code?: number | null; diagnostic?: CodingTask['diagnostic'] | null;
    }[];
    inherited?: { run_id: string; task_id: string; kind: string; content: string } | null;
    preflight?: Preflight;
    source_task_id?: string;
  }[];
};

export function versions(source: Source) {
  return `PRD v${source.prd_version ?? '—'} · 接口 v${source.api_doc_version ?? '—'} · 提示词 v${source.prompts_version ?? '—'}`;
}
