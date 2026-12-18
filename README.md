# DevFlow · 需求驱动的 AI 开发工作台

DevFlow 把用户确认的产品需求文档（PRD）、接口文档和开发提示词转成一组可逐项验收的编码任务。打开任意一次运行（Run），就能对照当时的需求版本、每次尝试的命令输出和 Git 变更，定位实现偏差。

![DevFlow 核心流程，从确认需求、校验版本、拆分任务，到串行编码、逐项验收和汇总报告](docs/devflow-workflow.svg)

FastAPI 后台任务直接调用 `RunService`。React 工作台通过 SSE 展示进度，关闭页面后本机后端仍可继续执行。

## 代码已生成，执行器却提前退出怎么办？

假设任务 1 已写入项目骨架，但执行器在验收前因额度不足退出。DevFlow 保留文件，将任务 1 标为 `FAILED`，后续任务标为 `SKIPPED`。

1. 确认需求版本和目标目录未变。若原任务有可复验的命令，在 **编码执行与验收** 中选择 **仅复验任务 1**。这一步只运行本机验收命令，不调用模型。
2. 复验通过且还有后续任务时，新 Run 停在 `PAUSED`。恢复执行器额度后，选择 **从任务 2 继续**。暂停期间若源码有变化，系统会先复验上一步。
3. 如果执行器已经可用，也可以直接选择 **复验通过后从任务 2 继续**。复验失败会停在任务 1。每次恢复都沿用原计划并创建新的 Run，原始失败记录可随时回查。

## 核心实现

[编码验收与离线评测](docs/coding-quality.md) 介绍多技术栈验收、需求追踪矩阵、项目源码检索和运行统计。无需模型密钥即可在 `backend/` 中运行 `python -m coding_evaluation` 复现规划器对照实验。

| 关注点 | 处理方式 | 源码 |
| --- | --- | --- |
| 需求变更后如何避免使用旧文档？ | PRD 初稿评审未通过时最多自动改写一轮。启动编码时核对基线和文档依赖，拦截过期产物，保存版本与正文哈希。 | [文档评审](backend/services/document_service.py) · [输入校验](backend/services/coding_inputs.py) |
| 任务失败后从哪里继续？ | 规则或 LLM 生成串行计划。Run 和 Task 分别跟踪状态，只有当前任务会自动重试。 | [规划器](backend/coding_engine/planners/) · [状态机](backend/coding_engine/domain/state_machine.py) · [恢复逻辑](backend/services/coding_resume.py) |
| 如何避免测试全跳过却验收通过？ | 标准模式下，若 `node --test` 或 `npm test` 的可识别摘要显示通过数为 0，即使退出码为 0 也判失败。未配置验证命令时仅做基础检查。 | [命令验收](backend/coding_engine/reviewers/command.py) · [质量测试](backend/tests/test_coding_quality.py) |
| 刷新页面会丢进度吗？ | 服务端先订阅事件，再发送任务快照和最近 300 条事件。后续按序号推送，发现缺口时从 `events.jsonl` 补齐。 | [SSE 接口](backend/api/coding_runs.py) · [执行面板](frontend/src/components/v2/CodingStage.tsx) |

## 本机启动

需要 Python 3.11 或更高版本、Node.js 20 或更高版本及 npm。使用哪个编码执行器，就在后端所在机器上安装并登录对应的 Codex CLI 或 Claude Code。目标项目的构建工具和测试依赖也应能在后端进程的环境中运行。

**Windows PowerShell**。在项目根目录运行以下命令。首次安装时复制配置样例，在 `backend/.env` 中填写所用模型的凭据。

```powershell
Set-Location backend
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
.\.venv\Scripts\python.exe -m uvicorn main:app --host 127.0.0.1 --port 8000
```

**macOS / Linux**。在项目根目录运行以下命令。需要配置的环境变量与 Windows 相同。

```sh
cd backend
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements-dev.txt
test -f .env || cp .env.example .env
python -m uvicorn main:app --host 127.0.0.1 --port 8000
```

**前端**。另开一个终端，在项目根目录运行以下命令。

```sh
cd frontend
npm ci
npm run dev
```

