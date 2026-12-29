[English](README.en.md)

<img src="assets/logo.svg" alt="Codex Bridge 标志" width="96">

# Codex Bridge

通过标准输入输出（stdio）MCP 桥接，在你的编码助手中调用本机的 OpenAI
官方 Codex CLI。配套的 `dual-agent-dev` 技能提供一套不绑定宿主的六步工程
流程，由编排者与 Codex 工作者协作完成方案评审、实现、独立验收和交付。

Codex Bridge 支持 **macOS、Windows 和 Linux**，仅使用 Python 3.9+
标准库，无第三方 Python 运行时依赖。登录、沙箱和审批由 Codex 自身负责。

## 支持的编排者

任何支持 MCP 和 Agent Skills 的非 Codex 编码助手都可以作为编排者，运行完整
工作流。

| 宿主 | 接入方式 |
| --- | --- |
| **最推荐 Antigravity（App 与 `agy` CLI）** | 原生插件同时提供桥接服务和技能。第 5 步可用内置的 `self` 子代理（带禁改仓库约束）执行白盒审计和按需黑盒验证，也可用只读 `research` 子代理作为拆分回退。 |
| Claude Code | 使用原生插件，或运行 `codex-bridge setup --agent claude-code`。第 5 步可用 `general-purpose` 子代理（带禁改仓库约束）执行白盒审计和按需黑盒验证，也可用只读 `Explore` 子代理作为拆分回退。 |
| Cursor | 运行 `codex-bridge setup --agent cursor`，用子代理或新会话做独立验证。 |
| Windsurf | 运行 `codex-bridge setup --agent windsurf`。用户级安装会配置 MCP 和技能，项目级安装会放置技能并输出 MCP 配置指引。 |
| OpenCode、Cline、Roo Code 及其他支持 MCP 和 Agent Skills 的宿主 | 运行 `codex-bridge setup --agent generic` 安装技能，并获取标准 MCP JSON 和 OpenCode 配置。 |

没有子代理的宿主也能使用这套流程，由编排者在本地执行确定性门禁并搭配独立的
只读 Codex 审查，按需在临时目录运行黑盒验证脚本。[各宿主的验证方式](skills/dual-agent-dev/references/orchestrator-adapters.md)

## 安装前准备

