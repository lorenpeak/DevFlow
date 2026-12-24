# 编码验收与离线评测

## 运行前

规则规划在 create 模式读取需求中的技术栈，在 update 模式优先读取项目清单。支持根目录和约定的 frontend、backend 子目录。子目录有对应清单时优先使用子目录。同一技术栈有多个包时不会自动逐包遍历。标准模式仅执行允许列表内的命令，命令中不要拼接 cd。真实项目需自行准备运行环境与依赖。

| 项目 | 依据 | 典型验收 |
| --- | --- | --- |
| 前端 | package.json | npm run build，按项目追加 npm test 或 node --test |
| Python | pyproject.toml、requirements.txt、pytest.ini、setup.py | python3 -m pytest，Windows 映射至 python |
| Go | go.mod | go test ./...，标准模式附加 -v 统计通过的测试 |
| Rust | Cargo.toml | cargo test，未解析通过数时仅显示命令结果 |

混合项目执行多个栈的命令。JS 规则默认假设存在 npm 构建脚本。Java 暂无标准验收命令。没有识别出明确栈的普通需求保留历史 Python 默认值。LLM 规划器仍按模型给出的计划执行。

## 读懂结果

Run 成功仅表示计划中的任务按当前检查规则通过。报告和详情接口的 verification_level 进一步说明证据强度。

| 等级 | 依据 |
| --- | --- |
| VERIFIED | 命令通过并且有解析到的正数测试通过记录 |
| BUILD_ONLY | 仅构建成功 |
| COMMAND_ONLY | 命令通过，未确认实际通过数 |
| BASIC_ONLY | 仅执行器成功且返回摘要 |
| INHERITED | 沿用父运行的通过记录 |
| NOT_RUN / FAILED | 尚无通过记录或验收失败 |

支持 Node 内置、npm 或 pnpm 常见测试摘要、Jest、Vitest、pytest 和标准 Go 测试。输出格式变化可能使计数未知。明确零通过的受支持摘要会判失败。两个连续尝试提取到相同的关键错误时，即使还有重试次数也会停止。查看 FAILURE_DIAGNOSED 事件及对应 attempt 目录定位原因。

## 需求追踪

coverage.json 使用已冻结的 mvp_features，按顺序生成 REQ-001 等编号。没有结构化清单时，读取 PRD 正文中以 REQ-001 加冒号或空格起始的条目。无法确定分母时报告不计算覆盖率。

例如需求为登录，任务说明包含“登录”，可用 test_REQ_001_login 验证真实的登录逻辑。仅在对应 Task 通过、测试输出有明确通过标记和编号时收录日志路径。跳过、未绑定与未出现具名证据的情况分别保留任务状态、UNMAPPED 或 NO_EVIDENCE。复验后的子 Run 只计本次证据。具名测试证据无法证明断言充分，需要独立检查业务行为。

## 上下文与本地链路

- CODING_RETRIEVAL 默认启用。置为 false 并重启后端可关闭本地源码和历史检索。项目已有的文档摘录继续生效。
- CODING_HISTORY_RETRIEVAL 默认启用。将其单独设为 false 并保持 CODING_RETRIEVAL=true，重启后端后仍会检索源码。检查 CONTEXT_SELECTED 事件和 metrics.json 的 history_enabled 可以核对实际配置。
- 内存 SQLite FTS5 按任务关键词检索，缺少 FTS5 时按匹配词数排序。每个文件至多选一行，共至多六条，包含文件名与行号。只选择相同会话与来源摘要的历史通过记录。
- 每次最多扫描 180 个源码文件和约 2 MB 正文，排除隐藏目录、依赖目录、敏感命名和常见凭据。启用时选中片段会进入编码器上下文，过滤无法保证排除所有敏感信息。
- TASK_CONTEXT_MAX_CHARS 默认 10000，TASK_CONTEXT_MAX_TOKENS 默认 8000。后者为中英文混合文本启发式估算，仅约束项目记忆与检索片段，未包含 CLI 内部提示词、工具结果、输出或重试反馈。
- metrics.json 按 Run 与 Task 统计耗时、重试和上下文估算。spans 的 start_seq 与 end_seq 对应 events.jsonl 中的规划、执行与验收事件。未产生闭合事件对时不会推测耗时。报告接口返回 metrics 和 coverage。历史运行可能没有这些字段。统计留在本机。

## 复现对照评测

在 backend 目录安装开发依赖后执行以下命令。

```sh
python -m coding_evaluation
python -m pytest -q
```

[20 个固定样例](../evals/coding_cases/planner.jsonl)覆盖中文技术栈、混合项目和已有项目清单。指标是最后一个任务的验收命令列表与预期完全一致。旧版基线复现 99a5736 中二选一的规则，新版调用 SimplePlanner。该集合为针对已知问题编写的回归集，没有运行真实模型，不代表泛化能力或编码成功率。

对已有运行做配对比较时，用一个本地 JSON 文件列出以下结构的记录，目录相对于文件所在目录。不要把私有运行记录提交到仓库。

```json
[
  {
    "id": "login-01",
    "baseline": "runs/old",
    "candidate": "runs/new",
    "baseline_oracle_pass": false,
    "candidate_oracle_pass": true
  }
]
```

运行 `python -m coding_evaluation --pairs pairs.json`。每个目录需包含本次生成的 metrics.json 和 coverage.json。比较器检查需求摘要、执行器、需求总数、终态和重复 Run。实验者还需固定初始代码、模型版本、预算和环境，每组只改变目标变量。oracle_pass 由独立业务测试提供，未评判时省略。仅对已独立评判的成功运行统计误通过率。费用或分母未知时输出 null，P95 使用最近秩。

前端在 frontend 目录执行 `npm ci`、`node --test tests/coding.test.mjs` 和 `npm run build`。渲染测试覆盖旧报告兼容和新统计信息。


## 历史任务检索对照

在 backend 目录执行 `python -m coding_history_eval`。[对照脚本](../backend/coding_history_eval.py) 使用临时目录、SQLite、Simple Planner 的 update 任务和实际的上下文选择器。两组保留相同的源码、需求和预算，只改变是否传入历史候选。

同一会话与需求版本下最多读取最近 80 个有实际尝试的通过任务。检索片段包含脱敏标题、计划范围及明确通过的需求编号。通用的更新任务标题不足以区分功能，有结构化清单时另提取至多 6 个功能名。检索到的历史通过记录不能替代本次验收。

| 本地固定样例 | 不传历史 | 传入历史 |
| --- | ---: | ---: |
| 同时包含预期范围和通过编号的正例 | 0/4 | 4/4 |
| 无关对照中出现历史片段 | 0/1 | 0/1 |
| 命中预期源码位置 | 5/5 | 5/5 |
| 5 条上下文估算 Token 总和 | 396 | 523 |

这是检索到执行器输入之间的数据检查。样例为合成数据，未调用编码模型。比较真实交付时应从同一份项目与历史快照分别启动两组，固定模型、预算、任务与独立验收用例，仅切换历史开关。再用上述配对评测核对成功率、首轮通过率和成本。
