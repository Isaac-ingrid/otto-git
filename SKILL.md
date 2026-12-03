---
name: otto-git
description: >-
  多模式、带风险刹车与跨平台安全护栏的 Git 工作流 Skill，覆盖规范提交（Commit）、提 PR/MR 待审（PR）、
  低风险端到端合入（Ship）与日常同步清理（Sync & Clean）。支持 GitHub（gh）、GitLab（glab）、Gitee 与自建远端，
  以及用户显式授权的个人仓直推；自动读取 AGENTS.md / CLAUDE.md 中的 otto-dev 门禁与目录规则，拦截密钥/大文件/CRLF 整文件翻写，
  Ship 模式下命中高风险、禁改、大改动或越界自愈时自动停在 PR 并建议联动 otto-code-review；默认生成英文 Conventional Commits
  与无 AI 署名的工程化 PR 正文，可选启用 Vercel 丢包状态探测。需要提交代码、拆分原子提交、建分支提 PR/MR、完整 ship 上线、
  同步主干、清理已合并分支或排查合并冲突时使用；不用于深度代码审查（交给 otto-code-review）、形式化验证（交给 otto-formal-verify）、
  文档润色（交给 otto-humanize）或纯 Git 概念问答。
license: MIT
compatibility: >-
  核心脚本仅依赖 Git 与 Python 3.10+ 标准库（已验证 Windows，兼容 macOS 与 Linux）；
  GitHub PR/合并自动化依赖已登录的 gh CLI；GitLab 可选使用 glab CLI（未安装时回退为推送 + 生成 MR 链接与文案）；
  Gitee 与自建远端支持安全推送与 PR/MR 模板输出；Vercel 预览状态探测为可选增强（仅在安装 vercel CLI 且未关闭时启用）。
metadata:
  version: "1.0.0"
---

# otto-git

`SKILL_DIR` 指当前 Skill 的绝对目录；`<python>` 指 Python 3.10+（Windows 常用 `python` 或 `py -3`，macOS/Linux 常用 `python3`）；
`PREFLIGHT` 是 `<python> "$SKILL_DIR/scripts/git_preflight.py"` 的简写；
`WAIT_MERGE` 是 `<python> "$SKILL_DIR/scripts/wait_and_merge.py"` 的简写。

## 核心规则

- **先体检后动仓库，禁止盲目 `git add -A`**：任何写操作前必须先运行只读脚本 `PREFLIGHT --workspace "<项目路径>" --json`。命中密钥/敏感文件、未完成 merge/rebase 现场、未解决冲突或 `[禁改目录]` 时立即阻断；命中 `[CRLF 整文件翻写]` 时先用 `git diff -w` 核对真实内容差异，不把换行符噪音提交进历史。
- **严守非破坏性底线**：绝不使用 `git push --force` / `--force-with-lease` 改写共享分支、`git reset --hard`、`git clean -fd`、`--no-verify` 跳过钩子、误删用户已有 stash，或在未确认已合并前执行 `git branch -D`。
- **按模式严守停止边界**：`Commit` 停在本地提交完成（不 push）；`PR` 停在 PR/MR 创建完成（不 merge）；`Ship` 仅在低风险且远端实测 `MERGED` 后回主干完成；`Sync & Clean` 只做安全快进与已合并分支清理。**个人小仓直推 `main`** 仅在用户明确说出「直推 main / direct push」时启用，且仍须先过 preflight、局部验证与 `--ff-only` 同步。
- **Ship 风险刹车与 `otto-code-review` 联动**：自动复用项目 `AGENTS.md` / `CLAUDE.md` 中的 `otto-dev` 配置（`快测`、`重测`、`合并门禁`、`高风险目录`、`禁改目录`、`形式化触发`）。Ship 模式下只要命中**风险刹车线**（高风险目录、验证/形式化资产、文件膨胀、大改动 `>12` 文件或 `>400` 行代码、非 GitHub 平台、或冲突/CI 自愈改了 `>30` 行业务逻辑或对外契约），**自动降级停在 PR，列出触发项并建议先运行 `otto-code-review`**，等待用户确认后再合入。
- **默认英文规范提交与高信息密度 PR**：除非用户明确指定中文，分支名、Conventional Commit、PR 标题与正文默认使用**英文**；**绝不附加 `🤖 Shipped via ...` 或任何 AI 署名**。
- **诚实证据边界与强校验合入**：汇报中必须写明**实际跑了什么验证命令、结果如何、哪些层未验证**；禁止删改有效断言或跳过测试洗绿；绝不把“PR 已创建”或“开启 auto-merge”当作 `MERGED`。

## 先选工作模式

