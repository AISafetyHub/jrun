# jrun

Submit and manage jobs on the jiuding (九鼎) platform from a YAML file — grid search, multi-node,
local debugging, and job tracking.

[中文文档](README_zh.md)

## Install

```bash
uv tool install git+https://github.com/AISafetyHub/jrun.git   # recommended
uv tool upgrade jrun                                          # upgrade
uvx --from git+https://github.com/AISafetyHub/jrun.git jrun --help   # try without installing
```

For development: clone the repo, then `uv sync` and `uv run jrun --help`.

jrun calls the platform over HTTPS and bypasses `http_proxy`/`https_proxy` for those requests, so proxy
environment variables need no special handling.

## Concepts

| Concept | What it is | Managed by |
|---|---|---|
| **Project** | The `.jrun/` folder in your working directory. It records every job you submitted from here, in `.jrun/jobs.json`. | `jrun init` |
| **Experiment** | An experiment on the platform; jobs run under it. A config names it in the `experiment:` block and jrun creates it if missing. | `jrun experiment ...` |
| **Job** | One run under an experiment. Each grid trial is one job. | `jrun submit`, `jrun job ...` |

`.jrun/` is found by walking up from the current directory, so run commands anywhere inside your project.

## Quick start

```bash
jrun init                              # create .jrun/ here
jrun login                             # store your AK/SK (prompts); optional on jiuding pods
jrun whoami                            # account, identity type, joined project sets

jrun template -f config/my.yaml        # fully annotated config to edit
jrun submit config/my.yaml --dry-run   # preview: placement, jobs, experiment
jrun submit config/my.yaml             # submit
jrun job status                        # tracked jobs, with platform links
```

Credentials resolve in this order: `AIRS_TOKEN` → `AIRS_AK`/`AIRS_SK` → `~/.jrun/auth.json` (written by
`jrun login`) → `/etc/accesskey/{user-ak,user-sk}` (mounted on jiuding pods) → the pod token cache
`/tmp/.airs/.token`. On a jiuding pod login is therefore unnecessary.

## A config

```yaml
experiment:
  name: my_exp            # required: looked up by exact name, created if missing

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

Four variants you will likely want (complete files in [`examples/`](examples/)):

- **Grid search** — `search:` with a `job_template`, `params`, and `max_trials`; `parallel_trials` caps
  concurrency and runs the rest through a background scheduler.
- **Multi-node** — `resource_config.roles` (`[{name: Master, replicas: 1}, {name: Worker, replicas: 3}]`).
- **Local debugging** — `resource_config.queue_name: local` runs the command on your machine.
- **Public / idle pools and auto placement** — see [Shared pools](#shared-pools-public-and-idle).

Full field reference, variable substitution, placement rules, submit semantics, and remote job
environment variables: **[`docs/config-reference.md`](docs/config-reference.md)**.

## Commands

| Command | What it does |
|---|---|
| `jrun init` | Create `.jrun/` in the current directory |
| `jrun login [--ak/--sk]` | Store platform AK/SK in `~/.jrun/auth.json` |
| `jrun whoami` | Show account, identity type, joined project sets |
| `jrun template [-f FILE]` | Print or write the annotated config template |
| `jrun ownership [--tree] [--json]` | Approval items (审批事项) your account may charge public jobs to |
| `jrun submit CONFIG` | Submit jobs; `--dry-run`, `-y`, `-o/--overwrite`, `-s STATUS`, `--only NAME`, `--json` |
| `jrun queues [--category C] [--ids] [--all]` | Free cards, waiting jobs and the cards they need, per queue, grouped by cluster; shared pools are limited to what your project set can submit to, `--all` lists every pool on the platform (idle rows: TOTAL/FREE `-`, USED = cards idle jobs hold) |
| `jrun gpu-usage` | Per-job GPU utilization and queue category (needs an admin token); `--category dedicated/public/idle` |
| `jrun job status [SEARCH\|JOB\|ID]` | Tracked jobs with their queue category; `-n N`, `-s STATUS`, `--queue`, `--json` |
| `jrun job stop [...]` | Stop a job, a whole search, or all jobs in a status |
| `jrun job remove [...]` | Stop (if active) + archive + delete config + untrack |
| `jrun experiment create CONFIG` | Create the config's experiment without submitting |
| `jrun experiment list` | List experiments on the platform |
| `jrun experiment jobs NAME\|ID` | Platform-side jobs under an experiment (incl. ones not tracked here) |
| `jrun experiment delete NAME\|ID` | Delete (archive) an experiment; `-y` skips the prompt |

`--json` is available on `whoami`, `queues`, `ownership`, `submit`, `job status/stop/remove`. The shapes are
documented in [`docs/remote-service.md`](docs/remote-service.md). `--proj-id` / `--projset-id` on `queues`,
`gpu-usage`, and the `experiment` subcommands scope the request; by default the project set is detected from
your account.

## Shared pools (public and idle)

Public and idle are two submission modes on the same physical pools. Jobs there need `run_options` — an
approval item, a duration, and a usage description — which jrun writes into the job's `approvalInfo`:

```yaml
resource_config:
  queue_category: public              # dedicated (default), public, or idle
  queue_name: Public-Pool-Nvidia-A100
  accelerator_model: NVIDIA_A100-SXM4-40GB
  accelerator_count: 1
