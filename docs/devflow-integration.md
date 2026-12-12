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
- 自动保存可能保持版本号不变。新生成的依赖同时记录生成开始时的版本引用与输入正文哈希。旧记录可使用原生成 Job 的输入复核。只有版本引用的旧记录按其已有依赖信息校验，缺少依赖记录时提示重新生成。
- 表单提交 `expected_revision`，用于拦截打开表单后发生的版本变化。服务端始终自行读取三份正文。只有与当前 PRD 正文对应的生成摘要可作为结构化摘要，否则截取当前 PRD 的开头，同时提供完整 PRD。
- 产物目录按 Run ID 隔离。`source.json` 保存各上游版本 ID 和内容哈希。`artifacts.json` 在结束后列出本次物料的相对路径和 SHA-256，可核对每次尝试的日志。

## 编码 API

| 方法与路径 | 返回或行为 |
| --- | --- |
| `POST /api/sessions/{session_id}/coding-runs` | 校验版本、路径、并发后返回 202 和 `{job_id, run_id, status}`。 |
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

### 快照与重连

服务端先在 Job 总线上订阅，再读取持久化事件游标与 Run/Task 快照。计划和状态变更事件在相关数据库提交后发布，前端按事件序号去重。订阅者消费较慢、内存队列溢出时，服务端从 JSONL 补回缺失的增量。闲置期间发送 SSE 心跳。

每次新连接都包含最新快照，无需客户端提供旧游标。快照带全部任务和最近 300 条事件，完整事件保存在 JSONL。前端在连接异常或提前结束时读取详情并退避重连，切换 Run 或离开阶段时关闭原连接。最终报告包含各次验收记录。

## 测试位置

- [Web 集成测试](../backend/tests/test_coding_runs.py)覆盖五个 API、冻结输入、验收失败后的修复、重试耗尽、跳过、并发冲突和 SSE。
- [重启与迁移测试](../backend/tests/test_coding_recovery.py)覆盖中断状态持久化、已完成事务回写、等待执行的 Job 和旧版项目数据库。
- [原 Coding-Harness 回归](../backend/tests/coding_engine_tests)覆盖 Planner、CLI 适配器、状态机、Git 行为、错误收敛和上下文注入。上游测试仍在 `backend/tests/`。