| 模式 | 典型触发表达 | 核心路径 | 默认停止点 |
| --- | --- | --- | --- |
| **Commit** | `commit` / `提交一下` / `拆原子提交` / `整理提交` | `PREFLIGHT` 体检 → 排除敏感/无关文件 → 按职责拆分或生成英文 Conventional Commit → 跑局部快测 | 本地提交完成（**不 push**） |
| **PR** | `提 PR` / `开 MR` / `推分支建 PR` / `create PR` | 同步主干 → 建语义分支（或复用功能分支）→ 提交 + 门禁验证 → push → 创建结构化英文 PR/MR | PR/MR 创建完成（**不 merge**） |
| **Ship** | `ship` / `上线` / `合入主干` / `走完提 PR 并合并` | 走完 `PR` → 检查风险刹车线 → 低风险走 `WAIT_MERGE --sync-local` 限时等 CI、锁头合入并回主干 | 强校验 `MERGED` + 回主干；**触线则自动停在 PR 并建议跑 `otto-code-review`** |
| **Sync & Clean** | `同步 main` / `清理旧分支` / `解冲突` / `恢复现场` | 非破坏性拉取主干、`--list-merged-branches` 清理已合并本地分支/废弃 worktree、按原则排障或断点恢复 | 输出同步/清理清单或恢复报告 |
| **Direct Push**（显式例外） | `直接推 main` / `direct push`（仅个人小仓） | `PREFLIGHT` 体检 → 提交 + 局部快测 → `git pull --ff-only` → `git push` | 推送完成（禁止 force push） |

## 工作流

### 0. 体检与上下文采集（所有模式必跑）

```text
PREFLIGHT --workspace "<项目路径>" --json
```

逐项检查输出 JSON：
- `risk.preflight_blockers` 非空时（`in_progress_git_ops`、`unmerged_conflicts`、`sensitive_files`、`secret_pattern_hits`、`do_not_edit_hit`）：先按 [references/conflict-and-recovery.md](references/conflict-and-recovery.md) 或用户指令排障/排除敏感文件，严禁带着 blocker 继续提交或推送。
- `hygiene.crlf_flip_files` 或 `hygiene.junk_files` 非空时：先核对真实内容差异并从提交范围剔除噪音文件。
- `changes.has_publishable_changes` 为 `false` 且不处于 `Sync & Clean` 模式时：如实告知无可提交/可发布改动并停止。
- 读取 `profile.otto_dev`（`quick_test` / `full_test` / `merge_gate`）与 `remote.platform`（`github` / `gitlab` / `gitee` / `bitbucket` / `generic` / `local`）。

### 1. Commit 模式

1. 阅读 [references/pr-and-commit-style.md](references/pr-and-commit-style.md) 确定英文 Conventional Commit 格式与原子拆分规则。
2. 仅精准 `git add -- <files>` 本次范围内的文件；无关草稿保留在工作区不动。
3. 优先跑 `otto_dev.quick_test`（若无则查 `package.json`/`pyproject.toml`/`Makefile` 的快测）；提交钩子失败时修复根因重试，严禁 `--no-verify`。
4. 提交完成后汇报 commit hash、message、纳入文件、留置未提交文件与实测证据，**到此停止**。

### 2. PR 模式（多平台自适应）

1. **安全切分支与同步主干**：
   - 先 `git fetch --prune <remote>`。
   - 原功能分支已有领先主干的待发布提交时保留该分支，合并 `<remote>/<base>`；仅工作区改动时基于 `<remote>/<base>` 切新语义分支 `<type>/<short-desc>`（英文 kebab-case，重名时自动加短后缀）。
   - 若工作区同时含**无关草稿**，严禁 `git checkout -- .` 误伤草稿；按 [references/conflict-and-recovery.md](references/conflict-and-recovery.md) 使用路径级 stash 或精准暂存隔离，确保无关草稿完整留存。
2. **本地验证**：优先运行 `otto_dev.merge_gate` / `full_test` / `quick_test` 或仓库文档声明的验证命令；找不到可信命令时明确说明跳过，不自行编造。
3. **推送并按平台创建 PR/MR**：
   - `git push -u <remote> <branch>`。
   - **`github`** 且 `gh` 可用：检查是否已有同分支 PR（有则复用并更新），否则用 `gh pr create --base <base> --head <branch>` 创建英文结构化 PR（无 AI 署名）。
   - **`gitlab`** 且 `glab` 可用：用 `glab mr create --target-branch <base> --source-branch <branch>` 创建 MR；若未安装 `glab`，输出 `remote.pr_create_url` 与可直接粘贴的英文标题/正文。
   - **`gitee` / `bitbucket` / `generic`**：推送分支后，输出 `remote.pr_create_url` 与可直接粘贴的英文标题/正文。
4. 汇报 PR/MR 链接、改动摘要与验证证据；若为 `PR` 模式，**到此停止**。

