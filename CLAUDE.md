# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What is jrun

A Python CLI tool for the jiuding platform that provides grid-search parameter expansion, multi-node job support, local debugging, and job tracking. It lets users define jobs in YAML configs (single, grid search, multi-node, or local), submits them through the platform REST API, and tracks their state in a local `.jrun/jobs.json` file.

## Build & Run

```bash
# Install dependencies incl. pytest (uses uv + hatchling)
uv sync --extra dev

# Run in development mode
uv run jrun --help

# Install as editable tool (already done, no need to reinstall after code changes)
uv tool install -e .
```

**Important:** jrun is installed with `uv tool install -e .` (editable mode). Code changes take effect immediately — do NOT reinstall after modifying source files. (The package moved from `src/jrun/` to a flat `jrun/` layout on 2026-11-27; an editable install made before that needs one `uv tool install -e . --force`.)

**Note:** jrun bypasses `http_proxy`/`https_proxy` for platform requests (`ProxyHandler({})`), so proxy environment variables do not need to be unset. Every platform request carries a per-call `X-Request-Id` and is bounded by a timeout (`JRUN_HTTP_TIMEOUT`, default 30s); see `docs/platform-api.md` §「超时与请求追踪」.

## Platform API Documentation

`docs/platform-api.md` is the authoritative reference for every jiuding platform REST API that jrun depends on (auth, queue/select, experiment create/edit/delete, job/select, job-snapshots, etc.), including request/response shapes, projset scoping rules, and a jrun-module ↔ endpoint mapping table.

**Rule: Any change to jrun that touches platform behavior must first consult `docs/platform-api.md`.** When the platform API itself changes (new/changed fields, endpoints, auth), update BOTH `docs/platform-api.md` and the code (raw endpoint in `jrun/jiuding/rest.py`, jrun logic in `jrun/api.py`) in the same change — never one without the other. When adding a new endpoint call to the code, add it to the doc (including the mapping table) as part of the same task.

jrun no longer depends on `airsctl`: experiment lookup is `experiment/select`, the config working set is `PUT /experiment/{id}`, starting a job is `POST /job` with `jobOrigin: JOB_ORIGIN_CLI`, job state is `job/select`, and stop/archive are `POST /job/cancel` / `POST /job/archive`. All of it is documented in `docs/platform-api.md` (§8 and §14–§16).

### Diagnosing a platform-API mismatch

When a bug looks like the platform rejecting or reshaping something jrun sends (a 400 on a body that used to work, an unknown enum name, a field that arrives under a different key, a "field is required" on a value jrun already sets), the doc is the first suspect but not the last word. `docs/platform-api.md` records what was verified at the time it was written; the platform can drift. Re-capture the real traffic before theorising — in this order:

1. **Capture `airsctl`.** It is no longer a runtime dependency, but it still speaks the same endpoints and the same gRPC-gateway envelope, so it is the cheapest oracle: run the equivalent operation (`airsctl experiment ...`, `airsctl job run ...`) against the same account and record the request it actually sends. Point it at a local logging proxy, or compare its behaviour with the same call made by hand. Whatever it sends a field under, in which enum spelling, with which required siblings, is ground truth for that moment. Note that jrun bypasses `http_proxy`/`https_proxy` while `airsctl` may honour them, so a proxy route to the platform can work for the capture and not for jrun itself.
2. **Capture the platform UI.** If airsctl does not exercise the path (new page, new button, a shape only the frontend produces), reproduce the action in the platform web console with DevTools → Network open and copy the request as `curl`. This needs a browser-capable environment; from a bare shell, ask the user for the capture rather than guessing.
3. **Write it down.** Fold the confirmed shape into `docs/platform-api.md` (and the mapping table if a new endpoint appears), implement against it, and add a test that would have caught the mismatch. A capture that is not in the doc is lost.

`scripts/probe_platform.py` is the harness for this kind of work: it reuses the normal credential chain and prints redacted output, read-only probes run freely, and write probes require `--yes` and only touch experiments/jobs it created itself (`jrun-probe-*`) which it then cleans up. Never paste real `AIRS-Token` / `Authorization` / AK/SK values or raw captured headers into the repo, a commit, or an issue — record the shape of the request and redact the credential.

`docs/remote-service.md` documents the remote-submission service: the `remote:` client flow, the HTTP protocol, the `--json` output contracts of `jrun whoami/queues/submit/job status/stop/remove` that the service parses, its access checks and config allowlists, and deployment. **Rule: changing any `--json` shape, the protocol, or the allowlists must update `jrun/` (client), `server/` (service), both test suites, and that doc together.**

Maintenance docs like these live in `docs/` — put future docs of the same kind there too.

## Docs & Skill Sync

**Rule: Any change to the CLI surface (commands, flags, output) or the config schema must, in the same change, update all of:**

- `skills/jrun-workflow/` (`SKILL.md` + `references/config-patterns.md`) — the workflow skill shipped with the repo
- `README.md` and `README_zh.md` — keep both languages in sync (they are the short getting-started + command table; the exhaustive field reference belongs in the next item, not here)
- `docs/config-reference.md` — the full config field reference, variable substitution, `mounts`, auto placement rules, submit semantics, remote job env vars, and common errors (Chinese, like the other `docs/`)
- `jrun/template.py` and `config/template.yaml` — must stay content-identical (guarded by `test_template_file_in_repo_matches_builtin` in `test_cli_misc.py`)
- `examples/*.yaml` — when the schema change affects them
- The test-mapping table and module descriptions in this file

