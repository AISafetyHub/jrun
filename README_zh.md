# jrun

用一份 YAML 在九鼎平台上提交和管理任务：网格搜索、多机任务、本地调试、任务追踪。

[English](README.md)

## 安装

```bash
uv tool install git+https://github.com/AISafetyHub/jrun.git   # 推荐
uv tool upgrade jrun                                          # 升级
uvx --from git+https://github.com/AISafetyHub/jrun.git jrun --help   # 不安装直接试
```

开发：克隆仓库后 `uv sync`，再用 `uv run jrun --help`。

jrun 通过 HTTPS 直接访问平台，并绕过 `http_proxy`/`https_proxy`，所以代理环境变量不需要特殊处理。

## 核心概念

| 概念 | 是什么 | 相关命令 |
|---|---|---|
| **项目（Project）** | 当前目录下的 `.jrun/`，记录你从这里提交过的所有任务（`.jrun/jobs.json`） | `jrun init` |
| **实验（Experiment）** | 平台上的实验，任务都挂在它下面。配置里的 `experiment:` 块指定名字，不存在时 jrun 自动创建 | `jrun experiment ...` |
| **任务（Job）** | 实验下的一次运行；网格搜索的每个组合都是一个任务 | `jrun submit`、`jrun job ...` |

`.jrun/` 是从当前目录逐级向上查找的，所以在项目内任意子目录执行命令都可以。

## 快速开始

```bash
jrun init                              # 在当前目录创建 .jrun/
jrun login                             # 保存 AK/SK（交互输入）；在九鼎 Pod 上可跳过
jrun whoami                            # 账号、身份类型、已加入的项目集

jrun template -f config/my.yaml        # 生成带完整注释的配置，按需修改
jrun submit config/my.yaml --dry-run   # 预览：落位结果、任务列表、实验
jrun submit config/my.yaml             # 正式提交
jrun job status                        # 已追踪任务，带平台链接
```

凭据按以下顺序解析：`AIRS_TOKEN` → `AIRS_AK`/`AIRS_SK` → `~/.jrun/auth.json`（`jrun login` 写入）→
`/etc/accesskey/{user-ak,user-sk}`（九鼎 Pod 上自动挂载）→ Pod 上的 token 缓存 `/tmp/.airs/.token`。
所以九鼎 Pod 内通常不需要登录。

## 配置文件

```yaml
experiment:
  name: my_exp            # 必填：按精确名称查找，不存在则自动创建

job:
  name: eval_llama3
  image: harbor.platform.baai-inner.ac.cn/library/pytorch-sshd:23.08
  commands:
    - python evaluate.py --model llama3_8b
  envs:
    CUDA_LAUNCH_BLOCKING: "1"
  resource_config:
    queue_category: dedicated
    project_set_name: baai-safety
    project_name: baai-safety_research
    region_name: 北京-大兴
    zone_name: 可用区A
    queue_name: my-queue
    accelerator_model: J1_ADV_H1-SXM4-80GB
    accelerator_count: 1
    cpu_cores: 8
    mem_gib: 64
```

常用的四种变体（完整文件见 [`examples/`](examples/)）：

- **网格搜索** —— `search:` + `job_template` + `params` + `max_trials`；`parallel_trials` 限制并发，
  其余由后台 scheduler 依次启动。
