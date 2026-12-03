---
name: otto-git
description: >-
  多模式、带风险刹车与身份强绑定的 Git 工作流 Skill，覆盖规范提交（Commit）、提 PR/MR 待审（PR）、
  低风险锁头合入（Ship）以及显式分权的同步/清理/恢复（Sync / Clean / Recover）。支持 GitHub（gh）、GitLab（glab）、
  Gitee 与自建远端，以及用户显式授权的个人仓直推；从可信基线读取 AGENTS.md / CLAUDE.md 的 otto-dev 规则，
  分对象扫描 index 暂存区与待推历史提交的密钥/大 blob，Ship 模式下命中高风险、策略/CI 改动、大改动或越界自愈时自动停在 PR
  并建议联动 otto-code-review；默认英文 Conventional Commits 与无 AI 署名 PR 正文，可选启用 Vercel 诊断探测。
  需要提交代码、拆分原子提交、建分支提 PR/MR、合入主干、同步主干、清理已合并分支或排查冲突时使用；不用于代码审查
  （交给 otto-code-review）、形式化验证（交给 otto-formal-verify）、文稿润色（交给 otto-humanize）或纯 Git 概念问答。
license: MIT
compatibility: >-
  核心脚本仅依赖 Git 与 Python 3.10+ 标准库（已验证 Windows，兼容 macOS 与 Linux）；
  GitHub PR 合并自动化依赖已登录的 gh CLI；GitLab 可选 glab CLI（未安装时仅推送并标为 PUSHED_AWAITING_PR）；
  Vercel 探测默认仅作可选诊断（不自动绕过 GitHub pending 检查）。
metadata:
  version: "1.1.0"
---

# otto-git

`SKILL_DIR` 指当前 Skill 的绝对目录；`<python>` 指 Python 3.10+（Windows 常用 `python` 或 `py -3`，macOS/Linux 常用 `python3`）；
`PREFLIGHT` 是 `<python> "$SKILL_DIR/scripts/git_preflight.py"` 的简写；
`WAIT_MERGE` 是 `<python> "$SKILL_DIR/scripts/wait_and_merge.py"` 的简写。

## 核心规则

- **先体检后动仓库，探针失败一律阻断（Fail-Closed）**：任何写操作前先跑只读脚本 `PREFLIGHT --workspace "<项目路径>" --json`，必须检查退出码与 `status == "OK"`。命中密钥、敏感文件、未完成操作、冲突、`[禁改目录]` 或 `SCAN_INCOMPLETE` 时立即停止，绝不把探测失败当干净放行。
- **严守非破坏性底线与零写 `--dry-run`**：绝不使用 `git push --force`、`git reset --hard`、`git clean -fd`、`--no-verify`、盲清用户已有 index 或误删未验证分支。`WAIT_MERGE` 只做身份核验、检查等待与锁头合入，**绝不自动删分支、改 draft 状态或切本地分支**。
- **按显式授权分流，不靠模糊词偷偷升级权限**：
  - 审查类请求转 `otto-code-review`（只读）；
  - 「提交 / commit」只走 **Commit**；
  - 「提 PR / 开 MR / 上线 / 发布」默认走 **PR**（停在 PR 等人看）；
  - 仅在用户明确授权合入主干（如 `ship` / `合入主干` / `走完提 PR 并合并` / `merge PR #N`）时才进入 **Ship**；
  - **Sync**（同步主干）、**Clean**（清理已合并本地分支）、**Recover**（排查/恢复中断现场）各自独立授权，说「恢复现场」不授权删分支；
  - **Direct Push** 仅在用户明确指定个人仓直推目标分支时触发，且须核对 `remote.push_url` 并先快进、再验证、再显式 refspec 推送。
- **局部提交严禁夹带已有暂存**：Commit 前必须核对**完整 `git diff --cached`**（路径与 hunk）。若用户 index 中已有无关预暂存，或同一文件混有本次改动与无关草稿，**立即停止询问**，严禁靠精准 `git add` 掩盖既有 index，也不擅自 `git reset`。
- **可信策略加载与 Ship 风险刹车**：`otto-dev` 规则优先从可信基线 `<base_ref>` 加载；改动 `AGENTS.md` / `CLAUDE.md` / CI workflow / `.gitmodules`、命中高风险目录、验证资产、大改动（`>12` 文件或 `>400` 增删行）、非 GitHub 平台，或冲突/CI 自愈改动超过 `30` 行增删 / 动到对外契约时，**自动停在 PR 并建议先运行 `otto-code-review`**。「已 review，继续合入 #N」必须绑定具体仓库、PR 号与已审完整 SHA；头提交变化须重新确认，且不可绕过密钥、禁改或分支保护。
- **默认英文规范提交与诚实证据边界**：分支名、Conventional Commit、PR 标题与正文默认**英文**，绝不附带 `🤖 Shipped via ...` 或任何 AI 署名；始终汇报实际运行命令、结果与未验证层级，绝不把 `QUEUED` / `AUTO_MERGE_ENABLED` / `PUSHED_AWAITING_PR` 报成已完成。

