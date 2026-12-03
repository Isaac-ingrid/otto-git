<p align="right">
  <a href="./README.md">English</a> | <strong>简体中文</strong> | <a href="./SKILL.md">SKILL.md</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/zh-CN/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/zh-CN/hero-light.svg">
    <img src="./assets/readme/zh-CN/hero-light.svg" width="100%" alt="otto-git 首屏总览：左侧展示四种 Git 工作模式与非破坏性边界，右侧发布闸门卡展示预检阻断、命中风险刹车停在 PR 并建议联动 otto-code-review，以及低风险锁头校验合入">
  </picture>
</p>

**`otto-git` 是一个面向 AI 编程 Agent 的多模式、带风险刹车 Git 工作流 Skill。** 动仓库前先跑零依赖只读预检，在 `Commit`、`PR`、`Ship` 与 `Sync & Clean` 四种模式下严守停止边界，并在 `Ship` 命中高风险改动时自动停在 PR 交回人工复核。

<p align="center">
  <a href="#解决什么问题">解决什么问题</a> |
  <a href="#工作流程与模式">工作流程</a> |
  <a href="#快速开始">快速开始</a> |
  <a href="#使用示例">使用示例</a> |
  <a href="#能力边界隐私与兼容性">边界与隐私</a> |
  <a href="#目录结构">目录结构</a>
</p>

## 解决什么问题

常见的“一键 ship”提示词在个人静态站点上很顺手，但在多仓库工程和 Windows 环境下常留下隐蔽事故：刚 push 建 PR 就因为 GitHub Actions 还没来得及注册检查而跳过 CI 秒合；盲目 `git add -A` 把 `.env` 或整文件 CRLF 换行翻写推上远端；或者 Agent 为了让 CI 变绿改了大段业务逻辑后直接合进 `main`。

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <strong>1. 零依赖只读前置体检</strong><br>
      <code>scripts/git_preflight.py</code>（Python 3.10+ 标准库）在动仓前识别远端平台、Worktree 与 <code>AGENTS.md</code> 的 <code>otto-dev</code> 配置，拦截密钥、大文件、CRLF 翻写与禁改路径。
    </td>
    <td width="50%" valign="top">
      <strong>2. 风险刹车并联动代码审查</strong><br>
      <code>Ship</code> 模式一旦命中高风险目录、形式化/验证资产、文件膨胀、<code>&gt;12</code> 文件、<code>&gt;400</code> 行代码或越界自愈，自动停在 PR 并建议先运行 <a href="https://github.com/Isaac-ingrid/otto-code-review"><code>otto-code-review</code></a>。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>3. 锁头校验合入与 CI 防秒合</strong><br>
      <code>scripts/wait_and_merge.py</code> 自动等待 CI 注册静默期、通过 <code>--match-head-commit</code> 锁定目标提交、重试瞬时网络抖动，并强校验远端 <code>state == "MERGED"</code> 后再回主干。
    </td>
    <td width="50%" valign="top">
      <strong>4. 多平台与 Windows 实机兼容</strong><br>
      覆盖 GitHub（<code>gh</code>）、GitLab（<code>glab</code> 或 MR 链接回退）、Gitee 与自建远端，全程 UTF-8 子进程编码、兼容次级 Worktree，默认输出英文提交与无 AI 署名的 PR 正文。
    </td>
  </tr>
</table>

### 常见事故与 `otto-git` 防护对照

| 常见一键发布踩坑 | 使用 `otto-git` 后 |
| --- | --- |
| 刚 push 建 PR，CI 还没注册（`statusCheckRollup == []`），脚本以为无检查直接秒合。 | 探测到 `.github/workflows` 时自动开启 `--settle-grace`（默认 `10s`），确认真无检查触发后再继续。 |
| 检查通过到执行 merge 之间有人新推了 commit，未经检验的代码被直接合入。 | 轮询期间锁定 `headRefOid`，合并必传 `--match-head-commit`；头提交漂移即以退出码 `9`（`HEAD_CHANGED`）中止。 |
| Agent 为修冲突或 CI 改了 80 行业务代码，还没给作者看就直接 squash 进 `main`。 | 触发自愈熔断线（净增 `>30` 行业务逻辑或变更对外契约），自动停在 PR 并建议跑 `otto-code-review`。 |
| `git add -A` 带上 `.env`、CRLF 整文件翻写，或用 `git checkout -- .` 误伤无关本地草稿。 | `git_preflight.py` 对密钥/禁改直接以退出码 `2` 阻断，用 `git diff -w` 揪出换行翻写，并用路径级 stash 安全隔离无关草稿。 |

### 前置体检脚本输出示例

动仓库前，`scripts/git_preflight.py` 先产出一份只读状态与发布闸门摘要：

```text
Workspace : ./my-service
Branch    : feat/auth-refresh @ 9a41e0c7b210 (base: origin/main, ahead +2 / behind -0)
Worktree  : primary
Remote    : github (org/my-service) | CLIs: gh
Changes   : staged=0, unstaged=2, untracked=0, unmerged=0, total_files=2, code_lines=64
CI / Prof : ci_workflows=1, otto_dev=AGENTS.md:14
Ship Gate : STOP_AT_PR_AND_REVIEW
  [BRAKES]   high_risk_paths:1
  [ADVICE]   Recommend stopping at PR and running otto-code-review before merge.
```