run_options:
  duration_hours: 12
  queue_priority_mode: normal         # must be high when duration_hours > 72
  usage_desc: evaluation benchmark run of the safety evaluation suite for the research team
  ownership: "366"                    # an approval item ID from `jrun ownership`
```

`usage_desc` needs at least 50 non-whitespace characters. Shared queues fix `priority` (public `high`, idle
`low`): leave it unset and jrun writes the required value. Not sure which item to charge? `jrun ownership`
lists the IDs with their department/special/module/item path.

Instead of pinning a queue, `resource_config.queue_name: auto` lets jrun pick one by free cards and the
queue's own remaining submit slots, then start, queue, or wait for a slot accordingly:

```yaml
resource_config:
  queue_name: auto
  queue_category: [public, idle]      # public A100, then idle V100 (paired by position)
  accelerator_model: [NVIDIA_A100-SXM4-40GB, NVIDIA_V100-PCIE-32GB]
  accelerator_count: [4, 8]           # paired by position
```

Details (FIFO blocking, per-queue submit slots, deferred jobs): [`docs/config-reference.md`](docs/config-reference.md) §7.

## Remote submission service

If your account may not submit to the public pool, `server/` contains a small service that submits those jobs
for verified users under its own key. Opt in per config:

```yaml
remote:
  url: https://jrun-svc.example.com   # or $JRUN_REMOTE_URL
  categories: [public]                # default
```

Jobs whose placed category is listed go to the service; everything else is submitted locally as usual.
`jrun job status/stop/remove` reach those jobs through the service. Deployment and the access checks are in
[`docs/remote-service.md`](docs/remote-service.md); a full example is [`examples/remote-public.yaml`](examples/remote-public.yaml).

## Where things live

```
your-project/
├── .jrun/
│   ├── settings.json    # project marker
│   ├── jobs.json        # job and search tracking
│   └── scheduler/       # parallel_trials PID files and logs
└── config/
    └── my.yaml
```

Credentials live in `~/.jrun/auth.json` (user-level), never in the project.

## Documentation

| File | Contents |
|---|---|
| [`docs/config-reference.md`](docs/config-reference.md) | Every config field, variable substitution, `mounts`, auto-placement rules, submit semantics, remote job env vars, common errors |
| [`docs/platform-api.md`](docs/platform-api.md) | The platform REST API jrun depends on (auth, experiment/job/queue endpoints) |
| [`docs/remote-service.md`](docs/remote-service.md) | Remote-submission protocol, access checks, `--json` contracts, deployment |
| [`examples/`](examples/) | Minimal configs: single, grid, multi-node, local, public pool, auto placement, remote |

## Agent skill

[`skills/jrun-workflow/`](skills/jrun-workflow/) is a self-contained Skill that teaches Codex and Claude Code
to write and review jrun YAML, run dry-runs, submit and monitor jobs, and manage experiments. It bundles all
the config guidance it needs, so an installed copy does not depend on this repo. Install jrun first.

```bash
# Codex (default skill root; adjust if you use a custom CODEX_HOME)
dest="${CODEX_HOME:-$HOME/.codex}/skills/jrun-workflow"; mkdir -p "$dest"; cp -a skills/jrun-workflow/. "$dest/"

# Claude Code, project-shared (use ~/.claude/skills/jrun-workflow for a personal copy)
dest=".claude/skills/jrun-workflow"; mkdir -p "$dest"; cp -a skills/jrun-workflow/. "$dest/"
```

Ask for it explicitly (`Use $jrun-workflow to prepare and preview a grid-search job.`) or, in Claude Code,
with `/jrun-workflow`. Restart the session if the host does not pick up a new skill directory immediately.
