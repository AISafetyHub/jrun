"""Inspection commands: queues / gpu-usage."""

import click

from jrun.api import (PlatformAPI, idle_pool_resources, job_queue_category,
                      queue_location_info, shared_waiting_ahead)
from jrun.errors import ApiError
from jrun.models import normalize_queue_category
from jrun.jiuding.enums import blocks_on_waiting
from jrun.formatter import (display_width, format_ms, pad, pct, rpad,
                            snapshot_sort_key, truncate)
from jrun.commands import echo_json, fail


def register(cli):
    cli.add_command(queues)
    cli.add_command(gpu_usage)


@click.command()
@click.option("--proj-id", default=None, help="Project ID header (default: none)")
@click.option("--projset-id", default=None,
              help="Project set ID (default: all / first joined project set)")
@click.option("--ids", is_flag=True, help="Also show queue/cluster/zone IDs")
@click.option("--all", "show_all", is_flag=True,
              help="List every shared pool on the platform, including pools this "
                   "project set cannot submit to")
@click.option("--category", type=click.Choice(["dedicated", "public", "idle"]),
              multiple=True, help="Queue category filter (default: all categories)")
@click.option("--json", "as_json", is_flag=True, help="Print the queues as JSON")
def queues(proj_id, projset_id, ids, show_all, category, as_json):
    """List dedicated, public, and idle queues with free card counts."""
    api = PlatformAPI()
    try:
        wanted = set(category) or {"dedicated", "public", "idle"}
        queue_list = []
        if "dedicated" in wanted:
            queue_list.extend(api.list_queues(proj_id=proj_id, projset_id=projset_id))
        shared_counts = {}
        shared_limits = {}
        for shared_category in ("public", "idle"):
            if shared_category not in wanted:
                continue
            # job-count doubles as the pool list (list hides pools outside
            # visibleProjsets, idle ignores visibility), so read it once.
            try:
                count_rows = api.list_shared_queue_job_counts(
                    proj_id=proj_id, projset_id=projset_id,
                    queue_category=shared_category,
                )
            except ApiError as e:
                click.echo(f"Warning: {shared_category} shared queues unavailable: {e}",
                           err=True)
                count_rows = None
            if count_rows is not None:
                for row in count_rows:
                    queue = row.get("queue") or {}
                    queue_id = queue.get("queueId") or queue.get("id")
                    if queue_id:
                        shared_counts[(shared_category, queue_id)] = row
                if show_all:
                    try:
                        queue_list.extend(api.list_shared_queues(
                            proj_id=proj_id, projset_id=projset_id,
                            queue_category=shared_category, all_pools=True,
                        ))
                    except ApiError as e:
                        click.echo(f"Warning: {shared_category} shared queues "
                                   f"unavailable: {e}", err=True)
                else:
                    queue_list.extend(_queues_from_counts(count_rows, shared_category))
            try:
                shared_limits[shared_category] = api.shared_queue_limits(
                    proj_id=proj_id, projset_id=projset_id,
                )
            except ApiError:
                # Limits are decorative; the queue list still prints.
                pass
        waiting, waiting_cards = _waiting_stats(api, queue_list, wanted, proj_id, projset_id)
        idle_used = _idle_used(api, queue_list)
    except ApiError as e:
        fail(e)
    if as_json:
        echo_json({"queues": [_queue_json(q, shared_counts, shared_limits,
                                         waiting, waiting_cards, idle_used)
                              for q in queue_list]})
        return
    if not queue_list:
        click.echo("No queues found.")
        return

    groups: dict[str, list] = {}
    for queue in queue_list:
        location = queue_location_info(queue)
        cluster = location["region_name"] or "unknown"
        groups.setdefault(cluster, []).append((queue, location))

    # Text columns grow to their longest cell (CJK-aware), so a long model or
    # cluster name never pushes the numbers out from under their headers.
    resources_of = {id(q): _resources(q, loc, idle_used) or
                    [{"model": "-", "total": "-", "used": "-", "free": "-"}]
                    for rows in groups.values() for q, loc in rows}
    every = [(q, loc) for rows in groups.values() for q, loc in rows]
    w_queue = max([40] + [display_width(q.get("name", "")) for q, _ in every])
    w_cluster = max([16] + [display_width(loc["region_name"] or "") for _, loc in every])
    w_zone = max([12] + [display_width(loc["zone_name"] or "") for _, loc in every])
    w_model = max([24] + [display_width(r["model"]) for q, _ in every
                          for r in resources_of[id(q)]])

    for cluster, rows in groups.items():
        click.echo(f"\nCluster: {cluster}")
        header = ("  " + " ".join((
            pad("CATEGORY", 12), pad("QUEUE", w_queue), pad("CLUSTER", w_cluster),
            pad("ZONE", w_zone), pad("MODEL", w_model), rpad("TOTAL", 6),
            rpad("USED", 6), rpad("FREE", 6), rpad("RUN/LIMIT", 10),
            rpad("WAITING", 8), rpad("WAIT_CARDS", 11),
        )))
        if ids:
            header += f"  {pad('QUEUE_ID', 38)} {pad('CLUSTER_ID', 38)} ZONE_ID"
        click.echo(header)
        click.echo("  " + "-" * (display_width(header) - 2))
        for queue, location in rows:
            resources = resources_of[id(queue)]
            for i, r in enumerate(resources):
                name = queue.get("name", "") if i == 0 else ""
                category_name = (location.get("queue_category") or queue.get("queueCategory", "")
                                 or "dedicated").replace("QUEUE_CATEGORY_", "").lower()
                count_row = shared_counts.get((category_name, location.get("queue_id")), {})
                limits = shared_limits.get(category_name, {})
                if count_row:
                    running = count_row.get("runningCount", 0)
                    limit_key = ("max_idle_jobs_per_projset" if category_name == "idle"
                                 else "max_jobs_per_projset")
                    run_limit = f"{running}/{limits.get(limit_key, '-')}"
                else:
                    run_limit = "-"
                line = ("  " + " ".join((
                    pad(category_name, 12), pad(name, w_queue),
                    pad(location['region_name'], w_cluster),
                    pad(location['zone_name'], w_zone),
                    pad(r['model'], w_model), rpad(_cell(r['total']), 6),
                    rpad(_cell(r['used']), 6), rpad(_cell(r['free']), 6),
                    rpad(run_limit, 10),
                    rpad(waiting.get((category_name, location.get("queue_id")), "-")
                         if i == 0 else "", 8),
                    rpad(waiting_cards.get((category_name, location.get("queue_id")), "-")
                         if i == 0 else "", 11),
                )))
                if ids and i == 0:
                    line += (f"  {pad(location['queue_id'], 38)} "
                             f"{pad(location['cluster_id'], 38)} {location['zone_id']}")
                click.echo(line)