## 工作流程与模式

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/zh-CN/workflow-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/zh-CN/workflow-light.svg">
    <img src="./assets/readme/zh-CN/workflow-light.svg" width="100%" alt="otto-git 三阶段执行轨道图：第一阶段运行只读 git_preflight.py 体检，第二阶段按四种模式与停止边界分流，第三阶段在命中风险刹车时自动停在 PR 并建议联动 otto-code-review，低风险则经 wait_and_merge.py 锁头合入并安全回主干">
  </picture>
</p>

| 模式 | 常见触发表达 | 默认停止边界 |
| --- | --- | --- |
| **Commit** | `commit` / `提交一下` / `拆原子提交` | 本地原子提交完成即停（**绝不 push**） |
| **PR** | `提 PR` / `开 MR` / `推分支建 PR` | 推分支并创建英文结构化 PR/MR 即停（**绝不 merge**） |
| **Ship** | `ship` / `上线` / `合入主干` | 强校验 `MERGED` + 安全回主干；**任一风险刹车命中即停在 PR** |
| **Sync & Clean** | `同步 main` / `清理旧分支` / `解冲突` / `恢复现场` | 输出安全快进、已合并分支清理或非破坏性恢复报告 |
| **Direct Push**（显式例外） | `直接推 main` / `direct push`（仅个人小仓） | 体检 + 快测 + `pull --ff-only` + `push`（禁止 `--force`） |

> [!IMPORTANT]
> **默认严格非破坏性。** 绝不执行 `git push --force`、`git reset --hard`、`git clean -fd` 或 `--no-verify`。GitHub 确认 squash 合并后，`--sync-local` 仅在本地分支最新提交 SHA 与远端已合并 PR 的 `headRefOid` 完全一致时才删除该本地分支，杜绝误删未推送提交。

<details>
<summary><strong>Ship 风险刹车线与 <code>wait_and_merge.py</code> 退出码矩阵（展开查看）</strong></summary>

#### 触发 `Ship` 自动停在 PR 的条件

- 命中 `do_not_edit` 禁改目录（在提交前即以退出码 `2` 阻断）。
- 命中 `high_risk` 高风险目录或 `formal_watch` / 验证资产（`formal/**`、`*.tla`、`.agents/skills/verify-*/**`）。
- 触发文件膨胀（代码文件 `>500` 行且净增 `>=30` 行，或新建代码文件 `>400` 行）或大改动（`>12` 个文件或 `>400` 行代码）。
- 存在未清理的大文件、垃圾产物或 CRLF 整文件翻写告警。
- 冲突解决或 CI 修复对生产业务逻辑净改动超过 `30` 行，或涉及对外契约变化。
- 非 GitHub 远端、缺少 `gh` CLI，或分支保护要求人工审批。

#### `wait_and_merge.py` 退出码处置

| 退出码 | JSON `status` | 处理动作 |
| --- | --- | --- |
| `0` | `MERGED` / `READY_TO_MERGE` | 已核验远端 `MERGED`、清理远端分支（容错自动删分支 404/422）并完成可选 `--sync-local` |
| `2` | `CLOSED` | PR 已关闭未合并，立即停止并回报 |
| `3` | `EXTERNAL_BLOCKER` | 权限不足、分支保护或必需人工审批，给出唯一待办动作并暂停 |
| `4` | `CONFLICT` | 拉取合并主干、解冲突、核对自愈熔断、重验并推送后重试 |
| `5` | `BEHIND` | 拉取合并主干、重验并推送后重试 |
| `6` | `CHECKS_FAILED` | 用 `gh run view --log-failed` 查根因，在熔断边界内修复推送并重试 |
| `7` | `CHECKS_TIMEOUT` | 到达硬超时，检查卡住任务或外部平台状态 |
| `8` | `MERGE_NOT_COMPLETED` | 合并队列或自动合并使 PR 仍处 `OPEN`，严禁提前宣布完成 |
| `9` | `HEAD_CHANGED` | 等待期头提交变化或触发 `--match-head-commit` 保护，先核查新提交再重验 |

</details>

## 快速开始

