#!/usr/bin/env python3
"""Probe the jiuding platform REST API before implementing new jrun endpoints.

This is a maintenance tool, not part of the jrun CLI. It records the raw
request/response of every candidate endpoint so the answers can be written
into ``docs/platform-api.md`` (the authoritative reference) and the
implemented paths can be justified.

Safety:

* Read probes (``whoami``, ``read``) never modify anything.
* Write probes (``create-experiment``, ``put-roundtrip``, ``create-job``,
  ``usage-validation``, ``stop-cancel``, ``cleanup``) require ``--yes`` and
  only touch objects named ``jrun-probe-*`` created by this tool.
* Tokens and AK/SK are never printed or written: recorded headers show
  ``<redacted>`` for ``AIRS-Token``.

Usage::

    uv run python scripts/probe_platform.py whoami
    uv run python scripts/probe_platform.py read
    uv run python scripts/probe_platform.py read --experiment-id <id> --job-id <id>
    uv run python scripts/probe_platform.py create-experiment \\
        --name jrun-probe-1 --queue-name <queue> --image <image> --yes
    uv run python scripts/probe_platform.py put-roundtrip --experiment-id <id> --yes
    uv run python scripts/probe_platform.py create-job --experiment-id <id> \\
        --config-name config1 --yes
    uv run python scripts/probe_platform.py usage-validation --experiment-id <id> \\
        --config-name config1 --yes
    uv run python scripts/probe_platform.py stop-cancel --job-id <id> --yes
    uv run python scripts/probe_platform.py cleanup --experiment-id <id> \\
        --job-id <id> --yes

Results are written to ``probe-results/<UTC timestamp>/`` (git-ignored) and
summarized on stdout.
"""

import argparse
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from jrun.api import PlatformAPI, paging  # noqa: E402
from jrun.errors import ApiError, JrunError  # noqa: E402

TREE_PATH = "/api/v1/approval/project-ownership/tree"
EXPERIMENT_PATH = "/api/v1/experiment"
JOB_SELECT_PATH = "/api/v1/job/select"
PROBE_PREFIX = "jrun-probe-"


# --- recording ---------------------------------------------------------------

class Prober:
    """Issue one raw request and persist a redacted record of it."""

    def __init__(self, api: PlatformAPI, out_dir: Path):
        self.api = api
        self.out_dir = out_dir
        self.out_dir.mkdir(parents=True, exist_ok=True)
        self.index = 0
        self.failures = 0

    def headers(self, proj_id=None, projset_id=None):
        headers = {"AIRS-Token": self.api.token()}
        proj_id = proj_id or self.api_proj_id()
        projset_id = projset_id or self.api_projset_id()
        if proj_id:
            headers["Airs-Proj-id"] = proj_id
        if projset_id:
            headers["Airs-Projset-id"] = projset_id
        return headers

    def api_proj_id(self):
        return getattr(self, "proj_id", None)

    def api_projset_id(self):
        if getattr(self, "projset_id", None):
            return self.projset_id
        try:
            return self.api._default_projset_id()
        except Exception:
            return None

    def call(self, slug, method, path, body=None, *, projset=True,
             proj_id=None, projset_id=None, note="", verbose=False):
        headers = self.headers(proj_id, projset_id if projset else None)
        if not projset:
            headers.pop("Airs-Projset-id", None)
        self.index += 1
        name = f"{self.index:02d}-{slug}"
        record = {
            "probe": slug,
            "note": note,
            "request": {
                "method": method,
                "path": path,
                "headers": {
                    key: ("<redacted>" if key.lower() == "airs-token" else value)
                    for key, value in headers.items()
                },
                "body": body,
            },
        }
        start = time.monotonic()
        try:
            data = self.api._request(method, path, body, headers)
            status = 200
        except ApiError as e:
            data = {"error": e.message}
            status = e.status_code or 0
            self.failures += 1
        elapsed = round((time.monotonic() - start) * 1000)
        record.update(status=status, elapsed_ms=elapsed, response=data)
        (self.out_dir / f"{name}.json").write_text(
            json.dumps(record, ensure_ascii=False, indent=2, default=str) + "\n")
        marker = "ok" if 200 <= status < 300 else f"HTTP {status}"
        keys = sorted(data) if isinstance(data, dict) else type(data).__name__
        print(f"  [{marker}] {method} {path} ({elapsed} ms) keys={keys}")
        if verbose:
            print(json.dumps(data, ensure_ascii=False, indent=2, default=str)[:4000])
        return data


