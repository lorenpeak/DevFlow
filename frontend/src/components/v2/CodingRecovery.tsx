import { AlertCircle, CheckCircle2, ClipboardCheck, CornerDownRight, Play, RotateCw, ShieldCheck } from 'lucide-react';
import type { CodingRun, Preflight, ResumeAction } from '../../types/coding';

export function EnvironmentChecks({ value }: { value?: Preflight }) {
  if (!value?.checks?.length) return null;
  return <ul className="flex flex-wrap gap-x-4 gap-y-1.5 text-xs leading-5">
    {value.checks.map(({ status, message, code }) => {
      const Icon = status === 'ok' ? CheckCircle2 : AlertCircle;
      return <li key={code} className={'flex min-w-0 items-start gap-1.5 break-words ' +
        (status === 'error' ? 'text-rose-700' : status === 'warning' ? 'text-amber-700' : 'text-emerald-700')}>
        <Icon size={14} className="mt-0.5 shrink-0" /><span>{message}</span>
      </li>;
    })}
  </ul>;
}

const button = 'inline-flex min-h-9 items-center justify-center gap-1.5 rounded-lg border px-3 py-2 text-xs font-medium disabled:cursor-not-allowed disabled:opacity-50';
const primary = button + ' border-sky-700 bg-sky-700 text-white hover:bg-sky-800';
const secondary = button + ' border-slate-200 bg-white text-slate-700 hover:bg-slate-50';

export default function CodingRecovery({ run, busy, current, newer, select, onResume }: {
  run: CodingRun;
  busy: boolean;
  current: boolean;
  newer?: string;
  select: (id: string) => void;
  onResume: (action: ResumeAction, taskId: string) => void;
}) {
  const task = run.tasks.find(t => t.status !== 'PASSED');
  const paused = run.status === 'PAUSED';
  if (!task || !['failed', 'completed'].includes(run.job_status)
      || (!paused && run.status !== 'FAILED')) return null;
  const canRecheck = task.status === 'FAILED' && !!task.verification_commands?.length;
  const n = task.order_index;
  const remaining = n < run.tasks.length;
  const blocked = busy || !current;
  const restart = (action: ResumeAction) => onResume(action, task.id);
  const Icon = paused ? ShieldCheck : ClipboardCheck;
  return (
    <section aria-label="按原计划恢复" className="space-y-3 border-b border-slate-200 bg-slate-50/70 px-5 py-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="min-w-0 flex-1 basis-72">
          <h3 className="flex items-center gap-1.5 text-sm font-semibold text-slate-900">
            <Icon size={16} className={paused ? 'text-emerald-600' : 'text-sky-700'} />
            {paused ? '复验已通过' : '恢复原计划'} · 任务 {n}　{task.title}
          </h3>
          <p className="mt-1 text-xs leading-5 text-slate-600">
            {newer ? '项目已有后续记录，可查看最新结果。' : !current ? '当前文档与本次版本不一致，请核对需求后新建更新任务。'
              : paused ? '保留已通过的任务，从下一项继续编码。若源码有变化，将先复验上一步。'
              : canRecheck ? '只复验会运行本地验收命令，不调用模型。复验失败会停在本项，保留原记录。'
              : '本任务无法仅靠命令复验。可从本项恢复编码，已通过的任务不会重新执行。'}
          </p>
        </div>
        {newer ? (
          <button className={secondary} onClick={() => select(newer)}><CornerDownRight size={14} />查看后续记录</button>
        ) : current && <div className="flex flex-wrap gap-2">
          {canRecheck && <button className={remaining ? secondary : primary} disabled={blocked}
            onClick={() => restart('recheck')}><ClipboardCheck size={14} />仅复验任务 {n}</button>}
          {canRecheck && remaining && <button className={primary} disabled={blocked}
            onClick={() => restart('recheck_and_resume')}><Play size={14} />复验通过后从任务 {n + 1} 继续</button>}
          {paused ? <button className={primary} disabled={blocked} onClick={() => restart('continue')}>
            <Play size={14} />从任务 {n} 继续</button>
            : <button className={canRecheck ? secondary : primary} disabled={blocked} onClick={() => restart('retry')}>
              <RotateCw size={14} />从任务 {n} 重新编码</button>}
        </div>}
      </div>
      {!newer && current && <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-slate-500">
        {canRecheck && <span>原验收命令 <code className="font-mono text-slate-700">{task.verification_commands?.join(' · ')}</code></span>}
        <span>复验可追加已有的业务测试。继续编码将调用 {run.executor} 并写入原目录。</span>
      </div>}
    </section>
  );
}
