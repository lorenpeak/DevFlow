import { useCallback, useEffect, useState } from 'react';
import { AlertCircle, ArrowLeft, CheckCircle2, ChevronDown, FolderOpen, History as HistoryIcon, Play, RefreshCw, SlidersHorizontal } from 'lucide-react';
import { useCodingRun } from '../../hooks/useCodingRun';
import { checkEnvironment, listRuns, resumeRun, startRun } from '../../services/codingApi';
import { versions, type CodingConfig, type History, type Preflight, type ResumeAction } from '../../types/coding';
import CodingConsole, { statusText } from './CodingConsole';
import CodingRecovery, { EnvironmentChecks } from './CodingRecovery';

const defaults: CodingConfig = {
  path: '', mode: 'create', planner: 'simple', strategy: 'skeleton-first', executor: 'codex',
  max_tasks: 6, max_attempts: 2,
};
const field = 'mt-1.5 block h-10 w-full rounded-lg border border-slate-200 bg-white px-3 text-sm text-slate-900 outline-none focus:border-sky-500 focus:ring-2 focus:ring-sky-100';
const smallButton = 'inline-flex items-center justify-center gap-1.5 rounded-lg border border-slate-200 bg-white px-3 py-2 text-sm font-medium text-slate-700 hover:bg-slate-50 disabled:opacity-50';

