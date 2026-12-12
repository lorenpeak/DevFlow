import type { PrdReviewResult, RunSummary } from '../types';
import type { JobSnapshotEvent, JobStreamHandlers } from '../types/job';
import { StreamError } from '../services/api';

type GenerationFrame =
  | JobSnapshotEvent
  | { type: 'error'; message?: string; code?: string; request_id?: string }
  | { type: 'chunk' | 'text_delta'; content: string }
  | { type: 'phase'; phase: string }
  | { type: 'review'; content: PrdReviewResult }
  | ({ type: 'run_summary' } & RunSummary)
  | ({ type: 'done' } & Record<string, unknown>);

/** Both generation and coding use single-line JSON SSE data frames. */
export async function* readSse<T>(url: string, signal?: AbortSignal): AsyncGenerator<T> {
  const response = await fetch(url, { signal });

  if (!response.ok) {
    const err = await response.json().catch(() => ({ detail: 'Request failed' }));
    throw new StreamError(typeof err.detail === 'string' ? err.detail : 'Request failed');
  }

  if (!response.body) throw new StreamError('响应缺少事件流');
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;

      buffer += decoder.decode(value, { stream: true });
      const lines = buffer.split('\n');
      buffer = lines.pop() ?? '';

      for (const line of lines) {
        if (!line.startsWith('data: ')) continue;
        const data = line.slice(6).trim();
        if (data === '[DONE]') return;
        yield JSON.parse(data) as T;
      }
    }
  } finally {
    await reader.cancel().catch(() => {});
  }
}

export async function readJobStream(
  jobId: string,
  handlers: JobStreamHandlers,
  signal?: AbortSignal,
): Promise<unknown> {
  let result: unknown = null;
  let streamError: StreamError | null = null;

  for await (const event of readSse<GenerationFrame>(`/api/jobs/${jobId}/stream`, signal)) {
    if (event.type === 'error') {
      streamError = new StreamError(
        event.message || 'Request failed',
        event.code,
        event.request_id,
      );
      continue;
    }
    if (event.type === 'snapshot') {
      handlers.onSnapshot?.(event);
      continue;
    }
    if (event.type === 'chunk' || event.type === 'text_delta') {
      handlers.onChunk?.(event.content);
    } else if (event.type === 'phase') {
      handlers.onPhase?.(event.phase);
    } else if (event.type === 'review') {
      handlers.onReview?.(event.content);
    } else if (event.type === 'run_summary') {
      const { type: _type, ...summary } = event;
      handlers.onRunSummary?.(summary);
    } else if (event.type === 'done') {
      result = event;
    }
  }

  if (streamError) throw streamError;
  return result;
}
