"""Submission service: experiment resolution and job submission orchestration.

Pure orchestration over ConfigLoader/Project/PlatformClient/PlatformAPI — no
click dependency. Interactive decisions (confirm/choose) and user-facing
messages are injected as callbacks by the command layer, so this module can be
unit-tested directly.
"""

import subprocess
from dataclasses import dataclass, field

from jrun.api import PlatformAPI, queue_location_info
from jrun.errors import ApiError, ConfigError, PlatformError
from jrun.models import (DEFAULT_IMAGE_REGION, PUBLIC, SHARED_CATEGORIES,
                         ExperimentSpec, Job, JobTarget, RemoteSpec,
                         TERMINAL_STATUSES, job_target, queue_category_alias,
                         validate_job)
from jrun.placement import Placement, is_auto_job, place_auto_jobs
from jrun.platform import PlatformClient
from jrun.project import Project
from jrun.scheduler import Scheduler
from jrun.remote import RemoteRegistry
from jrun.tracking import is_queued_id, is_remote, plain_progress, release_job

CONFIG_COUNT_WARNING = 100


@dataclass
class ResolvedExperiment:
    spec: ExperimentSpec | None
    id: str | None = None
    queue_locations: dict = field(default_factory=dict)  # JobTarget.location_key -> location
    # The experiment detail read once per submit: used for the config-count
    # warning and as the template for the single full-replacement modify.
    experiment_data: dict | None = None
    # Auto-placement result (queue_name: auto jobs); None when there were none.
    placement: Placement | None = None
    # job name -> approvalInfo.ownership for public-queue jobs.
    ownerships: dict = field(default_factory=dict)

    @property
    def deferred(self) -> set[str]:
        """Jobs that must wait for a public/idle submit slot."""
        return self.placement.deferred if self.placement else set()

    @property
    def name(self) -> str | None:
        return self.spec.name if self.spec else None

    @property
    def config_count(self) -> int | None:
        if self.experiment_data is None:
            return None
        return len(PlatformClient.experiment_configs(self.experiment_data))


@dataclass
class JobClassification:
    new: list = field(default_factory=list)
    overwrite: list = field(default_factory=list)  # (job, old_id, old_status)
    skipped: list = field(default_factory=list)    # (job, old_id, old_status)


@dataclass
class SubmitResult:
    job_entries: list = field(default_factory=list)
    pending: int = 0
    scheduler_pid: int | None = None


# --- queues & experiments ---------------------------------------------------

def find_queue(api: PlatformAPI, target: JobTarget) -> dict:
    """Resolve a job target's named queue to its platform row.

    Raises ConfigError when the queue is ambiguous or not found (listing the
    queues that are available in that category).
    """
    try:
        queue = api.find_queue(
            target.queue_name, queue_category=target.category,
            project_set_name=target.project_set_name,
            project_name=target.project_name,
            region_name=target.region_name, zone_name=target.zone_name,
        )
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    if queue:
        return queue
    if target.category in SHARED_CATEGORIES:
        candidates = api.list_shared_queues(queue_category=target.category)
    else:
        candidates = api.list_queues()
    available = ", ".join(sorted({q.get("name", "") for q in candidates})) or "(none)"
    raise ConfigError(
        f"{queue_category_alias(target.category)} queue '{target.queue_name}' "
        f"not found. Available: {available}"
    )


def resolve_queue_locations(api: PlatformAPI, jobs: list[Job],
                            spec: ExperimentSpec | None,
                            known_queues: dict | None = None) -> dict:
    """Resolve each distinct effective queue once; keyed by location_key.

    ``known_queues`` (location_key -> queue row, from auto placement) skips
    the lookup for queues that were already read.
    """
    known_queues = known_queues or {}
    locations: dict[str, dict] = {}
    for job in jobs:
        target = job_target(job, spec)
        if not target.queue_name or target.location_key in locations:
            continue
        queue = known_queues.get(target.location_key) or find_queue(api, target)
        location = queue_location_info(queue)
        location["queue_category"] = target.category
        for key in ("project_set_name", "project_name", "region_name", "zone_name"):
            location[key] = location.get(key) or getattr(target, key) or ""
        locations[target.location_key] = location
    return locations