export default function CodingStage({ sessionId, onBack }: { sessionId: string; onBack: () => void }) {
  const [history, setHistory] = useState<History>();
  const [selected, setSelected] = useState('');
  const [config, setConfig] = useState(defaults);
  const [expanded, setExpanded] = useState(false);
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState(false);
  const [environment, setEnvironment] = useState<Preflight>();
  const [error, setError] = useState('');
  const [refresh, setRefresh] = useState(0);
  const [revision, setRevision] = useState(0);
  const reload = useCallback(() => setRevision((n) => n + 1), []);
  const { run, report, connection, notice } = useCodingRun(selected, refresh, reload);
  const memoryKey = 'devflow.run.' + sessionId;

  useEffect(() => {
    const ac = new AbortController();
    listRuns(sessionId, ac.signal).then((response) => {
      if (ac.signal.aborted) return;
      setHistory(response);
      const last = sessionStorage.getItem(memoryKey);
      const active = response.runs.find(r => ['pending', 'running'].includes(r.job_status));
      const previous = response.runs.find(r => r.id === last);
      const pick = active ?? response.runs.find(r => r.path === previous?.path) ?? previous ?? response.runs[0];
      if (pick) {
        setSelected((id) => id || pick.id);
        setConfig((prev) => prev.path ? prev : { ...prev, path: pick.path, mode: 'update' });
      }
    }).catch((e) => {
      if (!ac.signal.aborted) setError(e.message);
    });
    return () => ac.abort();
  }, [memoryKey, sessionId, revision]);

  const select = (id: string) => {
    sessionStorage.setItem(memoryKey, id);
    setSelected(id);
    setError('');
  };
  const busy = saving || checking || !!history?.runs.some((r) => ['running', 'pending'].includes(r.job_status))
    || !!run && ['running', 'pending'].includes(run.job_status);
  const ready = history?.readiness;
  const update = (patch: Partial<CodingConfig>) => {
    setEnvironment(undefined);
    setConfig((prev) => ({ ...prev, ...patch }));
  };
  const inspect = async () => {
    if (busy || !ready?.ready) return;
    setChecking(true);
    setError('');
    try {
      setEnvironment(await checkEnvironment(sessionId, config, ready.source_revision));
    } catch (e) {
      setEnvironment(undefined);
      setError(e instanceof Error ? e.message : '环境预检失败');
    } finally {
      setChecking(false);
    }
  };
  const recover = async (action: ResumeAction, taskId: string) => {
    if (busy || !run || !ready?.ready || ready.source_revision !== run.source_revision) return;
    setSaving(true);
    setError('');
    try {
      const result = await resumeRun(run.id, taskId, action, run.source_revision);
      select(result.run_id);
      setExpanded(false);
      update({ path: run.path, mode: 'update' });
    } catch (e) {
      setError(e instanceof Error ? e.message : '无法恢复原计划，请刷新重试');
    } finally {
      setSaving(false);
      reload();
    }
  };
  // Only a newer committed plan replaces this checkpoint. An aborted
  // preflight has no plan and must not hide recovery of the previous run.
  const position = history?.runs.findIndex(r => r.id === run?.id) ?? -1;
  const latest = history?.runs.find((r, i) => i < position && r.path === run?.path && r.plan_pinned);
  const submit = async () => {
    if (busy || !ready?.ready) return;
    setError('');
    setSaving(true);
    try {
      const { run_id } = await startRun(sessionId, { ...config, path: config.path.trim() }, ready.source_revision);
      select(run_id);
      setExpanded(false);
      update({ mode: 'update' });
    } catch (e) {
      setError(e instanceof Error ? e.message : '启动失败，请重试');
    } finally {
      setSaving(false);
      reload();
    }
  };

  return (
    <main className="min-h-0 flex-1 overflow-y-auto text-slate-900">
      <div className="mx-auto w-full max-w-6xl space-y-4 px-4 py-5 sm:px-6">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <button onClick={onBack} className="mb-1 flex items-center gap-1 text-xs text-slate-500 hover:text-sky-700">
              <ArrowLeft size={14} /> 返回提示词
            </button>
            <h1 className="text-xl font-semibold tracking-tight">编码执行与验收</h1>
          </div>
          <div className="flex max-w-full flex-wrap gap-2">
            {!!history?.runs.length && (
              <>
                <label className="relative min-w-0">
                  <HistoryIcon className="absolute left-3 top-3 text-slate-400" size={15} />
                  <select aria-label="历史编码 Run" value={selected} disabled={saving} onChange={(e) => select(e.target.value)}
                    className="h-10 w-full max-w-[19rem] rounded-lg border border-slate-200 bg-white pl-9 pr-3 text-sm">
                    {history.runs.map((item) => (
                      <option key={item.id} value={item.id}>
                        {new Date(item.created_at).toLocaleString('zh-CN', { month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit' })}
                        {' · '}PRD v{item.prd_version} · {item.resume_action === 'recheck' ? '复验 · ' : item.parent_run_id ? '续跑 · ' : ''}{statusText[item.status]} · {item.id.slice(0, 6)}
                      </option>
                    ))}
                  </select>
                </label>
                <button onClick={() => setExpanded(!expanded)} className={smallButton} aria-expanded={expanded}>
                  <SlidersHorizontal size={15} /> 启动配置 <ChevronDown size={14} />
                </button>
              </>
            )}
            <button aria-label="刷新编码状态" title="刷新编码状态" className={smallButton}
              onClick={() => { setError(''); reload(); setRefresh((v) => v + 1); }}>
              <RefreshCw size={15} />
            </button>
          </div>
        </div>

        {ready && !ready.ready && (
          <div role="alert" className="flex gap-3 rounded-xl border border-amber-200 bg-amber-50 p-4 text-sm text-amber-900">
            <AlertCircle className="mt-0.5 shrink-0" size={17} />
            <div><strong>请核对当前文档后再启动编码</strong>
              <ul className="mt-1 list-inside list-disc space-y-1">{ready.issues.map((issue) => <li key={issue}>{issue}</li>)}</ul>
            </div>
          </div>
        )}
        {error && <p role="alert" className="rounded-lg border border-red-200 bg-red-50 p-3 text-sm text-red-700">{error}</p>}
        {!history && !error && <p className="text-sm text-slate-500">正在核对文档版本和编码记录…</p>}
        {ready && (!selected || expanded) && (
          <form onSubmit={(e) => { e.preventDefault(); void submit(); }} className="rounded-xl border border-slate-200 bg-white shadow-sm">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 px-5 py-4">
              <h2 className="text-base font-semibold">启动配置</h2>
              {ready.ready && <span className="flex items-center gap-1.5 text-xs font-medium text-emerald-700">
                <CheckCircle2 size={15} /> 版本一致　{versions(ready)}
              </span>}
            </div>
            <fieldset disabled={busy} className="grid grid-cols-2 gap-4 p-5 text-xs font-medium text-slate-600 sm:grid-cols-6 lg:grid-cols-12">
              <label className="col-span-2 sm:col-span-4 lg:col-span-8">目标项目路径
                <span className="relative block">
                  <FolderOpen size={17} className="absolute left-3 top-3 text-slate-400" />
                  <input className={field + ' !pl-10 font-mono'} required value={config.path} onChange={(e) => update({ path: e.target.value })}
                    placeholder="例如 D:\projects\atlas 或 /home/me/projects/atlas" />
                </span>
              </label>
              <label className="col-span-2 lg:col-span-4">执行模式
                <select className={field} value={config.mode} onChange={(e) => update({ mode: e.target.value as CodingConfig['mode'] })}>
                  <option value="create">新建项目 · create</option><option value="update">更新项目 · update</option>
                </select>
              </label>
              <label className="sm:col-span-2 lg:col-span-3">任务规划
                <select value={config.planner} className={field} onChange={(e) => update({ planner: e.target.value as CodingConfig['planner'] })}>
                  <option value="simple">Simple · 规则拆解</option><option value="llm">LLM · 模型规划</option>
                </select>
              </label>
              <label className="sm:col-span-2 lg:col-span-3">规划策略
                <select className={field} value={config.strategy} onChange={() => update({ strategy: 'skeleton-first' })}>
                  <option value="skeleton-first">skeleton-first</option>
                </select>
              </label>
              <label className="sm:col-span-2">执行器
                <select className={field} value={config.executor} onChange={(e) => update({ executor: e.target.value as CodingConfig['executor'] })}>
                  <option value="codex">Codex CLI</option><option value="claude">Claude CLI</option>
                </select>
              </label>
              <label className="sm:col-span-3 lg:col-span-2">任务上限
                <input className={field} type="number" min="1" max="8" required value={config.max_tasks || ''}
                  onChange={(e) => update({ max_tasks: Number(e.target.value) })} />
              </label>
              <label className="sm:col-span-3 lg:col-span-2">单任务尝试上限
                <input className={field} type="number" min="1" max="4" required value={config.max_attempts || ''}
                  onChange={(e) => update({ max_attempts: Number(e.target.value) })} />
              </label>
            </fieldset>
            {environment && <div className="border-t border-slate-100 px-5 py-3" role="status">
              <EnvironmentChecks value={environment} />
            </div>}
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-slate-100 px-5 py-4">
              <div className="max-w-2xl text-xs leading-5 text-slate-500">
                <p>{config.mode === 'create' ? '新建需要空目录或尚未创建的目录。' : '更新会直接修改已有项目的文件。'}
                  执行器会读取需求文档，验收命令使用本机权限。请仅运行可信项目。</p>
                {config.planner === 'llm' && <p>LLM 规划会把需求与项目约束发送到后端配置的 OpenAI 兼容服务。</p>}
              </div>
              <div className="flex flex-wrap gap-2">
                <button type="button" onClick={() => void inspect()} className={smallButton}
                  disabled={!ready.ready || !config.path.trim() || busy}>{checking ? '检查中…' : '环境预检'}</button>
                <button disabled={!ready.ready || !config.path.trim() || busy || environment?.ready === false} className="inline-flex h-10 items-center gap-2 rounded-lg bg-sky-600 px-5 text-sm font-semibold text-white hover:bg-sky-700 disabled:cursor-not-allowed disabled:bg-slate-300">
                  <Play size={15} fill="currentColor" /> {saving ? '正在启动…' : busy && !checking ? '编码任务进行中' : '开始编码执行'}
                </button>
              </div>
            </div>
          </form>
        )}
        {selected && !run && <div className="rounded-xl border bg-white p-5 text-sm text-slate-500">正在恢复执行快照…</div>}
        {notice && <p role="status" className="break-all text-sm text-amber-700">{notice}{connection === 'retry' && ' · 正在重连'}</p>}
        {run && <CodingConsole key={run.id} run={run} report={report} connection={connection}
          select={select} controls={ready && <CodingRecovery run={run} select={select} busy={busy}
            current={ready.ready && ready.source_revision === run.source_revision}
            newer={latest && latest.id !== run.id ? latest.id : undefined} onResume={recover} />} />}
      </div>
    </main>
  );
}