- 在 macOS 或 Windows 上，通过 `npm install -g @openai/codex` 安装官方
  OpenAI Codex CLI，也可使用对应平台的原生安装程序或二进制文件。运行
  `codex` 并完成登录。Linux 也可使用 npm 包或官方二进制文件。
  [Codex 官方安装说明](https://github.com/openai/codex#getting-started)
- 安装 [uv](https://docs.astral.sh/uv/getting-started/installation/)（推荐），
  或使用 Python 3.9+ 搭配 `pipx` 或 `pip`。如果 MCP 配置通过命令名启动服务，
  请确保宿主能在其 `PATH` 中找到该命令。

## 安装

请从 GitHub 安装。本版本尚未发布到 PyPI。

### 方式一：通用安装 CLI（macOS 和 Windows 推荐）

使用 uv 时，在终端、Bash 或 PowerShell 中运行以下命令。

```sh
uv tool install git+https://github.com/Darren-Zho/codex-bridge
codex-bridge doctor
codex-bridge setup
```

也可以用 uv 一次完成配置。

```sh
uvx --from git+https://github.com/Darren-Zho/codex-bridge codex-bridge setup
```

未安装 uv 时，任选 `pipx` 或 `pip` 完成安装，再运行 setup。

```sh
pipx install git+https://github.com/Darren-Zho/codex-bridge
codex-bridge setup
```

```sh
pip install git+https://github.com/Darren-Zho/codex-bridge
codex-bridge setup
```

在交互式终端中，setup 会提示选择宿主。在脚本中请显式传入 `--agent`。
默认安装到用户范围。用 `--scope project` 配置当前仓库，也可用
`--project-dir` 指定其他仓库，或用 `--dry-run` 预览变更。安装程序会合并
MCP 条目，并在替换已有 JSON 文件前创建备份。

### 方式二：安装原生插件或技能

**Antigravity App 与 `agy` CLI。** 确保 `uv` 在 `PATH` 上，再从终端安装
插件。也可以运行 `codex-bridge setup --agent antigravity`。
[Antigravity 插件安装说明](https://antigravity.google/docs/skills/#managing-skills-with-plugins)

```sh
agy plugin install https://github.com/Darren-Zho/codex-bridge
```

**Claude Code。** 原生插件通过 `uv` 启动，请确保 `uv` 在 `PATH` 上。
在 Claude Code 会话内运行以下命令。也可用
`/plugin install codex-bridge@codex-bridge` 明确指定插件市场，或在终端运行
`codex-bridge setup --agent claude-code`。
[Claude Code 插件安装说明](https://code.claude.com/docs/en/plugins/install)

```text
/plugin marketplace add Darren-Zho/codex-bridge
/plugin install codex-bridge
```

**仅安装技能。** 支持 Agent Skills 的宿主可以通过 `npx` 安装技能，再按
方式三配置 MCP。[Agent Skills 安装工具](https://github.com/vercel-labs/skills)

```sh
npx skills add Darren-Zho/codex-bridge
```

### 方式三：手动配置 MCP JSON

将以下条目合并到宿主的 MCP 配置中。如果已经在本机安装，可以改用
`"command": "codex-bridge-mcp"` 和 `"args": []`。`codex-bridge mcp`
子命令也会启动同一个服务。

```json
{
  "mcpServers": {
    "codex-bridge": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/Darren-Zho/codex-bridge", "codex-bridge-mcp"]
    }
  }
}
```

配置完成后，重新加载或重启宿主。要启动完整流程，可以请编码助手使用
`dual-agent-dev`，评审当前仓库的设计或需求规格。

## MCP 工具

五个工具都需要传入指向现有项目目录的 `cwd`。服务通过 stdio 支持按行分隔的
JSON 和 `Content-Length` 两种消息格式。

| 工具 | 用途与默认行为 |
| --- | --- |
| `codex_review_plan` | 以只读方式评审 `doc_paths` 指定的文档。默认使用 `plan_review` 结构化输出，设为 `schema="none"` 可自由撰写评审结果。 |
| `codex_run_task` | 按 `task` 启动里程碑，可指定 `allowed_paths` 和 `verification_commands`。默认使用工作区写入模式和 `impl_report`。可用 `read_only=true` 做只读分析，或用 `schema="none"` 获取自由格式输出。请记录返回的 `session_id`。 |
| `codex_resume_task` | 用后续 `prompt` 继续指定的 `session_id`。默认的 `impl_report` 使用工作区写入模式，`plan_review` 使用只读模式，`none` 继承原会话的策略。 |
| `codex_fork_task` | 从指定 `session_id` 分出独立会话并发送新的 `prompt`。默认 `read_only=true`、`schema="none"`，分支会记录 `parent_session_id`。 |
| `codex_code_review` | 通过只读的 `codex review` 审查 `uncommitted` 未提交变更（默认）、相对于 `base` 分支的变更或指定的 `commit`。传入 `prompt` 时，桥接服务会把文字版范围说明与提示一起通过 stdin 传给 Codex。 |

### 进度通知与后台运行

调用默认同步执行（`background=false`）。客户端发送 `params._meta.progressToken`
后，桥接服务根据 `codex exec --json` 的关键事件和定期的空闲更新发送 MCP
`notifications/progress`。支持收到进度后重置超时的宿主可以保持长时间同步调用。
如果断连导致进度发送失败，桥接服务会停止发送该次调用的通知，继续读取 Codex
输出、更新心跳并写入最终审计记录。

五个工具都接受可选的 `background` 和 `run_id` 参数。调用方可以传入 `run_id`
以关联调用及其后续结果。设置 `background=true` 时，桥接服务先校验参数并记录
`running` 状态，再返回 `run_id`、`wait_argv` 和 `wait_command`。两种等待形式
都包含 `--data-dir`，指向服务解析后的数据目录。

如果宿主有固定的 MCP 超时限制，长任务只需将返回的命令作为后台终端任务运行
一次，由宿主通知完成。本地 `codex-bridge wait` 消耗零模型 token，只输出最终
JSON 摘要。原生插件未全局安装桥接 CLI 时，返回的命令可以调用
`python server/codex_mcp_server.py wait`。请直接使用返回的参数和路径。
[各宿主的等待方式](skills/dual-agent-dev/references/orchestrator-adapters.md#waiting-for-background-codex-runs)

## 六步双代理工作流

1. **明确计划与定位。** 与用户共同制定具体、无歧义的计划并沉淀为文档（不限
   固定文件名，例如 `DESIGN.md` + `SPEC.md` 或 plan 模式产物），明确项目定位、
   目标用户和使用场景；进入第 2 步前复述范围、外部接口和验收标准并与用户确认
   一致。
2. **评审方案。** 让 Codex 只读评审。编排者依据仓库中的证据逐项核对，
   将已确认的 P0/P1 问题整理并呈现给用户。
3. **修订计划并划分里程碑。** 与用户解决确认的问题并更新计划文档，将工作拆成
   小而独立可验的里程碑。
4. **逐个实现里程碑。** 告知 Codex 允许改动的路径和必跑的验证命令。编排者做
   轻量边界与测试检查后再开始下一项。存在未提交变更时，使用 `worktree=false`
   和 `forbid_git_write=true`。
5. **独立验收。** 在冻结基线上并发执行非修改验证：必选的**白盒审计**（验证
   边界与测试，并对照计划与实际差异做对抗审查与复现）和按需启动的**黑盒验证**
   （仅凭计划与公开入口在仓库外验证真实行为）；编排者核对仓库未被改动并核查
   所有缺陷。
6. **返工与验收。** 恢复实现会话，修复确认的 P0/P1 问题，每次修复后重跑
   第 5 步。同一组问题经过两轮返工仍未解决时，提交用户决策。

[完整工作流](skills/dual-agent-dev/SKILL.md)

## 配置与环境变量

在 MCP 服务的进程环境中设置以下变量，例如写到服务条目的 `env` 对象里。
桥接服务按工具和运行模式选择审查或实现配置。所有工具都接受单次调用的
`model` 和 `reasoning_effort` 参数。

| 变量 | 行为 |
| --- | --- |
| `CODEX_REVIEW_MODEL` | 用于方案评审、代码评审、只读会话分支，以及使用 `plan_review` 恢复的会话。默认为空。 |
| `CODEX_IMPL_MODEL` | 用于任务执行、可写会话分支，以及使用 `impl_report` 或 `none` 恢复的会话。默认为空。 |
| `CODEX_REVIEW_REASONING_EFFORT`、`CODEX_IMPL_REASONING_EFFORT` | 分别指定审查与实现的推理强度，可选 `low`、`medium`、`high`、`xhigh`、`max`、`ultra`、`persistent`（具体可用项取决于所选模型）。空字符串表示省略覆盖，变量未设置时使用共享默认值。 |
| `CODEX_DEFAULT_REASONING_EFFORT` | 共享的推理强度默认值。默认为 `high`，取值同上。 |
| `CODEX_LANGUAGE` | 默认 `auto`，桥接服务生成的指令要求沿用输入语言。用 `en` 指定英文，`zh` 指定中文，无效值回退到 `auto`。 |
| `CODEX_DISABLE_NOTIFY` | 默认为 `1`，向 Codex 传入 `-c notify=[]`。设为 `0` 时省略这项覆盖。 |
| `CODEX_EXTRA_CONFIG` | 附加的 Codex `-c key=value` 配置项。用换行或分号分隔，按需使用点号分隔的键名。每项必须有效且非空，末尾不要添加分隔符。 |
| `CODEX_BRIDGE_DATA_DIR`、`PLUGIN_DATA`、`CLAUDE_PLUGIN_DATA` | 按此顺序查找遥测目录，跳过空值和未展开的模板。默认使用 `~/.codex-bridge`。 |
| `CODEX_BIN` | 显式指定官方 Codex 可执行文件。未设置时，桥接服务会搜索 `PATH` 中的绝对目录以及已知安装位置。 |

两个模型变量均默认为空。此时桥接服务省略模型覆盖参数，由 Codex 读取本地
配置（通常为 `~/.codex/config.toml`）选择模型。下面的命令为审查和实现
分别指定模型，请按你的 Codex 安装可用的模型 ID 调整。

```sh
codex-bridge setup --agent cursor --review-model gpt-5.4 --impl-model gpt-5.3-codex
```

该命令会向 MCP 条目的环境写入 `CODEX_REVIEW_MODEL=gpt-5.4` 和
`CODEX_IMPL_MODEL=gpt-5.3-codex`。

## 运行状态与日志

运行 `codex-bridge status` 查看正在执行和近期完成的任务。请使用与 MCP
服务相同的遥测目录设置，尤其是通过插件提供数据目录时。文件成功写入后，
对应的工具结果会给出实际路径。

| 相对于数据目录的路径 | 工具结果字段 | 内容 |
| --- | --- | --- |
| `logs/heartbeat.json` | `heartbeat_path` | 正在执行及近期运行的状态、存活信息和最近活动。 |
| `logs/<stamp>_<tool>_<pid>.json` | `audit_log_path` | 已脱敏的单次运行审计记录，含工程结果。 |

如果同步调用已超时而心跳仍显示 `running`，请先运行一次
`codex-bridge wait <run_id> --data-dir <path>` 等待原任务，再决定是否重试。
缺少运行 ID 时，`wait --cwd <path>` 可以匹配一项正在执行或近期结束的任务。
存在多个匹配项时，请指定运行 ID。

`wait` 退出后，读取其 JSON 摘要中的 `audit_log_path`，查看完整的 `report`
或 `review_output`，并按适用情况检查 `verdict`、`status`、`findings` 和
`commands_run`。仅凭退出码 `0` 无法判定工程任务成功。审计记录缺失或无法
读取时，验收不能通过。请在有返回值时记录 `session_id`，以便按需查看审计
记录或对应的本地 Codex 会话。

## 安全与合规

- 桥接服务仅调用本机的官方 Codex CLI，身份认证交由 Codex 处理。桥接服务
  不读取 Codex 凭据文件，也不提取令牌。
- 始终遵守 Codex 的沙箱和审批策略。桥接服务不会传入绕过沙箱或钩子信任
  检查的参数。恢复或分出会话时，会校验会话 ID，并明确分隔位置参数。
- 通过 `PATH` 查找可执行文件时只搜索绝对目录。项目工作目录必须存在，
  且不能是文件系统根目录或受保护的系统目录。
- 审计日志、心跳和返回的 stderr 尾部会对常见凭据模式和敏感字段
  做脱敏处理。
- `allowed_paths` 和 `forbid_git_write` 是发给工作者的指令。Codex 负责
  执行沙箱策略，编排者负责核对最终差异与 Git 状态。

## 排查问题

- **macOS。** 运行 `codex-bridge doctor` 查看找到的 Codex 路径、实际启动
  命令、版本和数据目录。如果图形界面宿主和终端的 `PATH` 不同，在宿主的
  MCP 环境中将 `CODEX_BIN` 设为可执行文件的绝对路径。
- **Windows。** 在 PowerShell 或 Bash 中运行 `codex-bridge doctor`。
  原生 `codex.exe` 可直接启动。遇到可识别的 npm `.cmd` 启动脚本时，
  桥接服务优先使用同目录下的 `codex.exe`，否则用 `node.exe` 直接执行
  npm 的 JavaScript 入口。如果启动脚本无法使用，请确认 `node.exe` 位于
  `PATH` 的绝对目录中，或将 `CODEX_BIN` 指向原生 `codex.exe`。无法
  安全解析的自定义批处理脚本会被拒绝。
- **能找到 Codex，但调用失败。** 直接运行 `codex` 检查是否已登录。
  doctor 的版本检查用于确认能否启动，实际调用时由 Codex 处理身份认证。

## 许可证

[MIT](LICENSE)