- **多机** —— `resource_config.roles`（`[{name: Master, replicas: 1}, {name: Worker, replicas: 3}]`）。
- **本地调试** —— `resource_config.queue_name: local`，命令直接在本机运行。
- **公共池 / 闲时池 / 自动落位** —— 见[共享资源池](#共享资源池公共池与闲时池)。

完整字段参考、变量替换、落位规则、提交语义、远端任务环境变量：**[`docs/config-reference.md`](docs/config-reference.md)**。

## 命令一览

| 命令 | 作用 |
|---|---|
| `jrun init` | 在当前目录创建 `.jrun/` |
| `jrun login [--ak/--sk]` | 把平台 AK/SK 写入 `~/.jrun/auth.json` |
| `jrun whoami` | 查看账号、身份类型、已加入的项目集 |
| `jrun template [-f FILE]` | 输出或写入带注释的配置模板 |
| `jrun ownership [--tree] [--json]` | 查看可挂在公共池任务上的审批事项 |
| `jrun submit CONFIG` | 提交任务；`--dry-run`、`-y`、`-o/--overwrite`、`-s STATUS`、`--only NAME`、`--json` |
| `jrun queues [--category C] [--ids] [--all]` | 按集群分组查看各队列的空闲卡数、排队任务数及排队任务需要的卡数；共享池默认只列本项目集可提交的，`--all` 列出平台上全部资源池（idle 行 TOTAL/FREE 为 `-`，USED 为闲时任务占用的卡） |
| `jrun gpu-usage` | 查看各任务的 GPU 利用率与队列类别（需要管理员 token）；`--category dedicated/public/idle` |
| `jrun job status [搜索名\|任务名\|ID]` | 查看已追踪任务及其队列类别；`-n N`、`-s STATUS`、`--queue`、`--json` |
| `jrun job stop [...]` | 停止单个任务、整个搜索，或所有处于某状态的任务 |
| `jrun job remove [...]` | 停止（若仍活跃）+ 归档 + 删除配置 + 取消追踪 |
| `jrun experiment create CONFIG` | 只创建实验，不提交任务 |
| `jrun experiment list` | 列出平台上的实验 |
| `jrun experiment jobs 名称\|ID` | 查看某实验在平台侧的任务（含未被本项目追踪的） |
| `jrun experiment delete 名称\|ID` | 删除（归档）实验；`-y` 跳过确认 |

`whoami`、`queues`、`ownership`、`submit`、`job status/stop/remove` 都支持 `--json`，输出结构见
[`docs/remote-service.md`](docs/remote-service.md)。`queues`、`gpu-usage` 和 `experiment` 子命令支持
`--proj-id` / `--projset-id` 限定范围；默认项目集由账号自动探测。

## 共享资源池（公共池与闲时池）

公共池和闲时池是同一批物理资源的两种提交模式。投到共享池的任务必须带 `run_options`（审批事项、时长、用途说明），
jrun 会把它写进任务的 `approvalInfo`：

```yaml
resource_config:
  queue_category: public              # dedicated（默认）/ public / idle
  queue_name: Public-Pool-Nvidia-A100
  accelerator_model: NVIDIA_A100-SXM4-40GB
  accelerator_count: 1
run_options:
  duration_hours: 12
  queue_priority_mode: normal         # duration_hours 超过 72 时必须是 high
  usage_desc: evaluation benchmark run of the safety evaluation suite for the research team
  ownership: "366"                    # 审批事项 ID，用 `jrun ownership` 查
```

`usage_desc` 至少 50 个非空白字符。共享队列的 `priority` 是固定的（公共池 `high`、闲时池 `low`），
**不要自己写**，jrun 会自动填上要求的取值。不确定挂在哪个事项下？用 `jrun ownership` 查看可选项及其
部门/专项/模块/事项路径。

不想固定某个队列时，写 `resource_config.queue_name: auto`，jrun 会按空闲卡数和该队列自己的剩余提交名额
挑队列，并相应决定「立即启动 / 平台排队 / 等名额」：

```yaml
resource_config:
  queue_name: auto
  queue_category: [public, idle]      # 按位置配对，先公共 A100，再闲时 V100
  accelerator_model: [NVIDIA_A100-SXM4-40GB, NVIDIA_V100-PCIE-32GB]
  accelerator_count: [4, 8]           # 按位置配对
```

细节（FIFO 阻塞、按队列的提交名额、deferred 任务）见 [`docs/config-reference.md`](docs/config-reference.md) 第 7 节。

## 远程提交服务

如果你的账号不能直接提交公共池，`server/` 里有一个小服务，可以用它自己的账号替通过校验的用户提交。
在配置里开启：

```yaml
remote:
  url: https://jrun-svc.example.com   # 或 $JRUN_REMOTE_URL
  categories: [public]                # 默认值
```

落位后类别在列表里的任务交给服务，其余照常本地提交。这些任务照样能用 `jrun job status/stop/remove` 管理
（通过服务转发）。部署方式与访问校验见 [`docs/remote-service.md`](docs/remote-service.md)，
完整示例见 [`examples/remote-public.yaml`](examples/remote-public.yaml)。

## 目录结构

```
your-project/
├── .jrun/
│   ├── settings.json    # 项目标记
│   ├── jobs.json        # 任务与搜索的追踪记录
│   └── scheduler/       # parallel_trials 的 PID 文件与日志
└── config/
    └── my.yaml
```

凭据保存在用户级的 `~/.jrun/auth.json`，不会写进项目目录。

## 文档

| 文件 | 内容 |
|---|---|
| [`docs/config-reference.md`](docs/config-reference.md) | 全部配置字段、变量替换、`mounts`、自动落位规则、提交语义、远端环境变量、常见报错 |
| [`docs/platform-api.md`](docs/platform-api.md) | jrun 依赖的平台 REST 接口（认证、实验/任务/队列等） |
| [`docs/remote-service.md`](docs/remote-service.md) | 远程提交协议、访问校验、`--json` 输出约定、部署 |
| [`examples/`](examples/) | 最小示例：单任务、网格、多机、本地、公共池、自动落位、远程 |

## Agent Skill

[`skills/jrun-workflow/`](skills/jrun-workflow/) 是一个自包含的 Skill，教 Codex 和 Claude Code 编写与检查
jrun YAML、跑安全的 dry-run、提交并监控单机/网格/多机任务、管理实验与已追踪任务。它内置了运行所需的全部
配置说明，装好的副本不依赖本仓库。请先安装 jrun。

```bash
# Codex（默认 Skill 目录；自定义 CODEX_HOME 时替换目标路径）
dest="${CODEX_HOME:-$HOME/.codex}/skills/jrun-workflow"; mkdir -p "$dest"; cp -a skills/jrun-workflow/. "$dest/"

# Claude Code，项目共享版（个人版把目标换成 ~/.claude/skills/jrun-workflow）
dest=".claude/skills/jrun-workflow"; mkdir -p "$dest"; cp -a skills/jrun-workflow/. "$dest/"
```

可以显式调用（`Use $jrun-workflow to prepare and preview a grid-search job.`），在 Claude Code 里也可以用
`/jrun-workflow`。如果宿主没有立即发现新目录，重启会话即可。
