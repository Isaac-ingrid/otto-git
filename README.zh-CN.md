<p align="right">
  <a href="./README.md">English</a> | <strong>简体中文</strong> | <a href="./SKILL.md">SKILL.md</a>
</p>

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/zh-CN/hero-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/zh-CN/hero-light.svg">
    <img src="./assets/readme/zh-CN/hero-light.svg" width="100%" alt="otto-git 首屏总览：左侧展示四种 Git 工作模式与显式授权边界，右侧发布闸门卡展示预检阻断、命中风险刹车停在 PR 并建议联动 otto-code-review，以及低风险 40 位 SHA 锁头校验合入">
  </picture>
</p>

**`otto-git` 是写给 AI 编程 Agent 用的 Git 工作流 Skill。** 每次改动仓库前，它先对实际暂存区和待推历史做一次只读预检，再按你的明确授权执行 `Commit`、`PR`、`Ship` 或 `Sync / Clean / Recover`；一旦遇到高风险改动，自动停在 PR 等你复核。

<p align="center">
  <a href="#快速开始">快速开始</a> |
  <a href="#工作流程与模式">工作流程</a> |
  <a href="#解决什么问题">解决什么问题</a> |
  <a href="#使用示例">使用示例</a> |
  <a href="#能力边界隐私与兼容性">边界与隐私</a> |
  <a href="#目录结构">目录结构</a>
</p>

## 快速开始