def ensure_experiment(spec: ExperimentSpec, platform: PlatformClient,
                      api: PlatformAPI, target: JobTarget, *,
                      assume_yes: bool = False, confirm, echo=print) -> str:
    """Look up the experiment named by spec; create it via the API if missing.

    ``target`` (usually the first job's) supplies the image and queue for the
    creation placeholder config. Returns experiment_id.
    """
    existing = platform.find_experiment(spec.name)
    if existing:
        echo(f"Experiment '{spec.name}' exists (id={existing['experimentId']})")
        return existing["experimentId"]

    if not target.image or not target.queue_name:
        raise ConfigError(
            f"cannot create experiment '{spec.name}': no image/queue configured. "
            "Set image: and resource_config.queue_name: (plus optional "
            "project_set_name/project_name/region_name/zone_name) at job or "
            "experiment level."
        )
    queue = find_queue(api, target)
    if not assume_yes and not confirm(
        f"Experiment '{spec.name}' not found. Create it "
        f"(queue={target.queue_name}, image={target.image})?",
        default=True,
    ):
        raise ConfigError("Aborted: experiment creation declined.")
    location = queue_location_info(queue)
    exp_id = api.create_experiment(
        name=spec.name,
        queue=queue,
        image=target.image,
        proj_id=location["proj_id"],
        projset_id=location["projset_id"],
        description=spec.description or "",
        image_region=target.image_region or DEFAULT_IMAGE_REGION,
        queue_category=target.category,
        train_frame=spec.train_frame or "PyTorch",
        restart_policy=spec.restart_policy or "Never",
        mounts=spec.mounts,
        platform_overrides=spec.platform_overrides,
    )
    echo(f"Created experiment '{spec.name}' (id={exp_id})")
    return exp_id


def validate_jobs(jobs: list[Job], spec: ExperimentSpec | None):
    """Check each job's effective queue settings and run_options (no API)."""
    for job in jobs:
        try:
            validate_job(job, spec)
        except ValueError as exc:
            raise ConfigError(f"job '{job.name}': {exc}") from exc


def has_auto_jobs(jobs: list[Job], spec: ExperimentSpec | None) -> bool:
    return any(is_auto_job(j, spec) for j in jobs)


def place_jobs(api: PlatformAPI | None, jobs: list[Job], spec: ExperimentSpec | None,
               *, dry_run: bool, echo=print) -> tuple[Placement | None, dict]:
    """Place ``queue_name: auto`` jobs (rewritten in place into concrete jobs).

    Returns ``(placement or None, known queue rows by location_key)``. In
    dry-run mode an API failure only warns and leaves the jobs unplaced.
    """
    validate_jobs(jobs, spec)
    if api is None or not has_auto_jobs(jobs, spec):
        return None, {}
    try:
        placement, known_queues = place_auto_jobs(api, jobs, spec)
    except ApiError as e:
        if not dry_run:
            raise
        echo(f"Warning: cannot read queue capacity for auto placement: {e}")
        return None, {}
    return (placement if placement.assignments else None), known_queues


def split_remote(jobs: list[Job], spec: ExperimentSpec | None,
                 remote: RemoteSpec | None) -> tuple[list[Job], list[Job]]:
    """Split (placed) jobs into ``(local, remote)`` by the ``remote:`` block."""
    if remote is None:
        return list(jobs), []
    local, routed = [], []
    for job in jobs:
        (routed if remote.routes(job, spec) else local).append(job)
    for job in routed:
        if not job_target(job, spec).project_set_name:
            raise ConfigError(
                f"job '{job.name}' goes through the remote service and needs "
                "project_set_name (job resource_config or experiment block)"
            )
    return local, routed