def _queues_from_counts(count_rows: list[dict], shared_category: str) -> list[dict]:
    """Shared-pool rows from job-count rows (each carries its ``queue``)."""
    category = normalize_queue_category(shared_category)
    rows = []
    for row in count_rows:
        queue = row.get("queue")
        if isinstance(queue, dict):
            rows.append({**queue, "queueCategory": category})
    return rows


def _category_name(queue: dict, location: dict) -> str:
    return (location.get("queue_category") or queue.get("queueCategory", "")
            or "dedicated").replace("QUEUE_CATEGORY_", "").lower()


def _cell(value) -> str:
    """Table cell for a card count; None (unknown) prints as "-"."""
    return "-" if value is None else str(value)


def _idle_used(api: PlatformAPI, queue_list: list[dict]) -> dict | None:
    """Cards held by idle jobs per idle-listed pool; None when the read failed."""
    queue_ids = [queue_location_info(q)["queue_id"] for q in queue_list
                 if _category_name(q, queue_location_info(q)) == "idle"]
    if not queue_ids:
        return {}
    try:
        return api.shared_idle_used_cards(queue_ids)
    except ApiError:
        return None  # decorative like WAITING: USED prints "-"


def _resources(queue: dict, location: dict, idle_used: dict | None) -> list[dict]:
    """Cards per model of one row; idle rows show only what idle jobs hold.

    Idle jobs may run on any card of the physical cluster, which no endpoint
    reports, so an idle row has no total or free (see docs/platform-api.md).
    """
    if _category_name(queue, location) != "idle":
        return PlatformAPI.queue_free_resources(queue)
    used = None if idle_used is None else idle_used.get(location.get("queue_id"), 0)
    return idle_pool_resources(queue, used)