## 先选工作模式（按显式授权）

| 模式 | 授权触发示例 | 核心路径 | 默认停止点 |
| --- | --- | --- | --- |
| **Commit** | `commit` / `提交一下` / `拆原子提交` | `PREFLIGHT` → 核对完整 `git diff --cached` → 英文 Conventional Commit → 跑局部快测 | 本地提交完成（**不 push**） |
| **PR** | `提 PR` / `开 MR` / `上线` / `发布` | 同步主干 → 独立 worktree 或干净分支组装 → 验证 → 显式推送 → 创建英文 PR/MR | PR/MR 创建完成或 `PUSHED_AWAITING_PR`（**不 merge**） |
| **Ship** | `ship` / `合入主干` / `走完提 PR 并合并` | 走完 `PR` → 检查风险刹车 → 低风险调 `WAIT_MERGE`（绑定 host/repo/base/完整 SHA） | 远端实测 `MERGED`；**触线停在 PR 并建议 `otto-code-review`** |
| **Sync / Clean / Recover** | `同步 main` / `清理已合并分支` / `恢复冲突现场` | 按具体子动作分别执行快进同步、基于明确 base 祖先检验的分支清理，或中断恢复 | 仅完成所授权的单一子动作并输出报告 |
| **Direct Push**（显式例外） | `直接推 main` / `direct push`（个人小仓） | 核对 `push_url` → `git fetch` + 确认快进 → 在最终提交上跑验证 → 显式 refspec 推送 | 推送完成（落后或分叉即停，禁止 `--force`） |

## 工作流

### 0. 只读体检与边界分流（所有模式必跑）

```text
PREFLIGHT --workspace "<项目路径>" --json
```

逐项检查返回（PowerShell 5.1 下每步独立检查 `$LASTEXITCODE`，不假设 `&&` 可用）：
- `status != "OK"` 或退出码非 `0`（`BLOCK_PREFLIGHT` / `SCAN_INCOMPLETE`）：先排障、排除敏感文件或处理冲突，严禁继续提交或推送。
- `repository.has_commits == false`（首次空仓）：只允许执行 **Commit** 完成首次提交（并由用户确认无基线的策略与测试命令），不进入依赖 `<base_ref>` 的 PR/Ship 流程。
- `repository.detached_head == true`：先显式切到或新建命名分支再继续，不在 detached HEAD 上直接提交后切走。
- `profile.profile_trust == "untrusted_working_tree"` 或 `profile.profile_conflicts` 非空：先向用户确认真实策略与验证命令。

### 1. Commit 模式

1. 阅读 [references/pr-and-commit-style.md](references/pr-and-commit-style.md)。
2. 若 `changes.has_preexisting_staged` 为 `true`，先检查完整 `git diff --cached`：发现无关预暂存或同文件混合 hunk 时立即停止询问。
3. 确认仅包含本次目标改动后，运行可信基线中的 `quick_test`；钩子失败修根因重试，严禁 `--no-verify`。
4. 提交完成即停，汇报 commit SHA、message、纳入文件与验证证据。

### 2. PR 模式（多平台自适应）