def resolve_ownership(api: PlatformAPI, jobs: list[Job],
                      spec: ExperimentSpec | None) -> dict:
    """Resolve ``run_options.ownership`` to ``approvalInfo.ownership`` per job.

    Only jobs whose effective queue category is public need an approval item.
    The account's ownership tree is read once per submit; a missing or
    unknown ID raises ConfigError listing the selectable items.
    """
    needed = [job for job in jobs
              if PUBLIC in job_target(job, spec).categories]
    if not needed:
        return {}
    try:
        items = api.ownership_items()
    except ApiError as e:
        raise ConfigError(
            f"cannot read approval items (approval/project-ownership/tree): {e}") from e
    by_id = {item["item_id"]: item for item in items}
    listed = "\n".join(f"  {item['item_id']}  {item['path']}" for item in items) \
        or "  (none)"
    missing = [job for job in needed if not job.run_options.ownership]
    if missing:
        names = ", ".join(f"'{job.name}'" for job in missing)
        raise ConfigError(
            f"public-queue job {names} needs run_options.ownership (审批事项). "
            f"Available items:\n{listed}")
    ownerships = {}
    for job in needed:
        item_id = str(job.run_options.ownership).strip()
        item = by_id.get(item_id)
        if item is None:
            raise ConfigError(
                f"job '{job.name}': unknown run_options.ownership '{item_id}'. "
                f"Available items:\n{listed}")
        ownerships[job.name] = {
            "itemId": item["item_id"],
            "department": item["department"],
            "special": item["special"],
            "module": item["module"],
            "item": item["item"],
            "path": item["path"],
        }
    return ownerships


def resolve_experiment(platform: PlatformClient, api: PlatformAPI | None,
                       spec: ExperimentSpec | None, jobs: list[Job], *,
                       dry_run: bool, assume_yes: bool = False,
                       confirm, echo=print, placed=None) -> ResolvedExperiment:
    """Find or create the experiment from the config's ``experiment:`` block.

    ``jobs`` are the jobs about to be submitted. ``queue_name: auto`` jobs are
    placed first (rewritten into concrete jobs) unless ``placed`` (the
    ``place_jobs`` result) is given, so the experiment can be created from a
    real queue. Then queue locations are resolved for every distinct
    effective job queue, the approval items of public-queue jobs are resolved,
    and the experiment detail is read once.

    The first job's resolved project becomes the platform context, since
    experiment lookups are project-scoped.

    In dry-run mode nothing is created or read; auto jobs are still placed
    when an API client is given (read-only queries), and an API failure only
    warns.
    """
    if placed is None:
        placed = place_jobs(api, jobs, spec, dry_run=dry_run, echo=echo)
    else:
        validate_jobs(jobs, spec)
    placement, known_queues = placed
    if dry_run:
        return ResolvedExperiment(spec, placement=placement)
    if spec is None:
        raise ConfigError(
            "config has no 'experiment:' section; add one with at least 'name:'."
        )
    if api is None:
        raise ConfigError("submitting requires platform API credentials (run 'jrun login').")

    queue_locations = resolve_queue_locations(api, jobs, spec, known_queues)
    first = queue_locations.get(job_target(jobs[0], spec).location_key) or {}
    platform.set_context(first.get("proj_id"), first.get("projset_id"))
    ownerships = resolve_ownership(api, jobs, spec)
    exp_id = ensure_experiment(spec, platform, api, job_target(jobs[0], spec),
                               assume_yes=assume_yes, confirm=confirm, echo=echo)
    experiment_data = platform.get_experiment(exp_id, check=True)
    return ResolvedExperiment(spec, exp_id, queue_locations, experiment_data,
                              placement=placement, ownerships=ownerships)


# --- local runs ---------------------------------------------------------------

def run_local(job: Job, *, echo=print, err_echo=None) -> int:
    """Run a job's command locally (queue_name: local). Returns the exit code."""
    err_echo = err_echo or echo
    echo(f"[local] {job.name}")
    echo(f"  $ {job.command}")
    result = subprocess.run(job.command, shell=True)
    if result.returncode != 0:
        err_echo(f"  Exit code: {result.returncode}")
    return result.returncode


# --- submission -----------------------------------------------------------------