**前置条件**：Git 与 Python 3.10+（只用标准库，无需 `pip install`）。GitHub 自动化需要提前登录 [GitHub CLI（`gh`）](https://cli.github.com/)；GitLab 可选安装 [`glab`](https://gitlab.com/gitlab-org/cli)；如果需要排查卡住的 Vercel 预览状态，再按需安装 `vercel` CLI（`--probe-vercel auto|on|off`）。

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

*完成标志*：命令返回退出码 `0`（遇到阻断项或扫描不完整时返回 `2`），打印出当前分支、含 host 的仓库标识、可信 `otto-dev` 规则来源和 `Ship Gate` 判定，且不会改动仓库里的任何文件。

### 3. 可选：复用 `AGENTS.md` 中的 `otto-dev` 配置

`otto-git` 与 [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review) 共用同一套 `otto-dev` Profile v1 规则（优先从可信 `<base_ref>` 读取，未指定 `--base` 且无默认主分支时回退到 `HEAD`；`do-not-edit` 不区分大小写，遇到无法判定的非法规则直接阻断）：

```markdown
## otto-dev
- 快测：`python -m unittest discover -s tests`
- 合并门禁：`python -m unittest discover -s tests -v`
- 高风险目录：`src/auth/**`、`src/storage/**`
- 禁改目录：`vendor/**`
```

## 工作流程与模式

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="./assets/readme/zh-CN/workflow-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="./assets/readme/zh-CN/workflow-light.svg">
    <img src="./assets/readme/zh-CN/workflow-light.svg" width="100%" alt="otto-git 三阶段执行轨道图：第一阶段从可信基线跑只读预检，第二阶段按显式授权分流 Commit、PR、Ship 与 Sync/Clean/Recover，第三阶段在命中风险刹车时停在 PR 并建议联动 otto-code-review，低风险则由纯净化 wait_and_merge.py 锁头合入">
  </picture>
</p>

| 模式 | 显式授权触发示例 | 默认停止边界 |
| --- | --- | --- |
| **Commit** | `commit` / `提交一下` / `拆原子提交` | 核对完整 `git diff --cached` 后完成本地提交（**绝不 push**） |
| **PR** | `提 PR` / `开 MR` / `上线` / `发布` | 推送分支并创建英文 PR/MR，无 CLI 时报 `PUSHED_AWAITING_PR`（**绝不 merge**） |
| **Ship** | `ship` / `合入主干` / `走完提 PR 并合并` | 确认远端状态为 `MERGED`（或如实报 `QUEUED`）；**触线就停在 PR** |
| **Sync / Clean / Recover** | `同步 main` / `清理已合并分支` / `恢复冲突现场` | 只执行你授权的那一个动作（恢复现场绝不顺手删分支） |
| **Direct Push**（显式例外） | `直接推 main` / `direct push`（仅个人小仓） | 核对 `push_url` → fetch 并确认可快进 → 测最终树 → 显式 refspec 推送 |

> [!IMPORTANT]
> **只负责核验与合并，不做隐式分支改动。** `wait_and_merge.py` 不会自动删远端或本地分支，不会把 draft PR 改成 ready，也不会帮你切分支。远端分支清理建议直接开 GitHub 仓库自带的自动删除选项，本地回主干或清旧分支则显式走 `Sync` / `Clean`。

<details>
<summary><strong>Ship 风险刹车线与 <code>wait_and_merge.py</code> 退出码矩阵（展开查看）</strong></summary>

#### 触发 `Ship` 自动停在 PR 的条件

- **预检阻断（退出码 `2`，全模式拦截）**：index 或待推历史命中密钥/敏感文件、`do_not_edit`、非法 `invalid_do_not_edit` 规则、未解冲突、进行中的 Git 操作或 `scan_incomplete`。
- **策略 / CI / 子模块改动**：触及 `AGENTS.md`、`CLAUDE.md`、`.github/workflows/**`、`.gitlab-ci.yml`、`.gitattributes`、`.gitmodules` 或子模块 gitlink（`160000`）。
- **风险与改动规模**：命中高风险目录或验证资产、`>12` 文件、`>400` 增删总行（排除锁文件）、超大 blob、垃圾产物或实测 EOL 不一致。
- **跨轮自愈熔断**：解冲突或修 CI 对生产代码增删超过 `30` 行、涉及对外契约、同一失败指纹重复出现或超过 2 轮推送。
- **平台能力限制**：非 GitHub 远端、缺少 `gh` CLI 或分支保护要求人工审批。

#### `wait_and_merge.py` 退出码处置

| 退出码 | JSON `status` | 处理动作 |
| --- | --- | --- |
| `0` | `MERGED` / `READY_TO_MERGE` | 确认精确 base 与完整 40 位 SHA 已远端 `MERGED`（`--dry-run` 严格零写） |
| `1` | `ERROR` | 参数不合法或 CLI/JSON 异常，立即停止并排查 stderr |
| `2` | `CLOSED` | PR 已关闭未合并，停止并回报 |
| `3` | `EXTERNAL_BLOCKER` | Draft PR（`pr_is_draft`）、权限不足、分支保护或必需人工审批 |
| `4` | `CONFLICT` | 合并冲突；同步主干、在自愈预算内解决并重验，用新完整 SHA 重试 |
| `5` | `BEHIND` | 落后于主干；同步主干并重验后重试 |
| `6` | `CHECKS_FAILED` | 最新一次检查 attempt（或经核验的 Vercel `Error`/`Canceled`）失败 |
| `7` | `CHECKS_TIMEOUT` | 到达全局硬超时（检查挂起、缺 `--require-check` 或 `mergeable == UNKNOWN`） |
| `8` | `QUEUED` / `AUTO_MERGE_ENABLED` / `MERGE_NOT_COMPLETED` | 进入 Merge Queue、开启自动合并或仍为 `OPEN`，严禁提前宣布 `MERGED` |
| `9` | `HEAD_CHANGED` | PR `headRefOid` 缺失或与 `--expected-head` 不符，或触发 `--match-head-commit` 保护 |
| `10` | `TARGET_MISMATCH` | PR `baseRefName` 与 `--expected-base` 不符，立即停止 |

</details>

## 解决什么问题

把通用的“一键 ship”提示词拿去跑多仓库工程，很容易埋下几个隐蔽坑：只看工作区差异，会漏掉已经暂存或藏在前面提交里的密钥和大文件；合并时不锁死目标分支和完整提交 SHA，可能把等待期间新推上来的未验证代码直接合进 `main`；合完顺手删分支或自动把 draft 标成 ready，也容易误伤正在进行的其他工作。

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <strong>1. 分层只读预检与可信规则</strong><br>
      <code>scripts/git_preflight.py</code>（Python 3.10+ 标准库）从可信基线读取 <code>otto-dev</code> 规则，分开检查暂存区（index）和待推历史里的 blob，自动脱敏 URL 凭据；探针出错就报 <code>SCAN_INCOMPLETE</code>。
    </td>
    <td width="50%" valign="top">
      <strong>2. 高风险自动刹车，转交代码审查</strong><br>
      在 <code>Ship</code> 模式下，只要改到策略、CI 或子模块，或者触发高风险目录、<code>&gt;12</code> 文件、<code>&gt;400</code> 增删行、自愈超 <code>30</code> 行，就停在 PR 并建议先跑 <a href="https://github.com/Isaac-ingrid/otto-code-review"><code>otto-code-review</code></a>。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>3. 只做锁头合并，不碰本地和远端分支</strong><br>
      <code>scripts/wait_and_merge.py</code> 要求传入含 host 的 <code>--repo</code>、<code>--expected-base</code> 和完整 40 位 <code>--expected-head</code>，共享全局超时、能区分 Merge Queue，且绝不自动删分支或切分支。
    </td>
    <td width="50%" valign="top">
      <strong>4. 多平台支持与 Windows 实机验证</strong><br>
      覆盖 GitHub（<code>gh</code>）、GitLab（<code>glab</code> 或 <code>PUSHED_AWAITING_PR</code>）、Gitee 与自建远端，全程用 <code>-z</code> 做 UTF-8 字节解析、兼容 PowerShell 5.1，并生成不带 AI 署名的英文 PR。
    </td>
  </tr>
</table>

### 常见事故与 `otto-git` 防护对照

| 常见一键发布问题 | 换成 `otto-git`（`v1.1.0`）后 |
| --- | --- |
| 密钥已经暂存进 index 但工作区还原了，或者第 1 次提交加了密钥、第 2 次又删掉，`git diff HEAD` 扫不出来。 | 分别扫描 `git diff --cached` + index blob，以及 `base..HEAD` 每次提交的补丁和 blob；命中就以退出码 `2` 阻断。 |
| 候选分支顺手改了工作区里的 `AGENTS.md`，删掉禁改规则或换掉测试命令。 | 默认从可信基线 `<base_ref>` 读取 `otto-dev` 并检查 `AGENTS.md`/`CLAUDE.md` 冲突；改策略或 CI 文件本身就会停在 PR。 |
| 合并前 PR 的头提交或目标分支变了，或者跑 `--dry-run` 时误把 draft 标成 ready、误删远端分支。 | 必须传入含 host 的 `--repo`、`--expected-base` 和完整 40 位 `--expected-head`；`--dry-run` 严格不发任何写命令。 |
| `git add` 时顺带把之前已暂存的草稿一起提交了，或者 `mergeable=UNKNOWN` 等到超时后反而继续合入。 | Commit 前先核对完整 `git diff --cached`，遇无关预暂存或混改就停；PR/Ship 优先独立 Worktree；`UNKNOWN` 超时直接中止。 |

### 前置体检脚本输出示例

在提交或切分支之前，`scripts/git_preflight.py` 会先输出一份只读的状态和门禁摘要：

```text
Workspace : ./my-service
Branch    : feat/auth-refresh @ 9a41e0c7b210 (base: origin/main, ahead +2 / behind -0)
Worktree  : primary
Remote    : github (github.com/org/my-service) | CLIs: gh
Changes   : staged=0, unstaged=2, untracked=0, unmerged=0, total_files=2, churn_lines=64
CI / Prof : ci_workflows=1, otto_dev=origin/main:AGENTS.md:14 (trusted_base_ref)
Ship Gate : STOP_AT_PR_AND_REVIEW
  [RISK]     high_risk_paths:1
  [ADVICE]   Recommend stopping at PR and running otto-code-review before merge.
```

## 使用示例

### 在对话中触发

```text
# Commit 模式：核对完整暂存区后拆成规范的英文原子提交，停在本地不推
用 otto-git 把当前改动拆成干净的原子提交，不要 push。

# PR 模式：隔离无关草稿、跑门禁、推送并建英文 PR（不合并；说「上线 / 发布」默认也停在 PR）
用 otto-git 帮我提一个 PR。

# Ship 模式：显式授权合入主干；低风险锁头合入，高风险或改策略/CI 自动停在 PR
ship

# Sync / Clean / Recover（各自独立授权）
用 otto-git 同步 main。
用 otto-git 清理已合并到 main 的本地旧分支。

# 显式个人仓直推（绝不隐式默认触发）
用 otto-git 把这处文档小改直接推到 main。
```

### 直接调用脚本

```bash
# 输出 JSON 供 Agent 或 CI 消费
python scripts/git_preflight.py --workspace "<项目路径>" --json

# 列出经严格 base 祖先校验且未被任何 Worktree 占用的本地旧分支
python scripts/git_preflight.py --workspace "<项目路径>" --list-merged-branches

# 严格零写就绪检查（--dry-run 不发任何写命令）
python scripts/wait_and_merge.py 42 --repo github.com/org/repo --expected-base main --expected-head "<40位完整SHA>" --dry-run

# 绑定 host/repo/base/完整 SHA，并指定必过检查项在 240s 全局超时内合入
python scripts/wait_and_merge.py 42 --repo github.com/org/repo --expected-base main --expected-head "<40位完整SHA>" --require-check tests --timeout 240
```

## 能力边界、隐私与兼容性

### 多平台支持矩阵

| 托管平台 | 自动识别范围 | PR / MR 创建 | 校验式自动合入 |
| --- | --- | --- | --- |
| **GitHub / GHES** | `github.com`、`github.*` | `gh pr create --repo <host/owner/repo>` | 支持（`scripts/wait_and_merge.py`） |
| **GitLab** | `gitlab.com`、`*gitlab*` | `glab mr create`（未装则报 `PUSHED_AWAITING_PR` + MR 链接与英文模板） | 停在 MR |
| **Gitee / Bitbucket / 自建远端** | `gitee.com`、`bitbucket.org`、企业内网地址 | 推分支并报 `PUSHED_AWAITING_PR` + 英文模板（支持平台附创建链接） | 停在 PR/MR |
| **个人仓直推** | 仅在用户显式要求时触发 | 不适用 | 核对 `push_url` → fetch/ff-only → 测最终树 → 显式 refspec 推送 |

### 明确不做什么与隐私边界

- **职责分工**：深度审查交给 [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review)，并发验证交给 [`otto-formal-verify`](https://github.com/Isaac-ingrid/otto-formal-verify)，文稿润色交给 [`otto-humanize`](https://github.com/Isaac-ingrid/otto-humanize)。
- **本地凭据边界**：脚本不收集任何 API Key，也没有遥测，会自动脱敏远端 URL 里的凭据；所有认证都交给本机已登录的 Git、`gh`、`glab` 或可选 `vercel` CLI。
- **已验证范围（Windows · Python 3.10+）**：`18` 组单测与真仓测试全过，覆盖共享 `otto-dev` 规则夹具、非法 `do-not-edit` 阻断、历史重命名、index 与待推历史扫描、身份锁头、零写 `--dry-run`、rerun、Merge Queue、全局超时与 Vercel 诊断。
- **未验证与平台边界**：macOS 和 Linux 走的是 POSIX 兼容标准库路径；真实线上 GitHub / GHES / GitLab 的合并与 Merge Queue 行为，仍取决于目标仓库的 CLI 登录状态和分支保护设置。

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
    ├── fixtures/
    │   └── profile-fixtures.json
    ├── test_git_preflight.py
    └── test_wait_and_merge.py
```

## 运行测试

```bash
python -m unittest discover -s tests -v
```

## 开源协议

[MIT](./LICENSE)
