"""The job status command (mounted on the `job` group in jobs.py)."""

from collections import Counter

import click

from jrun.commands import echo_json, open_project, refresh_statuses
from jrun.formatter import StatusFormatter
from jrun.platform import PlatformClient
from jrun.project import Project, build_job_url, job_queue
from jrun.remote import RemoteRegistry
from jrun.scheduler import Scheduler
from jrun.tracking import (find_tracked_job, is_queued_id, refresh_job_for_display,
                           sync_remote_jobs)

# Display order of the categories a search can span (auto placement may put
# different trials in different pools).
_CATEGORY_ORDER = ("dedicated", "public", "idle", "shared")


@click.command("status")
@click.argument("name_or_id", required=False)
@click.option("--status", "-s", multiple=True, help="Filter by status")
@click.option("-n", "max_jobs", default=10, help="Max jobs to show (0 for all)")
@click.option("--queue", "show_queue", is_flag=True,
              help="Also show the queue name column (default: category only)")
@click.option("--json", "as_json", is_flag=True,
              help="Print the refreshed jobs as JSON (all matches; -n is ignored)")
def status_cmd(name_or_id, status, max_jobs, show_queue, as_json):
    """Show job status."""
    project = open_project()
    platform = PlatformClient()
    formatter = StatusFormatter()
    tracker = project.load_tracker()
    status_filter = set(status) if status else None

    remotes = RemoteRegistry()
    if as_json:
        _print_json(project, platform, remotes, tracker, name_or_id, status_filter)
        return
    # Jobs submitted through a remote service are refreshed in one call per
    # service; the per-job display refresh below only covers local jobs.
    sync_remote_jobs(project, tracker, remotes, on_error=lambda url, e: click.echo(
        f"Warning: remote service {url}: {e}", err=True))

    if name_or_id:
        if name_or_id in tracker.get("searches", {}):
            _show_search_jobs(project, platform, formatter, tracker, name_or_id,
                              status_filter, max_jobs, show_queue)
            return

        found = find_tracked_job(tracker, name_or_id)
        if found:
            _show_single_job(project, platform, formatter, found[0], tracker, show_queue)
            return

        for sname, sinfo in tracker.get("searches", {}).items():
            if name_or_id.lower() in sname.lower():
                _show_search_jobs(project, platform, formatter, tracker, sname,
                                  status_filter, max_jobs, show_queue)
                return

        click.echo(f"No job or search matching '{name_or_id}'.")
        return

    _show_all_jobs(project, platform, formatter, tracker, status_filter, max_jobs,
                   show_queue)


def _category_summary(categories: list[str]) -> str:
    """The distinct categories a search spans, in a stable order."""
    known = [category for category in _CATEGORY_ORDER if category in categories]
    return ",".join(known) or "-"


def _show_all_jobs(project: Project, platform: PlatformClient, formatter: StatusFormatter,
                   tracker: dict, status_filter: set | None, max_jobs: int,
                   show_queue: bool = False):
    searches = tracker.get("searches", {})
    standalone_jobs = {
        jid: info for jid, info in tracker.get("jobs", {}).items()
        if not info.get("search_name")
    }

    if not searches and not standalone_jobs:
        click.echo("No jobs tracked. Submit jobs with 'jrun submit <config>'.")
        return

    rows = []
    for sname, sinfo in searches.items():
        job_ids = sinfo.get("job_ids", [])
        statuses = []
        categories = []
        for jid in job_ids:
            job_info = tracker["jobs"].get(jid)
            if job_info:
                if jid.startswith("queued-"):
                    if job_info.get("status") != "Queued":
                        job_info["status"] = "Queued"
                        project.update_job_status(jid, "Queued")
                else:
                    refresh_job_for_display(project, platform, jid, job_info)
                statuses.append(job_info.get("status", "?"))
                categories.append(job_queue(job_info)[1])
        if status_filter and not any(s in status_filter for s in statuses):
            continue
        counts = Counter(statuses)
        summary = ", ".join(f"{v} {k}" for k, v in counts.items())
        n_jobs = len(job_ids)
        rows.append((f"{sname} ({n_jobs} jobs)", summary, sinfo.get("submitted_at", ""),
                     None, "search", _category_summary(categories), None))

    job_urls = {}
    for jid, info in standalone_jobs.items():
        refresh_job_for_display(project, platform, jid, info)
        if status_filter and info.get("status") not in status_filter:
            continue
        job_urls[jid] = build_job_url(jid, info.get("platform"), info.get("experiment_name"))
        queue_name, category = job_queue(info)
        rows.append((info["name"], info.get("status", "?"), info.get("submitted_at", ""),
                     jid, "job", category, queue_name))

    if not rows:
        click.echo("No jobs match the filter.")
        return

    total = len(rows)
    if max_jobs > 0 and total > max_jobs:
        rows = rows[:max_jobs]

    formatter.print_summary_table(rows, job_urls, show_queue=show_queue)

    if max_jobs > 0 and total > max_jobs:
        click.echo(f"\n... showing {max_jobs}/{total} entries (use -n to show more)")

    for sname in searches:
        scheduler = Scheduler(project.jrun_dir, sname)
        pid = scheduler.is_running()
        if pid:
            click.echo(f"\nScheduler active for '{sname}' (pid={pid})")


