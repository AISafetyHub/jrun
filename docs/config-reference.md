# jrun 配置参考

本文档是 jrun 配置文件的完整字段参考与提交行为说明。快速上手请看 [README](../README_zh.md)；
平台接口本身见 `docs/platform-api.md`，远程提交服务见 `docs/remote-service.md`。

最省事的起点永远是 `jrun template`（或 `jrun template -f config/my.yaml`）：它输出一份带注释的完整模板，
字段含义、公共池必填项、`queue_name: auto` 的写法都在里面。

## 目录

1. 配置文件结构
2. 变量替换
3. `experiment:` 实验块
4. 任务字段（`job:` / `search.job_template:`）
5. `resource_config:` 资源
6. `run_options:` 公共池审批
7. `queue_name: auto` 自动落位
8. 提交语义
9. 远程任务环境变量
10. 常见配置错误

## 1. 配置文件结构

一个 YAML 文件里，工作负载只有两种，二选一（同时出现时 `search:` 生效）：

- `search:` — 网格搜索：`job_template` + `params` + `sampling` + `max_trials`（可选 `parallel_trials`、`poll_interval`）
- `job:` — 单个任务

两者之上都可以有：

- `experiment:` — 必填（真实提交时至少 `name`），见第 3 节
- `remote:` — 把公共池任务交给远程提交服务，见 `docs/remote-service.md`
- `description:` — 人类可读的说明，jrun 不使用

`jrun template` 生成的就是这个结构。

## 2. 变量替换

所有替换都在 YAML 解析之前、对原始文本进行（纯注释行不参与）：

| 写法 | 展开为 |
|---|---|
| `$CONFIG_DIR` | 配置文件所在目录（jrun 内置） |
| `$VAR` | 提交时的本地环境变量；未定义直接报错 |
| `$$VAR` | 变成 `$VAR`，即让远端任务自己展开 |
| `{param}` | 网格参数的值 |
| `{auto:Ns}` | 由参数决定的 N 位 MD5 哈希，用于生成不重名的名字 |

`commands:` 列表的每一项会按行拼接成一段脚本。它们不是 fail-fast 的：需要「前一行失败就停」时，
第一行写 `set -e`，或者用一行 `&&` 串起来。`command:` 接受单个字符串。

`queue_name: auto` 落位的任务会额外拿到 `JRUN_QUEUE_NAME`、`JRUN_ACCELERATOR_MODEL`、
`JRUN_ACCELERATOR_COUNT`（命令里写作 `$$JRUN_ACCELERATOR_COUNT`）。

## 3. `experiment:` 实验块

| 字段 | 说明 |
|---|---|
| `name` | **必填**。实验名，按精确名称查找，不存在则通过平台接口创建 |
| `description` | 创建实验时使用 |
| `train_frame` / `restart_policy` / `native_cluster` / `profiler_info` / `model_storage_info` | 实验级设置，提交时写入实验 |
| `mounts` | `{home, project, projset}` → `rw` / `ro` / `false`，见下 |
| `image` / `image_region` | 任务未写自己的 `image` 时的默认镜像与仓库类型 |
| `project_set_name` / `project_name` / `region_name` / `zone_name` / `queue_name` / `queue_category` | 队列解析的默认路径；任务级的值优先 |
| `platform_overrides` | 直接透传给平台的原始字段 |

**`mounts`** 控制挂进该实验每个任务的存储：`home`（`/home/<user>`）、`project`（`/share/project`）、
`projset`（`/share/projset`），取值 `rw`、`ro` 或 `false`（不挂）。没写的目录按 `rw` 处理；
完全不写 `mounts` 时保留平台默认（三个都是 `rw`）。该设置在建实验时生效，并且每次提交都会重写，
所以改 YAML 就会影响之后的任务。旧的 `storage_info` 原始列表已移除并会被拒绝；
确实需要原始写法时放进 `platform_overrides`。

