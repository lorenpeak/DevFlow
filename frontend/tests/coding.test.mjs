import test, { after } from 'node:test';
import assert from 'node:assert/strict';
import { createServer } from 'vite';
import { createElement } from 'react';
import { renderToStaticMarkup } from 'react-dom/server';

const vite = await createServer({ server: { middlewareMode: true, hmr: false, watch: null }, appType: 'custom' });
after(() => vite.close());
const { default: Console } = await vite.ssrLoadModule('/src/components/v2/CodingConsole.tsx');
function render(report) {
  const run = { id: '123456789', status: 'SUCCESS', job_status: 'completed', recent_events: [],
    tasks: [{ id: 'task', order_index: 1, title: '登录', retries: 0,
      status: 'PASSED', verification_level: 'BUILD_ONLY' }] };
  return renderToStaticMarkup(createElement(Console, { run, report, connection: '', select() {} }));
}

test('renders older runs without metrics', () => {
  const html = render(undefined);
  assert.match(html, /仅构建/);
  assert.doesNotMatch(html, /首次通过|有测试通过/);
});
test('separates task success from requirement evidence', () => {
  const html = render({ metrics: { first_pass: 1, coding_tasks: 1, retried: 0, seconds: 2 },
    coverage: { verified: 0, total: 2 } });
  assert.match(html, /首次通过 1\/1/);
  assert.match(html, /具名测试证据 0\/2/);
  assert.doesNotMatch(html, /重试恢复/);
});

const { startRun, resumeRun } = await vite.ssrLoadModule('/src/services/codingApi.ts');

test('concurrent starts and a lost response reuse one key, a new action gets a fresh one', async t => {
  const keys = [];
  t.mock.method(globalThis, 'fetch', async (_, options) => {
    keys.push(options.headers['Idempotency-Key']);
    if (keys.length === 1) throw new TypeError('connection lost');
    return Response.json({ run_id: 'run' });
  });
  const start = () => startRun('s', { path: 'project', mode: 'update' }, 'v1');
  const results = await Promise.all([start(), start()]);
  assert.equal(results[0].run_id, results[1].run_id);
  assert.equal(keys.length, 2);
  assert.ok(keys[0]);
  assert.equal(keys[0], keys[1]);
  await start();
  assert.notEqual(keys[0], keys[2]);
});

test('a rejected checkpoint is not retried', async t => {
  const post = t.mock.method(globalThis, 'fetch', async (_, options) => {
    assert.ok(options.headers['Idempotency-Key']);
    return Response.json({ detail: '版本过期' }, { status: 409 });
  });
  await assert.rejects(resumeRun('r', 't', 'retry', 'rev'), /版本过期/);
  assert.equal(post.mock.callCount(), 1);
});

test('a source change moves the recheck marker to the actual task', async () => {
  const { applyProgress } = await vite.ssrLoadModule('/src/hooks/useCodingRun.ts');
  const previous = { cursor: 0, recent_events: [], tasks: [], status: 'PENDING',
    start_index: 2, resume_action: 'continue' };
  const next = applyProgress(previous, { seq: 1, event_type: 'PLAN_RESTORED',
    payload: { action: 'recheck_and_resume', start_index: 1 } });
  assert.equal(next.start_index, 1);
  assert.equal(next.resume_action, 'recheck_and_resume');
});
