# DevFlow · 需求驱动的 AI 编程与验收工作台

![Python 3.11+](https://img.shields.io/badge/Python-3.11%2B-3776AB) ![FastAPI](https://img.shields.io/badge/FastAPI-009688) ![React 与 TypeScript](https://img.shields.io/badge/React-TypeScript-3178C6) ![SQLite FTS5](https://img.shields.io/badge/SQLite-FTS5-285080)

DevFlow 将评审并确认的 PRD 拆成串行任务，调用 Codex CLI 或 Claude Code 在本地写代码，再用构建和测试命令逐项验收。每次运行都能追溯到当时的需求版本、验收日志和 Git 变更。

![Agent 撰写与评审 PRD，用户确认基线，冻结文档后规划任务，逐项编码、验收与重试，由 Run 和 Task 双层状态机记录进度](docs/devflow-workflow.svg)

- **评审后再编码。** [撰写与评审 Agent](backend/services/document_service.py) 分工处理 PRD，评审未通过时最多自动改写一轮。用户确认基线后，[版本检查](backend/services/coding_inputs.py) 会核对文档版本和正文，拦截过期的接口文档或开发提示词。
- **断线后能接着看。** [Run / Task 双层状态机](backend/coding_engine/domain/state_machine.py) 分别记录全局和单项进度。[SSE 重连](backend/api/coding_runs.py) 先返回任务快照和最近 300 条事件，再推送增量。订阅期间出现序号缺口时，从本地日志补发。
- **退出码为 0 也可能失败。** [命令验收器](backend/coding_engine/reviewers/command.py) 会检查可识别的测试摘要。即使 `npm test` 正常退出，全部跳过、通过数为 0 也会被拦截。

[免密钥示例](#免密钥示例) · [启动工作台](#启动工作台) · [验收与恢复](#验收与恢复) · [源码导航](#源码导航) · [离线验证](#离线验证) · [已知限制](#已知限制)

## 免密钥示例

准备 Git、Python 3.11+、Node.js 20+ 和 npm。以下命令从仓库根目录运行，建议使用独立的 Python 虚拟环境。这个示例不需要 API Key、CLI 登录或前端依赖。

```sh
cd backend
python -m pip install -r requirements-dev.txt
python -m pytest -q -k "nested_npm or success_review_retry_and_history"
```

预期看到 **3 passed**。前两个用例在临时项目里真实运行 `npm test`。第三个用例通过 FastAPI 测试客户端发起编码任务，用 Mock Executor 写入测试文件，实际执行 pytest、局部重试、SQLite 持久化和 SSE 回放。

### 同样返回 0，为什么一个失败、一个通过？

下面是 [两次 npm 验收](backend/tests/test_project_checks.py) 生成的 `verification.log` 节选。两次执行的唯一区别是测试是否被跳过。

| 日志字段 | 全部跳过 | 测试通过 |
| --- | --- | --- |
| `ℹ pass` | 0 | 1 |
| `ℹ fail` | 0 | 0 |
| `ℹ skipped` | 1 | 0 |
| `exit_code` | 0 | 0 |
| 验收结果 | **FAILED** | **PASSED** |

[第三个用例](backend/tests/test_coding_runs.py) 的首次验收失败，执行器收到错误反馈后只重试当前任务。以下几行摘自同一次运行的 `report.md`，省略了路径、标识符及部分原因说明。

```text
- Status: SUCCESS
- 首次通过 0/1 个编码任务
- 重试恢复 1/1 个重试任务
- 验收等级 VERIFIED
- Attempt 1: RETRYING; executor=True; review=FAILED; reason=命令验收失败：第 1 条验证命令 exited with code 1…
- Attempt 2: PASSED; executor=True; review=PASSED; reason=命令验收通过：已执行 1 条验证命令。
```

## 启动工作台

<details>
<summary>首次安装时，如何创建虚拟环境并复制配置？</summary>

未安装过依赖时，在仓库根目录选择一组命令。后续启动后端时也要使用该环境。

**Windows PowerShell**

```powershell
Set-Location backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

**macOS / Linux**

```sh
cd backend
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
test -f .env || cp .env.example .env
```

</details>

**后端**　首次启动前将 [配置模板](backend/.env.example) 复制为 `backend/.env`。从旧版升级时保留已有配置，重启后端会自动创建提交去重所需的表。

| 场景 | 需要配置的内容 |
| --- | --- |
| 澄清需求与生成文档 | 使用 OpenAI 兼容服务时，设置 `DEFAULT_LLM_PROVIDER=openai`、`DEFAULT_LLM_MODEL`、`OPENAI_API_KEY` 和服务商指定的 `OPENAI_BASE_URL`。切换到 Anthropic 时使用模板中的对应字段。 |
| 规划任务 | Simple Planner 在本地拆分任务。LLM Planner 使用 OpenAI 兼容接口，另用 `OPENAI_MODEL` 指定规划模型。 |
| 实际编码 | 在后端所在机器上安装并登录 Codex CLI 或 Claude Code，确保同一终端能运行 `codex --version` 或 `claude --version`。程序不在 PATH 时填写 `CODEX_COMMAND` 或 `CLAUDE_COMMAND` 的完整路径。 |
| 检索编码上下文 | 默认检索本地源码和历史任务。只保留源码检索时，设置 `CODING_HISTORY_RETRIEVAL=false`。关闭两项检索时，设置 `CODING_RETRIEVAL=false`。修改后重启后端。 |
| 限制写入范围 | 可将 `CODING_WORKSPACE` 设为受信任项目的父目录绝对路径。目标项目的构建工具和测试依赖需在后端环境中可用。 |

基础流程可以留空 `LANGSMITH_API_KEY`。配置完成后在 `backend/` 启动 FastAPI，访问 [健康检查](http://127.0.0.1:8000/health) 应看到 `{"status":"healthy"}`。

```sh
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

**前端**　另开终端，在仓库根目录运行以下命令。

```sh
cd frontend
npm ci
npm run dev
```

打开 [工作台](http://localhost:5173)，也可查看 [历史方案](http://localhost:5173/v2/list) 和 [本机 API 文档](http://127.0.0.1:8000/docs)。

1. 创建方案，澄清需求并确认 PRD 基线。生成接口文档，再基于两份文档生成开发提示词。
2. 进入 **编码执行与验收**，填写后端机器上的绝对路径。`create` 使用空目录或父目录已存在的新路径，`update` 使用已有项目。
3. 选择规划器和执行器。新项目使用 `skeleton-first` 先搭建可运行骨架。点击 **开始编码执行**，按任务查看日志、验收记录、运行报告和 Git 变更。

**版本号没变，为什么还提示过期？** 如果接口文档自动保存后仍是 v1，但正文已变，旧提示词就需要重新生成。旧版方案缺少正文摘要时，系统会用原生成任务的输入核对。若无法核实，请按提示重新生成受影响的文档，历史 Run 会保留。

> 真实编码会修改目标文件，验收命令会以本机用户权限运行项目代码。仅使用受信任的目录。工作台默认不自动提交或推送。请勿公开 `.env`、数据库和包含源代码或需求的运行目录。

## 验收与恢复

### 提交后没收到响应，会重复编码吗？

工作台会合并尚未返回的相同请求。遇到网络错误时，会用原来的 `Idempotency-Key` 自动重试一次。直接调用 API 时，启动和恢复都支持这个可选的幂等键。

- 同一会话内，使用相同的键和参数重发已受理的请求，即使任务已经结束，服务端也会返回原 Run ID 和最初的受理状态，不会再次执行。最新进度请查运行详情或 SSE。
- 复用同一个键却更改参数或父 Run，服务端会返回 `409`。刷新页面后请先查看运行历史，重新点击启动会生成新键。

[提交与恢复时序图](docs/devflow-integration.md#从提交到恢复) · [并发与重放测试](backend/tests/test_coding_submission.py)

### 任务通过，需求证据够吗？

[需求追踪回归用例](backend/tests/test_traceability.py) 给出了一种容易误判的情况。登录和注销共用一个已通过的任务，测试输出只明确标记了登录。第三条需求还没有匹配任务。

| 需求 | 对应任务 | 证据状态 |
| --- | --- | --- |
| REQ-001 登录 | 任务 1 | `VERIFIED`，有同编号的通过记录 |
| REQ-002 注销 | 任务 1 | `NO_EVIDENCE`，缺少对应的通过记录 |
| REQ-003 修改密码 | 无 | `UNMAPPED`，尚未关联任务 |

这组用例的具名测试证据覆盖率是 **1/3**。缺证据会在报告中标出，当前不会因此把整个 Run 判为失败。没有可用的需求清单时，覆盖率显示为不可计算。

### 失败后从哪里继续？

- **自动重试**　默认最多 6 个任务，每项最多尝试 2 次。可修复的错误会反馈给当前任务。即使调高尝试上限，连续两次提取出[相同关键错误](backend/coding_engine/services/repair.py)也会停止重试。额度耗尽、登录失效等问题会提前停止，后续任务标为 `SKIPPED`。
- **仅复验**　若任务 1 已写入代码，但 CLI 提前退出，确认文档版本、原计划与目标目录仍匹配，且有可复验命令后，选择 **仅复验任务 1**。这一步不调用模型。通过且还有后续任务时，新 Run 进入 `PAUSED`。
- **继续执行**　选择 **从任务 2 继续**，或直接选择 **复验通过后从任务 2 继续**。若暂停期间工作区有变化，或缺少可核对的工作区指纹，系统会先复验任务 1。恢复操作创建子 Run，保留原始失败记录。[恢复逻辑](backend/services/coding_resume.py) · [恢复测试](backend/tests/test_coding_resume.py)

### 后端进程中断了怎么办？

刷新页面只会重新连接进度流。后端重启时会根据项目 SQLite 中已保存的验收结果[恢复运行状态](backend/services/coding_recovery.py)，不会自动调用编码器。

| 中断时已保存的记录 | 重启后的处理 |
| --- | --- |
| 任务记录完整，全部通过，最后一次验收已保存，但 Run 还没标记完成 | 恢复为 `SUCCESS` |
| 单独复验已通过，后续任务尚未开始 | 恢复为 `PAUSED`，等待用户继续 |
| 任务在编码或验收过程中中断，未保存通过结果 | 保留已通过项，将中断任务标为 `FAILED`，后续待执行任务标为 `SKIPPED` |

## 源码导航

FastAPI 将请求交给后台 Job，工作线程直接调用 [RunService](backend/coding_engine/services/run_service.py)。外部进程用于编码 CLI、Git 和项目验收命令。

```text
backend/
├── api/coding_runs.py              启动、预检、复验、快照、SSE 和报告
├── services/                       文档评审、版本校验、Job 调度与事件总线
│   ├── coding_submission.py        提交去重与请求参数比对
│   ├── coding_resume.py            手动复验与续跑
│   └── coding_recovery.py          后端重启后的状态恢复
├── coding_engine/
│   ├── planners/                   Simple / LLM 规划
│   ├── executors/                  Codex CLI / Claude Code 适配
│   ├── reviewers/                  命令执行与测试摘要解析
│   ├── domain/state_machine.py     Run / Task 状态迁移
│   ├── db/                         项目 SQLite 数据库
│   └── services/retrieval.py       内存 FTS5 检索与上下文预算
└── tests/                          规划、验收、重连和恢复回归测试
frontend/src/components/v2/         工作台、任务列表、日志和报告
evals/coding_cases/                 固定规划样例
```

会话与 Job 保存在 `backend/data/sessions.db`。项目的 Run 和 Task 保存在目标目录的 `.coding-agent/coding-agent.db`。通过 `run_id` 可在 `.coding-agent/runs/<run_id>/` 中找到版本来源、计划、日志和报告。

<details>
<summary>查看每次运行的文件</summary>

```text
source.json                     会话、三份文档版本及正文 SHA-256
input.md / memory.md            本次需求与项目约束快照
plan.json / events.jsonl        任务计划及带序号的事件
tasks/<task_id>/
  attempts.json                 本项尝试历史
  attempt-<n>/executor.log      执行器输出
  attempt-<n>/verification.log  验收命令与输出
git_before.json / git_after.json
coverage.json / metrics.json    需求证据与分阶段耗时
report.md / artifacts.json      验收报告与物料校验清单
```

</details>

## 离线验证

安装后端开发依赖后，在 `backend/` 运行以下命令，无需模型密钥。

```sh
python -m pytest -q tests/test_coding_submission.py tests/test_coding_recovery.py
python -m coding_evaluation
python -m coding_history_eval
```

| 验证内容 | 预期结果 |
| --- | --- |
| [并发提交](backend/tests/test_coding_submission.py) | 8 个同键、同参数的并发请求获得同一个 Run ID，后台只调度一次。 |
| [进程中断](backend/tests/test_coding_recovery.py) | 测试让子进程在写入验收结果后、更新 Run 前退出。重启后，全部通过的运行恢复为 `SUCCESS`，仅复验通过且还有后续任务的运行恢复为 `PAUSED`。 |
| [规划器选择验收命令](evals/coding_cases/planner.jsonl) | 比较最后一项任务的验收命令列表，旧规则匹配 **7/20** 个固定样例，当前规则匹配 **20/20**。 |
| [历史任务检索](docs/coding-quality.md#历史任务检索对照) | 在 4 个相关样例中，执行器输入同时包含预期路径和已通过需求编号的比例从 **0/4** 升至 **4/4**。另 1 个无关样例未引入历史片段。 |

历史检索仅参考同一会话、同一需求版本下实际执行并通过的任务。本次任务仍需独立验收。在上述 5 个合成样例中，两组均命中预期源码位置，引入历史后，估算的上下文总量从 396 增至 523 Token。

两项评测均未调用编码模型，无法据此推断真实交付成功率。要比较实际编码效果，可按[配对评测方法](docs/coding-quality.md#复现对照评测)固定初始代码、模型和验收用例，只切换历史检索开关。

完整后端回归使用 `python -m pytest -q`。前端在 `frontend/` 运行 `node --test tests/coding.test.mjs` 和 `npm run build`。自动检查步骤见 [GitHub Actions](.github/workflows/devflow.yml)。

## 已知限制

| 当前边界 | 后续方向 |
| --- | --- |
| 面向本机单用户、单个 Uvicorn worker。同一会话内的编码任务不能并发运行，跨会话也不能同时写入相同目录或互为父子的目录。Git 快照只记录变更。 | 使用独立 Git worktree 隔离不同运行，合并前由用户查看差异。 |
| 未配置命令时只有基础检查。自定义测试输出可能无法解析通过数，具名测试也不能证明断言充分。 | 增加结构化测试报告适配和可选的需求覆盖门槛。 |
| 上下文 Token 为本地估算，CLI 未提供的实际用量与费用显示为未知。 | 在执行器提供可信用量数据时按任务汇总。 |