def classify_jobs(jobs: list[Job], find_existing, overwrite: bool,
                  status_filter, *, choose) -> JobClassification:
    """Split grid jobs into new/overwrite/skipped against the tracker.

    find_existing: name -> (old_id, old_info) | None  (Project.find_job_by_name)
    choose: (job, old_id, old_status) -> bool — interactive decision callback,
    only called when overwrite is False.
    """
    result = JobClassification()
    for j in jobs:
        existing = find_existing(j.name)
        if not existing:
            result.new.append(j)
            continue
        old_id, old_info = existing
        old_status = old_info.get("status", "?")
        if overwrite:
            if status_filter and old_status not in status_filter:
                result.skipped.append((j, old_id, old_status))
            else:
                result.overwrite.append((j, old_id, old_status))
        elif choose(j, old_id, old_status):
            result.overwrite.append((j, old_id, old_status))
        else:
            result.skipped.append((j, old_id, old_status))
    return result


def _run_one(platform: PlatformClient, job: Job, exp_id: str) -> str:
    """Start one config that was already installed by modify_configs."""
    return platform.run_config(
        exp_id, job.name, run_options=job.run_options,
        queue_category=job.resource_config.queue_category,
    )


def _run_all(platform: PlatformClient, jobs, exp_id: str, err_echo) -> dict[str, str]:
    """Run each job; per-job failures are reported and skipped. name -> job_id."""
    started = {}
    for job in jobs:
        try:
            started[job.name] = _run_one(platform, job, exp_id)
        except PlatformError as e:
            err_echo(f"\n  {job.name}: Error: {e}")
    return started


def _install(platform: PlatformClient, resolved: ResolvedExperiment, jobs: list[Job]):
    """Install exactly ``jobs`` as the experiment's config set (one modify).

    The effective queue category and project names are persisted on each job
    first, so the background scheduler passes the same public/idle mode to
    ``job run`` and checks submit slots in the right project set.
    """
    for job in jobs:
        target = job_target(job, resolved.spec)
        rc = job.resource_config
        rc.queue_category = target.queue_category
        rc.project_set_name = target.project_set_name
        rc.project_name = target.project_name
    platform.modify_configs(jobs, resolved.id, spec=resolved.spec,
                            queue_locations=resolved.queue_locations,
                            experiment_data=resolved.experiment_data,
                            ownerships=resolved.ownerships)


def _drop_replaced(project: Project, replacements: dict[str, str],
                   started: dict[str, str]):
    """Drop old local IDs only for replacements that actually started."""
    for name, new_id in started.items():
        old_id = replacements.get(name)
        if old_id and old_id != new_id:
            project.remove_job(old_id)


def _tracked_entry(job: Job, job_id: str, spec: ExperimentSpec | None) -> dict:
    """Tracker row for a started job, with the queue it really runs on.

    The queue may come from the ``experiment:`` block, from an explicit
    ``resource_config`` or from auto placement, so resolve it the same way
    the platform document is built.
    """
    target = job_target(job, spec)
    return {
        "job_id": job_id,
        "name": job.name,
        "params": job.params,
        "queue_name": target.queue_name,
        "queue_category": (queue_category_alias(target.category)
                           if target.category else None),
    }