1. 核对 `remote.url` 与 `remote.push_url`（若两者不同先明确提示）。先 `git fetch --prune <remote>` 刷新远端基线。
2. **草稿隔离**：若工作区同时存在无关草稿，按 [references/conflict-and-recovery.md](references/conflict-and-recovery.md) **优先使用独立 `git worktree`** 组装和验证发布内容；隔离失败就停，不回退到原工作树盲提。
3. 核对本地待推历史（再跑一次 `PREFLIGHT` 确认 `push_history` 无密钥/大 blob 遗漏）并运行合并门禁/测试。
4. 显式推送：`git push -u <remote> HEAD:refs/heads/<branch>`。
5. 按平台创建 PR/MR：
   - **`github`** 且 `gh` 可用：复用既有 PR 时必须核对其 `headRepository` 与 `baseRefName == <base>` 一致；新建用 `gh pr create --repo <host_qualified_repo> --base <base> --head <branch>`，正文遵循英文高信号模板（无 AI 署名）。
   - **`gitlab`** 且 `glab` 可用：用 `glab mr create` 创建；无 `glab` 时输出 `remote.pr_create_url` 与英文标题/正文，状态报 **`PUSHED_AWAITING_PR`**（绝不称已创建 PR）。
   - **`gitee` / `bitbucket` / `generic`**：推送后输出可用链接（generic 不伪造创建 URL）与英文模板，状态报 **`PUSHED_AWAITING_PR`**。
6. 若为 `PR` 模式，到此停止。

### 3. Ship 模式（风险刹车 + 身份锁头合入）

先阅读 [references/ship-gates.md](references/ship-gates.md) 核对刹车条件、自愈预算与退出码处置。

1. **风险刹车检查**：若 `PREFLIGHT` 标出 `risk.risk_brakes` 或 `risk.capability_limits` 非空（或解冲突/修错期间生产代码增删总量 `>30` 行、涉及契约变化），完成第 2 步后**自动停在 PR**，列出精确触发原因与验证证据，并**建议运行 `otto-code-review`**。
2. **低风险 GitHub PR 锁头合入**：记录本地已验证并推送的**完整 40 位 SHA**（`git rev-parse HEAD`），统一调用：

```text
WAIT_MERGE <pr-number> --workspace "<项目路径>" --repo "<host_qualified_repo>" --expected-base "<base>" --expected-head "<full-40-sha>" --strategy squash --timeout 240
```

   - 参数说明：全局共享单一 `--timeout` 截止时间；可用 `--require-check <name>` 锁定预期检查集合；`--probe-vercel auto` 默认仅作诊断（报错快速失败，**不自动绕过 pending**，仅在用户显式要求加 `--allow-vercel-bypass` 且部署 SHA 吻合时才允许放行）；`--dry-run` 严格零写操作。
   - 按退出码分支处置（详见 [references/ship-gates.md](references/ship-gates.md)）：`0` 确认 `MERGED` 即完成（不自动删分支或切本地分支；需要回主干或清本地旧分支时提示用户按需走 `Sync` / `Clean`）；`8` 区分 `QUEUED` / `AUTO_MERGE_ENABLED` / `MERGE_NOT_COMPLETED`，严禁在 `OPEN` 时宣布已合并；`9`（`HEAD_CHANGED`）或 `10`（`TARGET_MISMATCH`）立即停止核查。

### 4. Sync / Clean / Recover（独立子动作）

- **Sync**：`git fetch --prune <remote>`；若在主分支且工作区干净，先查 `git merge-base --is-ancestor HEAD <remote>/<base>`，仅可快进时 `git merge --ff-only <remote>/<base>`；有本地独有提交时保留并如实报告。
- **Clean**：仅在用户明确要求清理分支时运行 `PREFLIGHT --workspace "<项目路径>" --list-merged-branches --json`（脚本已用 `merge-base --is-ancestor` 对明确 `<base_ref>` 做严格祖先校验并排除所有 worktree 占用分支），仅对返回清单执行安全删除；squash 合并后的本地分支默认保留，除非用户逐个确认。
- **Recover**：按 [references/conflict-and-recovery.md](references/conflict-and-recovery.md) 诊断中断现场，询问继续还是安全中止，绝不顺手清理其他分支。

## 按需参考路由

- [references/pr-and-commit-style.md](references/pr-and-commit-style.md)：英文 Conventional Commits、完整暂存区核对、原子提交与无 AI 署名 PR/MR 模板。
- [references/ship-gates.md](references/ship-gates.md)：可信基线门禁、风险刹车 vs 平台限制、跨轮自愈预算、`wait_and_merge.py` 退出码矩阵与可选 Vercel 诊断细则。
- [references/conflict-and-recovery.md](references/conflict-and-recovery.md)：独立 worktree 优先草稿隔离、事务式字面路径 stash、冲突仲裁、PowerShell 5.1 安全写法与中断恢复。
- `scripts/git_preflight.py` 与 `scripts/wait_and_merge.py`：零依赖 Python 3.10+ 核心脚本；修改后运行 `<python> -m unittest discover -s "$SKILL_DIR/tests" -v`。