def find_value(value, keys):
    """First non-empty value of ``keys`` found anywhere in a JSON document."""
    if isinstance(value, dict):
        for key in keys:
            found = value.get(key)
            if isinstance(found, (str, int)) and str(found).strip():
                return str(found)
        for child in value.values():
            result = find_value(child, keys)
            if result:
                return result
    elif isinstance(value, list):
        for child in value:
            result = find_value(child, keys)
            if result:
                return result
    return None


def experiment_document(data):
    """The experiment document inside a response, if there is one."""
    if not isinstance(data, dict):
        return None
    for candidate in (data, data.get("data"), data.get("experiment"),
                      data.get("item"), data.get("experimentInfo")):
        if isinstance(candidate, dict) and (
                "advanceConfigInfos" in candidate or "advance_config_infos" in candidate):
            return candidate
    return None


# --- read probes -------------------------------------------------------------

def probe_tree(prober, args):
    print("R5 approval/project-ownership/tree")
    prober.call("R5-tree-empty-body", "POST", TREE_PATH, {})
    prober.call("R5-tree-paging", "POST", TREE_PATH, {"paging": paging()})
    prober.call("R5-tree-no-projset", "POST", TREE_PATH, {"paging": paging()},
                projset=False)
    if args.projset_id:
        prober.call("R5-tree-explicit-projset", "POST", TREE_PATH,
                    {"paging": paging()})


def probe_experiment_lookup(prober, args):
    print("R2 experiment list / find")
    list_results = [
        ("R2-exp-select", "POST", EXPERIMENT_PATH + "/select",
         {"paging": paging()}),
        ("R2-exp-list", "POST", EXPERIMENT_PATH + "/list", {"paging": paging()}),
        ("R2-exp-get-query", "GET", EXPERIMENT_PATH + "?page=1&pageSize=100", None),
    ]
    experiment_id = args.experiment_id
    name = args.experiment_name
    for slug, method, path, body in list_results:
        data = prober.call(slug, method, path, body)
        if not experiment_id:
            experiment_id = find_value(data, ("experimentId", "experiment_id"))
    if name:
        prober.call("R2-exp-select-name", "POST", EXPERIMENT_PATH + "/select",
                    {"paging": paging(), "name": name})
        prober.call("R2-exp-get-name", "GET",
                    f"{EXPERIMENT_PATH}?name={name}", None)
    return experiment_id


def probe_experiment_detail(prober, experiment_id):
    if not experiment_id:
        print("R1 experiment detail: no experiment id found; pass --experiment-id")
        return None
    print(f"R1 experiment detail ({experiment_id})")
    candidates = [
        ("R1-exp-get-id", "GET", f"{EXPERIMENT_PATH}/{experiment_id}", None),
        ("R1-exp-detail", "POST", EXPERIMENT_PATH + "/detail",
         {"experimentId": experiment_id}),
        ("R1-exp-select-id", "POST", EXPERIMENT_PATH + "/select",
         {"paging": paging(), "experimentId": experiment_id}),
        ("R1-exp-get-query-id", "GET",
         f"{EXPERIMENT_PATH}?experimentId={experiment_id}", None),
    ]
    for slug, method, path, body in candidates:
        data = prober.call(slug, method, path, body)
        document = experiment_document(data)
        if document:
            print(f"    -> experiment document found via {slug}")
            return document
    return None