def submit_jobs(project: Project, platform: PlatformClient,
                resolved: ResolvedExperiment, search_name: str, config_file: str,
                jobs: list[Job], sched_params: dict, *,
                replacements: dict[str, str] | None = None,
                echo=print, err_echo=None, progress=plain_progress) -> SubmitResult:
    """Stop replaced jobs, install the configs once, then run each job.

    ``replacements`` maps a job name to the old tracked ID it overwrites. The
    old job is stopped first; if that fails, the job is skipped (reported via
    ``err_echo``) so two runs never compete. A modify failure is fatal before
    any run or tracker write; individual run failures are reported while the
    remaining jobs continue.
    """
    err_echo = err_echo or echo
    replacements = replacements or {}

    tracked = project.load_tracker().get("jobs", {})
    selected = []
    for job in jobs:
        old_id = replacements.get(job.name)
        if old_id:
            try:
                release_job(project, platform, old_id, tracked.get(old_id, {}))
            except PlatformError as e:
                err_echo(f"  {job.name}: could not stop old job {old_id[:8]}, "
                         f"skipped: {e}")
                continue
        selected.append(job)
    if not selected:
        return SubmitResult()

    _install(platform, resolved, selected)

    # Jobs placed with no public/idle submit slot left go straight to the
    # scheduler, which starts them once a slot frees up.
    deferred = resolved.deferred
    ready = [j for j in selected if j.name not in deferred]
    waiting = [j for j in selected if j.name in deferred]
    parallel = sched_params.get("parallel_trials")
    if parallel and parallel < len(ready):
        immediate, pending = ready[:parallel], ready[parallel:]
        echo(f"Submitting first {len(immediate)} jobs (parallel_trials={parallel})...")
    else:
        immediate, pending = ready, []
    if waiting:
        echo(f"{len(waiting)} jobs wait for a public/idle submit slot (scheduler).")
    pending += waiting

    with progress(immediate, label="Submitting",
                  item_show_func=lambda j: j.name if j else "") as bar:
        started = _run_all(platform, bar, resolved.id, err_echo)
    entries = [_tracked_entry(j, started[j.name], resolved.spec)
               for j in immediate if j.name in started]
    project.record_search(search_name, config_file, entries,
                          experiment_id=resolved.id, experiment_name=resolved.name)
    _drop_replaced(project, replacements, started)

    if not pending:
        echo(f"\nSubmitted {len(entries)} jobs under search '{search_name}'")
        return SubmitResult(entries)

    pending_dicts = [j.to_dict() for j in pending]
    project.record_pending_jobs(
        search_name, config_file, pending_dicts,
        experiment_id=resolved.id, experiment_name=resolved.name,
        replacement_ids={j.name: replacements[j.name]
                         for j in pending if j.name in replacements},
    )
    poll = sched_params.get("poll_interval", 30)
    scheduler = Scheduler(project.jrun_dir, search_name, resolved.name,
                          resolved.id, parallel or 0, poll,
                          platform_context=platform.context)
    pid = scheduler.start(pending_dicts)
    echo(f"Submitted {len(entries)} jobs, {len(pending)} queued")
    echo(f"Scheduler daemon started (pid={pid}, poll={poll}s)")
    echo(f"  Log: {project.jrun_dir / 'scheduler' / f'{search_name}.log'}")
    return SubmitResult(entries, pending=len(pending), scheduler_pid=pid)


def decide_single(project: Project, platform: PlatformClient, job: Job, *,
                  overwrite: bool, status_filter, confirm, choose,
                  echo=print) -> tuple[bool, tuple[str, dict] | None]:
    """Overwrite/skip decision for a single job whose name may be tracked.

    Returns ``(proceed, existing)`` where ``existing`` is the tracked
    ``(old_id, info)`` to replace (None for a new name). Nothing is stopped
    here. Remote jobs are refreshed by ``tracking.sync_remote_jobs``
    beforehand, not through the local platform.
    """
    existing = project.find_job_by_name(job.name)
    if not existing:
        return True, None
    old_id, old_info = existing
    if (not is_queued_id(old_id) and not is_remote(old_info)
            and old_info.get("status") not in TERMINAL_STATUSES):
        new_status = platform.get_job_status(old_id)
        if new_status:
            old_info["status"] = new_status
            project.update_job_status(old_id, new_status)
    old_status = old_info.get("status", "?")
    if overwrite:
        if status_filter and old_status not in status_filter:
            echo(f"Skipped {job.name} (status={old_status} not in {list(status_filter)}).")
            return False, existing
        echo(f"Will overwrite: {job.name} (id={old_id[:8]}, status={old_status})")
        if not confirm("Proceed?", default=True):
            echo("Aborted.")
            return False, existing
    else:
        echo(f"Job '{job.name}' already exists (id={old_id[:8]}, status={old_status})")
        if not choose(job, old_id, old_status):
            echo("Skipped.")
            return False, existing
    return True, existing