def _queue_json(queue: dict, shared_counts: dict, shared_limits: dict, waiting: dict,
                waiting_cards: dict, idle_used: dict | None = None) -> dict:
    """One `queues --json` row: location, cards per model, RUN/LIMIT, waiting."""
    location = queue_location_info(queue)
    category = _category_name(queue, location)
    count_row = shared_counts.get((category, location.get("queue_id"))) or {}
    limit_key = "max_idle_jobs_per_projset" if category == "idle" else "max_jobs_per_projset"
    key = (category, location.get("queue_id"))
    return {
        "category": category,
        "queue_name": queue.get("name", ""),
        "queue_id": location.get("queue_id"),
        "region_name": location.get("region_name"),
        "zone_name": location.get("zone_name"),
        "cluster_id": location.get("cluster_id"),
        "zone_id": location.get("zone_id"),
        "project_set_name": location.get("project_set_name"),
        "projset_id": location.get("projset_id"),
        "project_name": location.get("project_name"),
        "proj_id": location.get("proj_id"),
        "resources": _resources(queue, location, idle_used),
        "running": count_row.get("runningCount") if count_row else None,
        "limit": shared_limits.get(category, {}).get(limit_key) if category != "dedicated" else None,
        "waiting": waiting.get(key),
        "waiting_cards": waiting_cards.get(key),
    }


def _waiting_stats(api: PlatformAPI, queue_list: list[dict], wanted: set,
                   proj_id: str | None, projset_id: str | None) -> tuple[dict, dict]:
    """Jobs and cards waiting ahead in each queue.

    Returns ``({(category, queue_id): count}, {(category, queue_id): cards})``.
    Dedicated queues are counted only when their schedule strategy lets
    waiting jobs block new ones (not Traverse). Like RUN/LIMIT, both columns
    are decorative: a failed read leaves the queue at "-".
    """
    counts: dict = {}
    cards: dict = {}
    for queue in queue_list:
        location = queue_location_info(queue)
        if location.get("queue_category") or not location.get("queue_id"):
            continue  # shared pools are counted below
        if not blocks_on_waiting(queue.get("scheduleStrategy")):
            continue
        try:
            jobs = api.dedicated_waiting_jobs(
                location["queue_id"], proj_id=queue.get("projId") or proj_id,
                projset_id=queue.get("projsetId") or projset_id)
        except ApiError:
            continue
        counts[("dedicated", location["queue_id"])] = len(jobs)
        cards[("dedicated", location["queue_id"])] = _cards(jobs)
    shared = [c for c in ("public", "idle") if c in wanted]
    if shared:
        try:
            shared_counts = api.shared_waiting_counts(proj_id=proj_id,
                                                      projset_id=projset_id)
        except ApiError:
            shared_counts = None
        if shared_counts is not None:
            try:
                shared_cards = api.shared_waiting_cards(shared_counts)
            except ApiError:
                shared_cards = {}
            for queue in queue_list:
                location = queue_location_info(queue)
                category = (location.get("queue_category") or "").replace(
                    "QUEUE_CATEGORY_", "").lower()
                if category in shared:
                    key = (category, location["queue_id"])
                    counts[key] = shared_waiting_ahead(shared_counts, category,
                                                       location["queue_id"])
                    cards[key] = shared_waiting_ahead(shared_cards, category,
                                                      location["queue_id"])
    return counts, cards


def _cards(jobs: list[dict]) -> int:
    """Cards the given job rows are asking for."""
    return sum(int(job.get("totalAcceleratorCount") or 0) for job in jobs)


@click.command("gpu-usage")
@click.option("--proj-id", default=None, help="Project ID header (default: none)")
@click.option("--projset-id", default=None,
              help="Project set ID (default: all / first joined project set)")