**前置条件**：Git 与 Python 3.10+（仅用标准库，无需 `pip install`）。GitHub 自动化需已登录 [GitHub CLI（`gh`）](https://cli.github.com/)；GitLab 可选安装 [`glab`](https://gitlab.com/gitlab-org/cli)；仅在需要探测卡住的 Vercel 预览状态时才可选使用 `vercel` CLI（`--probe-vercel auto|on|off`）。

### 1. 安装 Skill

**方式一：直接让 Agent 安装（推荐）**

```text
请帮我安装这个 Skill：https://github.com/Isaac-ingrid/otto-git
```

**方式二：命令行安装**

```bash
npx skills add Isaac-ingrid/otto-git
```

**方式三：手动克隆**到客户端的 skills 目录（如 `~/.claude/skills/`、`~/.codex/skills/` 或 `~/.gemini/config/skills.json` 挂载目录）：

```bash
git clone https://github.com/Isaac-ingrid/otto-git.git
```

### 2. 跑一次只读预检

```bash
python scripts/git_preflight.py --workspace .
```

*完成标志*：命令返回退出码 `0`（发现阻断项时返回 `2`），输出当前分支、识别到的代码托管平台、`otto-dev` 规则来源与 `Ship Gate` 判定，且不修改仓库内任何文件。

### 3. 可选：复用 `AGENTS.md` 中的 `otto-dev` 配置

`otto-git` 与 [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review) 读取同一份 `AGENTS.md` / `CLAUDE.md` 单源配置：

```markdown
## otto-dev
- 快测：`python -m unittest discover -s tests`
- 合并门禁：`python -m unittest discover -s tests -v`
- 高风险目录：`src/auth/**`、`src/storage/**`
- 禁改目录：`vendor/**`
```

## 使用示例

### 在对话中触发

```text
# Commit 模式：按职责拆成英文原子提交，停在本地不推
用 otto-git 把当前工作区改动拆成规范的原子提交，不要 push。

# PR 模式：同步主干、切分支、跑门禁、推送并建英文 PR（不合并）
用 otto-git 帮我提一个 PR。

# Ship 模式：低风险自动锁头合入，高风险自动停在 PR 并建议先 review
ship

# Sync & Clean 模式：安全快进主干并清理已合并本地分支
用 otto-git 同步 main 并清理已经合并的旧分支。

# 显式个人仓直推（绝不隐式默认触发）
用 otto-git 把这处文档小改直接推到 main。
```

### 直接调用脚本

```bash
# 输出 JSON 供 Agent 或 CI 消费
python scripts/git_preflight.py --workspace "<项目路径>" --json

# 列出已合并到主干且未被其他 Worktree 占用的本地分支
python scripts/git_preflight.py --workspace "<项目路径>" --list-merged-branches

# 限时等 CI + 锁头校验合并 + 强校验 MERGED + 跨平台安全回主干
python scripts/wait_and_merge.py 42 --workspace "<项目路径>" --strategy squash --timeout 240 --sync-local

# 显式关闭可选 Vercel 状态探测
python scripts/wait_and_merge.py 42 --workspace "<项目路径>" --probe-vercel off
```

## 能力边界、隐私与兼容性

### 多平台支持矩阵

| 托管平台 | 自动识别范围 | PR / MR 创建 | 校验式自动合入 |
| --- | --- | --- | --- |
| **GitHub** | `github.com`、`github.*` | `gh pr create` | 支持（`scripts/wait_and_merge.py`） |
| **GitLab** | `gitlab.com`、`*gitlab*` | `glab mr create`（未装则推分支 + MR 链接与英文模板） | 停在 MR |
| **Gitee / Bitbucket / 自建远端** | `gitee.com`、`bitbucket.org`、企业内网地址 | 推分支 + PR/MR 网页链接与英文模板 | 停在 PR/MR |
| **个人仓直推** | 仅在用户显式要求时触发 | 不适用 | 体检 + 快测 + `pull --ff-only` + `push` |

### 明确不做什么与隐私边界

- **职责分工**：深度审查交给 [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review)，协议验证交给 [`otto-formal-verify`](https://github.com/Isaac-ingrid/otto-formal-verify)，文稿润色交给 [`otto-humanize`](https://github.com/Isaac-ingrid/otto-humanize)。
- **本地凭据边界**：脚本不采集任何 API Key，不发送遥测数据，认证完全委托给本机 Git、`gh`、`glab` 或可选 `vercel` CLI。
- **已验证范围（Windows · Python 3.10+）**：`19` 项单测与真实 Git 仓测试全过，覆盖多平台 URL、`otto-dev` 门禁、密钥拦截、CRLF 翻写、中文路径、三方冲突、次级 Worktree、CI 静默期、锁头合入与 squash 安全清分支。
- **未验证与平台边界**：macOS / Linux 采用 POSIX 兼容标准库路径；真实远端 GitHub / GitLab 合并取决于仓库的 CLI 登录态与分支保护策略。

## 目录结构

```text
otto-git/
├── SKILL.md
├── LICENSE
├── README.md
├── README.zh-CN.md
├── assets/
│   └── readme/
│       ├── en/
│       │   ├── hero-light.svg / hero-dark.svg
│       │   └── workflow-light.svg / workflow-dark.svg
│       └── zh-CN/
│           ├── hero-light.svg / hero-dark.svg
│           └── workflow-light.svg / workflow-dark.svg
├── references/
│   ├── pr-and-commit-style.md
│   ├── ship-gates.md
│   └── conflict-and-recovery.md
├── scripts/
│   ├── git_preflight.py
│   └── wait_and_merge.py
└── tests/
    ├── test_git_preflight.py
    └── test_wait_and_merge.py
```

## 运行测试

```bash
python -m unittest discover -s tests -v
```

## 开源协议

[MIT](./LICENSE)