```yaml
experiment:
  name: my-exp
  mounts:
    project: false   # 不挂 /share/project
    projset: ro      # /share/projset 只读
```

## 4. 任务字段（`job:` / `search.job_template:`）

| 字段 | 说明 |
|---|---|
| `name` | 任务名，支持 `{param}` 与 `{auto:Ns}` |
| `image` | 镜像，搜索中支持 `{param}`；覆盖 `experiment.image` |
| `image_region` | `PUBLIC`（默认）或 `PRIVATE`，大小写不敏感 |
| `command` | 单条命令字符串 |
| `commands` | 命令行列表（按换行拼接） |
| `envs` | 环境变量，支持 `{param}` 与 `$$` |
| `train_frame` / `restart_policy` | 该配置的框架与重启策略 |
| `code` / `code_path` / `git_prefix` / `git_branch` / `git_commit` / `gitee` | 代码来源字段，原样写入平台配置 |
| `dataset` / `model_storage_info` / `model_storage_info_items` | 数据集与模型存储挂载，原样写入平台配置 |
| `selected_nodes` | 指定节点 |
| `resource_config` | 资源配置，见第 5 节 |
| `run_options` | 公共池审批信息，见第 6 节 |
| `platform_overrides` | 平台原始字段（jrun 未建模的字段只能走这里） |

任务里出现未知键会当作拼写错误拒绝；`resource_config`、`roles`、`experiment` 内部的未知键则作为
`platform_overrides` 透传。

搜索块：

| 字段 | 说明 |
|---|---|
| `search.name` | 搜索名（可省略，自动推导） |
| `search.job_template` | 带 `{param}` 占位的任务定义 |
| `search.params` | `{name, values}` 列表，用于网格展开 |
| `search.sampling` | `grid` |
| `search.max_trials` | 组合数上限（默认 9999） |
| `search.parallel_trials` | 并发上限；超出的配置由后台 scheduler 逐个启动 |
| `search.poll_interval` | scheduler 轮询间隔秒数（默认 30） |

## 5. `resource_config:` 资源

| 字段 | 说明 |
|---|---|
| `queue_name` | 目标队列（按名称路径解析为平台 ID）；`local` 表示本机运行；`auto` 表示自动落位 |
| `queue_category` | `dedicated`（默认）、`public`、`idle`；`queue_name: auto` 时可写偏好顺序列表 |
| `project_set_name` / `project_name` | 队列所在的项目集与项目 |
| `region_name` / `zone_name` | 地域与可用区 |
| `priority` | `low` / `medium` / `high`（共享队列的取值由 jrun 自动写入，见第 6 节） |
| `accelerator_model` | GPU 型号；`auto` 时可写列表 |
| `accelerator_count` | 每节点卡数；`auto` 时与型号列表按位置配对，或写一个标量适用于所有型号 |
| `cpu_cores` / `mem_gib` / `shared_mem_gib` | 每节点 CPU 核数、内存、共享内存（GiB） |
| `rdma_shared_count` / `accelerator_resource_name` / `fb_mem_gib` / `accelerator_mem_gib` / `cpu_model` | 其余每节点资源请求字段 |
| `resource_region` | 主节点资源地域（roles 继承） |
| `pod_restart_policy` / `restart_scope` | Pod 重启行为 |
| `roles` | 节点角色列表；不写即单机（一个 Master） |
| `platform_overrides` | 平台原始字段 |

队列名可能在不同项目或地域重名，需要时写全路径：
`project_set_name` → `project_name` → `region_name` → `zone_name` → `queue_name`，jrun 会解析成平台 ID。
可用的队列名用 `jrun queues` 查。**不要把平台 UUID 抄进 YAML**：旧 ID / 显示名字段已被移除，写了会报错。