@click.option("--cluster-id", multiple=True, help="Filter by cluster ID (repeatable)")
@click.option("--zone-id", multiple=True, help="Filter by zone ID (repeatable)")
@click.option("--owner", default=None, help="Filter by owner (job/workspace name)")
@click.option("-s", "--status", multiple=True,
              help="Filter by status (repeatable, default: Running)")
@click.option("--all", "show_all", is_flag=True, help="Include jobs of any status")
@click.option("--gpu-only/--include-cpu", default=True,
              help="Only show jobs occupying GPUs (default), or include CPU-only jobs")
@click.option("--category", type=click.Choice(["dedicated", "public", "idle"]),
              multiple=True, help="Queue category filter (default: all categories)")
@click.option("--sort", "sort_by",
              type=click.Choice(["time", "gpus", "gpu", "gmem", "cpu", "mem", "owner"]),
              default="time", help="Sort by: start time, GPU count, utilization, owner")
@click.option("--asc", is_flag=True, help="Sort ascending (default: descending)")
@click.option("-n", "max_rows", default=50, help="Max rows to show")
def gpu_usage(proj_id, projset_id, cluster_id, zone_id, owner, status, show_all,
              gpu_only, category, sort_by, asc, max_rows):
    """Show GPU utilization of jobs across the cluster (requires admin token)."""
    api = PlatformAPI()
    try:
        items = api.job_snapshots_all(
            proj_id=proj_id, projset_id=projset_id,
            cluster_ids=list(cluster_id), zone_ids=list(zone_id), owner=owner,
        )
    except ApiError as e:
        hint = " (this endpoint requires an admin token)" if e.status_code in (401, 403) else ""
        click.echo(f"Error: {e}{hint}", err=True)
        raise SystemExit(1)

    if not show_all:
        wanted = {s.lower() for s in status} if status else {"running"}
        items = [i for i in items if (i.get("stateName") or "").lower() in wanted]
    if gpu_only:
        items = [i for i in items if (i.get("acceleratorReq") or 0) > 0]
    if not items:
        click.echo("No matching jobs.")
        return

    # One queue listing resolves every row's category.  Without --category a
    # failed lookup only costs the column (it prints "-"); with it the filter
    # cannot be honoured, so report the failure instead of an empty table.
    try:
        kinds = api.queue_kinds(proj_id=proj_id, projset_id=projset_id)
    except ApiError as e:
        if category:
            fail(e)
        kinds = {}
    if category:
        wanted_categories = set(category)
        items = [i for i in items
                 if job_queue_category(i, kinds) in wanted_categories]
        if not items:
            click.echo("No matching jobs.")
            return

    items.sort(key=snapshot_sort_key(sort_by), reverse=not asc)
    items = items[:max_rows]

    header = " ".join((
        pad("JOB", 10), pad("CREATOR", 12), pad("QUEUE", 34), pad("CATEGORY", 10),
        pad("CLUSTER", 12), pad("STATUS", 10), rpad("GPUS", 5), rpad("GPU%", 7),
        rpad("GMEM%", 7), rpad("CPU%", 7), rpad("MEM%", 7), "STARTED",
    ))
    click.echo(header)
    click.echo("-" * display_width(header))
    for item in items:
        creator = truncate(item.get("creatorName") or item.get("ownerName") or "", 12)
        cluster = truncate(item.get("clusterDisplayName") or item.get("clusterName", ""), 12)
        click.echo(" ".join((
            pad(item.get('jobId', '')[:8], 10), pad(creator, 12),
            pad(truncate(item.get('queueName', ''), 34), 34),
            pad(job_queue_category(item, kinds), 10),
            pad(cluster, 12),
            pad(item.get('stateName', ''), 10), rpad(item.get('acceleratorReq', 0), 5),
            rpad(pct(item.get('acceleratorUtil')), 7),
            rpad(pct(item.get('fbmemUtil')), 7), rpad(pct(item.get('cpuUtil')), 7),
            rpad(pct(item.get('memUtil')), 7), format_ms(item.get('beginTime')),
        )))
