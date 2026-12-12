import type { CodingConfig, CodingReport, CodingRun, History } from '../types/coding';

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const response = await fetch(url, options);
  if (!response.ok) {
    const error = await response.json().catch(() => ({}));
    throw new Error(typeof error.detail === 'string' ? error.detail : error.detail?.[0]?.msg || '请求失败，请稍后重试');
  }
  return response.json();
}

const historyPath = (id: string) => `/api/sessions/${encodeURIComponent(id)}/coding-runs`;
export const runPath = (id: string) => `/api/coding-runs/${encodeURIComponent(id)}`;
export const listRuns = (id: string, signal?: AbortSignal) => request<History>(historyPath(id), { signal });
export const getRun = (id: string, signal: AbortSignal) => request<CodingRun>(runPath(id), { signal });
export const getReport = (id: string, signal: AbortSignal) =>
  request<CodingReport>(runPath(id) + '/report', { signal });
export function startRun(id: string, config: CodingConfig, revision: string) {
  return request<{ run_id: string }>(historyPath(id), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ...config, expected_revision: revision }),
  });
}