**多机（`roles`）**：每项是一个平台节点角色，`{name, replicas, <资源字段>, resource_region, extra_label_info, platform_overrides}`。
角色继承外层 `resource_config` 的资源字段（`accelerator_model`、`accelerator_count`、`cpu_cores`、`mem_gib`、
`shared_mem_gib`、`rdma_shared_count`、`accelerator_resource_name`、`fb_mem_gib`、`accelerator_mem_gib`、`cpu_model`）
和 `resource_region`，角色上写的值覆盖继承值。旧的 `resource_config.worker` 已移除并会被拒绝。

```yaml
resource_config:
  queue_name: my-queue
  accelerator_count: 1
  cpu_cores: 8
  mem_gib: 32
  roles:
    - name: Master
      replicas: 1
    - name: Worker
      replicas: 3
```

## 6. `run_options:` 公共池审批

`run_options` 写在任务级（与 `resource_config` 同级），只接受下列键，未知键拒绝：

| 字段 | 说明 |
|---|---|
| `duration_hours` | 预计运行时长（小时） |
| `queue_priority_mode` | `normal` 或 `high` |
| `usage_desc` | 用途说明，**至少 50 个非空白字符** |
| `enable_checkpoint` | 是否开启 checkpoint |
| `ownership` | 审批事项 ID（`jrun ownership` 查看） |

公共池任务四项必填：`duration_hours`、`queue_priority_mode`、`usage_desc`、`ownership`。
`duration_hours` 超过 72 时 `queue_priority_mode` 必须是 `high`。jrun 把它们写进任务的
`approvalInfo`（平台不持久化该字段，所以每次起任务前都会重建）。

`ownership` 是这笔公共池开销挂在哪个审批事项上。先查账号可选的审批事项：

```bash
jrun ownership            # ID + 部门/专项/模块/事项 路径
jrun ownership --tree     # 同一批事项的树状视图
jrun ownership --json     # 机器可读（远程服务用）
```

共享队列的 `priority` 是固定的：公共池只接受 `high`，闲时池只接受 `low`。**共享队列上不要写 `priority`**，
jrun 会自动写入要求的取值，写了冲突值会报错。专属队列 `queue_category: dedicated`（默认）任意优先级。

```yaml
resource_config:
  queue_category: public       # dedicated / public / idle
  queue_name: Public-Pool-Nvidia-A100
  accelerator_model: NVIDIA_A100-SXM4-40GB
  accelerator_count: 1
run_options:
  duration_hours: 12
  queue_priority_mode: normal
  usage_desc: evaluation benchmark run of the safety evaluation suite for the research team
  ownership: "366"
```

## 7. `queue_name: auto` 自动落位

空闲卡常常散落在多个队列和多个型号上。这时把 `queue_name` 写成 `auto`，用 `(queue_category, accelerator_model, accelerator_count)`
列表表达可接受的组合，让 jrun 自己挑队列（示例见 `examples/auto.yaml`）。

```yaml
resource_config:
  queue_name: auto
  queue_category: [public, idle]      # 偏好顺序；写单个值也行
  project_set_name: baai-safety       # 位置名用于过滤候选队列
  project_name: baai-safety_research
  accelerator_model: [NVIDIA_A100-SXM4-40GB, NVIDIA_V100-PCIE-32GB]
  accelerator_count: [4, 8]           # 按位置配对；写标量则适用于所有型号
  cpu_cores: 32                       # 所有组合共用：按最大的那个来配
  mem_gib: 256
run_options:                          # 允许 public，所以必填
  duration_hours: 12
  queue_priority_mode: normal
  usage_desc: evaluation benchmark run of the safety evaluation suite for the research team
  ownership: "366"
```

三项按位置一一配对，保留重复项。标量或单元素列表会复用，其余列表长度必须一致。
旧配置若依赖类别和型号的笛卡尔积，需要逐项列出所有允许的组合。例如上例只允许公共 A100 和闲时 V100。
下面的单卡配置依次尝试专属 A100、闲时 A800、闲时 A100、闲时 V100：

