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

**`otto-git` 是一个面向 AI 编程 Agent 的多模式、带风险刹车与身份强绑定 Git 工作流 Skill。** 动仓库前先对实际暂存区与待推历史跑只读预检，按显式授权分流 `Commit`、`PR`、`Ship` 与 `Sync / Clean / Recover`，命中高风险改动时自动停在 PR 交回人工复核。

<p align="center">
  <a href="#解决什么问题">解决什么问题</a> |
  <a href="#工作流程与模式">工作流程</a> |
  <a href="#快速开始">快速开始</a> |
  <a href="#使用示例">使用示例</a> |
  <a href="#能力边界隐私与兼容性">边界与隐私</a> |
  <a href="#目录结构">目录结构</a>
</p>

## 解决什么问题

常见的“一键 ship”提示词在多仓库工程里存在隐蔽事故：只扫工作树净差会漏掉已暂存或埋在历史提交里的密钥与大文件；未锁定完整头提交和目标分支的合并可能把等待期新推的未验代码合进 `main`；合后自动删分支或自动把 draft 改 ready 则容易误伤无关工作。

<table width="100%">
  <tr>
    <td width="50%" valign="top">
      <strong>1. 分对象只读预检与可信策略</strong><br>
      <code>scripts/git_preflight.py</code>（Python 3.10+ 标准库）从可信基线读取 <code>otto-dev</code>，分别扫描 index 与待推历史 blob，脱敏 URL 凭据，探针异常一律报 <code>SCAN_INCOMPLETE</code>。
    </td>
    <td width="50%" valign="top">
      <strong>2. 风险刹车并联动代码审查</strong><br>
      <code>Ship</code> 模式一旦改到策略/CI/子模块，或命中高风险目录、<code>&gt;12</code> 文件、<code>&gt;400</code> 增删行、自愈超 <code>30</code> 行，自动停在 PR 并建议先跑 <a href="https://github.com/Isaac-ingrid/otto-code-review"><code>otto-code-review</code></a>。
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <strong>3. 纯净化身份锁头合并器</strong><br>
      <code>scripts/wait_and_merge.py</code> 强制绑定含 host 的 <code>--repo</code>、<code>--expected-base</code> 与完整 40 位 <code>--expected-head</code>，共享全局超时、区分 Merge Queue，且绝不自动删枝或切分支。
    </td>
    <td width="50%" valign="top">
      <strong>4. 多平台与 Windows 实机兼容</strong><br>
      覆盖 GitHub（<code>gh</code>）、GitLab（<code>glab</code> 或 <code>PUSHED_AWAITING_PR</code>）、Gitee 与自建远端，全程 <code>-z</code> UTF-8 字节解析、兼容 PowerShell 5.1，输出无 AI 署名的英文 PR。
    </td>
  </tr>
</table>

### 常见事故与 `otto-git` 防护对照

| 常见一键发布踩坑 | 使用 `otto-git`（`v1.1.0`）后 |
| --- | --- |
| 密钥暂存进 index 后工作区还原，或第 1 次提交加密钥第 2 次删掉，躲过 `git diff HEAD`。 | 分开扫描实际 `git diff --cached` + index blob，以及 `base..HEAD` 逐 commit 补丁与全部 blob；命中即以退出码 `2` 阻断。 |
| 候选分支顺手改掉工作树里的 `AGENTS.md`，删去禁改规则或篡改测试命令。 | 默认从可信基线 `<base_ref>` 加载 `otto-dev` 并检查 `AGENTS.md`/`CLAUDE.md` 冲突；改策略/CI 本身直接停在 PR。 |
| 合并前 PR 头提交或 base 漂移，或者 `--dry-run` 误把 draft 标 ready / 误删远端分支。 | 必传含 host 的 `--repo`、`--expected-base` 与完整 40 位 `--expected-head`；`--dry-run` 严格零写操作。 |
| 精准 `git add` 夹带已有预暂存草稿，或 `mergeable=UNKNOWN` 超时反倒继续合入。 | Commit 前核对完整 `git diff --cached`，遇无关预暂存或混改即停；PR/Ship 优先独立 Worktree；`UNKNOWN` 超时安全中止。 |

### 前置体检脚本输出示例

