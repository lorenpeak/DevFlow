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