def _show_search_jobs(project: Project, platform: PlatformClient, formatter: StatusFormatter,
                      tracker: dict, search_name: str, status_filter: set | None,
                      max_jobs: int, show_queue: bool = False):
    search = tracker["searches"][search_name]
    click.echo(f"Search: {search_name}")
    click.echo(f"Config: {search['config_file']}")
    click.echo(f"Submitted: {search['submitted_at']}")

    scheduler = Scheduler(project.jrun_dir, search_name)
    pid = scheduler.is_running()
    if pid:
        click.echo(f"Scheduler: active (pid={pid})")
    click.echo()

    jobs = {}
    for jid in search["job_ids"]:
        if jid in tracker["jobs"]:
            if jid.startswith("queued-"):
                if tracker["jobs"][jid].get("status") != "Queued":
                    tracker["jobs"][jid]["status"] = "Queued"
                    project.update_job_status(jid, "Queued")
            else:
                refresh_job_for_display(project, platform, jid, tracker["jobs"][jid])
            jobs[jid] = tracker["jobs"][jid]

    if status_filter:
        jobs = {jid: info for jid, info in jobs.items() if info.get("status") in status_filter}

    total = len(jobs)
    if max_jobs > 0 and total > max_jobs:
        jobs = dict(list(jobs.items())[:max_jobs])

    formatter.print_job_table(jobs, show_queue=show_queue)

    if max_jobs > 0 and total > max_jobs:
        click.echo(f"\n... showing {max_jobs}/{total} jobs (use -n to show more)")


def _show_single_job(project: Project, platform: PlatformClient, formatter: StatusFormatter,
                     job_id: str, tracker: dict, show_queue: bool = False):
    tracked_info = tracker.get("jobs", {}).get(job_id)
    if tracked_info:
        refresh_job_for_display(project, platform, job_id, tracked_info)
        formatter.print_job_table({job_id: tracked_info}, show_queue=show_queue)
        return
    job_info = platform.get_job_info(job_id)
    new_status = job_info.get("status") if isinstance(job_info, dict) else None

    click.echo(f"Job:    {job_id}")
    click.echo(f"Status: {new_status or '?'}")


_JSON_FIELDS = ("name", "search_name", "status", "params", "submitted_at", "experiment_id",
                "experiment_name", "platform", "remote", "queue_name", "queue_category")


def _select_ids(tracker: dict, name_or_id: str | None) -> list[str]:
    searches = tracker.get("searches", {})
    if not name_or_id:
        return list(tracker.get("jobs", {}))
    if name_or_id in searches:
        return list(searches[name_or_id].get("job_ids", []))
    found = find_tracked_job(tracker, name_or_id)
    if found:
        return [found[0]]
    for sname, sinfo in searches.items():
        if name_or_id.lower() in sname.lower():
            return list(sinfo.get("job_ids", []))
    return []


def _print_json(project: Project, platform: PlatformClient, remotes: RemoteRegistry,
                tracker: dict, name_or_id: str | None, status_filter: set | None):
    """``job status --json``: the selected jobs after a full refresh."""
    job_ids = _select_ids(tracker, name_or_id)
    refresh_statuses(project, platform, tracker, job_ids=job_ids, remotes=remotes,
                     as_json=True)
    jobs = tracker.get("jobs", {})
    rows = []
    # A refresh may re-key remote queued-* jobs: re-select afterwards.
    for jid in _select_ids(tracker, name_or_id):
        info = jobs.get(jid)
        if info is None:
            continue
        if not is_queued_id(jid):
            refresh_job_for_display(project, platform, jid, info)
        if status_filter and info.get("status") not in status_filter:
            continue
        rows.append({"job_id": jid, **{k: info.get(k) for k in _JSON_FIELDS}})
    searches = {}
    for sname, sinfo in tracker.get("searches", {}).items():
        if any(r["search_name"] == sname for r in rows):
            searches[sname] = {
                "config_file": sinfo.get("config_file"),
                "submitted_at": sinfo.get("submitted_at"),
                "job_ids": sinfo.get("job_ids", []),
                "scheduler_pid": Scheduler(project.jrun_dir, sname).is_running(),
            }
    echo_json({"jobs": rows, "searches": searches})