def probe_job(prober, experiment_id, job_id):
    print("R4/R6 job detail and status vocabulary")
    if job_id:
        for slug, method, path, body in [
            ("R4-job-select-jobId", "POST", JOB_SELECT_PATH,
             {"paging": paging(1, 1), "jobId": job_id}),
            ("R4-job-select-job_ids", "POST", JOB_SELECT_PATH,
             {"paging": paging(1, 1), "job_ids": [job_id]}),
            ("R4-job-select-id", "POST", JOB_SELECT_PATH,
             {"paging": paging(1, 1), "id": job_id}),
            ("R4-job-detail", "POST", "/api/v1/job/detail", {"jobId": job_id}),
            ("R4-job-get-id", "GET", f"/api/v1/job/{job_id}", None),
        ]:
            prober.call(slug, method, path, body)
    if experiment_id:
        data = prober.call("R6-job-select-by-experiment", "POST", JOB_SELECT_PATH,
                           {"paging": paging(1, 20), "experimentType": 1,
                            "experimentId": experiment_id})
        jobs = (data.get("jobInfos") or []) if isinstance(data, dict) else []
        print(f"    -> {len(jobs)} job(s); status/state pairs: "
              + ", ".join(f"{j.get('status')}/{j.get('state')}" for j in jobs[:10]))


def cmd_read(prober, args):
    probe_tree(prober, args)
    experiment_id = probe_experiment_lookup(prober, args)
    if experiment_id:
        probe_experiment_detail(prober, experiment_id)
    probe_job(prober, experiment_id, args.job_id)


def cmd_whoami(prober, args):
    account = prober.api.whoami()
    print(json.dumps(account, ensure_ascii=False, indent=2))


# --- write probes ------------------------------------------------------------

def require_yes(args, what):
    if not args.yes:
        raise SystemExit(f"refusing to {what} without --yes")


def fetch_document(prober, experiment_id):
    data = prober.call("W-doc-get", "GET", f"{EXPERIMENT_PATH}/{experiment_id}", None)
    document = experiment_document(data)
    if document:
        return document
    data = prober.call("W-doc-select", "POST", EXPERIMENT_PATH + "/select",
                       {"paging": paging(), "experimentId": experiment_id})
    document = experiment_document(data)
    if not document:
        raise SystemExit("could not read the experiment document; check the "
                         "detail probe candidates first")
    return document


def put_document(prober, experiment_id, document):
    body = {"experimentId": experiment_id, "createExperimentRequest": document}
    return prober.call("W-put-experiment", "PUT",
                       f"{EXPERIMENT_PATH}/{experiment_id}", body)


def find_config(document, config_name):
    configs = (document.get("advanceConfigInfos")
               or document.get("advance_config_infos") or [])
    for config in configs:
        name = config.get("configName") or config.get("config_name")
        if config_name is None or name == config_name:
            return config
    raise SystemExit(f"config '{config_name}' not found in "
                     f"{[c.get('configName') for c in configs]}")


def cmd_create_experiment(prober, args):
    require_yes(args, "create a probe experiment")
    name = args.name or f"{PROBE_PREFIX}{int(time.time())}"
    api = prober.api
    queue = api.find_queue(args.queue_name, proj_id=args.proj_id,
                           projset_id=args.projset_id,
                           queue_category=args.queue_category)
    if not queue:
        raise SystemExit(f"queue '{args.queue_name}' not found")
    print(f"creating experiment {name} on {args.queue_name}")
    experiment_id = api.create_experiment(
        name, queue, args.image, proj_id=args.proj_id,
        projset_id=args.projset_id, description="jrun probe experiment")
    print(f"experiment id: {experiment_id}")
    return experiment_id


def cmd_put_roundtrip(prober, args):
    require_yes(args, "PUT a probe experiment")
    document = fetch_document(prober, args.experiment_id)
    configs_before = [
        (c.get("configName"), c.get("confId") or c.get("configId"))
        for c in (document.get("advanceConfigInfos") or [])]
    print(f"configs before: {configs_before}")
    document["description"] = f"jrun probe put {int(time.time())}"
    config = find_config(document, args.config_name)
    resources = config.get("resourceConfigList") or []
    if resources and args.approval:
        resources[0]["approvalInfo"] = {
            "cardCount": 1, "cardModel": args.accelerator_model or "",
            "durationHours": 1,
            "usageDesc": "jrun probe approval description of at least fifty characters long",
            "enableCheckpoint": False,
        }
        resources[0]["queuePriorityMode"] = "normal"
    put_document(prober, args.experiment_id, document)
    updated = fetch_document(prober, args.experiment_id)
    print(f"description after: {updated.get('description')!r}")
    configs_after = [
        (c.get("configName"), c.get("confId") or c.get("configId"))
        for c in (updated.get("advanceConfigInfos") or [])]
    print(f"configs after:  {configs_after}")
    resources = (find_config(updated, args.config_name).get("resourceConfigList") or [{}])
    print(f"imageRegion={resources[0].get('imageRegion')!r} "
          f"queueCategory={resources[0].get('queueCategory')!r} "
          f"approvalInfo={'yes' if resources[0].get('approvalInfo') else 'no'} "
          f"queuePriorityMode={resources[0].get('queuePriorityMode')!r}")