```yaml
resource_config:
  queue_name: auto
  queue_category: [dedicated, idle, idle, idle]
  accelerator_model: [NVIDIA_A100-SXM4-40GB, LC_NVIDIA_A800-SXM4-80GB, NVIDIA_A100-SXM4-40GB, NVIDIA_V100-PCIE-32GB]
  accelerator_count: 1
```

提交时 jrun 读取每个候选队列的空闲卡数，以及**每个共享队列各自的**剩余公共/闲时提交名额（`jrun queues`
的 RUN/LIMIT 列，即该队列的上限减去它自己运行中与排队中的任务；不在项目集内跨池加总），
然后按顺序安置本次要提交的任务：

1. **立刻启动**：按三元组顺序，同一组合内按空闲卡从多到少，第一个满足「空闲卡 ≥ `accelerator_count` × 角色副本总数」、
   「前面没有排队任务」、且（公共/闲时）还有提交名额的候选。
2. **平台排队**：哪里都放不下的任务，若列表里有 `dedicated` 就投到专属队列（专属队列接受排队提交），
   否则投到一个还有名额的公共/闲时队列。同类候选先按配置顺序，再按等待卡数、等待任务数升序和空闲卡数降序选择。
3. **等名额**：公共/闲时名额用尽时，配置按首选队列先装好，由后台 scheduler 在名额空出后启动
   （有没有 `parallel_trials` 都可以）。单个 `job:` 如果需要等名额，直接报错而不是静默排队。

**FIFO 队列。** 队列可能显示有空闲卡、但前面已有任务在排队。先进先出调度下，前面第一个装不下的任务
会卡住它后面的所有任务，所以 jrun 用排队任务**要的卡数**和空闲卡数比较来判断：

- 排队任务的卡数**超过**空闲卡 → 这个队列排不空，不算「立刻启动」（落位时跳过，排队/等名额按卡数排序）。
- 排队任务的卡数**不超过**空闲卡 → 它们会被调度走，空闲卡减去这部分之后，剩下的才算是你能用的。

**闲时池只看排队的闲时卡数，不看空闲卡。** 闲时任务可以调度到整个物理集群的任意空闲卡上，
不受公共额度约束；而集群的物理总卡数平台不返回，所以 `jrun queues` 的 idle 行 TOTAL/FREE 显示
`-`，USED 是闲时任务实际占用的卡（Running/Starting，全平台）。闲时池没有排队阶段，提交后直接进入
Scheduling，拿不到卡就停在 Scheduling，所以闲时池的「等待」是 Scheduling（及 Pending）的闲时任务，
等待卡数是它们请求的卡数（全平台）。落位时 idle 候选只要有闲时任务在等就算「排不空」，没有就照常
投出去，不比较空闲卡，也不受公共额度总数限制。

专属队列一律按 FIFO 处理，除非它的调度策略是 Traverse（Smart 也算 FIFO）；`priority: low` 的任务是可抢占的，
排队时不挡后面的任务，占的卡也不算进 USED/FREE（见 `docs/platform-api.md` 第 4 节）。共享池永远是 FIFO：
公共任务排在排队的公共任务之后，闲时任务只排在排队的闲时任务之后（排队的公共任务不挡闲时），
跨越所有项目集统计。卡数读不到时退化为只看空闲卡。
`jrun queues` 的 WAITING / WAIT_CARDS 列就是这两个数量，落位预览会打印 `N waiting ahead, M cards`。
判断「现在提交有没有戏」看卡数比看任务数准：翠湖 H100 公共池 7 个任务排队、共要 208 张卡，
而池子只剩 8 张空闲。公共池只有 Pending 算排队，Scheduling 的任务已经计入 quota、不挡后面的任务
（2026-12-03 核实）；闲时池没有排队阶段，Scheduling 的就是等待的任务。

