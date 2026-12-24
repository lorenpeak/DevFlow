import { useEffect, useState } from 'react';
import { getReport, getRun, runPath } from '../services/codingApi';
import type { CodingFrame, CodingReport, CodingRun, CodingTask, Progress } from '../types/coding';
import { readSse } from '../utils/jobStream';

const taskStates: Partial<Record<string, CodingTask['status']>> = {
  TASK_STARTED: 'RUNNING', TASK_ATTEMPT_STARTED: 'RUNNING', REVIEW_STARTED: 'REVIEWING',
  TASK_SKIPPED: 'SKIPPED', TASK_ATTEMPT_PASSED: 'PASSED',
};

export function applyProgress(run: CodingRun, event: Progress): CodingRun {
  if (event.seq <= run.cursor) return run;
  const { event_type: kind, payload } = event;
  const next: CodingRun = {
    ...run,
    cursor: event.seq,
    recent_events: [...run.recent_events.slice(-299), event],
  };
  if (['PLANNING_STARTED', 'PLAN_RESTORED'].includes(kind) && run.status === 'PENDING') next.status = 'PLANNING';
  if (kind === 'PLAN_RESTORED') {
    next.start_index = payload.start_index;
    next.resume_action = payload.action ?? run.resume_action;
  }
  if (kind === 'PLAN_CREATED' && !run.tasks.length) next.tasks = payload.items ?? [];
  if (kind === 'RUN_STARTED' && ['PENDING', 'PLANNING'].includes(run.status)) next.status = 'RUNNING';
  if (kind === 'RUN_PAUSED') next.status = 'PAUSED';
  if (event.task_id) {
    next.tasks = run.tasks.map((t) => {
      if (t.id !== event.task_id) return t;
      // A snapshot can already include a just-committed transition whose notification
      // was still in flight. Keep terminal states and newer attempts when replaying it.
      if (['PASSED', 'FAILED', 'SKIPPED'].includes(t.status) || (payload.attempt ?? t.attempts) < t.attempts) return t;
      if (kind === 'PREFLIGHT_FINISHED') {
        return { ...t, preflight: { ready: !!payload.ready, checks: payload.checks ?? [] } };
      }
      if (kind === 'PREFLIGHT_FAILED' || kind === 'FAILURE_DIAGNOSED') return { ...t, review_summary: event.message };
      if (kind === 'VERIFICATION_OUTPUT') {
        return { ...t, verification_summary: ((t.verification_summary ?? '') + event.message + '\n').slice(-8192) };
      }
      if (t.status === 'REVIEWING' && (kind === 'TASK_STARTED' ||
          (kind === 'TASK_ATTEMPT_STARTED' && payload.attempt === t.attempts))) return t;
      const status = kind === 'TASK_FINISHED' ? event.message as CodingTask['status'] : taskStates[kind] ?? t.status;
      const attempts = kind === 'TASK_ATTEMPT_STARTED' ? payload.attempt ?? t.attempts : t.attempts;
      return { ...t, status, attempts, retries: Math.max(0, attempts - 1),
        verification_summary: attempts > t.attempts ? '' : t.verification_summary,
        review_summary: kind === 'REVIEW_FINISHED' ? payload.summary : t.review_summary };
    });
  }
  return next;
}

export function useCodingRun(id: string, refresh: number, onFinish: () => void) {
  const [run, setRun] = useState<CodingRun>();
  const [report, setReport] = useState<CodingReport>();
  const [notice, setNotice] = useState('');
  const [connection, setConnection] = useState<'connecting' | 'live' | 'retry' | 'closed'>('connecting');

  useEffect(() => {
    setRun(undefined);
    setReport(undefined);
    setNotice('');
    setConnection('connecting');
    if (!id) return;
    const controller = new AbortController();
    const { signal } = controller;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let delay = 800;
    let finished = false;

    const finish = async (current: CodingRun) => {
      if (signal.aborted) return;
      finished = true;
      setRun(current);
      setConnection('closed');
      setNotice('');
      onFinish();
      if (current.report_ready) {
        try {
          const result = await getReport(id, signal);
          if (!signal.aborted) setReport(result);
        } catch (e) {
          if (!signal.aborted) setNotice(e instanceof Error ? e.message : '报告读取失败');
        }
      }
    };

    async function connect() {
      try {
        for await (const event of readSse<CodingFrame>(runPath(id) + '/stream', signal)) {
          if (signal.aborted) return;
          if (event.type === 'done') {
            await finish(event.run);
            return;
          }
          if (event.type === 'snapshot') {
            setRun(event.run);
            setNotice('');
            setConnection('live');
            delay = 800;
          } else if (event.type === 'progress') {
            setRun((previous) => previous && applyProgress(previous, event));
          }
        }
      } catch (e) {
        if (signal.aborted) return;
        setNotice(e instanceof Error ? e.message : '暂时无法连接');
      }
      if (finished || signal.aborted) return;
      setConnection('retry');
      // Unexpected EOF and transport errors both require a fresh snapshot.
      try {
        const current = await getRun(id, signal);
        if (signal.aborted) return;
        if (['completed', 'failed'].includes(current.job_status)) return finish(current);
        setRun(current);
      } catch { /* The next stream request also carries a complete snapshot. */ }
      if (!signal.aborted) {
        timer = setTimeout(connect, delay);
        delay = Math.min(10000, delay * 2);
      }
    }
    void connect();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [id, refresh, onFinish]);
  return { run: run?.id === id ? run : undefined, report: run?.id === id ? report : undefined, connection, notice };
}
