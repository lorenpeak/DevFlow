import { useEffect, useRef, useState, type ReactNode } from 'react';
import { CheckCircle2, Circle, CircleDashed, XCircle, FileText, GitBranch, Loader2, SkipForward, TerminalSquare } from 'lucide-react';
import ReactMarkdown from 'react-markdown';
import type { CodingReport, CodingRun, CodingTask, GitState, Progress, RunStatus } from '../../types/coding';
import { versions } from '../../types/coding';
import { EnvironmentChecks } from './CodingRecovery';

type State = CodingTask['status'] | RunStatus;
export const statusText: Record<State, string> = {
  PENDING: '等待中', PLANNING: '规划中', RUNNING: '执行中', REVIEWING: '验收中', PAUSED: '待继续',
  PASSED: '已通过', SUCCESS: '已完成', FAILED: '失败', SKIPPED: '已跳过', CANCELED: '已取消',
};

function Badge({ status }: { status: State }) {
  const passed = status === 'PASSED' || status === 'SUCCESS';
  const active = ['RUNNING', 'REVIEWING', 'PLANNING'].includes(status);
  const Icon = passed ? CheckCircle2 : active ? Loader2 : status === 'FAILED' ? XCircle
    : status === 'SKIPPED' ? SkipForward : status === 'PENDING' ? CircleDashed : Circle;
  const color = passed ? 'text-emerald-700 bg-emerald-50' : active ? 'text-sky-700 bg-sky-50'
    : status === 'FAILED' ? 'text-rose-700 bg-rose-50' : status === 'PAUSED' ? 'text-amber-800 bg-amber-50' : 'text-slate-500 bg-slate-100';
  return <span title={status} className={'inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-xs font-medium ' + color}>
    <Icon size={13} className={active ? 'animate-spin' : ''} />{statusText[status]}
  </span>;
}

function GitView({ label, git }: { label: string; git?: GitState }) {
  return (
    <section className="space-y-2 border-b border-slate-100 pb-4 last:border-none">
      <div className="flex items-center gap-2 font-semibold"><GitBranch size={16} /> {label}</div>
      {!git ? <p className="text-slate-500">快照尚未生成</p> : !git.is_repository ? <p className="text-slate-500">此目录没有 Git 仓库</p> : (
        <>
          <p>{git.branch || '分离的 HEAD'} {git.head?.slice(0, 8)} · {git.dirty ? '工作区有变更' : '工作区干净'}</p>
          {git.dirty && <pre className="overflow-auto rounded-lg bg-slate-50 p-3 text-xs leading-5">{git.diff_summary}</pre>}
          <ul className="break-all font-mono text-xs leading-6 text-slate-600">
            {git.affected_files.map((name) => <li key={name}>{name}</li>)}
            {git.files_truncated && <li>仅列出部分变更文件</li>}
          </ul>
        </>
      )}
    </section>
  );
}

function LogLine({ event, task }: { event: Progress; task?: CodingTask }) {
  const kind = event.event_type;
  const review = kind.includes('VERIFICATION') || kind.startsWith('REVIEW');
  const failure = kind.includes('FAILED') || kind === 'FAILURE_DIAGNOSED' || event.message === 'FAILED';
  const accent = failure ? 'text-rose-300' : review ? 'text-amber-300' : kind === 'EXECUTOR_OUTPUT' ? 'text-sky-300' : 'text-emerald-300';
  const source = review ? '验收' : kind === 'EXECUTOR_OUTPUT' ? '执行' : '流程';
  return (
    <div className="flex items-baseline gap-2 py-0.5">
      <span className="hidden shrink-0 tabular-nums text-slate-400 sm:block">{event.created_at.slice(11, 19)}</span>
      <span className={'shrink-0 ' + accent}>{source}{task && ' / ' + task.order_index}</span>
      <span className="min-w-0 whitespace-pre-wrap break-all">
        {!kind.endsWith('_OUTPUT') && <span className="text-slate-400">{kind} </span>}
        {event.message} {event.payload.summary}
      </span>
    </div>
  );
}

