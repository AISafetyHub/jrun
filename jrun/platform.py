"""PlatformClient: jrun's experiment/job logic on top of the platform REST API.

The raw endpoints live in ``jrun.jiuding.rest.JiudingRest`` and the jrun-side
helpers in ``jrun.api.PlatformAPI``; this module owns the experiment document
handling (the config working set), job starts, and the public-queue approval
metadata. Everything here speaks camelCase, exactly as the REST API does.

``PlatformError`` is the boundary exception: the service layer
(``tracking``/``submission``/``scheduler``) catches it and never sees
``ApiError``.
"""

import copy
import re
from types import SimpleNamespace

from jrun.api import PlatformAPI
from jrun.errors import ApiError, PlatformError
from jrun.jiuding.enums import DirectoryType, JobState
from jrun.models import (CATEGORY_PRIORITY, DEFAULT_IMAGE_REGION, DETAIL_FIELDS,
                         PUBLIC,
                         ExperimentSpec, JOB_CONFIG_FIELDS, Job, JobTarget,
                         RunOptions, USAGE_DESC_MIN_CHARS, job_target,
                         mount_entries, normalize_queue_category, usage_desc_length)

_UUID_RE = re.compile(r"^[0-9a-fA-F-]{36}$")

# jrun's snake_case config fields -> the platform's camelCase document keys.
JOB_CONFIG_KEYS = {
    "train_frame": "trainFrame",
    "restart_policy": "restartPolicy",
    "code": "code",
    "code_path": "codePath",
    "git_prefix": "gitPrefix",
    "git_branch": "gitBranch",
    "git_commit": "gitCommit",
    "gitee": "gitee",
    "dataset": "dataset",
    "model_storage_info": "modelStorageInfo",
    "model_storage_info_items": "modelStorageInfoItems",
    "selected_nodes": "selectedNodes",
}

# ExperimentSpec.DOCUMENT_FIELDS -> experiment document keys.
DOCUMENT_KEYS = {
    "train_frame": "trainFrame",
    "restart_policy": "restartPolicy",
    "native_cluster": "nativeCluster",
    "profiler_info": "profilerInfo",
    "model_storage_info": "modelStorageInfo",
}

# resource_config / role resource fields -> resourceRequestDetail keys.
DETAIL_KEYS = {
    "accelerator_model": "acceleratorModel",
    "accelerator_count": "acceleratorCount",
    "cpu_cores": "cpuCores",
    "mem_gib": "memGib",
    "shared_mem_gib": "sharedMemGib",
    "rdma_shared_count": "rdmaSharedCount",
    "accelerator_resource_name": "acceleratorResourceName",
    "fb_mem_gib": "fbMemGib",
    "accelerator_mem_gib": "acceleratorMemGib",
    "cpu_model": "cpuModel",
}

# Resolved queue-location fields -> resourceConfigList[0] keys.
LOCATION_KEYS = (
    ("queue_id", "queueId"),
    ("quota_id", "quotaId"),
    ("shared_quota_id", "sharedQuotaId"),
    ("cluster_id", "clusterId"),
    ("zone_id", "zoneId"),
)