动仓库前，`scripts/git_preflight.py` 先产出一份只读状态与发布闸门摘要：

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
| **PR** | `提 PR` / `开 MR` / `上线` / `发布` | 推分支并建英文 PR/MR，或报 `PUSHED_AWAITING_PR`（**绝不 merge**） |
| **Ship** | `ship` / `合入主干` / `走完提 PR 并合并` | 远端实测 `MERGED`（或如实报 `QUEUED`）；**触线即停在 PR** |
| **Sync / Clean / Recover** | `同步 main` / `清理已合并分支` / `恢复冲突现场` | 仅执行所授权的单一子动作（说恢复现场绝不顺手删分支） |
| **Direct Push**（显式例外） | `直接推 main` / `direct push`（仅个人小仓） | 核对 `push_url` → fetch 并确认快进 → 测最终树 → 显式 refspec 推送 |

> [!IMPORTANT]
> **纯净化合并器，零隐式删枝副作用。** `wait_and_merge.py` 绝不自动删远端或本地分支，绝不把 draft 自动标 ready，也不替你切换本地分支。远端分支清理交由 GitHub 仓库原生设置，本地回主干或清理旧分支请显式走 `Sync` / `Clean`。

<details>
<summary><strong>Ship 风险刹车线与 <code>wait_and_merge.py</code> 退出码矩阵（展开查看）</strong></summary>

#### 触发 `Ship` 自动停在 PR 的条件

- **预检阻断（退出码 `2`，全模式拦截）**：index 或待推历史命中密钥/敏感文件、`do_not_edit`、未解冲突、进行中的 Git 操作或 `scan_incomplete`。
- **策略 / CI / 子模块改动**：触及 `AGENTS.md`、`CLAUDE.md`、`.github/workflows/**`、`.gitlab-ci.yml`、`.gitattributes`、`.gitmodules` 或子模块 gitlink（`160000`）。
- **风险与改动规模**：命中高风险目录或验证资产、`>12` 文件、`>400` 增删总行（排除锁文件）、超大 blob、垃圾产物或实测 EOL 不一致。
- **跨轮自愈熔断**：解冲突或修 CI 对生产代码增删超过 `30` 行、涉及对外契约、同一失败指纹重复出现或超过 2 轮推送。
- **平台能力限制**：非 GitHub 远端、缺少 `gh` CLI 或分支保护要求人工审批。

#### `wait_and_merge.py` 退出码处置

| 退出码 | JSON `status` | 处理动作 |
| --- | --- | --- |
| `0` | `MERGED` / `READY_TO_MERGE` | 确认精确 base 与完整 40 位 SHA 已远端 `MERGED`（`--dry-run` 严格零写） |
| `1` | `ERROR` | 参数不合法或 CLI/JSON 异常，立即停止排查 stderr |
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

## 快速开始

**前置条件**：Git 与 Python 3.10+（仅用标准库，无需 `pip install`）。GitHub 自动化需已登录 [GitHub CLI（`gh`）](https://cli.github.com/)；GitLab 可选安装 [`glab`](https://gitlab.com/gitlab-org/cli)；仅在需要可选 Vercel 诊断探测时才需 `vercel` CLI（`--probe-vercel auto|on|off`）。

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

*完成标志*：命令返回退出码 `0`（发现阻断项或扫描不完整时返回 `2`），输出当前分支、含 host 的仓库标识、可信 `otto-dev` 规则来源与 `Ship Gate` 判定，且不修改仓库内任何文件。

### 3. 可选：复用 `AGENTS.md` 中的 `otto-dev` 配置

`otto-git` 与 [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review) 共用 `AGENTS.md` / `CLAUDE.md` 单源配置（存在基线时优先从可信 `<base_ref>` 加载）：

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

- **职责分工**：深度审查交给 [`otto-code-review`](https://github.com/Isaac-ingrid/otto-code-review)，协议验证交给 [`otto-formal-verify`](https://github.com/Isaac-ingrid/otto-formal-verify)，文稿润色交给 [`otto-humanize`](https://github.com/Isaac-ingrid/otto-humanize)。
- **本地凭据边界**：脚本不采集任何 API Key，不发送遥测数据，自动脱敏远端 URL 凭据，认证完全委托给本机 Git、`gh`、`glab` 或可选 `vercel` CLI。
- **已验证范围（Windows · Python 3.10+）**：`15` 组多场景单测与真实 Git 仓测试全过，覆盖预暂存/同文件混改探测、index 与待推历史密钥/大 blob 扫描、可信基线防篡改、dotfile glob、中文冲突、次级 Worktree、身份锁头、零写 `--dry-run`、rerun、Merge Queue、全局超时与 SHA 核验 Vercel 诊断。
- **未验证与平台边界**：macOS / Linux 采用 POSIX 兼容标准库路径；真实远端 GitHub / GHES / GitLab 合并与 Merge Queue 行为取决于目标仓的 CLI 登录态与分支保护规则。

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