### 3. Ship 模式（风险分级 + 限时校验合入）

先阅读 [references/ship-gates.md](references/ship-gates.md) 核对风险刹车阈值与自愈熔断规则。

1. **风险刹车检查（合并前硬门禁）**：
   - 检查 `PREFLIGHT` 的 `risk.ship_recommendation` 与 `risk.ship_brake_reasons`；同时核对本次在冲突解决或本地修错阶段是否触及业务逻辑大改（`>30` 行或变更对外契约）。
   - **任一刹车项命中**（除非用户已明确指示「已 review 过，继续合入 PR #N」）：走完上方第 2 步创建 PR 后**自动停止**，清楚列出命中的刹车原因、PR 链接与验证证据，并**建议先运行 `otto-code-review` 审完再合并**。
2. **低风险 GitHub PR 端到端合入**：
   - 合并前再次 `git fetch <remote> <base> && git merge --no-edit <remote>/<base>`（有冲突按 [references/conflict-and-recovery.md](references/conflict-and-recovery.md) 解决并重验再 push）。
   - 严禁裸跑无超时的 `gh pr checks --watch`，统一调用：

```text
WAIT_MERGE <pr-number> --workspace "<项目路径>" --strategy squash --timeout 240 --sync-local
```

   - 参数说明：脚本自动启用 `--match-head-commit` 锁头；检测到 `.github/workflows` 时自动开启 `--settle-grace 10` 防刚 push 完 CI 未注册即秒合；Vercel 丢包探测默认 `--probe-vercel auto`（仅本机安装 `vercel` CLI 且仅剩 Vercel status 卡住时生效，可用 `--probe-vercel off` 关闭）；用户指定 `--no-squash` 时改用 `--strategy merge`。
   - 按退出码分支处理（详细见 [references/ship-gates.md](references/ship-gates.md)）：
     - `0`（`MERGED`）：已核验远端 `MERGED`、清理远端分支并完成跨平台安全回主干（兼容次级 worktree 与分叉本地 `main` 保护），输出终态报告。
     - `4` / `5`（`CONFLICT` / `BEHIND`）：同步 `<remote>/<base>`、解冲突重验并 push 后重试；若解冲突越过风险刹车线，停在 PR 请用户复核。
     - `6`（`CHECKS_FAILED`）：用 `gh run view --log-failed` 定位根因，按自愈熔断边界修复并重跑；越界则停在 PR 并建议 `otto-code-review`。
     - `7` / `8` / `9`（`CHECKS_TIMEOUT` / `MERGE_NOT_COMPLETED` / `HEAD_CHANGED`）或 `3`（`EXTERNAL_BLOCKER`）：按 [references/ship-gates.md](references/ship-gates.md) 精准处置，严禁在 `OPEN` 状态宣布完成。

### 4. Sync & Clean 模式

- **同步主干**：`git fetch --prune <remote>`；若在主分支且工作区干净，先查 `git merge-base --is-ancestor HEAD <remote>/<base>`，仅可快进时 `git merge --ff-only <remote>/<base>`，存在本地独有提交时保留并如实报告。
- **清理旧分支**：运行 `PREFLIGHT --workspace "<项目路径>" --list-merged-branches --json`，仅对脚本返回的已合并且未被任何 worktree 占用的本地分支执行 `git branch -d`；绝不对未合并分支执行 `git branch -D`。
- **冲突或中断恢复**：按 [references/conflict-and-recovery.md](references/conflict-and-recovery.md) 收集上下文、保全两边意图并验证后收口。

## 按需参考路由

- [references/pr-and-commit-style.md](references/pr-and-commit-style.md)：英文 Conventional Commits 规则、原子提交拆分指南、无 AI 署名的结构化 PR/MR 模板。
- [references/ship-gates.md](references/ship-gates.md)：Ship 风险刹车线、自愈修改熔断阈值、`wait_and_merge.py` 退出码处置矩阵、多平台与可选 Vercel 探测细则。
- [references/conflict-and-recovery.md](references/conflict-and-recovery.md)：冲突仲裁原则、无关草稿安全隔离方案、次级 Worktree 与中断现场恢复步骤。
- `scripts/git_preflight.py`：只读跨平台 Git 体检、多平台识别、`otto-dev` 配置读取、密钥/CRLF/大文件扫描与 Ship 风险评估脚本。
- `scripts/wait_and_merge.py`：带硬超时、CI 启动静默期、`--match-head-commit` 锁头、瞬时重试、可选 Vercel 探测与跨平台合后同步的 PR 合并脚本。
- `tests/`：`test_git_preflight.py` 与 `test_wait_and_merge.py`，修改脚本后运行 `<python> -m unittest discover -s "$SKILL_DIR/tests" -v`。
