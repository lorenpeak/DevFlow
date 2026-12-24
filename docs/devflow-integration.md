# DevFlow 分阶段融合计划与验收

上游基于 HarnessPRD 的 main 提交 `800835de7a438d8ebaac91fb30d24f1b549e83f8`。下游来自 `coding-harness-1base.zip`，压缩包 SHA-256 为 `707eff25e3fc664d9c95019358b067c5116eb7f9d684c62ba7f3df3e4acd588c`。[上游代码基线](https://github.com/lorenpeak/DevFlow/commit/800835de7a438d8ebaac91fb30d24f1b549e83f8)

## 分阶段实施

| 步骤 | 改造范围 | 验收方式 |
| --- | --- | --- |
| 1. 迁入引擎 | 把下游服务、策略、状态机、Git 检查器及原有测试移入后端。统一包导入和依赖，`RunService` 支持注入 Run ID、Planner、来源版本及事件回调。 | 原下游状态机、命令行适配、重试与 Git 用例通过。Web 请求直接进入 Python 服务。 |
| 2. 冻结文档输入 | 读取当前 PRD、接口文档、提示词版本。校验 PRD 基线、生成结果和文档间依赖。把内容与版本一起写入 Job，目标项目的 `memory.md` 只更新 DevFlow 管理的段落。 | 基线变更、缺文档、已跳过接口、失败草稿、旧版本或同版本正文变化均可定位。已启动 Run 继续使用原始输入。 |
| 3. 统一调度和存储 | 在现有 `generation_jobs`、`job_runner`、`job_bus` 上增加 coding Job。直接在后台线程调用引擎。原项目 SQLite 原位扩充可空版本字段与任务尝试次数。 | 启动接口返回 202，工作线程运行期间 API 可响应。旧 Run 可继续读取，并发启动不会写入同一目标。 |
| 4. 发布事件与查询 API | 每个 ProgressEvent 先写 JSONL，再从事件循环广播。命令验收边执行边记录输出。详情从项目 SQLite 读取全部 Task，报告按次返回日志。 | SSE 首帧包含快照，后续序号连续。执行中重连、终态重连、进程重启均能读取持久化状态。 |
| 5. 接入 AppV2 | 添加阶段入口、版本提示、启动表单、会话历史、Task 列表、执行和验收日志、Markdown 报告与 Git 摘要。文档生成和编码执行共用 SSE 解析器。 | 从提示词页面启动编码，刷新恢复所选 Run。选择 Task 可定位命令输出，历史 Run 在文档更新后仍可查看。 |
| 6. 联调与回归 | 使用 Mock Executor、临时 SQLite 和目标目录走真实 API、调度和 CommandReviewer。分别测试成功、修复成功、耗尽重试、过期拦截和恢复。 | 后端运行 pytest，前端运行 TypeScript 检查与 Vite 生产构建，浏览器核对启动、恢复、报告和移动端布局。 |

## 服务边界

```text
AppV2 → coding_runs API → 会话数据库中的版本检查、冻结输入及 Job
                             ↓
                      job_runner 工作线程
                             ↓
                      RunService → Planner → Task → Executor → Reviewer
                             ↓                          ↑          │
                     项目 SQLite 与运行物料               └─局部重试─┘
                             ↓
                   events.jsonl → job_bus → SSE → AppV2
```

FastAPI 按请求选择引擎实例、Planner 和 Executor。Typer 仍可用于独立的本机操作。外部进程用于 Codex/Claude、Git 与项目验收命令。每个 Web Run 在项目数据库中保存 `session_id`、`prd_version`、`api_doc_version`、`prompts_version` 和 `source_revision`。旧 CLI Run 的会话字段允许为空。

### 版本检查

- 在一个 SQLite 写事务内完成校验、并发检查和 Job 创建。读取权威文档版本与保存的会话基线，核对接口文档引用的 PRD，以及提示词引用的 PRD 和接口文档。
- 自动保存可能保持版本号不变。新生成的依赖同时记录生成开始时的版本引用与输入正文哈希。旧记录可使用原生成 Job 的输入复核。如果旧记录只有版本引用，且无法从原生成 Job 核对正文，则在预检和提交时拦截，提示重新生成对应产物。原文档和历史 Run 均保留。
- 表单提交 `expected_revision`，用于拦截打开表单后发生的版本变化。服务端始终自行读取三份正文。只有与当前 PRD 正文对应的生成摘要可作为结构化摘要，否则截取当前 PRD 的开头，同时提供完整 PRD。
- 产物目录按 Run ID 隔离。`source.json` 保存各上游版本 ID 和内容哈希。`artifacts.json` 在结束后列出本次物料的相对路径和 SHA-256，可核对每次尝试的日志。

## 从提交到恢复

```mermaid
sequenceDiagram
    participant UI as 浏览器
    participant API as FastAPI
    participant DB as 会话 SQLite
    participant Engine as RunService
    participant Project as 项目 SQLite 与日志
    UI->>API: 启动或恢复，携带提交标识
    API->>DB: 开启写事务，检查会话内的提交记录
    alt 同一请求重放
        DB-->>API: 原有 Run ID
    else 首次提交
        API->>DB: 核对文档与目录，原子保存 Job 和提交记录
        API->>Engine: 调度一次后台作业
    end
    API-->>UI: 202 与 Run ID，不等待编码完成
    UI->>API: 订阅 SSE
    Engine->>Project: 逐项提交验收状态和事件
    Engine->>DB: 回填运行结果与实际复验起点
    API-->>UI: 运行快照与增量事件
```

- 启动和恢复支持可选的 `Idempotency-Key` 请求头。每次用户新操作生成新标识，同一操作丢失响应时用原标识重发。允许 1 到 128 个英文字母、数字或 `._:-` 字符。工作台会合并在途的相同提交，网络错误时自动重试一次，HTTP 拒绝不会触发重试。
- 提交标识的作用域是会话。已接受请求使用相同标识和相同参数时返回原始受理响应，即使 Job 已结束，也不会再次执行。相同标识改参数或改父 Run 返回 409。以详情或 SSE 为准获取最新状态。未提供标识的旧客户端仍有在途互斥，终态之后重新提交会创建新任务。
- 同一会话或重叠目录的其他编码请求仍受互斥检查。文档生成和优化也在一个写事务内检查相同文档的冲突并插入 Job。提交与调度不随浏览器断开而取消，进程重启则按持久化状态对账。
- 单 worker 启动时，若任务序列完整且最后一次验收已经提交，恢复已完成的 Run。独立复验有明确的通过记录、后续任务还未开始时恢复为 `PAUSED`。无法核实的中断任务仍按失败处理，保留已通过项，不自动执行模型。缺失工作区指纹的暂停记录会在继续时重验上一步。
- 重新连接时完整但缺换行的末条事件也计入序号，截断的 JSON 保留在磁盘但不投递。暂停后源码发生变化时，历史、快照和实时事件均以实际复验起点为准。

## 编码 API

| 方法与路径 | 返回或行为 |
| --- | --- |
| `POST /api/sessions/{session_id}/coding-runs` | 校验版本、路径、并发后返回 202 和 `{job_id, run_id, status}`。 |
| `POST /api/sessions/{session_id}/coding-runs/preflight` | 使用与启动相同的表单检查本机工具和依赖，返回 `ready` 与 `checks`，不会创建任务。 |
| `POST /api/coding-runs/{run_id}/resume` | 返回 202 和子 Run、父 Run 的 ID。服务端沿用原计划、版本、路径和执行器。 |
| `GET /api/sessions/{session_id}/coding-runs` | `readiness` 含可启动状态、原因、三个版本及 `source_revision`。`runs` 按时间倒序列出配置、版本与执行状态。 |
| `GET /api/coding-runs/{run_id}` | Run 状态、所有 Task 与尝试次数、最近一次验证摘要、Git 快照、最近事件、当前游标与报告就绪状态。 |
| `GET /api/coding-runs/{run_id}/stream` | `text/event-stream`，首帧为 `snapshot`，增量为 `progress`，终态由带完整 Run 的 `done` 和 `[DONE]` 结束。 |
| `GET /api/coding-runs/{run_id}/report` | JSON 中的 `report` 是最终 Markdown 正文。`verification_logs` 按任务和尝试保存输出，另有 `git` 和 `artifacts` 文件清单。 |

启动请求示例。前端还会把上一步列表中取得的 `readiness.source_revision` 放入 `expected_revision`。

```json
{
  "path": "D:/projects/atlas",
  "mode": "create",
  "planner": "simple",
  "strategy": "skeleton-first",
  "executor": "codex",
  "max_tasks": 6,
  "max_attempts": 2
}
```

`mode` 支持 `create` 和 `update`，后者按当前冻结需求更新已有项目。`planner` 支持 `simple` 和 `llm`。`executor` 支持 `codex` 和 `claude`。任务上限范围为 1–8，单任务尝试上限为 1–4。未知资源返回 404，过期、版本变更或活跃运行冲突返回 409，无效配置返回 422。

### 复验和继续执行

在工作台选择项目最近一次失败记录。若已有代码可能可用，点击“仅复验任务 1”。确认命令输出后点击“从任务 2 继续”。也可以直接使用“复验通过后从任务 2 继续”。复验命令使用本机权限，会执行项目脚本，可能产生构建产物，请仅在可信项目中使用。

向恢复接口提交以下三项。`task_id` 是当前 Run 首个未通过任务的 ID，`expected_revision` 来自该 Run 的 `source_revision`。

| `action` | 适用状态 | 行为 |
| --- | --- | --- |
| `recheck` | 失败任务有可复验命令 | 只执行一次受限命令验收，不调用 Planner 或 Executor。通过后有剩余任务时子 Run 为 `PAUSED`，对应 Job 已结束。全部通过时为 `SUCCESS`。 |
| `recheck_and_resume` | 同上 | 复验通过后从下一项继续。复验失败即停止，后续任务跳过。 |
| `continue` | `PAUSED` | 从下一项开始。若暂停期间项目源码有变化或无法核对，将先重验刚通过的一项。 |
| `retry` | `FAILED` | 用原执行器重新处理首个未通过任务，适合需要修复代码或外部条件已恢复的情况。 |

每次操作生成独立 Run，按更新模式增量写入原目录。原 Run、任务状态、物料与失败记录会保留。沿用的任务有 `source_task_id`，本次尝试次数为 0。`verification_logs[].inherited` 指向实际通过的 Run 和验证日志。

服务端核对当前文档、来源快照、计划摘要、任务顺序和首个未通过任务，拒绝错版本、跳过失败项、重复提交和并行写入相同目录。客户端无法在恢复请求中追加命令或换路径。项目物料不完整时请先恢复原始文件。若需求版本有变化，请确认新版本并选择 update 新建计划。

### 诊断和验收

- 环境预检只读取本机配置和依赖，不运行安装脚本。依赖未就绪时可能探测 npm 公共源的 TCP 连通性，结果仅代表后端进程。通过预检不保证 CLI 已登录、模型尚有额度或执行器沙箱可以联网。
- 执行器非零退出时保留退出码和日志，标明未执行验收命令。额度、登录、权限、工具或依赖缺失等问题会停止自动重试。普通代码和断言失败仍受单任务尝试次数限制。
- 规则规划对新的创建任务均衡分配功能，保留骨架和最终验收。旧计划恢复时保持原顺序。使用 npm 构建的功能任务优先追加项目测试脚本。无测试脚本时要求执行器提供 `tests/devflow-NN.test.mjs`，通过 `node --test` 运行真实逻辑的测试，外部接口使用模拟响应。实际命令和执行结果保存在各次尝试与验证日志中。
- 版本化交付包保留完整的 `input.md` 和 `memory.md`。`TASK_CONTEXT_MAX_CHARS` 默认 10000，控制注入单个任务的摘录长度。`CODEX_REASONING_EFFORT` 可选，留空时沿用本机 CLI 配置。

### 快照与重连

服务端先在 Job 总线上订阅，再读取持久化事件游标与 Run/Task 快照。计划和状态变更事件在相关数据库提交后发布，前端按事件序号去重。订阅者消费较慢、内存队列溢出时，服务端从 JSONL 补回缺失的增量。闲置期间发送 SSE 心跳。

每次新连接都包含最新快照，无需客户端提供旧游标。快照带全部任务和最近 300 条事件，完整事件保存在 JSONL。前端在连接异常或提前结束时读取详情并退避重连，切换 Run 或离开阶段时关闭原连接。最终报告包含各次验收记录。

## 测试位置

- [提交一致性测试](../backend/tests/test_coding_submission.py)覆盖八路并发、终态重放、请求取消、旧文档内容核对与历史检索开关。
- [复验与续跑测试](../backend/tests/test_coding_resume.py)覆盖失败、跳过、仅验收、自动续跑、快照重连、物料完整性和旧计划兼容。
- [诊断与质量测试](../backend/tests/test_coding_quality.py)覆盖工具和网络故障分类、预检、上下文选取、任务分组和 Node 验收。
- [Web 集成测试](../backend/tests/test_coding_runs.py)覆盖五个 API、冻结输入、验收失败后的修复、重试耗尽、跳过、并发冲突和 SSE。
- [重启与迁移测试](../backend/tests/test_coding_recovery.py)覆盖中断状态持久化、已完成事务回写、等待执行的 Job 和旧版项目数据库。
- [原 Coding-Harness 回归](../backend/tests/coding_engine_tests)覆盖 Planner、CLI 适配器、状态机、Git 行为、错误收敛和上下文注入。上游测试仍在 `backend/tests/`。