The current command layout: top-level `init`/`login`/`whoami`/`template`/`submit`/`queues`/`gpu-usage`/`ownership`, plus the `experiment` group (`create`/`list`/`jobs`/`delete`) and the `job` group (`status`/`stop`/`remove`). Config schema highlights: a top-level `experiment:` block (at least `name`) is required for a real submit and supplies defaults; `image`/`image_region` and resource names are job-level fields that win over those defaults; queue placement uses `project_set_name`/`project_name`/`region_name`/`zone_name`/`queue_name`; multi-node uses `resource_config.roles`; `resource_config.queue_name: auto` places jobs by free cards minus the cards already waiting ahead (a queue only blocks when its waiting jobs cannot fit; idle candidates ignore free cards and the public quota total, consume no public free cards, and go by the waiting idle cards alone) with paired `accelerator_model`/`accelerator_count` lists and a preference-ordered `queue_category` list; `experiment.mounts` (`{home, project, projset}`: `rw`/`ro`/`false`) replaces the removed raw `storage_info`; unknown job keys are rejected (raw fields go under `platform_overrides:`); an optional top-level `remote:` block (`url`, `categories` default `[public]`) routes jobs whose placed category is listed to a jrun remote-submission service. Public-queue jobs must name an approval item with `run_options.ownership` (list the IDs with `jrun ownership`, `--tree` or `--json`). Machine-readable `--json` exists on `whoami`, `queues`, `ownership`, `submit` (incl. `--dry-run`), `job status/stop/remove`; `submit --only NAME` selects grid jobs.

## Testing

**Rule: Every feature or bug fix MUST include corresponding unit tests before it is considered complete.**

**Rule: When fixing a bug, also analyze why existing tests failed to catch it. Add or strengthen tests to cover the gap — the fix is not complete until the test suite would catch a regression.**

```bash
# Run the full test suite
uv run pytest

# Run with verbose output
uv run pytest -v

# Run a specific test file
uv run pytest tests/test_models.py

# Run a specific test class or method
uv run pytest tests/test_config.py::TestGridExpansion::test_multi_param_cartesian
```

Test files map 1:1 to source modules:

| Source | Test | Coverage |
|--------|------|----------|
| `models.py` | `test_models.py` | `RemoteSpec` (defaults, validation, `routes` by effective category), status constants (Approving/Pending active and stoppable), per-category priority rule, `mounts` validation/`mount_entries` (and rejected `storage_info`), queue-category (incl. lists) and image-region helpers, RunOptions (validation, unknown keys), ResourceConfig/RoleConfig (roles, removed `worker`/ID fields, `accelerator_choices` pairing), Job, ExperimentSpec, JobTarget/`job_target` precedence, `validate_job` (auto rules), `total_replicas` |
| `config.py` | `test_config.py` | ConfigLoader: `remote:` block, `select` (`--only`), variable resolution, $$ escaping, grid expansion, max_trials, search name, scheduler params, removed/invalid/unknown keys, `jobs()` and `commands` newline joining, experiment spec |
| `project.py` | `test_project.py` | Project: init (empty settings), tracker CRUD (record/update/remove jobs and searches, per-job experiment_id, queue name/category on every writer incl. `job_queue` and the pending `job_data` fallback, `sync_job_info` never clobbering a known queue, `record_remote_jobs`, `replace_job_id`), `build_job_url`, `extract_platform_ids` |
| `jiuding/rest.py` | `test_jiuding_rest.py` | JiudingRest: AK/SK signature, token exchange, auth precedence (`token=`/`AIRS_TOKEN` first), token renewal before `expiresIn`, proxy bypass, HTTP errors, per-endpoint path/body/context headers, `paging`/`paginate`, the per-call `X-Request-Id` header (fresh per request, caller-supplied id wins), timeout resolution (`JRUN_HTTP_TIMEOUT`, default 30s, explicit value wins, invalid value errors without sending), and the transport-error ladder (HTTP error → connect timeout → read timeout → connection reset → invalid JSON, each an `ApiError`, never a raw `TimeoutError`) (HTTP fakes in `tests/http_fakes.py`) |
| `jiuding/enums.py` | (covered via models/platform tests) | Job states, schedule strategies, queue-category image-region and directory enums |
| `platform.py` | `test_platform.py` | PlatformClient (fake opener, camelCase documents): job/select status normalization, `set_context` clears the experiment cache, `get_experiment` cache, `mounts` → camelCase `storageInfo` on PUT, `_build_job_config` (roles inheritance, overrides, public/idle get their required priority, dedicated keeps the template's), `approvalInfo` (card count, cardModel, ownership, dropping a template's approval), `modify_configs` (one read + one PUT), `run_config` (one config, job/select fallback, no job ID is an error), `remove_configs`, `find_experiment` (exact name), stop/cancel reporting the missing endpoint |
| `formatter.py` | `test_formatter.py` | StatusFormatter: colored output (every known status has a color), hyperlinks, table printing incl. the CATEGORY column and the opt-in QUEUE column; pct/format_ms/snapshot_sort_key/print_experiment_job_table helpers |
| `scheduler.py` | `test_scheduler.py` | Scheduler: `platform_context` persisted/applied (legacy `airsctl_context` args files still load), PID file management, is_running/stop, path properties, tracker sync, run-only loop, run_options/queue-category forwarding, unlimited `parallel_trials=0`, per-queue public/idle submit-slot gating and its read-failure fallback |
| `api.py` | `test_api.py` | PlatformAPI: `whoami` (normalized identity, `active` from `disabledTime`), dedicated and shared queues (list/job-count/config; an unscoped shared list queries each joined projset), waiting counts (`queue_waiting_count`, `dedicated_waiting_jobs` dropping preemptible `low`, `shared_waiting_counts`, per-mode `shared_waiting_ahead`), `queue_free_resources` (low usage not counted), `queue_jobs` pagination, `shared_idle_used_cards`, `idle_pool_resources`, `queue_kinds` and `job_queue_category` (row field, dedicated/shared + priority, unknown → `-`), create `storageInfo` from `mounts`, `list_category_queues`, `shared_queue_budgets`, `filter_queues`/`with_project_context`, queue location info, experiment creation/deletion, experiment jobs (job/select pagination + projset fallback), job snapshots, `resolve_project_context`, one request id shared by `X-Request-Id` and the job-action `header.trace.id` |
| `placement.py` | `test_placement.py` | Auto placement: pair/category/free-card preference, FIFO blocking (waiting job/card counts vs free cards, waiting/used `low` jobs ignored, Traverse/Smart, per-mode shared pools, read-failure fallback, one count per queue/projset), card consumption, public/idle shared pool (idle not bounded by the public quota and not consuming public free cards), per-queue submit slots, role replicas, overflow to dedicated, wait/deferred, location filters, no-candidate error, one query per context/category, `apply_placement` (concrete job + `JRUN_*` envs) |
| `submission.py` | `test_submission.py` | `place_jobs`, `split_remote`, `submit_remote` (release local old run, service replaces remote old run, errors keep old mapping), `decide_single`, off-platform context before experiment lookup, find_queue, resolve_queue_locations (incl. known queues), ensure_experiment, validate_jobs, resolve_experiment (auto placement before experiment creation; dry-run placement and API-failure warning), run_local (exit code), classify_jobs, submit_single (incl. refused deferred job, recorded queue), submit_jobs (incl. stop-on-overwrite, parallel_trials, deferred jobs to the scheduler, per-job recorded queue) |
| `tracking.py` | `test_tracking.py` | remote jobs (`sync_remote_jobs` status/queued re-key/unreachable, stop/release/remove through the service), find_tracked_job, stop_tracked_job and release_job (strict; platform Pending/Approving jobs are really stopped), remove_tracked_jobs (stops and waits for active jobs before cancel, keeps still-active jobs tracked, per-experiment config removal), refresh_active_statuses |
| `errors.py` | `test_errors.py` | `ApiError` legacy message shapes unchanged, `method` prefix, `request_id` appended once; `PlatformError` `request_id` and `from_api_error` forwarding it without duplicating the framing |
| `remote.py` | `test_remote.py` | RemoteClient (headers incl. a fresh `X-Request-Id` per call, endpoints, error mapping incl. read/connect timeouts as `ApiError` with the id), RemoteRegistry (one client per URL, lazy token); shared fake service in `tests/remote_fakes.py` |
| `server/jrun_server/` | `server/tests/` | Service: settings, runner env (caller token vs service key), rewrite allowlists/`$` escaping/name prefix/home off (plus an allowlist-vs-jrun-models check when jrun is importable), access checks, per-caller workspaces and locks, HTTP status mapping, startup checks. Run `cd server && uv run --extra dev pytest` or `uv run pytest server/tests` from the root |
| `commands/` | `test_cli_<area>.py` | Per-command CliRunner tests: `test_cli_misc.py` (template/init/login/whoami), `test_cli_submit.py` (remote routing/`--only`/`--json`, dry-run, clean config errors, local run exit code, overwrite stop, batch flow, auto placement table/skip-before-place/no-slot error/waiting ahead), `test_cli_status.py` (job status incl. the CATEGORY column, `--queue`, remote refresh and `--json`), `test_cli_jobs.py` (job stop/remove incl. search and status filters, remove stops running jobs first and keeps still-active ones, remote jobs and `--json`), `test_cli_experiment.py` (experiment create/list/jobs/delete), `test_cli_inspect.py` (queues all/public/idle incl. idle pools sourced from job-count, WAITING/WAIT_CARDS columns, columns widening to long model/cluster names, idle rows' `-` TOTAL/FREE and idle-used USED, and `--json`, gpu-usage incl. its CATEGORY column and `--category` filter), `test_cli_ownership.py` (`jrun ownership` flat/tree/JSON output, projset scoping, empty result, API errors). Shared fixtures (runner, project_dir, SAMPLE_QUEUE, SPEC_CONFIG) live in `tests/conftest.py`, plus an autouse fixture that makes any real HTTP request fail fast (mock `PlatformAPI` or inject a fake opener) |

Dev dependency: `pytest>=7.0` (install with `uv sync`).

No linter or formatter configured. No CI pipeline exists.

## Key Commands

Conceptual model: a **project** is the current directory's `.jrun/` folder tracking all submissions made from it; an **experiment** is a jiuding platform experiment; a **job** is a single run under an experiment. The CLI mirrors this: `jrun submit` creates jobs, `jrun job ...` manages tracked jobs, `jrun experiment ...` manages platform experiments.

```bash
jrun init                                        # Initialize .jrun/ in current directory (settings.json = {} marker, no experiment binding)
jrun login                                       # Store platform AK/SK in ~/.jrun/auth.json (0600); --ak/--sk skip the prompts
jrun whoami [--json]                             # Account, identity type, joined project sets
jrun template                                    # Print config template to stdout
jrun template -f config/my.yaml                  # Write config template to file
jrun experiment create config/my.yaml            # Create experiment from the config's experiment: block
jrun experiment list                             # List all experiments on the platform
jrun experiment jobs <name-or-id>                # List platform-side jobs under an experiment (-s status filter; --proj-id/--projset-id)
jrun experiment delete <name-or-id>              # Delete (archive) an experiment; -y skips confirmation
jrun submit config/search.yaml                   # Submit jobs (auto-creates the experiment if missing)
jrun submit config/search.yaml -y                # Skip the experiment-creation confirmation
jrun queues                                      # Free GPUs and waiting jobs per queue, grouped by cluster (shared pools listed under both public and idle)
jrun queues --category public --ids              # Category filter (dedicated/public/idle, repeatable) + show IDs
jrun queues --all                                # Every shared pool on the platform, incl. ones this project set cannot use
jrun gpu-usage                                   # Per-job GPU utilization and queue category (admin token; --category dedicated/public/idle, -s status filter, --gpu-only default, --sort time/gpus/gpu/gmem/cpu/mem/owner, --asc, --cluster-id/--zone-id, -n 50)
jrun submit config/search.yaml --dry-run         # Preview without submitting (warns if no experiment: block; queue_name: auto prints the placement via read-only API queries)
jrun submit config/search.yaml -o                # Auto-overwrite existing jobs (stops the old runs first)
jrun submit config/search.yaml -o -s Failed      # Only overwrite jobs with specific status
jrun submit config/search.yaml --only NAME       # Only these grid jobs (repeatable)
jrun submit config/search.yaml --json            # JSON result on stdout, no prompts (also queues / job status|stop|remove / whoami)
jrun job status                                  # Show tracked jobs with their queue category (colored, with platform links); 10 entries by default
jrun job status -n 0                             # Show all entries
jrun job status --queue                          # Also show the queue name column
jrun job status <search-name-or-job-name-or-id>  # Filter by search, job name, or job ID
jrun job status -s Running                       # Filter by status
jrun job stop <job-name-or-id>                   # Stop a running job
jrun job stop <search-name>                      # Stop a search's stoppable jobs and its scheduler
jrun job stop -s Running                         # Stop all tracked jobs in a stoppable status
jrun job remove <job-name-or-id>                 # Remove job: stop if active (wait to end) + cancel/archive + delete config (job's own experiment) + untrack
jrun job remove <search-name> [-s Failed]        # Remove entire search (or only jobs with the status)
```

`--proj-id`/`--projset-id` on `queues`, `gpu-usage`, `experiment jobs`, and `experiment delete` default to none / an auto-detected joined projset; nothing is read from `.jrun/settings.json`. Experiment lookup by name requires an exact match.

## Architecture

All CLI source lives in `jrun/` (flat layout). The remote-submission service is a separate package in `server/` (`jrun_server`, its own pyproject/Dockerfile/docker-compose; it only runs the `jrun` CLI with `--json` and never imports jrun). Entry point: `jrun = "jrun.cli:cli"` in pyproject.toml. Dependencies are only `click>=8.0` and `pyyaml>=6.0`. Layering: `commands/` (click 命令层) → `submission.py`/`placement.py`/`tracking.py` (服务层) → `platform.py`/`api.py`/`project.py` (平台与状态) → `jiuding/` (九鼎原始接口：REST、枚举) and `models.py`/`config.py` (数据与配置).

- **cli.py** — Entry point only: defines the click group and calls `jrun.commands.register(cli)`. No command logic here.

- **commands/** — Thin Click command layer, one module per command area: `misc.py` (template/init/login), `inspect.py` (queues/gpu-usage), `experiment.py` (`experiment` group: create/list/jobs/delete), `submit.py`, `jobs.py` (`job` group: stop/remove, plus `status` mounted from `status.py`). Each module exposes `register(cli)`. This is the only layer that formats errors for the user. Shared helpers in `commands/__init__.py`: `fail(message)` (prints `Error: ...` to stderr, exits 1), `open_project()` (clean error when no `.jrun/`), `progressbar`, `refresh_statuses` (refresh + summary line), `register`.

- **remote.py** — Client of the remote-submission service (no click): `RemoteClient(url, token_provider)` (`whoami`, `submit(config, only, overwrite)`, `jobs`, `stop`, `remove`; JSON POSTs with the caller's token in `X-Jrun-Airs-Token`, env proxies bypassed, HTTP errors → `ApiError` with the service's `error`), `RemoteRegistry` (one client per URL, caller token resolved lazily via `PlatformAPI().token()`).

- **placement.py** — Auto queue placement for `queue_name: auto`, no click. `collect_candidates(api, [(target, wanted_models)])` (one `list_category_queues` per project context × category, one `shared_queue_budgets`, one `shared_waiting_counts` and one `shared_waiting_cards` per context, one `dedicated_waiting_jobs` per dedicated FIFO/Smart queue offering a wanted model; public free cards per pool `(queue_id, model)`, idle candidates use none; `Candidate.waiting`/`waiting_cards`/`blocked`), pure `plan_placement(requests, free, budgets)` (start skips blocked candidates and subtracts the waiting cards that will fit → queue/wait prefer the fewest waiting cards, then jobs, see Config Format), `apply_placement` (rewrites the job into a concrete job + `JRUN_QUEUE_NAME`/`JRUN_ACCELERATOR_MODEL`/`JRUN_ACCELERATOR_COUNT` envs), `place_auto_jobs(api, jobs, spec) -> (Placement, queues by location_key)`. `Placement.deferred` names jobs waiting for a public/idle slot. Downstream code only sees concrete jobs.

- **submission.py** — Submission orchestration service, no click dependency (interactive decisions and messages injected as `confirm`/`choose`/`echo`/`err_echo`/`progress` callbacks). `ResolvedExperiment(spec, id, queue_locations, experiment_data)` with `.name`/`.config_count`; `find_queue` (ConfigError listing available queues), `resolve_queue_locations` (one lookup per distinct `JobTarget.location_key`), `ensure_experiment(spec, platform, api, target, ...)` (find by exact name or create via API from the target's image/queue), `validate_jobs` (`models.validate_job` per job), `has_auto_jobs`, `resolve_ownership(api, jobs, spec)` (one ownership-tree read; public jobs must name a known `run_options.ownership`, otherwise ConfigError listing `ID  path`), `resolve_experiment(platform, api, spec, jobs, dry_run=..., ...)` (jobs = the ones being submitted; places auto jobs first, then requires the `experiment:` block unless dry-run, sets the platform context from the first queue location, resolves ownership, reads the experiment detail once; dry-run places only when given an API and warns on ApiError), `run_local` (returns the exit code), `classify_jobs` (new/overwrite/skipped), `submit_jobs(project, platform, resolved, search_name, config_file, jobs, sched_params, replacements=...)` (release old jobs, one modify, run each, track, scheduler for `parallel_trials` pending plus deferred auto jobs), `submit_single(project, platform, resolved, job, ...)` (refuses a deferred auto job with ConfigError; overwrite decision in `decide_single`). `place_jobs` runs auto placement before routing (`resolve_experiment(..., placed=)` reuses it); `split_remote(jobs, spec, remote)` routes placed jobs by `RemoteSpec.categories` (remote jobs need `project_set_name`); `submit_remote(project, platform, url, config, search_name, config_file, jobs, replacements=..., remotes=...)` releases old local runs, sends the substituted config minus `remote:` plus `only` names (always `overwrite`), records the rows with `Project.record_remote_jobs`, and drops replaced mappings. `resolve_experiment` always sets the platform context from the first job's queue location before the (project-scoped) experiment lookup. Result dataclasses: `ResolvedExperiment` (with `placement`/`deferred`/`ownerships`), `JobClassification`, `SubmitResult`. The `submit` command classifies grid jobs before `resolve_experiment`, so skipped jobs consume no placement capacity.

- **tracking.py** — Tracker/lifecycle service, no click. Entries with `remote: <url>` are handled by their service (`is_remote`): `sync_remote_jobs` (one `/v1/jobs/status` per URL; updates status/platform, re-keys started `queued-*` by search+name; unreachable → `on_error`), `stop_tracked_job`/`release_job`/`remove_tracked_jobs` take `remotes=` and call the service (release raises PlatformError when the service cannot stop the job); local refreshes skip remote entries. Also: `plain_progress`, `is_queued_id`, `refresh_job_for_display`, `refresh_active_statuses` (returns changed count; progress injected), `find_tracked_job` (by ID or name), `stop_tracked_job` (best-effort; local `queued-*` entries are only marked Stopped, platform `Pending`/`Approving` jobs are really stopped), `release_job` (strict stop used before an overwrite; raises PlatformError if a still-active job cannot be stopped), `remove_tracked_jobs` (stops non-terminal jobs and polls up to `wait_seconds` until they end, since `job cancel` only archives ended jobs; then best-effort cancel + config removal grouped per job's own experiment + untrack; returns `RemoveResult(removed, still_active)` and jobs still active stay tracked).

- **models.py** — Core data model. Dataclasses `RunOptions` (rejects unknown keys; validates public-queue fields), `RoleConfig`, `ResourceConfig` (`roles`, no `worker`; rejects removed ID fields), `ExperimentSpec` (identity, job defaults, and `DOCUMENT_FIELDS` written to the experiment document on modify), `Job`. `JobTarget` + `job_target(job, spec)` is the single resolver of the effective image/image_region/queue/category/location (job wins, spec fallback), with `.is_auto`, `.categories` (preference tuple), `.category` (first) and `.location_key`. `validate_job(job, spec)` enforces the auto rules (lists only with `queue_name: auto`, model+count required, roles must not override accelerators, public in the list requires run_options); `ResourceConfig.accelerator_choices()` pairs the model/count lists (scalar broadcast); `total_replicas`; constants `AUTO_QUEUE`/`LOCAL_QUEUE`; `normalize_queue_categories`. Status constants `TERMINAL_STATUSES`/`ACTIVE_STATUSES`/`STOPPABLE_STATUSES` (platform `Approving` and `Pending` are active and stoppable; `STOPPABLE_STATUSES == ACTIVE_STATUSES`); queue-category helpers `normalize_queue_category`/`queue_category_value`/`queue_category_alias`; image-region helpers (`normalize_image_region`, `IMAGE_REGION_VALUES`); `DETAIL_FIELDS` (per-node resource fields shared by resource_config and roles) and `JOB_CONFIG_FIELDS` (job fields copied into the advance config). Generic `_from_dict`/`_to_dict` collect unknown keys into `platform_overrides`. `Job.is_local` checks `queue_name == "local"`.

- **config.py** — `ConfigLoader` raises `ConfigError` for every problem. Loads YAML with `$CONFIG_DIR`/`$VAR` substitution and `$$` → `$` escaping at the raw text level before parsing (comment-only lines skipped). `jobs()` (expanded grid or the single job), `is_search`, `expand_grid()` and `build_single_job()` (both via `Job.from_dict`), rejecting removed keys (`experiment_id`, `experiment_name`, `submission`) and unknown job keys; `commands` lists are joined with newlines. Also `get_experiment_spec()`, `get_search_name()`, `get_scheduler_params()`. `{auto:Ns}` in job names produces a deterministic MD5-based hash.

- **jiuding/** — Raw jiuding platform interfaces, no jrun models or business rules. `rest.py`: `JiudingRest` (auth: `token=`/`AIRS_TOKEN` used as-is first, then token exchange with renewal 5 min before `expiresIn`, public `token()`, credential resolution, `compute_signature`, `save_auth`; `_request`/`_post`; one thin method per endpoint taking a body plus `proj_id`/`projset_id`/`cluster_id`/`zone_id` context and returning the raw response: `get_userinfo`, `projsets_select_joined`, `queue_select`, `job_select`, `shared_queue_list`, `shared_queue_job_count`, `shared_queue_config`, `experiment_select`, `experiment_update`, `experiment_create`, `experiment_delete`, `approval_ownership_tree`, `job_snapshots_select`; `paging`/`paginate`). `enums.py`: `JobState` (0–10, `WAITING`), `ScheduleStrategy` + `blocks_on_waiting` (all but Traverse), queue-category/image-region values, `DirectoryType`/`AccessMode`. New endpoints go here first, jrun logic on top in `api.py`/`platform.py`.

- **platform.py** — `PlatformClient` composes `PlatformAPI` (no subprocesses) and speaks camelCase only. Holds the `(proj_id, projset_id)` context; `set_context` clears the experiment cache. `get_job_info`/`get_job_status` (job/select, status via `JobState.NAMES`/capitalization, ApiError → None); `run_config` (validates run_options for the category, reads the installed config, starts it with `POST /job` — exactly one `advanceConfigInfos` + its `approvalInfo`, `confId`/`confName`, `jobOrigin: JOB_ORIGIN_CLI`, falls back to job/select by `configName` when the response has no job ID, and raises rather than faking one); `get_experiment` (cached detail), `find_experiment` (UUID or exact name via `experiment/select`; the platform name filter is fuzzy, so jrun matches exactly), `experiment_configs` (`advanceConfigInfos`), `modify_configs` (full replacement in one `PUT`, cloned from the first existing config, plus `ownerships`), `remove_configs` (best-effort); `_build_job_config` + `_apply_resource_config` (image, resolved location IDs, roles with inherited resource fields, overrides, and for public queues `queuePriorityMode` + `approvalInfo` — `cardCount` = Σ `replicas × acceleratorCount`, single `cardModel`, `ownership` from the tree; non-public resources drop both keys); `job_stop` (POST `job/cancel`) and `job_cancel` (POST `job/archive`) take the same gRPC-gateway envelope airsctl uses (`header.context`/`header.token`/`header.trace` + `jobIds`); `header.trace.id` is the same string as that call's `X-Request-Id`.

- **api.py** — `PlatformAPI(JiudingRest)`: jrun logic on top of the raw REST endpoints (`https://platform-multi.baai.ac.cn`): token exchange (AK/SK + HMAC-SHA256, in `jiuding/rest.py`), dedicated `queue/select`, shared `shared-queue/list`/`job-count`/`config`, experiment creation/query/update, `experiment/delete` (archive semantics), `job/select` (by experiment, by queue, or one `jobId`), starting one config (`start_job`, plus `find_started_job` when the response has no job ID), the approval ownership tree (`ownership_tree`/`ownership_items`/`resolve_ownership`), `job-snapshots/select` (utilization), `projsets/select-joined` (the account's projsets), `whoami()` (normalized userinfo + joined projsets; `active` = `disabledTime` empty/"0"), `resolve_project_context` (project_set_name/project_name → IDs), `find_queue`. Auth resolves in order: `AIRS_AK`/`AIRS_SK` env → `~/.jrun/auth.json` (`jrun login`) → `/etc/accesskey/{user-ak,user-sk}` (base64-encoded, k8s secret mount on jiuding pods) → `/tmp/.airs/.token` (legacy pod token cache). Uses stdlib urllib with env proxies bypassed (`ProxyHandler({})`). Queue and shared queue endpoints are projset-scoped where required; `jrun queues` combines dedicated/public/idle card counts. `list_shared_queues` reads its pools from `shared-queue/job-count` (list hides pools outside `visibleProjsets`; idle returns all pools), `--all` still uses the unscoped list; `list_category_queues(category)` dispatches dedicated/shared listing; `shared_queue_budgets` returns remaining public/idle submit slots per shared queue, keyed by `(category, queue name)` (that queue's limit − its running − its queueing; a queue absent = unlimited — the limit is a per-queue config, never summed across pools). `queue_waiting_count` (job/select by queue, Pending total) and `shared_waiting_counts` (job-count with `allProjsets`, `queueingCount` = Pending only; Scheduling jobs already hold quota and are not waiting) feed FIFO-aware placement and the `jrun queues` WAITING column; `shared_idle_used_cards(queue_ids)` (one paginated job/select per pool, `JobState.HOLDING` rows, idle `totalAcceleratorCount` summed; the idle rows' USED in `jrun queues`, whose TOTAL/FREE stay `-` because the cluster capacity is not reported); `queue_waiting_jobs` (the Pending rows themselves; `dedicated_waiting_jobs` drops preemptible `low` rows for dedicated queues) and `shared_waiting_cards` (their summed `totalAcceleratorCount`, one extra job/select per pool that has a queue) feed the WAIT_CARDS column; `create_experiment(mounts=...)` builds camelCase `storageInfo`. `queue_kinds(proj_id, projset_id)` maps queue ID → `dedicated`/`shared` from the dedicated listing plus the shared-pool listing (public+idle job-count rows merged; shared pools serve both modes, so it never names the mode). Module helpers: `queue_location_info`, `job_queue_category(row, kinds)` (the job row's own `queueCategory` first, else the queue kind + `priority` — public is pinned `high`, idle `low` — else `shared`, `-` when the queue is unknown), `shared_waiting_ahead` (each mode waits behind its own mode only), `idle_pool_resources` (idle row: total/free `None`, used = idle-held cards), `filter_queues` (named-location filter shared by `find_queue` and placement), `with_project_context`, `save_auth`.

- **project.py** — `Project` class. Manages `.jrun/` (`settings.json` is an empty `{}` marker) and the job tracker (`jobs.json`). `Project.init(directory=None)` takes no experiment/platform arguments; `Project` has no experiment or platform-ID attributes (each tracked job/search stores its own `experiment_id`/`experiment_name`). `_find_jrun_dir()` walks up the directory tree. Tracker operations: `record_search`, `record_single_job`, `find_job_by_name`, `remove_job`, `remove_search`, `update_job_status`, `sync_job_info`, `record_pending_jobs`. Each job entry also records `queue_name`/`queue_category` (from submit time, the queued job document, or a refreshed job/select row), so `jrun job status` shows the pool without extra requests. `extract_platform_ids` is a staticmethod; module functions `job_queue(info)` (queue name + category of a tracked job, `-` when unknown) and `build_job_url(job_id, platform, experiment_name)`. Uses `_LockedTracker` context manager with `fcntl` file locking.

- **formatter.py** — `StatusFormatter()` (no project argument; colored output, ANSI hyperlinks, job tables with links built per job via `project.build_job_url`) plus pure display helpers: `pct`, `format_ms`, `format_ms_long`, `snapshot_sort_key`, `colored_status`, `hyperlink`, `print_experiment_job_table` (the `experiment jobs` panel; mirrors the `job status` columns, adds the queue's CATEGORY from the job row or the `kinds` map, LINK when job URLs can be built, else raw IDs). `print_job_table(jobs, show_queue=False)` and `print_summary_table(rows, job_urls, show_queue=False)` always show CATEGORY (from `project.job_queue`) and add the QUEUE column only on request (search rows summarize the categories they span).

- **scheduler.py** — `Scheduler` class (optional `platform_context=(proj_id, projset_id)` persisted in its args file; `Scheduler.from_args_file` still reads the legacy `airsctl_context` key). Run-only background daemon for `parallel_trials`: manages PID files, polls job statuses, and runs already-installed pending configs up to the parallel limit (dropping a replaced job's old mapping once its replacement starts). It never modifies the experiment. `parallel_trials <= 0` means no concurrency limit (used for deferred auto jobs). Before running a public/idle job it reads the remaining submit slots once per poll via `PlatformAPI.shared_queue_budgets` and skips the job while the job's own queue has none left (on read failure it just tries the run). `Scheduler(jrun_dir, search_name)` is enough for PID management (`is_running`/`stop`); status constants come from `models`.

- **errors.py** — Exception hierarchy: `JrunError` (base), `PlatformError` (platform-operation failures at the `PlatformClient` boundary; `from_api_error()` wraps an `ApiError`, forwarding its `request_id`), `ConfigError` (config loading/validation), `ApiError` (raw REST API failures; optional `method`/`request_id`, both surfaced in the message).

- **template.py** — Contains `TEMPLATE_CONTENT`, the annotated YAML config template string.

## Error Handling Convention

All error handling follows a layered exception pattern:

1. **`errors.py` defines the exception hierarchy:**
   - `JrunError` — base exception for all jrun errors
   - `PlatformError(command, returncode, stderr, stdout, request_id=None)` — raised when a platform operation fails (`PlatformError.from_api_error()` wraps `ApiError`)
   - `ConfigError` — raised for config loading/validation errors (config.py converts YAML, variable, and model `ValueError`s into it)
   - `ApiError(url, status_code, message, *, method=None, request_id=None)` — raised when platform REST API calls fail

2. **`PlatformClient` (platform.py) raises exceptions, never logs:**
   - `modify_configs()` and `run_config()` raise `PlatformError` on platform failures; `run_config()` also raises when neither the start response nor job/select yields a job ID
   - Query methods like `get_job_status()` / `get_job_info()` return `None` on failure (`check=False` semantics)
   - `get_experiment(..., check=True)` raises when the document cannot be read
   - `remove_configs` swallows write failures (best-effort cleanup)
   - `job_stop` / `job_cancel` wrap `ApiError` in `PlatformError` (stop = `job/cancel`, cancel = `job/archive`)

3. **Service layer (`tracking.py`, `submission.py`):**
   - `release_job` is strict: it raises `PlatformError` when a still-active job cannot be stopped (an overwrite must not start a duplicate run). `submit_jobs` reports that per job via `err_echo` and skips it; `submit_single` lets it propagate (the submit aborts).
   - `stop_tracked_job` and `remove_tracked_jobs` are best-effort: explicit `except PlatformError: pass`.
   - Per-job run errors in batch submit are caught in `submission.submit_jobs`, printed via injected `err_echo`, and the next job continues.

4. **Command layer (commands/) catches and formats:**
   - Critical operations: `except (ConfigError, PlatformError, ApiError) as e: fail(e)` → `Error: <message>` on stderr + exit 1, never a traceback
   - Local jobs (`queue_name: local`): `jrun submit` exits with the command's exit code

5. **Scheduler (scheduler.py) catches and logs:**
   - `try/except PlatformError as e` → `self._log(f"Submit error: {e}")` + retry logic

**Rules for new code:**
- Never use `log_fn` callbacks for error reporting
- Never silently swallow errors with bare `return None` — either raise or explicitly `except PlatformError: pass` with clear intent
- `PlatformError.__str__()` produces a human-readable message like: `platform job run failed (rc=400): quota exceeded`
- The command layer (`commands/`) is the only place that formats errors for the user (use `jrun.commands.fail`); service modules raise or take injected `echo`/`confirm` callbacks
- **One request id per HTTP call, and no escaping transport error:** `JiudingRest._request` (and `RemoteClient._post`) generates `X-Request-Id`, attaches it to the `ApiError` (and to the job-action `header.trace.id` when there is one), and converts every transport failure — connect timeout, read timeout, connection reset, unreadable error body, invalid JSON — into an `ApiError` naming the method and path. A raw `TimeoutError`/`OSError` reaching the command layer is a bug. Best-effort reads that intentionally swallow `ApiError` (`platform.get_job_status`/`get_job_info`, placement probes) have no user-facing line to attach the id to; that is expected, do not "fix" it.

## Job Submission Flow

0. Classify grid jobs (new/overwrite/skip) so only the jobs being submitted
   go on. Place `queue_name: auto` jobs (`placement.place_auto_jobs`): read
   free cards and each shared queue's own public/idle submit slots, rewrite
   each into a concrete job.
   Jobs with no public/idle slot are "deferred" (grid: scheduler; single job:
   error).
1. Resolve the experiment named by the config's `experiment:` block (exact
   name; created via the REST API if missing) and read its detail once. The
   first existing `advanceConfigInfos` entry is retained as a structural
   template. Public-queue jobs also resolve their `run_options.ownership`
   against the account's approval tree (one read; a missing or unknown item
   is a `ConfigError` listing the selectable IDs).
2. Expand the YAML and classify names as new, explicitly overwritten, or
   skipped. Only the first two categories form the current submission set.
3. For each overwritten name, `tracking.release_job` stops the old job if it is
   still active on the platform (local `queued-*` entries are only marked
   `Stopped`; platform `Pending`/`Approving` jobs are stopped like running
   ones; terminal jobs are untouched). Grid search: a job whose
   old run cannot be stopped is skipped with an error, the rest proceed.
   Single job: the stop failure aborts the submit.
4. Clone the template once per selected job and replace the entire
   `advanceConfigInfos` list with that set in one `PUT /experiment/{id}` call
   (the body is `{"experimentId", "createExperimentRequest"}`).
5. Start each selected job with one "create JOB" call (`POST /experiment`
   with the experiment, exactly one `advanceConfigInfos` entry, and its
   `approvalInfo`/`queuePriorityMode` for public queues). A failure —
   including a response from which no job ID can be obtained — is reported
   and does not prevent other selected jobs from being attempted.
6. Write successful IDs to `.jrun/jobs.json`. For an overwrite, remove the old
   local mapping only after its replacement starts; modify/run failure leaves
   the old mapping intact.
7. With `parallel_trials` or deferred auto jobs, all selected configs are
   installed in step 4; the scheduler later performs only step 5 for pending
   configs (gated by `parallel_trials` and the queue's public/idle submit
   slots) and drops
   a replaced job's old mapping once its replacement starts.

The experiment config is therefore the current YAML working set, not a job
history. Configs dropped from the list do not stop jobs that already started;
only overwritten names stop their previous run. `.jrun/jobs.json` is the
durable local source of job IDs and status. Do not share an experiment between
independent submitters unless full-list replacement is intended.

**Important:** every platform document is camelCase and the REST API takes **enum names** (`imageRegion: "PUBLIC"`/`"PRIVATE"`, `queueCategory: "QUEUE_CATEGORY_PUBLIC"`/`"QUEUE_CATEGORY_IDLE"`/`"QUEUE_CATEGORY_DEDICATED"`). The experiment detail read from `experiment/select` is the same object the PUT sends back; jrun only edits the keys it owns (`advanceConfigInfos`, `storageInfo`, the spec's document fields) and leaves the platform's echo fields alone. A config's `confId` is dropped when cloning so the platform assigns a fresh one. `platform_overrides` therefore uses camelCase platform field names.

## Config Format

Two mutually exclusive top-level workload keys (if both are present, `search:` wins):

- **`search:`** — Grid search with `job_template` (name, command/commands, envs, image, resource_config, run_options, ...), `params` (list of name/values), `sampling: grid`, `max_trials`, optional `parallel_trials` (initial batch plus run-only scheduler) and `poll_interval` (default 30s).
- **`job:`** — Single job with `name`, `command`/`commands`, `envs`, `image`, `resource_config`, ...

A top-level **`experiment:`** block with at least `name` is required for a real submit (`--dry-run` only warns; local jobs never reach it). On submit, jrun looks the experiment up by exact name through `experiment/select` and creates it via the REST API (`PlatformAPI.create_experiment`) if missing, using the first job's image and resolved resource path for the placeholder config. The block also accepts job defaults (`image`, `image_region`, `queue_name`, `queue_category`, `project_set_name`, `project_name`, `region_name`, `zone_name`) and experiment-level settings (`description`, `train_frame`, `restart_policy`, `mounts`, `native_cluster`, `profiler_info`, `model_storage_info`, `platform_overrides`). `mounts` (`{home, project, projset}` → `rw`/`ro`/`false`, omitted = `rw`; directory types 5/4/2) becomes camelCase `storageInfo` on create and rewrites `storageInfo` on every update (keeping existing `userId`/`medium`); unset leaves the document alone. Job-level values win over experiment defaults (`models.job_target`). Resource IDs are resolved per distinct effective named path via `queue/select` or the shared queue API (`submission.resolve_queue_locations`), so different jobs in one config may use different queues.

Removed and rejected with a `ConfigError`: `experiment.storage_info` (use `mounts`), `search.experiment_id`/`experiment_name`, `job.experiment_id`/`experiment_name` (and the same in `job_template`), `submission:` (use `run_options:`), `resource_config.worker` (use `roles`), and the old resource ID/display-name fields. There is no project-level experiment binding; `.jrun/settings.json` is only a marker.

Unknown keys in `job:` / `search.job_template:` are rejected as typos; raw platform fields go under `platform_overrides:`. Unknown keys inside `resource_config`, roles, and `experiment` still pass through as platform overrides.

When submitting, if the target experiment already has ≥100 configs, jrun will warn and ask for confirmation before proceeding. `resource_config.queue_category` selects dedicated (default), public, or idle shared queues. `run_options` (`duration_hours`, `usage_desc`, `queue_priority_mode` normal|high, `enable_checkpoint`, `ownership`; unknown keys rejected) is required for public queues — all four of `duration_hours`, `usage_desc` (>= 50 non-whitespace characters), `queue_priority_mode` and `ownership` — and is written into the job's `approvalInfo` (`duration_hours` over 72 also needs `queue_priority_mode: high`). `ownership` is an approval item ID from `jrun ownership`; `submission.resolve_ownership` turns it into the `{itemId, department, special, module, item, path}` object the platform expects (the tree's own `path` is an ID path, not this name path).

Auto placement (`resource_config.queue_name: auto`, also allowed as `experiment.queue_name`): `accelerator_model`/`accelerator_count` may be lists paired by position (a scalar repeats), `queue_category` may be a preference-ordered list; lists without `auto` are rejected. Location names filter candidates. Each job needs `count × total role replicas` cards. Order: (1) **start** on the first candidate (category pref, pair pref, most free cards) with enough free cards and, for public/idle, a remaining submit slot on that queue; (2) **queue** on dedicated if listed, else on a public/idle queue with a slot left; (3) **wait** (deferred) for a slot via the scheduler. Queues whose total is below the job's cards are never used (public/dedicated only; idle may use any card of the physical cluster, so the public quota total does not bound it and idle starts consume no public free cards). A FIFO candidate is "blocked" (never used for start) when the jobs already waiting ask for more cards than the pool has free — the queue cannot drain, so nothing behind them starts; when the waiting cards do fit, they are simply subtracted from the free cards. Idle candidates ignore free cards entirely (the platform's `quota`/`used` describe the public quota only) and go by the waiting idle cards alone: any idle card queued ahead means blocked, none means it starts. Queue/wait rank by fewest waiting cards, then fewest jobs: dedicated queues are FIFO unless `scheduleStrategy` is Traverse (Smart counts as FIFO) and ignore preemptible `priority: low` jobs (not in USED/FREE, not waiting; `api.PREEMPTIBLE_PRIORITY`), shared pools always (public blocked by waiting public jobs, idle by waiting idle jobs only, across all projsets); an unreadable count means unblocked. Model match is exact, case-insensitive. Placed jobs get `JRUN_QUEUE_NAME`/`JRUN_ACCELERATOR_MODEL`/`JRUN_ACCELERATOR_COUNT` envs. A deferred job's queue is fixed at submit time.

Shared queues accept exactly one priority (`models.CATEGORY_PRIORITY`: public `high`, idle `low`; platform `QueueCategoryPriorityMismatch` otherwise; dedicated is free). `_apply_resource_config` writes the required priority for public/idle jobs without one (the cloned template's priority would otherwise leak in), and `validate_job` rejects a conflicting explicit priority for any of the job's categories.

Remote job environment (verified 2026-11-24, see `docs/platform-api.md` §18): `envs:` are delivered as environment variables via `hyper_parameter`; the platform sets `AIRS_WORKLOAD_TYPE=experiment`, `AIRS_EXPERIMENT_ID`, `HOSTNAME=job-<job id>-master-0`, `MASTER_ADDR`/`MASTER_PORT`/`RANK`/`WORLD_SIZE`, the torchrun `PET_*` set (`PET_NPROC_PER_NODE=auto`), and `NVIDIA_VISIBLE_DEVICES`. There is no platform job-ID/queue/accelerator variable. Keep README, skill, and template in sync when this list changes.

Special cases:
- `resource_config.queue_name: local` → runs command locally via `subprocess.run(shell=True)` instead of submitting; `jrun submit` exits with its exit code
- `resource_config.roles` → node roles (`[{name: Master, replicas: 1}, {name: Worker, replicas: 3}]`); each role inherits the resource_config resource fields (`DETAIL_FIELDS`) and `resource_region`, its own values override, and it accepts `extra_label_info`/`platform_overrides`. Without roles the job is single-node (one Master); `resource_config.resource_region` applies to the master role.

Variable substitution (all resolved in `ConfigLoader` at the raw text level before YAML parsing, skipping comment-only lines): `$CONFIG_DIR` (jrun built-in), `$VAR` (local env, errors if undefined), `$$VAR` → `$VAR` (remote env passthrough), `{param}` (grid params), `{auto:Ns}` (MD5 hash). `commands:` list items are joined with newlines.