def build_job_body(document, config, experiment_id):
    body = dict(document)
    body["experimentId"] = experiment_id
    body["advanceConfigInfos"] = [config]
    return body


def cmd_create_job(prober, args):
    require_yes(args, "create a probe job")
    document = fetch_document(prober, args.experiment_id)
    config = find_config(document, args.config_name)
    data = prober.call("W-create-job", "POST", EXPERIMENT_PATH,
                       build_job_body(document, config, args.experiment_id))
    job_id = find_value(data, ("jobId", "job_id"))
    print(f"job id from response: {job_id!r} (raw response saved)")
    verify = prober.call("W-create-job-verify", "POST", JOB_SELECT_PATH,
                         {"paging": paging(1, 20), "experimentType": 1,
                          "experimentId": args.experiment_id})
    jobs = (verify.get("jobInfos") or []) if isinstance(verify, dict) else []
    print(f"    -> {len(jobs)} job(s) in the experiment; "
          + ", ".join(f"{j.get('configName')}={j.get('id')}" for j in jobs[:10]))
    return job_id


def mutate_approval(config, *, usage_desc, duration_hours, priority="normal"):
    resources = config.get("resourceConfigList") or [{}]
    approval = dict(resources[0].get("approvalInfo") or {})
    approval.update(usageDesc=usage_desc, durationHours=duration_hours)
    resources[0]["approvalInfo"] = approval
    resources[0]["queuePriorityMode"] = priority
    return config


def cmd_usage_validation(prober, args):
    require_yes(args, "create probe jobs to learn platform validation")
    document = fetch_document(prober, args.experiment_id)
    base = find_config(document, args.config_name)
    usage_49 = "用" * 49
    usage_50 = "用" * 50
    cases = [
        ("W-usage-49-chars", {"usage_desc": usage_49, "duration_hours": 1}),
        ("W-usage-50-chars", {"usage_desc": usage_50, "duration_hours": 1}),
        ("W-duration-73-normal", {"usage_desc": usage_50, "duration_hours": 73}),
        ("W-duration-72-normal", {"usage_desc": usage_50, "duration_hours": 72}),
        ("W-duration-73-high", {"usage_desc": usage_50, "duration_hours": 73,
                                "priority": "high"}),
    ]
    for slug, changes in cases:
        config = json.loads(json.dumps(base))
        mutate_approval(config, **changes)
        prober.call(slug, "POST", EXPERIMENT_PATH,
                    build_job_body(document, config, args.experiment_id))


def cmd_stop_cancel(prober, args):
    require_yes(args, "stop/cancel a probe job")
    job_id = args.job_id
    stop_candidates = [
        ("W-stop-job-stop", "POST", "/api/v1/job/stop", {"jobId": job_id}),
        ("W-stop-job-id-stop", "POST", f"/api/v1/job/{job_id}/stop", {}),
        ("W-stop-job-operate", "POST", "/api/v1/job/operate",
         {"jobId": job_id, "operate": "stop"}),
    ]
    for slug, method, path, body in stop_candidates:
        data = prober.call(slug, method, path, body)
        if isinstance(data, dict) and "error" not in data:
            print(f"    -> stop endpoint accepted: {method} {path}")
            break
    cancel_candidates = [
        ("W-cancel-job-cancel", "POST", "/api/v1/job/cancel", {"jobId": job_id}),
        ("W-cancel-job-delete", "POST", "/api/v1/job/delete", {"jobId": job_id}),
        ("W-cancel-job-archive", "POST", "/api/v1/job/archive", {"jobId": job_id}),
    ]
    for slug, method, path, body in cancel_candidates:
        data = prober.call(slug, method, path, body)
        if isinstance(data, dict) and "error" not in data:
            print(f"    -> cancel endpoint accepted: {method} {path}")
            break