公共空闲卡只给公共任务用，闲时任务不消耗它；提交名额按「模式 × 队列」分别计算，一个池子跑满
不会占用另一个池子的名额。型号名精确匹配（不区分大小写）；
总容量小于任务所需卡数的队列不会被选中。落位后的任务就是所选队列上的普通任务，并带上
`JRUN_QUEUE_NAME` / `JRUN_ACCELERATOR_MODEL` / `JRUN_ACCELERATOR_COUNT` 三个环境变量。
落位的队列名与类别也会写进 `.jrun/jobs.json`，`jrun job status` 的 CATEGORY 列（以及 `--queue` 的
QUEUE 列）显示的就是它；`jrun gpu-usage` 对集群里任意任务按「队列归属 + 优先级」推导类别
（public 固定 high、idle 固定 low，dedicated 任意）。
`--dry-run` 会用只读接口预览落位结果，真实提交时会按那一刻的容量重新落位。
`accelerator_model` / `accelerator_count` / `queue_category` 写列表时必须配合 `queue_name: auto`
（`auto` 也可以写在 `experiment:` 块上），auto 任务的 roles 不能覆盖加速器字段。等名额的任务，队列在提交时就已固定。

`local` 与 `auto` 单独说明：`queue_name: local` 时命令直接在本机执行（不需要 `experiment:` 块和凭据），
`jrun submit` 用该命令的退出码退出；本地 `search:` 只运行展开后的第一个任务。

## 8. 提交语义

**实验配置就是「当前工作集」，不是任务历史。** 每次非 dry-run 提交都会：展开 YAML、按 新增/覆盖/跳过 分类、
把公共任务的 `ownership` 解析成审批事项，然后用**一次** `PUT /experiment/{id}` 把选中的任务整体写入实验配置列表。
被跳过的任务、以及上一次提交留下但这次不在列表里的配置，都会被排除。实验里第一条已有配置只作为平台字段的结构模板，
不会被追加进新列表。随后每个选中的配置各发一次「创建 JOB」；某个任务失败（包括响应里没有 job ID）只报该任务，
其余继续。

`.jrun/jobs.json` 是任务历史的唯一来源，实验配置只描述最近一次提交。因此共享一个实验给多个人/多份配置使用时，
每次提交都会整体替换——除非你就是想要这个效果，否则一个实验只给一组提交使用。实验已有 100 条及以上配置时，
jrun 会警告并要求确认。

**覆盖（`-o`）**：同名任务已存在时 jrun 会询问覆盖还是跳过；`--overwrite`（`-o`）自动覆盖，
可用 `--status`（`-s`）限定只覆盖某些状态。覆盖会先停掉旧任务：scheduler 持有的 `queued-*` 只在本地标记为
`Stopped`；平台上仍处于 `Pending` / `Approving` 的任务和运行中一样会被停掉；已结束的不动。网格搜索里某个旧任务停不掉，
只跳过它并报错，其余照常；单个任务停不掉则整个提交流程中止。旧的名字→ID 映射要等新任务启动成功后才删除，
修改或启动失败时保留。

**`parallel_trials`**：所有选中的配置都在那次 `PUT` 里装好，后台 scheduler 只负责按并发上限启动还没启动的配置
（每次启动前检查该任务所在队列的剩余名额，名额为 0 就跳过等到下一轮）。deferred 的 auto 任务也由它启动。

`jrun job remove` 会先停掉仍活跃（Approving/Pending/Running）的任务并最多等 60 秒，因为平台的 cancel 只能归档已结束的任务；
然后归档每个任务、从该任务自己的实验里删除配置、并从 `.jrun/jobs.json` 移除。60 秒后仍活跃的任务保持追踪并给出提示，
停掉后再执行一次即可（搜索要等它名下任务全部移除才会消失）。

## 9. 远程任务环境变量