打开 [DevFlow 工作台](http://localhost:5173)。已保存的方案在 [我的方案](http://localhost:5173/v2/list)，FastAPI 接口说明在 [本机 API 文档](http://127.0.0.1:8000/docs)。

## 从文档到代码

1. 创建或打开方案，完成澄清并生成 PRD。在 PRD 审阅页确认当前基线。
2. 基于这份 PRD 生成接口文档，再使用 PRD 与接口文档生成开发提示词。若提示词曾跳过接口文档，带上当前接口文档重新生成即可。
3. 从提示词页进入 **编码执行与验收**。核对三份版本，填写后端机器上的绝对路径。新项目选 `create`，目录可以为空或尚未创建，父目录须存在。已有项目选 `update`。
4. 选择 Simple 或 LLM Planner、`skeleton-first` 策略和执行器，点击 **开始编码执行**。默认最多 6 个 Task，每个 Task 最多尝试 2 次。可修复的失败会将反馈传给下一次尝试。遇到额度不足、登录失效等阻断问题或耗尽尝试次数时，后续任务标记为 `SKIPPED`。
5. 点击 Task 可筛选日志。“验收记录”按任务和尝试次数展示命令输出。“运行报告”和“Git 变更”给出最终结果。同一标签页刷新会恢复所选 Run，新打开的方案默认显示最近一次 Run。

## 主要配置

| 配置 | 用途 |
| --- | --- |
| `DEFAULT_LLM_PROVIDER`、`DEFAULT_LLM_MODEL` | 上游文档生成模型。凭据按 `backend/.env.example` 配置。 |
| `OPENAI_API_KEY`、`OPENAI_BASE_URL`、`OPENAI_MODEL` | 下游 LLM Planner 使用 OpenAI 兼容接口。`BASE_URL` 可留空。Simple Planner 在本机拆解任务。 |
| `CODEX_COMMAND`、`CLAUDE_COMMAND` | 执行器程序名或可执行文件路径，默认分别为 `codex` 和 `claude`。 |
| `CODING_WORKSPACE` | 可选。填写绝对路径时，目标项目须位于该目录内。 |
| `CODING_REVIEW_MODE` | 工作台默认使用 `standard`，允许 pytest、npm/pnpm 常用构建测试、`cargo test`、`go test ./...` 等标准命令。受信任项目需要自定义 shell 验收命令时可设为 `trusted-shell` 并重启后端。 |
| `EXECUTOR_TIMEOUT_SECONDS`、`VERIFICATION_TIMEOUT_SECONDS` | 分别控制单次编码和单条验收命令的超时。 |

工作台面向本机单用户、单个 Uvicorn worker。编码执行器会修改目标文件，验收命令会以本机用户身份运行项目代码。真实运行应使用受信任的目录。工作台默认保留工作区变更，由用户决定如何提交。

## 数据与排查

会话、文档版本和 Job 记录位于 `backend/data/sessions.db`。每个目标项目使用自己的 `.coding-agent/coding-agent.db` 保存 Run 和 Task。`run_id` 同时也是后台 Job ID。

```text
<目标项目>/.coding-agent/
  memory.md                       项目已有约束及当前需求
  coding-agent.db                 项目 Run 和 Task 状态
  runs/<run_id>/
    source.json                   会话、版本 ID、版本号及各份正文的 SHA-256
    input.md / memory.md          本次运行的输入与项目约束快照
    plan.json / events.jsonl      任务计划和带递增序号的事件
    tasks/<task_id>/
      attempts.json               局部重试历史
      attempt-<n>/executor.log    执行输出
      attempt-<n>/verification.log
    git_before.json / git_after.json
    coverage.json / metrics.json  具名需求测试证据与本地执行统计
    report.md / artifacts.json    验收报告及文件校验清单
```

刷新页面只会恢复观察。若后端进程中断，下一次启动会核对项目数据库，保留已完成 Task，将中断的 Task 标为失败、未执行的 Task 标为跳过。项目数据库和运行目录需要一起保留，移动它们会影响按原路径查询历史物料。

## 开发与验证

安装 `requirements-dev.txt` 后，在 `backend/` 目录激活虚拟环境，确保 Git、Node.js 和 npm 可用。以下示例使用临时项目和 Mock Executor，无需配置模型密钥或登录编码 CLI。

```sh
python -m pytest -q -k "live_sse_reconnect or quota_recheck_resume or zero_passing_tests"
```

示例覆盖 [SSE 断线重连](backend/tests/test_coding_runs.py)、[额度不足后的复验与续跑](backend/tests/test_coding_resume.py) 和 [零通过测试的拦截](backend/tests/test_coding_quality.py)。调度器、SQLite、命令验收器和 SSE 均使用实际实现。

完整后端测试使用 `python -m pytest -q`。前端在 `frontend/` 中执行 `npm run build`。只运行服务时，Python 依赖可使用较小的 `requirements.txt`。

环境预检、编码 API、恢复条件和重连协议见 [融合计划与接口说明](docs/devflow-integration.md)。