def submit_remote(project: Project, platform: PlatformClient, remote_url: str,
                  config: dict, search_name: str | None, config_file: str,
                  jobs: list[Job], *, replacements: dict[str, str] | None = None,
                  remotes: RemoteRegistry | None = None,
                  echo=print, err_echo=None) -> SubmitResult:
    """Submit jobs through a remote jrun service and track them locally.

    ``config`` is the loaded (variable-substituted) YAML; the service
    expands it again and submits only the named ``jobs`` (always as an
    overwrite of its own same-name jobs, since this side already decided).
    An old *local* run being replaced is stopped here first (strict, like
    ``submit_jobs``: a job whose old run cannot be stopped is skipped); an
    old *remote* run is replaced by the service. Old mappings are dropped
    only for jobs the service actually accepted.
    """
    err_echo = err_echo or echo
    replacements = replacements or {}
    tracked = project.load_tracker().get("jobs", {})
    selected = []
    for job in jobs:
        old_id = replacements.get(job.name)
        old_info = tracked.get(old_id, {}) if old_id else {}
        if old_id and not is_remote(old_info):
            try:
                release_job(project, platform, old_id, old_info)
            except PlatformError as e:
                err_echo(f"  {job.name}: could not stop old job {old_id[:8]}, "
                         f"skipped: {e}")
                continue
        selected.append(job)
    if not selected:
        return SubmitResult()

    remotes = remotes or RemoteRegistry()
    echo(f"Submitting {len(selected)} job(s) through remote service {remote_url} ...")
    result = remotes.get(remote_url).submit(
        {k: v for k, v in config.items() if k != "remote"},
        only=[j.name for j in selected], overwrite=True)
    for message in result.get("errors") or []:
        err_echo(f"  remote: {message}")
    wanted = {j.name for j in selected}
    rows = [r for r in result.get("jobs") or []
            if r.get("job_id") and r.get("name") in wanted]
    project.record_remote_jobs(search_name, config_file, rows, remote_url)
    started = {r["name"]: r["job_id"] for r in rows}
    _drop_replaced(project, replacements, started)
    queued = sum(1 for r in rows if is_queued_id(r["job_id"]))
    experiment = (result.get("experiment") or {}).get("name") or "?"
    echo(f"Remote: {len(rows) - queued} submitted, {queued} queued "
         f"(service experiment '{experiment}')")
    entries = [{"job_id": r["job_id"], "name": r["name"], "params": r.get("params") or {}}
               for r in rows]
    return SubmitResult(entries, pending=queued)


def submit_single(project: Project, platform: PlatformClient,
                  resolved: ResolvedExperiment, job: Job, *,
                  overwrite: bool, status_filter, confirm, choose,
                  echo=print) -> str | None:
    """Submit a single job, handling existing-name overwrite/skip.

    Returns the new job ID, or None when skipped/aborted. Raises
    PlatformError when the old job cannot be stopped or the submit fails, and
    ConfigError when an auto job found no public/idle submit slot.
    choose: (job, old_id, old_status) -> bool — interactive overwrite decision.
    """
    if job.name in resolved.deferred:
        queue = ""
        for assignment in (resolved.placement.assignments if resolved.placement else []):
            if assignment.job.name == job.name:
                queue = f" on '{assignment.candidate.queue_name}'"
        raise ConfigError(
            f"job '{job.name}': no public/idle submit slot left{queue} "
            "(see RUN/LIMIT in 'jrun queues'); pick another accelerator_model "
            "or add dedicated to queue_category."
        )
    proceed, existing = decide_single(project, platform, job, overwrite=overwrite,
                                      status_filter=status_filter, confirm=confirm,
                                      choose=choose, echo=echo)
    if not proceed:
        return None
    if existing:
        release_job(project, platform, existing[0], existing[1])

    echo(f"Submitting {job.name}...")
    # The previous local mapping stays until both modify and run succeed.
    _install(platform, resolved, [job])
    job_id = _run_one(platform, job, resolved.id)
    target = job_target(job, resolved.spec)
    project.record_single_job(job_id, job.name, experiment_id=resolved.id,
                              experiment_name=resolved.name,
                              queue_name=target.queue_name,
                              queue_category=target.category)
    if existing and existing[0] != job_id:
        project.remove_job(existing[0])
    echo(f"Submitted → {job_id[:8]}")
    return job_id