const tabs = [
  { name: '实时日志', icon: TerminalSquare }, { name: '验收记录', icon: CheckCircle2 },
  { name: '运行报告', icon: FileText }, { name: 'Git 变更', icon: GitBranch },
];

export default function CodingConsole({ run, report, connection, controls, select }: {
  run: CodingRun; report?: CodingReport; connection: string;
  controls?: ReactNode; select: (id: string) => void;
}) {
  const [focus, setFocus] = useState('');
  const [tab, setTab] = useState(0);
  const log = useRef<HTMLDivElement>(null);
  const follow = useRef(true);
  const task = run.tasks.find((t) => t.id === focus);
  const passed = run.tasks.filter((t) => t.status === 'PASSED').length;
  const visible = run.recent_events.filter((e) => !focus || e.task_id === focus);
  const finished = run.job_status === 'completed' || run.job_status === 'failed';

  useEffect(() => {
    follow.current = true;
  }, [tab, focus]);
  useEffect(() => {
    if (log.current && follow.current) log.current.scrollTop = log.current.scrollHeight;
  }, [run.cursor, tab, focus]);

  return (
    <div className="overflow-hidden rounded-xl border border-slate-200 bg-white shadow-sm">
      <div className="flex flex-wrap items-center justify-between gap-3 border-b border-slate-200 px-5 py-4">
        <div className="min-w-0">
          <div className="flex flex-wrap items-center gap-2.5">
            <h2 className="font-mono text-sm font-semibold" title={run.id}>Run {run.id.slice(0, 8)}</h2>
            <Badge status={run.status} />
            {run.parent_run_id && <button className="text-xs text-sky-700 hover:underline"
              onClick={() => select(run.parent_run_id!)}>查看原 Run {run.parent_run_id.slice(0, 8)}</button>}
            <span className="text-xs text-slate-500" title={run.source_revision}>{versions(run)}</span>
          </div>
          <p className="mt-1.5 break-all font-mono text-xs text-slate-500">{run.path}</p>
          {report?.metrics?.coding_tasks != null && (
            <div className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs text-slate-600">
              {report.metrics.seconds != null && <span>耗时 {report.metrics.seconds} 秒</span>}
              {!!report.metrics.coding_tasks && <span>首次通过 {report.metrics.first_pass}/{report.metrics.coding_tasks}</span>}
              {!!report.metrics.retried && <span>重试恢复 {report.metrics.recovered}/{report.metrics.retried}</span>}
              {!!report.coverage?.total && <span>具名测试证据 {report.coverage.verified}/{report.coverage.total}</span>}
              {!!report.metrics.context_tokens_estimate && <span>上下文约 {report.metrics.context_tokens_estimate} tokens</span>}
            </div>
          )}
        </div>
        <div className="text-right text-xs text-slate-500">
          <p className="font-mono text-slate-700">{run.resume_action === 'recheck' ? '仅复验' : run.parent_run_id ? '按原计划续跑' : run.mode} · {run.planner} · {run.strategy} · {run.executor}</p>
          <p className="mt-1">{new Date(run.created_at).toLocaleString('zh-CN', { hour12: false })}</p>
        </div>
      </div>
      {(run.error_message || run.artifact_error) && <p className="break-all border-b border-rose-100 bg-rose-50 px-5 py-3 text-sm text-rose-700">
        {run.error_message || run.artifact_error}
      </p>}
      {controls}
      <div className="grid min-w-0 lg:grid-cols-[19rem_minmax(0,1fr)]">
        <aside className="min-w-0 border-b border-slate-200 lg:border-b-0 lg:border-r">
          <div className="px-4 py-3">
            <button type="button" onClick={() => setFocus('')} className="flex w-full items-center justify-between py-1 text-sm font-semibold">
              <span>串行任务</span>
              <span className="text-xs font-normal text-slate-500">{passed} / {run.tasks.length} 通过</span>
            </button>
            <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-slate-100">
              <div className="h-full bg-emerald-500 transition-all" style={{ width: 100 * passed / Math.max(1, run.tasks.length) + '%' }} />
            </div>
          </div>
          {!run.tasks.length && <div className="px-4 py-5 text-sm text-slate-500">{finished ? '未生成任务计划' : '正在生成计划…'}</div>}
          <ol className="divide-y divide-slate-100 border-t border-slate-100">
            {run.tasks.map((item) => (
              <li key={item.id}>
                <button onClick={() => setFocus(item.id === focus ? '' : item.id)} aria-pressed={item.id === focus}
                  className={'w-full border-l-2 px-4 py-3 text-left hover:bg-slate-50 ' + (item.id === focus ? 'border-sky-500 bg-sky-50/70' : 'border-transparent')}>
                  <div className="flex items-start gap-2 text-sm">
                    <span className="mt-0.5 font-mono text-xs text-slate-400">{String(item.order_index).padStart(2, '0')}</span>
                    <span className="break-words font-medium leading-5">{item.title}</span>
                  </div>
                  <div className="mt-2 flex flex-wrap items-center gap-2 pl-5 text-xs text-slate-500">
                    <Badge status={item.status} />
                    {item.status === 'PASSED' && item.verification_level && (
                      <span className={item.verification_level === 'VERIFIED' ? 'text-emerald-700' : 'text-amber-700'}>
                        {({ VERIFIED: '有测试通过', BUILD_ONLY: '仅构建', COMMAND_ONLY: '命令通过，测试数未知',
                          BASIC_ONLY: '仅基础检查', FAILED: '', NOT_RUN: '', INHERITED: '' })[item.verification_level]}
                      </span>
                    )}
                    {item.source_task_id && !item.attempts && item.status === 'PASSED' ? '已沿用'
                      : item.order_index === run.start_index && run.resume_action?.startsWith('recheck')
                        ? '独立复验' : '重试 ' + item.retries + ' 次'}
                  </div>
                  {item.review_summary && <p className="mt-1.5 break-all pl-5 text-xs leading-5 text-slate-500">{item.review_summary}</p>}
                </button>
              </li>
            ))}
          </ol>
        </aside>
        <section className="min-w-0">
          <div className="flex items-center gap-4 overflow-x-auto border-b border-slate-200 px-4">
            {tabs.map(({ name, icon: Icon }, i) => (
              <button key={name} onClick={() => setTab(i)} aria-pressed={tab === i}
                className={'flex shrink-0 items-center gap-1.5 border-b-2 py-3 text-sm font-medium ' + (tab === i ? 'border-sky-600 text-sky-700' : 'border-transparent text-slate-500 hover:text-slate-700')}>
                <Icon size={15} /> {name}
              </button>
            ))}
          </div>
          {tab < 2 && (
            <div className="flex items-center justify-between gap-3 px-4 py-2 text-xs text-slate-500">
              {task ? <button onClick={() => setFocus('')} className="text-sky-700">任务 {task.order_index} ×　显示全部</button>
                : <span>{tab === 0 ? '最近 300 条 · UTC' : '按任务与尝试次数排列'}</span>}
              <span className="inline-flex items-center gap-1.5">
                <span className={'h-1.5 w-1.5 rounded-full ' + (connection === 'live' ? 'bg-emerald-500' : 'bg-slate-400')} />
                {run.status === 'PAUSED' ? '等待继续' : finished ? '执行结束' : connection === 'retry' ? '正在重连' : '实时同步'}
              </span>
            </div>
          )}
          {tab === 0 && (
            <div ref={log} onScroll={(e) => {
              const node = e.currentTarget;
              follow.current = node.scrollHeight - node.scrollTop - node.clientHeight < 50;
            }} className="h-[26rem] overflow-auto bg-slate-950 p-4 font-mono text-xs leading-5 text-slate-200" style={{ scrollBehavior: 'auto' }}>
              {visible.map((e) => <LogLine key={e.seq} event={e} task={run.tasks.find((t) => t.id === e.task_id)} />)}
              {!visible.length && <p className="text-slate-400">暂无日志</p>}
            </div>
          )}
          {tab === 1 && (
            <div className="h-[26rem] space-y-4 overflow-auto p-4 text-sm">
              {report ? report.verification_logs.filter((entry) => !focus || entry.task_id === focus).map((entry) => (
                <div key={entry.task_id}>
                  <div className="flex items-center justify-between gap-2 font-medium"><span>{entry.title}</span><Badge status={entry.status} /></div>
                  <EnvironmentChecks value={entry.preflight} />
                  {entry.inherited && <div className="mt-2 space-y-1 text-xs text-slate-600">
                    <button className="text-sky-700 hover:underline" onClick={() => select(entry.inherited!.run_id)}>
                      沿用 Run {entry.inherited.run_id.slice(0, 8)} 的{entry.inherited.kind === 'recheck' ? '独立复验' : '验收'}结果
                    </button>
                    {entry.inherited.content && <pre className="whitespace-pre-wrap break-all rounded-lg bg-slate-950 p-3 leading-5 text-slate-200">{entry.inherited.content}</pre>}
                  </div>}
                  {!entry.attempts.length && !entry.inherited && <p className="mt-2 text-xs text-slate-500">
                    {entry.status === 'PASSED' && entry.source_task_id ? '沿用上次通过结果，完整日志见原 Run' : '未执行验收命令'}
                  </p>}
                  {entry.attempts.map((attempt) => (
                    <div key={attempt.attempt}>
                      <p className="mb-1 mt-2 text-xs text-slate-500">
                        {attempt.kind === 'recheck' ? '独立复验 · 未调用编码器' : '第 ' + attempt.attempt + ' 次尝试'}
                        {attempt.executor_exit_code != null && ' · 执行器退出码 ' + attempt.executor_exit_code}
                        {attempt.executor_success === false && ' · 验收命令未执行'}
                      </p>
                      {attempt.diagnostic && <p className="mb-2 text-xs leading-5 text-amber-800">{attempt.diagnostic.message}</p>}
                      <pre className="whitespace-pre-wrap break-all rounded-lg bg-slate-950 p-3 text-xs leading-5 text-slate-200">{attempt.content || '未执行验收命令，请查看任务摘要。'}</pre>
                    </div>
                  ))}
                </div>
              )) : (
                <div className="space-y-3">
                  <p className="text-xs text-slate-600">{finished ? '暂无完整验收记录' : '显示每项任务最近一次验收的末尾输出。执行结束后可查看完整记录。'}</p>
                  {run.tasks.filter(t => (!focus || t.id === focus) && t.status !== 'PENDING').map(t => (
                    <div key={t.id} className="space-y-1.5">
                      <div className="flex items-center justify-between gap-2 font-medium"><span>{t.title}</span><Badge status={t.status} /></div>
                      <EnvironmentChecks value={t.preflight} />
                      {t.review_summary && <p className="text-xs leading-5 text-slate-600">{t.review_summary}</p>}
                      {t.verification_summary && <pre className="whitespace-pre-wrap break-all rounded-lg bg-slate-950 p-3 text-xs leading-5 text-slate-200">{t.verification_summary}</pre>}
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
          {tab === 2 && <div className="h-[28rem] overflow-auto break-words p-5 text-sm leading-6 text-slate-700">
            {report ? <div className="[&_h1]:mb-3 [&_h1]:text-lg [&_h1]:font-semibold [&_h2]:mb-1 [&_h2]:mt-5 [&_h2]:font-semibold [&_h3]:my-2 [&_h3]:font-medium [&_li]:ml-5 [&_li]:list-disc [&_pre]:whitespace-pre-wrap">
              <ReactMarkdown skipHtml disallowedElements={['img']}>{report.report}</ReactMarkdown>
            </div> : finished ? '暂无可用报告' : '运行结束后，将在此展示 report.md。'}
          </div>}
          {tab === 3 && <div className="h-[28rem] space-y-4 overflow-auto p-5 text-sm">
            <GitView label="执行前" git={run.git.before} /><GitView label="执行后" git={run.git.after} />
          </div>}
        </section>
      </div>
    </div>
  );
}