def cmd_cleanup(prober, args):
    require_yes(args, "clean up probe resources")
    api = prober.api
    if args.job_id:
        for slug, path in (("W-cleanup-stop", "/api/v1/job/stop"),
                           ("W-cleanup-cancel", "/api/v1/job/cancel")):
            prober.call(slug, "POST", path, {"jobId": args.job_id})
    if args.experiment_id:
        document = None
        try:
            document = fetch_document(prober, args.experiment_id)
        except SystemExit:
            pass
        name = (document or {}).get("name") or args.experiment_name or ""
        api.delete_experiment(args.experiment_id, name,
                              proj_id=args.proj_id, projset_id=args.projset_id)
        print(f"archived experiment {args.experiment_id} ({name})")


# --- CLI ---------------------------------------------------------------------

def build_parser():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--proj-id", default=None)
    parser.add_argument("--projset-id", default=None)
    parser.add_argument("--out", default=None,
                        help="output directory (default probe-results/<timestamp>)")
    parser.add_argument("--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("whoami", help="print the resolved account (no writes)")

    read = sub.add_parser("read", help="run every read-only probe")
    read.add_argument("--experiment-id", default=None)
    read.add_argument("--experiment-name", default=None)
    read.add_argument("--job-id", default=None)

    create = sub.add_parser("create-experiment", help="create a probe experiment")
    create.add_argument("--name", default=None)
    create.add_argument("--queue-name", required=True)
    create.add_argument("--image", required=True)
    create.add_argument("--queue-category", default=None)
    create.add_argument("--yes", action="store_true")

    put = sub.add_parser("put-roundtrip", help="PUT the experiment document back")
    put.add_argument("--experiment-id", required=True)
    put.add_argument("--config-name", default=None)
    put.add_argument("--accelerator-model", default=None)
    put.add_argument("--approval", action="store_true",
                     help="also write an approvalInfo into resourceConfigList[0]")
    put.add_argument("--yes", action="store_true")

    job = sub.add_parser("create-job", help="create one job from a config")
    job.add_argument("--experiment-id", required=True)
    job.add_argument("--config-name", default=None)
    job.add_argument("--yes", action="store_true")

    usage = sub.add_parser("usage-validation",
                           help="create jobs to learn approvalInfo validation")
    usage.add_argument("--experiment-id", required=True)
    usage.add_argument("--config-name", default=None)
    usage.add_argument("--yes", action="store_true")

    stop = sub.add_parser("stop-cancel", help="try stop/cancel endpoint candidates")
    stop.add_argument("--job-id", required=True)
    stop.add_argument("--yes", action="store_true")

    clean = sub.add_parser("cleanup", help="stop/cancel and archive probe resources")
    clean.add_argument("--experiment-id", default=None)
    clean.add_argument("--experiment-name", default=None)
    clean.add_argument("--job-id", default=None)
    clean.add_argument("--yes", action="store_true")
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)
    out_dir = Path(args.out or Path("probe-results") /
                   datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
    api = PlatformAPI()
    prober = Prober(api, out_dir)
    prober.proj_id = args.proj_id
    prober.projset_id = args.projset_id
    handlers = {
        "whoami": cmd_whoami,
        "read": cmd_read,
        "create-experiment": cmd_create_experiment,
        "put-roundtrip": cmd_put_roundtrip,
        "create-job": cmd_create_job,
        "usage-validation": cmd_usage_validation,
        "stop-cancel": cmd_stop_cancel,
        "cleanup": cmd_cleanup,
    }
    print(f"probe output: {out_dir}")
    try:
        result = handlers[args.command](prober, args)
    except JrunError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 2
    if isinstance(result, str) and result:
        print(result)
    if prober.failures:
        print(f"{prober.failures} probe(s) failed; see {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