九鼎实验任务运行时可看到的变量（2026-11-24 用单节点探针任务实测；命令里引用要写 `$$VAR`）：

| 变量 | 来源 | 值 |
|---|---|---|
| `AIRS_WORKLOAD_TYPE` | 平台 | 任务是 `experiment`（开发环境是 `workspace`） |
| `AIRS_EXPERIMENT_ID` | 平台 | 实验 UUID（`AIRS_EXPERIMENT` 为 `job`） |
| `HOSTNAME` | 平台 | `job-<job UUID>-master-0`，任务 ID 只在这里出现 |
| `MASTER_ADDR` / `MASTER_PORT` | 平台 | 主节点主机名 / `23456` |
| `RANK` / `WORLD_SIZE` | 平台 | 单节点为 `0` / `1` |
| `PET_NNODES` / `PET_NODE_RANK` / `PET_WORLD_SIZE` / `PET_MASTER_ADDR` / `PET_MASTER_PORT` | 平台 | `torchrun` 会当默认值读取 |
| `PET_NPROC_PER_NODE` | 平台 | `auto`：不带 `--nproc_per_node` 的 `torchrun` 会按可见 GPU 数起进程 |
| `NVIDIA_VISIBLE_DEVICES` | 平台 | 可见 GPU |
| `PATH` | 平台 | 以 `/client-tools` 开头 |
| `envs:` 里的键 | jrun | 逐个设为环境变量 |
| `JRUN_QUEUE_NAME` / `JRUN_ACCELERATOR_MODEL` / `JRUN_ACCELERATOR_COUNT` | jrun | 自动落位的任务才有 |

平台不提供任务 ID、队列、加速器这类变量，所以 auto 任务由 jrun 注入 `JRUN_*`。
`CUDA_VERSION`、`HOME`、`PIP_INDEX_URL` 之类来自镜像，随镜像变化。多机下的 `RANK` / `PET_*` 取值尚未实测。

## 10. 常见配置错误

配置类问题都会打印一行 `Error: ...` 并以状态码 1 退出，不会有 traceback。

| 报错 | 原因与处理 |
|---|---|
| `public queue usage_desc must be at least 50 non-whitespace characters (got N)` | `usage_desc` 太短。平台按**非空白字符**计数，中文一个字算一个 |
| `... does not name an approval item` / 列出可选事项 | `run_options.ownership` 缺失或 ID 不在账号可选列表里；`jrun ownership` 查 ID |
| `public queue job ... requires duration_hours > 72 ... high` | 时长超过 72 小时必须 `queue_priority_mode: high` |
| 未知键被拒绝 | 任务级未知键视为拼写错误；平台原始字段放进 `platform_overrides` |
| 旧字段被拒绝 | `experiment.storage_info`（改用 `mounts`）、`resource_config.worker`（改用 `roles`）、`experiment_id` / `experiment_name`、`submission:`（改用 `run_options`） |
| 列表字段被拒绝 | `accelerator_model` / `accelerator_count` / `queue_category` 写列表时必须 `queue_name: auto` |
| `$VAR` 未定义 | 变量替换发生在本地，未定义即报错；要让远端展开用 `$$VAR` |
| `... timed out after 30s ... [request-id: ...]` | 平台没在超时时间内响应。把末尾的 request id 交给平台运维，在网关日志里定位这一笔请求；需要放宽时设 `JRUN_HTTP_TIMEOUT=<秒>`（默认 30，只影响单次 socket 操作） |
| `invalid JRUN_HTTP_TIMEOUT ...` | 该环境变量必须是正数秒（如 `60` / `2.5`），非数字或 `<= 0` 直接报错 |

传输层失败（超时、连接被拒、连接中途断开）同样是这一行 `Error: ...`，文案会指明方法、路径、生效超时和花费时间。一次 HTTP 调用一个 request id，`paginate`、多队列查询这类会发多笔请求的操作各有一个；报错里只有失败那一笔的 id。