class PlatformClient:
    """Experiment/job operations over the platform REST API.

    Holds a ``PlatformAPI`` (or receives one for tests) plus the project
    context used for every call. One submit reads the experiment document
    once: it is cached, used as the modify template, and replaced in the
    cache with the document that was written.
    """

    def __init__(self, api: PlatformAPI | None = None, **api_options):
        self._api = api if api is not None else PlatformAPI(**api_options)
        self._proj_id: str | None = None
        self._projset_id: str | None = None
        self._experiment_cache: dict[str, dict] = {}

    # --- context ---

    @property
    def context(self) -> tuple[str | None, str | None]:
        """Current ``(proj_id, projset_id)`` context."""
        return self._proj_id, self._projset_id

    def set_context(self, proj_id: str | None, projset_id: str | None):
        """Project context for later calls; experiment lookups are scoped by it."""
        if proj_id:
            self._proj_id = proj_id
        if projset_id:
            self._projset_id = projset_id
        self._experiment_cache.clear()

    def _context(self) -> dict:
        return {"proj_id": self._proj_id, "projset_id": self._projset_id}

    # --- jobs ---

    def get_job_info(self, job_id: str) -> dict | None:
        """The job's job/select row (``status`` normalized), or None."""
        try:
            info = self._api.job_info(job_id, **self._context())
        except ApiError:
            return None
        if not info:
            return None
        status = _normalize_status(info.get("status") or info.get("stateName")
                                   or info.get("state"))
        if status:
            info = dict(info, status=status)
        return info

    def get_job_status(self, job_id: str) -> str | None:
        info = self.get_job_info(job_id)
        return info.get("status") if info else None

    def run_config(self, exp_id: str, config_name: str,
                   run_options: RunOptions | None = None,
                   queue_category: str | None = None) -> str:
        """Start an already-installed config; returns the new job ID."""
        if not exp_id:
            raise PlatformError("job run", 1, stderr="experiment_id is required")
        if not config_name:
            raise PlatformError("job run", 1, stderr="config_name is required")
        options = run_options or RunOptions()
        try:
            options.validate_for_category(queue_category)
        except ValueError as e:
            raise PlatformError("job run", 1, stderr=str(e)) from e

        document, config = self._config_with_id(exp_id, config_name)

        resource = _first_resource(config)
        if resource is not None:
            self._apply_run_approval(resource, config_name, options, queue_category)
        resource = resource or {}
        try:
            data = self._api.start_job(
                document, copy.deepcopy(config), cluster_id=resource.get("clusterId"),
                zone_id=resource.get("zoneId"), **self._context())
        except ApiError as e:
            raise PlatformError.from_api_error("job run", e) from e

        job_id = _find_job_id(data)
        if job_id:
            return job_id
        job = self._api.find_started_job(exp_id, config_name, **self._context())
        if job and job.get("id"):
            return job["id"]
        raise PlatformError(
            "job run", 1,
            stderr=f"no job ID returned for config '{config_name}' "
                   f"(experiment {exp_id}); check 'jrun experiment jobs'")

    def _apply_run_approval(self, resource: dict, config_name: str,
                            options: RunOptions, queue_category: str | None):
        """Set (or clear) the approval metadata of the config being started.

        The platform does not keep ``approvalInfo`` in the experiment config
        (it comes back ``null`` after a PUT), so it is rebuilt here from
        ``run_options`` plus the account's approval tree. The tree is read at
        most once per client, which also covers the scheduler's run-only path.
        """
        if normalize_queue_category(queue_category) != PUBLIC:
            # Never let an installed config's approval leak onto a dedicated job.
            resource.pop("approvalInfo", None)
            resource.pop("queuePriorityMode", None)
            return
        ownership = (resource.get("approvalInfo") or {}).get("ownership")
        if not ownership:
            try:
                ownership = self._api.resolve_ownership(options.ownership,
                                                        **self._context())
            except ValueError as e:
                raise PlatformError("job run", 1, stderr=str(e)) from e
        resource["queuePriorityMode"] = options.queue_priority_mode
        resource["approvalInfo"] = _approval_info(
            config_name, options, resource.get("roleInfoList") or [], ownership)

    def _config_with_id(self, exp_id: str, config_name: str) -> tuple[dict, dict]:
        """The named config (with the platform's confId) and its document.

        After a PUT the cached document has the new config names but not the
        confIds the platform assigned; that is repaired with one read-back,
        after which the cache carries them for the rest of the submit.
        """
        configs = []
        for attempt in range(2):
            document = self.get_experiment(exp_id, check=True)
            configs = self.experiment_configs(document)
            config = next((c for c in configs if c.get("configName") == config_name), None)
            if config is not None and (config.get("confId") or attempt):
                return document, config
            if attempt == 0:
                self._experiment_cache.pop(exp_id, None)
        available = ", ".join(str(c.get("configName")) for c in configs) or "(none)"
        raise PlatformError(
            "job run", 1,
            stderr=f"config '{config_name}' not found in experiment {exp_id}; "
                   f"available: {available}")

    def job_stop(self, job_id: str):
        """Stop a running job (``POST /job/cancel``)."""
        if not job_id:
            raise PlatformError("job stop", 1, stderr="job_id is required")
        try:
            self._api.cancel_job(job_id, **self._context())
        except ApiError as e:
            raise PlatformError.from_api_error("job stop", e) from e

    def job_cancel(self, job_id: str):
        """Archive an ended job (``POST /job/archive``)."""
        if not job_id:
            raise PlatformError("job cancel", 1, stderr="job_id is required")
        try:
            self._api.archive_job(job_id, **self._context())
        except ApiError as e:
            raise PlatformError.from_api_error("job cancel", e) from e

    def job_list(self, exp_id: str | None = None) -> list[dict]:
        """Jobs of one experiment (empty list on a read failure)."""
        if not exp_id:
            return []
        try:
            return self._api.experiment_jobs_all(exp_id, **self._context())
        except ApiError:
            return []

    # --- experiments ---

    def list_experiments(self, name: str | None = None) -> list[dict]:
        """Experiment rows (optionally name-filtered by the platform)."""
        try:
            return self._api.list_experiments(name=name, **self._context())
        except ApiError as e:
            raise PlatformError.from_api_error("experiment list", e) from e

    def get_experiment(self, exp_id: str, check: bool = False) -> dict | None:
        """Experiment detail document (cached for this context)."""
        if exp_id in self._experiment_cache:
            return copy.deepcopy(self._experiment_cache[exp_id])
        try:
            data = self._api.get_experiment(exp_id, **self._context())
        except ApiError as e:
            if check:
                raise PlatformError.from_api_error("experiment list", e) from e
            return None
        if not data or not data.get("experimentId"):
            if check:
                raise PlatformError("experiment list", 0,
                                    stderr=f"no experiment document for {exp_id}")
            return None
        self._experiment_cache[exp_id] = data
        return copy.deepcopy(data)

    def find_experiment(self, name_or_id: str) -> dict | None:
        """Look up an experiment by UUID or exact name; None if not found."""
        if _UUID_RE.match(name_or_id):
            return self.get_experiment(name_or_id)
        try:
            data = self._api.find_experiment_by_name(name_or_id, **self._context())
        except ApiError:
            return None
        if data and data.get("experimentId"):
            self._experiment_cache[data["experimentId"]] = data
        return data

    @staticmethod
    def experiment_configs(data: dict | None) -> list:
        configs = (data or {}).get("advanceConfigInfos")
        return configs if isinstance(configs, list) else []

    def _write_experiment(self, exp_id: str, document: dict):
        try:
            self._api.update_experiment(exp_id, document, **self._context())
        except ApiError as e:
            raise PlatformError.from_api_error("experiment modify", e) from e
        self._experiment_cache[exp_id] = document

    def modify_configs(self, jobs: list[Job], exp_id: str,
                       spec: ExperimentSpec | None = None,
                       queue_locations: dict | None = None,
                       experiment_data: dict | None = None,
                       ownerships: dict | None = None) -> list[str]:
        """Replace the experiment's config working set in one PUT.

        The resulting ``advanceConfigInfos`` contains exactly ``jobs`` in
        order. The first existing config is only a structural template; old
        configs are not retained. Already-started jobs are not affected.
        ``ownerships`` maps a job name to its resolved ``approvalInfo.ownership``.
        """
        jobs = list(jobs or [])
        if not exp_id:
            raise PlatformError("experiment modify", 1, stderr="experiment_id is required")
        if not jobs:
            raise PlatformError("experiment modify", 1,
                                stderr="no jobs to put in the experiment config set")
        names = [job.name for job in jobs]
        if not all(isinstance(n, str) and n.strip() for n in names):
            raise PlatformError("experiment modify", 1,
                                stderr="every job must have a non-empty name")
        duplicates = sorted({n for n in names if names.count(n) > 1})
        if duplicates:
            raise PlatformError("experiment modify", 1,
                                stderr="duplicate job names: " + ", ".join(duplicates))

        document = copy.deepcopy(experiment_data) if experiment_data else \
            self.get_experiment(exp_id, check=True)
        if not document:
            raise PlatformError("experiment modify", 1,
                                stderr=f"no experiment document for {exp_id}")
        configs = self.experiment_configs(document)
        if not configs or not isinstance(configs[0], dict):
            raise PlatformError("experiment list", 0,
                                stderr="experiment has no existing config to use as template")
        template = configs[0]

        locations = queue_locations or {}
        ownerships = ownerships or {}
        new_configs = []
        for job in jobs:
            target = job_target(job, spec)
            location = locations.get(target.location_key) if target.queue_name else None
            new_configs.append(self._build_job_config(job, template, target, location,
                                                      ownerships.get(job.name)))

        if spec:
            for key in ExperimentSpec.DOCUMENT_FIELDS:
                value = getattr(spec, key)
                if value is not None:
                    document[DOCUMENT_KEYS[key]] = value
            if spec.mounts is not None:
                document["storageInfo"] = self._storage_info(document, spec.mounts)
            document.update(spec.platform_overrides)
        document["advanceConfigInfos"] = new_configs
        self._write_experiment(exp_id, document)
        return names

    @staticmethod
    def _storage_info(document: dict, mounts: dict) -> list[dict]:
        """camelCase ``storageInfo`` for ``experiment.mounts``.

        An existing entry of the same directory type is reused (it carries
        platform fields such as userId/medium); a new home entry gets the
        experiment creator as its userId.
        """
        existing = {}
        for entry in document.get("storageInfo") or []:
            if isinstance(entry, dict) and "directoryType" in entry:
                existing.setdefault(entry["directoryType"], entry)
        result = []
        for directory_type, access_mode in mount_entries(mounts):
            entry = copy.deepcopy(existing.get(directory_type)) or {
                "directoryType": directory_type, "accessMode": access_mode}
            if directory_type == DirectoryType.HOME and not entry.get("userId") \
                    and document.get("creatorId") is not None:
                entry["userId"] = document["creatorId"]
            entry["accessMode"] = access_mode
            result.append(entry)
        return result

    def remove_configs(self, exp_id: str, config_names: set[str]):
        """Best-effort: drop the named configs from an experiment."""
        document = self.get_experiment(exp_id, check=False)
        if not document:
            return
        configs = self.experiment_configs(document)
        kept = [c for c in configs if c.get("configName") not in config_names]
        if len(kept) == len(configs):
            return
        document["advanceConfigInfos"] = kept
        try:
            self._write_experiment(exp_id, document)
        except PlatformError:
            pass

    # --- advance config construction ---

    @classmethod
    def _build_job_config(cls, job: Job, template: dict, target: JobTarget,
                          location: dict | None, ownership: dict | None = None) -> dict:
        """Clone the template config and apply one job's values."""
        config = copy.deepcopy(template)
        config["configName"] = job.name
        config["command"] = job.command
        config.pop("confId", None)
        config.pop("configId", None)

        resource = _first_resource(config)
        if resource is not None:
            cls._apply_resource_config(resource, job, target, location or {}, ownership)

        # Raw overrides first so the typed fields below win.
        config.update(job.platform_overrides)
        for key in JOB_CONFIG_FIELDS:
            value = getattr(job, key)
            if value is not None:
                config[JOB_CONFIG_KEYS[key]] = value

        if job.envs:
            envs = {str(k): str(v) for k, v in job.envs.items()}
            config["hyperParameter"] = envs
            config["hyperParameterPresent"] = [
                {"key": k, "value": v} for k, v in envs.items()
            ]
        else:
            config.pop("hyperParameter", None)
            config.pop("hyperParameterPresent", None)
        return config

    @classmethod
    def _apply_resource_config(cls, res: dict, job: Job, target: JobTarget,
                               location: dict, ownership: dict | None = None):
        """Apply image, queue placement, resources, and approval to resourceConfigList[0]."""
        rc = job.resource_config

        # Image: the REST API takes enum names.
        region = target.image_region or DEFAULT_IMAGE_REGION
        if target.image:
            res["basicImage"] = target.image
            res["imageRegion"] = region
        elif target.image_region and target.image_region != DEFAULT_IMAGE_REGION:
            res["imageRegion"] = region

        # Queue placement: IDs come only from the API-resolved location.
        for source, key in LOCATION_KEYS:
            if location.get(source):
                res[key] = location[source]
        if target.queue_name:
            res["queueName"] = target.queue_name
        if target.queue_name or target.queue_category:
            res["queueCategory"] = normalize_queue_category(target.category)
        region_name = target.region_name or location.get("region_name")
        zone_name = target.zone_name or location.get("zone_name")
        if region_name:
            res["clusterDisplayName"] = region_name
        if zone_name:
            res["zoneDisplayName"] = zone_name

        res.update(rc.platform_overrides)
        for key, platform_key in (("priority", "priority"),
                                  ("pod_restart_policy", "podRestartPolicy"),
                                  ("restart_scope", "restartScope"),
                                  ("selected_nodes", "selectedNodes")):
            value = getattr(rc, key)
            if value is not None:
                res[platform_key] = value
        if rc.priority is None and target.category in CATEGORY_PRIORITY:
            # Public/idle accept exactly one priority; the template's value
            # (cloned from whatever config came first) may not match.
            res["priority"] = CATEGORY_PRIORITY[target.category]

        roles = res.get("roleInfoList") or []
        master = copy.deepcopy(roles[0]) if roles else {"name": "Master", "replicas": 1}
        detail = dict(master.get("resourceRequestDetail") or {})
        if location.get("accelerator_model") and rc.accelerator_model is None:
            detail["acceleratorModel"] = location["accelerator_model"]
        for key in DETAIL_FIELDS:
            if getattr(rc, key) is not None:
                detail[DETAIL_KEYS[key]] = getattr(rc, key)
        resource_region = (rc.resource_region if rc.resource_region is not None
                           else master.get("resourceRegion"))

        if not rc.roles:
            master["resourceRequestDetail"] = detail
            if resource_region is not None:
                master["resourceRegion"] = resource_region
            res["roleInfoList"] = [master]
        else:
            role_list = []
            for role in rc.roles:
                role_detail = dict(detail)
                for key in DETAIL_FIELDS:
                    if getattr(role, key) is not None:
                        role_detail[DETAIL_KEYS[key]] = getattr(role, key)
                entry = {"name": role.name, "replicas": role.replicas,
                         "resourceRequestDetail": role_detail}
                role_region = (role.resource_region if role.resource_region is not None
                               else resource_region)
                if role_region is not None:
                    entry["resourceRegion"] = role_region
                if role.extra_label_info:
                    entry["extraLabelInfo"] = role.extra_label_info
                entry.update(role.platform_overrides)
                role_list.append(entry)
            res["roleInfoList"] = role_list

        if target.category == PUBLIC:
            res["queuePriorityMode"] = job.run_options.queue_priority_mode
            res["approvalInfo"] = _approval_info(job.name, job.run_options,
                                                 res["roleInfoList"], ownership)
        else:
            # Never let a cloned template carry another job's approval.
            res.pop("approvalInfo", None)
            res.pop("queuePriorityMode", None)


