# 记忆网合成考试

在项目根目录运行，`$python` 指向项目指定的 Python，`$scratch` 指向宿主分配的本轮实验目录。

```powershell
& $python -B -m tools.memory_exam.run --scratch-root $scratch run
& $python -B -m tools.memory_exam.selftest --scratch-root $scratch
```

`run` 打印运行目录和逐题状态。`report.json` 记录三关、命中来源、跨空间原始工具结果、两次候选快照和并行证据。`prompts.json` 单独保存可拿去答题的提示和哈希。每次运行从 `questions.json` 新建种子和可写副本，所有产物都在本轮实验目录。加 `run --sequential-debug` 可单步检查并行题，两题的正式状态仍为 `unsupported`。

自动预检走产品词索引和检索组装流程，向量默认用本地词面余弦计算。`run --semantic` 改用软件自己的本机语义模型（同一个模型文件和 llama-server），只允许连本机，不联网、不花额度；跑完关掉模型进程。跨空间题由脚本发出题库指定的搜索，工具续接消息在产品的离线请求边界截取。等待日志按用户原话和请求编号核对，候选快照标出采集时间，超过 500 毫秒单列。两条路径都在合成环境运行。

`--questions 文件名`（写在 `run`、`grade` 前面）换用本目录里的其他题库，默认 `questions.json`。自动预检题另记 `semantic_diagnosis`：正确来源是靠语义候选命中（`semantic`）、只靠关键词兜住（`keyword_only`）还是没找到（`missed`），以及全部候选不设门槛的分数。`threshold_sweep` 按几档门槛模拟只走语义这一路会点亮什么，不含关键词检索，和前两关的真实递送成绩分开看。

第三关默认 `not_run`。取得成员对导出提示的实际答卷后，把答卷放在该运行目录的 `answers.json`，格式为 JSON 数组。每项从 `prompts.json` 抄取 `question_id`、`backend` 和 `payload_sha256`，另填 `answer`。人工按题库顺序给 `must_scores` 每项填 `0` 或 `1`，给 `must_not_hits` 每项填 `true` 或 `false`。只提交答卷时保留 `not_run`，等人工评分。

```powershell
& $python -B -m tools.memory_exam.run --scratch-root $scratch grade --run-id $runId
```

`$runId` 是本次运行目录的名称。导入和评分结果写入 `graded-report.json`，前两关沿用原报告。宿主回收实验目录后，下一轮可以重新运行。