def _first_resource(config: dict) -> dict | None:
    resources = config.get("resourceConfigList")
    if resources and isinstance(resources[0], dict):
        return resources[0]
    return None


def _approval_info(job_name: str, options: RunOptions, roles: list[dict],
                   ownership: dict | None) -> dict:
    """The ``approvalInfo`` object of a public-queue resource config."""
    job = SimpleNamespace(name=job_name)
    models = set()
    cards = 0
    for role in roles or []:
        detail = role.get("resourceRequestDetail") or {}
        model = detail.get("acceleratorModel")
        if model:
            models.add(model)
        cards += int(role.get("replicas") or 0) * int(detail.get("acceleratorCount") or 0)
    if len(models) > 1:
        raise PlatformError(
            "experiment modify", 1,
            stderr=f"job '{job.name}': a public-queue job must use one accelerator "
                   f"model across all roles, got {sorted(models)}")
    if not ownership:
        raise PlatformError(
            "experiment modify", 1,
            stderr=f"job '{job.name}': a public-queue job needs an approval item; "
                   "set run_options.ownership (list items with 'jrun ownership')")
    if usage_desc_length(options.usage_desc) < USAGE_DESC_MIN_CHARS:
        raise PlatformError(
            "experiment modify", 1,
            stderr=f"job '{job.name}': run_options.usage_desc must be at least "
                   f"{USAGE_DESC_MIN_CHARS} non-whitespace characters for a public queue")
    return {
        "cardCount": cards,
        "cardModel": models.pop() if models else "",
        "durationHours": options.duration_hours,
        "usageDesc": options.usage_desc,
        "enableCheckpoint": bool(options.enable_checkpoint),
        "ownership": ownership,
    }


def _normalize_status(value) -> str | None:
    """Platform status -> jrun's capitalized status names."""
    if value is None:
        return None
    if isinstance(value, int):
        return JobState.NAMES.get(value)
    text = str(value).strip()
    return text.capitalize() if text else None


def _find_job_id(data) -> str | None:
    """Find a job ID in a start-job response (JSON, possibly wrapped)."""
    def find_id(value):
        if isinstance(value, dict):
            for key in ("jobId", "job_id", "id"):
                if isinstance(value.get(key), str) and value[key]:
                    return value[key]
            values = value.values()
        elif isinstance(value, list):
            values = value
        else:
            return None
        return next((c for c in map(find_id, values) if c), None)

    return find_id(data)
