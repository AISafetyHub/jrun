import json

import pytest

from jrun.api import PlatformAPI
from jrun.errors import PlatformError
from jrun.models import (ExperimentSpec, Job, ResourceConfig, RoleConfig, RunOptions,
                         job_target)
from jrun.platform import PlatformClient, _find_job_id
from tests.http_fakes import FakeOpener, make_http_error


def client_with(*responses, context=("p1", "ps1")):
    """A PlatformClient whose API is backed by queued fake responses."""
    client = PlatformClient(PlatformAPI(token="test-token", opener=FakeOpener(*responses)))
    client.set_context(*context)
    return client


def _opener(client):
    return client._api._opener


def _written(client, index=0):
    """The experiment document inside a PUT /experiment/{id} request."""
    body = json.loads(_opener(client).requests[index].data.decode())
    return body["createExperimentRequest"]


def _template_experiment(**overrides):
    experiment = {
        "experimentId": "eid",
        "advanceConfigInfos": [{
            "configName": "base",
            "command": "echo old",
            "resourceConfigList": [{
                "priority": "medium",
                "basicImage": "old-image:1",
                "queueId": "old-q",
                "queueName": "old-queue",
                "roleInfoList": [{
                    "name": "Master", "replicas": 1, "resourceRegion": 4,
                    "resourceRequestDetail": {
                        "acceleratorResourceName": "nvidia.com/gpu"},
                }],
            }],
        }],
    }
    experiment.update(overrides)
    return experiment


def _ownership():
    return {"itemId": "366", "department": "部门", "special": "专项",
            "module": "模块", "item": "事项", "path": "部门/专项/模块/事项"}


def _modify(job, spec=None, location=None, experiment=None, ownerships=None):
    """Run modify_configs on a snapshot and return the written document."""
    client = client_with({})
    target_key = job_target(job, spec).location_key
    client.modify_configs(
        [job], "eid", spec=spec,
        queue_locations={target_key: location} if location else None,
        experiment_data=experiment or _template_experiment(),
        ownerships=ownerships,
    )
    return _written(client)


def _resource(document):
    return document["advanceConfigInfos"][0]["resourceConfigList"][0]


class TestJobInfo:
    def test_reads_one_job_by_id(self):
        client = client_with({"jobInfos": [
            {"id": "j1", "status": "Running", "clusterName": "dx-calc1"}]})
        info = client.get_job_info("j1")
        assert info["status"] == "Running"
        assert info["clusterName"] == "dx-calc1"
        request = _opener(client).requests[0]
        assert request.get_method() == "POST"
        assert request.full_url.endswith("/api/v1/job/select")
        assert json.loads(request.data.decode())["jobId"] == "j1"
        assert request.headers["Airs-projset-id"] == "ps1"

    def test_lowercase_status_is_capitalized(self):
        client = client_with({"jobInfos": [{"id": "j1", "status": "running"}]})
        assert client.get_job_status("j1") == "Running"

    def test_state_name_used_when_status_missing(self):
        client = client_with({"jobInfos": [{"id": "j1", "stateName": "FAILED"}]})
        assert client.get_job_status("j1") == "Failed"

    def test_read_failure_returns_none(self):
        client = client_with(make_http_error(500, {"message": "boom"}),
                             make_http_error(500, {"message": "boom"}))
        assert client.get_job_info("j1") is None
        assert client.get_job_status("j1") is None

    def test_missing_job_returns_none(self):
        client = client_with({"jobInfos": []})
        assert client.get_job_info("j1") is None


class TestGetExperiment:
    def test_reads_once_and_caches(self):
        row = _template_experiment()
        row["advanceConfigInfos"] = [{"configName": f"cfg_{i}"} for i in range(5)]
        client = client_with({"experimentSummaryInfos": [row]})
        first = client.get_experiment("eid")
        assert len(PlatformClient.experiment_configs(first)) == 5
        first["advanceConfigInfos"].clear()  # callers get copies
        assert len(client.experiment_configs(client.get_experiment("eid"))) == 5
        assert len(_opener(client).requests) == 1

    def test_filters_rows_by_experiment_id(self):
        client = client_with({"experimentSummaryInfos": [
            {"experimentId": "other", "advanceConfigInfos": []}]})
        assert client.get_experiment("eid") is None

    def test_read_failure(self):
        assert client_with(make_http_error(500, {"message": "boom"})).get_experiment("eid") is None
        with pytest.raises(PlatformError, match="boom"):
            client_with(make_http_error(500, {"message": "boom"})).get_experiment(
                "eid", check=True)

    def test_empty_response_with_check_raises(self):
        with pytest.raises(PlatformError, match="no experiment document"):
            client_with({"experimentSummaryInfos": []}).get_experiment("eid", check=True)


class TestBuildJobConfig:
    LOCATION = {"queue_id": "qid-1", "queue_name": "q1", "quota_id": "quota-1",
                "cluster_id": "cid", "zone_id": "zid",
                "region_name": "北京", "zone_name": "A",
                "accelerator_model": "H100"}

    def test_spec_overrides_image_and_queue(self):
        spec = ExperimentSpec(name="e", image="new-image:2", queue_name="q1")
        res = _resource(_modify(Job(name="j", command="echo hi"), spec, self.LOCATION))
        assert res["basicImage"] == "new-image:2"
        assert res["imageRegion"] == "PUBLIC"
        assert res["queueCategory"] == "QUEUE_CATEGORY_DEDICATED"
        assert (res["queueId"], res["queueName"], res["quotaId"]) == ("qid-1", "q1", "quota-1")
        assert (res["clusterId"], res["zoneId"]) == ("cid", "zid")
        assert (res["clusterDisplayName"], res["zoneDisplayName"]) == ("北京", "A")
        detail = res["roleInfoList"][0]["resourceRequestDetail"]
        assert detail["acceleratorModel"] == "H100"
        assert detail["acceleratorResourceName"] == "nvidia.com/gpu"
        assert res["priority"] == "medium"  # untouched template value

    @pytest.mark.parametrize("category,expected", [("idle", "low"), ("public", "high")])
    def test_shared_job_gets_required_priority(self, category, expected):
        # Regression: public/idle reject a priority inherited from the template
        # config (QueueCategoryPriorityMismatch), e.g. a public job submitted
        # after an idle config became the template.
        spec = ExperimentSpec(name="e", image="img", queue_name="q1",
                              queue_category=category)
        if category == "public":
            job = Job(name="j", run_options=RunOptions(
                duration_hours=2, queue_priority_mode="high",
                usage_desc="d" * 50, ownership="366"))
            document = _modify(job, spec, self.LOCATION,
                               ownerships={"j": _ownership()})
        else:
            document = _modify(Job(name="j"), spec, self.LOCATION)
        assert _resource(document)["priority"] == expected

    def test_dedicated_keeps_template_priority(self):
        spec = ExperimentSpec(name="e", image="img", queue_name="q1")
        assert _resource(_modify(Job(name="j"), spec, self.LOCATION))["priority"] == "medium"

    def test_explicit_cluster_zone_win(self):
        spec = ExperimentSpec(name="e", image="img", queue_name="q1",
                              region_name="explicit-region", zone_name="explicit-zone")
        res = _resource(_modify(Job(name="j"), spec, self.LOCATION))
        assert res["clusterDisplayName"] == "explicit-region"
        assert res["zoneDisplayName"] == "explicit-zone"

    def test_image_region_private_uses_enum_name(self):
        spec = ExperimentSpec(name="e", image="img", image_region="PRIVATE")
        assert _resource(_modify(Job(name="j"), spec))["imageRegion"] == "PRIVATE"

    def test_job_image_wins_over_spec(self):
        spec = ExperimentSpec(name="e", image="spec-img")
        res = _resource(_modify(Job(name="j", image="job-img"), spec))
        assert res["basicImage"] == "job-img"

    def test_no_spec_keeps_template(self):
        res = _resource(_modify(Job(name="j", command="echo hi")))
        assert res["basicImage"] == "old-image:1"
        assert res["queueId"] == "old-q"
        assert "queueCategory" not in res

    def test_explicit_accelerator_model_beats_queue_lookup(self):
        job = Job(name="j", resource_config=ResourceConfig(
            queue_name="q1", accelerator_model="A100", accelerator_count=2))
        res = _resource(_modify(job, None, self.LOCATION))
        detail = res["roleInfoList"][0]["resourceRequestDetail"]
        assert detail["acceleratorModel"] == "A100"
        assert detail["acceleratorCount"] == 2

    def test_resource_region_applies_to_master_role(self):
        job = Job(name="j", resource_config=ResourceConfig(resource_region=1))
        res = _resource(_modify(job))
        assert res["roleInfoList"][0]["resourceRegion"] == 1
        assert "resourceRegion" not in res

    def test_roles_inherit_top_level_resources(self):
        job = Job(name="j", resource_config=ResourceConfig(
            cpu_cores=8, accelerator_count=4,
            roles=[RoleConfig(name="Master"),
                   RoleConfig(name="Worker", replicas=3, accelerator_count=8,
                              extra_label_info={"k": "v"})],
        ))
        roles = _resource(_modify(job))["roleInfoList"]
        assert [(r["name"], r["replicas"]) for r in roles] == [("Master", 1), ("Worker", 3)]
        assert roles[0]["resourceRequestDetail"]["acceleratorCount"] == 4
        assert roles[1]["resourceRequestDetail"]["acceleratorCount"] == 8
        assert roles[1]["resourceRequestDetail"]["cpuCores"] == 8
        # template detail and resourceRegion are inherited by every role
        assert roles[1]["resourceRequestDetail"]["acceleratorResourceName"] == "nvidia.com/gpu"
        assert roles[1]["resourceRegion"] == 4
        assert roles[1]["extraLabelInfo"] == {"k": "v"}

    def test_envs_and_job_fields(self):
        job = Job(name="j", envs={"A": 1}, git_branch="dev",
                  platform_overrides={"gitBranch": "raw", "slotsPerWorker": 2})
        config = _modify(job)["advanceConfigInfos"][0]
        assert config["hyperParameter"] == {"A": "1"}
        assert config["hyperParameterPresent"] == [{"key": "A", "value": "1"}]
        assert config["gitBranch"] == "dev"  # typed field beats raw override
        assert config["slotsPerWorker"] == 2

    def test_experiment_level_fields_written_to_document(self):
        spec = ExperimentSpec(name="e", train_frame="TensorFlow",
                              platform_overrides={"heteroType": 2})
        document = _modify(Job(name="j"), spec)
        assert document["trainFrame"] == "TensorFlow"
        assert document["heteroType"] == 2

    def test_config_name_set_and_conf_id_dropped(self):
        config = _modify(Job(name="current"))["advanceConfigInfos"][0]
        assert config["configName"] == "current"
        assert "confId" not in config


class TestApprovalInfo:
    """Public-queue jobs carry approvalInfo; every other job must not."""

    LOCATION = {"queue_id": "qid", "queue_name": "Public-Pool", "quota_id": "quota",
                "shared_quota_id": "shared", "cluster_id": "c", "zone_id": "z"}

    def _modify_public(self, job):
        spec = ExperimentSpec(name="e", image="img", queue_name="Public-Pool",
                              queue_category="public")
        return _resource(_modify(job, spec, self.LOCATION,
                                 ownerships={job.name: _ownership()}))

    def test_card_count_sums_roles(self):
        job = Job(name="j", run_options=RunOptions(
            duration_hours=8, usage_desc="d" * 50, queue_priority_mode="normal",
            enable_checkpoint=True, ownership="366"),
            resource_config=ResourceConfig(
                roles=[RoleConfig(name="Master", replicas=1, accelerator_model="H100",
                                  accelerator_count=1),
                       RoleConfig(name="Worker", replicas=3, accelerator_model="H100",
                                  accelerator_count=2)]))
        approval = self._modify_public(job)["approvalInfo"]
        assert approval["cardCount"] == 7
        assert approval["cardModel"] == "H100"
        assert approval["durationHours"] == 8
        assert approval["usageDesc"] == "d" * 50
        assert approval["enableCheckpoint"] is True
        assert approval["ownership"]["itemId"] == "366"
        assert approval["ownership"]["path"] == "部门/专项/模块/事项"

    def test_queue_priority_mode_written(self):
        job = Job(name="j", run_options=RunOptions(
            duration_hours=100, usage_desc="d" * 50, queue_priority_mode="high",
            ownership="366"))
        assert self._modify_public(job)["queuePriorityMode"] == "high"

    def test_mixed_accelerator_models_rejected(self):
        job = Job(name="j", run_options=RunOptions(
            duration_hours=8, usage_desc="d" * 50, queue_priority_mode="normal",
            ownership="366"),
            resource_config=ResourceConfig(
                roles=[RoleConfig(name="Master", accelerator_model="H100",
                                  accelerator_count=1),
                       RoleConfig(name="Worker", replicas=2,
                                  accelerator_model="A100", accelerator_count=1)]))
        with pytest.raises(PlatformError, match="one accelerator model"):
            self._modify_public(job)

    def test_missing_ownership_rejected(self):
        job = Job(name="j", run_options=RunOptions(
            duration_hours=8, usage_desc="d" * 50, queue_priority_mode="normal",
            ownership="366"))
        spec = ExperimentSpec(name="e", image="img", queue_name="Public-Pool",
                              queue_category="public")
        with pytest.raises(PlatformError, match="needs an approval item"):
            _modify(job, spec, self.LOCATION)

    def test_short_usage_desc_rejected(self):
        job = Job(name="j", run_options=RunOptions(
            duration_hours=8, usage_desc="short", queue_priority_mode="normal",
            ownership="366"))
        with pytest.raises(PlatformError, match="at least 50 non-whitespace characters"):
            self._modify_public(job)

    def test_dedicated_job_drops_template_approval(self):
        experiment = _template_experiment()
        resource = experiment["advanceConfigInfos"][0]["resourceConfigList"][0]
        resource["approvalInfo"] = {"cardCount": 1}
        resource["queuePriorityMode"] = "normal"
        res = _resource(_modify(Job(name="j"), None, None, experiment))
        assert "approvalInfo" not in res
        assert "queuePriorityMode" not in res


class TestMounts:
    """experiment.mounts -> camelCase storageInfo in the modify document."""

    STORAGE = [
        {"directoryType": 5, "accessMode": 1, "userId": 3198,
         "medium": "STORAGE_MEDIUM_FLASH"},
        {"directoryType": 4, "accessMode": 1, "medium": "STORAGE_MEDIUM_FLASH"},
        {"directoryType": 2, "accessMode": 1, "medium": "STORAGE_MEDIUM_FLASH"},
    ]

    def _experiment(self, storage=None):
        experiment = _template_experiment(creatorId=4242)
        if storage is not None:
            experiment["storageInfo"] = storage
        return experiment

    def test_unset_mounts_leave_document_untouched(self):
        document = _modify(Job(name="j"), ExperimentSpec(name="e"),
                           experiment=self._experiment(self.STORAGE))
        assert document["storageInfo"] == self.STORAGE

    def test_drop_and_read_only_keep_platform_fields(self):
        spec = ExperimentSpec.from_dict({"name": "e", "mounts": {"project": False,
                                                                 "projset": "ro"}})
        document = _modify(Job(name="j"), spec, experiment=self._experiment(self.STORAGE))
        assert document["storageInfo"] == [
            {"directoryType": 5, "accessMode": 1, "userId": 3198,
             "medium": "STORAGE_MEDIUM_FLASH"},
            {"directoryType": 2, "accessMode": 0, "medium": "STORAGE_MEDIUM_FLASH"},
        ]

    def test_remount_adds_entries(self):
        # Experiment created with nothing mounted; mounting again needs fresh
        # entries (home gets the creator as userId).
        spec = ExperimentSpec.from_dict({"name": "e", "mounts": {"home": "rw"}})
        document = _modify(Job(name="j"), spec, experiment=self._experiment([]))
        assert document["storageInfo"] == [
            {"directoryType": 5, "accessMode": 1, "userId": 4242},
            {"directoryType": 4, "accessMode": 1},
            {"directoryType": 2, "accessMode": 1},
        ]

    def test_all_unmounted_writes_empty_list(self):
        spec = ExperimentSpec.from_dict({"name": "e", "mounts": {
            "home": False, "project": False, "projset": False}})
        document = _modify(Job(name="j"), spec, experiment=self._experiment(self.STORAGE))
        assert document["storageInfo"] == []


class TestModifyConfigs:
    def _experiment(self):
        return {
            "experimentId": "eid",
            "experimentName": "exp",
            "description": "keep me",
            "advanceConfigInfos": [
                {
                    "configName": "history-1",
                    "confId": "old-conf-1",
                    "command": "old command",
                    "resourceConfigList": [{
                        "priority": "medium",
                        "basicImage": "old-image",
                        "queueName": "old-queue",
                        "roleInfoList": [{
                            "name": "Master",
                            "replicas": 1,
                            "resourceRequestDetail": {},
                        }, {
                            "name": "Worker",
                            "replicas": 9,
                            "resourceRequestDetail": {},
                        }],
                    }],
                },
                {"configName": "history-2", "confId": "old-conf-2"},
            ],
        }

    def test_replaces_entire_config_list_and_reads_once(self):
        client = client_with({"experimentSummaryInfos": [self._experiment()]}, {})
        jobs = [
            Job(
                name="current-a", command="echo a", envs={"A": 1},
                resource_config=ResourceConfig(
                    priority="high", accelerator_count=2,
                    cpu_cores=8, mem_gib=32,
                ),
            ),
            Job(name="current-b", command="echo b"),
        ]

        result = client.modify_configs(jobs, "eid")

        assert result == ["current-a", "current-b"]
        # one detail read, one PUT
        assert len(_opener(client).requests) == 2
        captured = _written(client, 1)
        assert captured["experimentName"] == "exp"
        assert captured["description"] == "keep me"
        configs = captured["advanceConfigInfos"]
        assert [c["configName"] for c in configs] == ["current-a", "current-b"]
        assert all("confId" not in c for c in configs)
        assert configs[0]["command"] == "echo a"
        assert configs[0]["hyperParameter"] == {"A": "1"}
        resource = configs[0]["resourceConfigList"][0]
        assert resource["priority"] == "high"
        assert resource["roleInfoList"][0]["resourceRequestDetail"]["acceleratorCount"] == 2
        assert all(r["name"] != "Worker" for r in resource["roleInfoList"])

    def test_put_envelope(self):
        client = client_with({})
        client.modify_configs([Job(name="only")], "eid",
                              experiment_data=self._experiment())
        request = _opener(client).requests[0]
        assert request.get_method() == "PUT"
        assert request.full_url.endswith("/api/v1/experiment/eid")
        body = json.loads(request.data.decode())
        assert body["experimentId"] == "eid"
        assert [c["configName"] for c in
                body["createExperimentRequest"]["advanceConfigInfos"]] == ["only"]

    def test_uses_supplied_snapshot_without_read(self):
        client = client_with({})
        client.modify_configs([Job(name="only", command="echo only")], "eid",
                              experiment_data=self._experiment())
        assert len(_opener(client).requests) == 1
        captured = _written(client)
        assert [c["configName"] for c in captured["advanceConfigInfos"]] == ["only"]

    def test_job_spec_and_queue_location_are_applied_to_each_config(self):
        client = client_with({})
        spec = ExperimentSpec(
            name="exp", image="new-image", image_region="PRIVATE",
            queue_name="q1", region_name="explicit-region",
        )
        location = {
            "queue_id": "qid", "queue_name": "q1", "quota_id": "quota",
            "cluster_id": "lookup-cluster", "zone_id": "zone",
        }
        client.modify_configs(
            [Job(name="job", command="echo")], "eid", spec=spec,
            queue_locations={job_target(Job(name="job"), spec).location_key: location},
            experiment_data=self._experiment(),
        )
        resource = _written(client)["advanceConfigInfos"][0]["resourceConfigList"][0]
        assert resource["basicImage"] == "new-image"
        assert resource["imageRegion"] == "PRIVATE"
        assert resource["queueId"] == "qid"
        assert resource["queueName"] == "q1"
        assert resource["clusterDisplayName"] == "explicit-region"
        assert resource["zoneId"] == "zone"

    def test_modify_failure_raises_platform_error(self):
        client = client_with(make_http_error(403, {"message": "permission denied"}))
        with pytest.raises(PlatformError, match="permission denied"):
            client.modify_configs([Job(name="job", command="echo")], "eid",
                                  experiment_data=self._experiment())

    @pytest.mark.parametrize("jobs,match", [
        ([], "no jobs"),
        ([Job(name="a"), Job(name="a")], "duplicate job names: a"),
        ([Job(name=" ")], "non-empty name"),
    ])
    def test_invalid_job_sets_rejected(self, jobs, match):
        with pytest.raises(PlatformError, match=match):
            PlatformClient(PlatformAPI(token="t", opener=FakeOpener())).modify_configs(
                jobs, "eid", experiment_data=self._experiment())

    def test_template_required(self):
        with pytest.raises(PlatformError, match="no existing config"):
            PlatformClient(PlatformAPI(token="t", opener=FakeOpener())).modify_configs(
                [Job(name="a")], "eid",
                experiment_data={"experimentId": "eid", "advanceConfigInfos": []})

    def test_public_queue_roles_and_overrides(self):
        job = Job(
            name="public-job", command="echo public",
            resource_config=ResourceConfig(
                queue_name="Public-Pool-H20", queue_category="public",
                roles=[RoleConfig(name="Master", replicas=1, accelerator_count=2,
                                  accelerator_model="H20",
                                  resource_region="ACCELERATOR_SUITE")],
                platform_overrides={"customResourceField": "value"},
            ),
            run_options=RunOptions(duration_hours=2, usage_desc="b" * 50,
                                   queue_priority_mode="normal", ownership="366"),
            platform_overrides={"customConfigField": "value"},
        )
        document = _modify(job, None, {
            "queue_id": "shared-q", "queue_name": "Public-Pool-H20",
            "quota_id": "quota", "shared_quota_id": "shared-quota",
            "cluster_id": "cluster", "zone_id": "zone",
        }, ownerships={"public-job": _ownership()})
        resource = _resource(document)
        assert resource["queueCategory"] == "QUEUE_CATEGORY_PUBLIC"
        assert resource["sharedQuotaId"] == "shared-quota"
        assert resource["clusterId"] == "cluster"
        assert resource["customResourceField"] == "value"
        assert resource["roleInfoList"][0]["resourceRequestDetail"]["acceleratorCount"] == 2
        assert resource["approvalInfo"]["cardCount"] == 2
        assert document["advanceConfigInfos"][0]["customConfigField"] == "value"


class TestRunConfig:
    CONFIG = {"configName": "cfg", "confId": "conf-1", "command": "sleep 1",
              "resourceConfigList": [{"clusterId": "c1", "zoneId": "z1"}]}

    def _document(self):
        return {"experimentId": "eid", "experimentName": "exp",
                "creatorId": "u1", "experimentType": 1,
                "advanceConfigInfos": [self.CONFIG]}

    def test_starts_one_config_and_returns_job_id(self):
        client = client_with({"experimentSummaryInfos": [self._document()]},
                             {"jobId": "11111111-1111-1111-1111-111111111111"})
        job_id = client.run_config("eid", "cfg")
        assert job_id == "11111111-1111-1111-1111-111111111111"
        request = _opener(client).requests[1]
        assert request.get_method() == "POST"
        assert request.full_url.endswith("/api/v1/job")
        body = json.loads(request.data.decode())
        assert body["experimentId"] == "eid"
        assert body["name"] == "exp"
        assert body["jobOrigin"] == "JOB_ORIGIN_CLI"
        assert body["confName"] == "cfg"
        assert [c["configName"] for c in body["advanceConfigInfos"]] == ["cfg"]
        assert request.headers["Airs-cluster-id"] == "c1"
        assert request.headers["Airs-zone-id"] == "z1"

    def test_nested_job_id(self):
        client = client_with({"experimentSummaryInfos": [self._document()]},
                             {"data": {"jobId": "nested-id"}})
        assert client.run_config("eid", "cfg") == "nested-id"

    def test_run_failure_keeps_the_request_id(self):
        client = client_with({"experimentSummaryInfos": [self._document()]},
                             make_http_error(400, {"message": "quota exceeded"}))
        with pytest.raises(PlatformError) as exc_info:
            client.run_config("eid", "cfg")
        sent = _opener(client).requests[1].headers["X-request-id"]
        assert exc_info.value.request_id == sent
        assert "quota exceeded" in str(exc_info.value)
        assert f"[request-id: {sent}]" in str(exc_info.value)

    def test_falls_back_to_job_select(self):
        client = client_with(
            {"experimentSummaryInfos": [self._document()]},
            {},  # start: no job ID in the response
            {"jobInfos": [{"id": "older", "configName": "cfg", "createdTime": "1"},
                          {"id": "newest", "configName": "cfg", "createdTime": "9"},
                          {"id": "other", "configName": "cfg-2", "createdTime": "10"}]},
        )
        assert client.run_config("eid", "cfg") == "newest"

    def test_no_job_id_anywhere_raises(self):
        client = client_with({"experimentSummaryInfos": [self._document()]},
                             {}, {"jobInfos": []})
        with pytest.raises(PlatformError, match="no job ID returned"):
            client.run_config("eid", "cfg")

    def test_start_failure_raises(self):
        client = client_with({"experimentSummaryInfos": [self._document()]},
                             make_http_error(400, {"message": "quota exceeded"}))
        with pytest.raises(PlatformError, match="quota exceeded"):
            client.run_config("eid", "cfg")

    def test_missing_config_lists_names(self):
        client = client_with({"experimentSummaryInfos": [self._document()]},
                             {"experimentSummaryInfos": [self._document()]})
        with pytest.raises(PlatformError, match="'nope' not found.*cfg"):
            client.run_config("eid", "nope")

    def test_reads_back_once_when_the_cached_config_has_no_conf_id(self):
        # After a PUT the cached document has the new names but no confIds;
        # the platform's are picked up with one read-back, then cached.
        sent = {"experimentId": "eid", "experimentName": "exp", "creatorId": "u1",
                "advanceConfigInfos": [
            {"configName": "cfg", "command": "sleep 1", "resourceConfigList": []},
            {"configName": "cfg2", "command": "sleep 2", "resourceConfigList": []}]}
        stored = {"experimentId": "eid", "experimentName": "exp", "creatorId": "u1",
                  "advanceConfigInfos": [
            {"configName": "cfg", "confId": "assigned-1", "command": "sleep 1",
             "resourceConfigList": []},
            {"configName": "cfg2", "confId": "assigned-2", "command": "sleep 2",
             "resourceConfigList": []}]}
        client = client_with({"experimentSummaryInfos": [stored]}, {"jobId": "jid-1"})
        client._experiment_cache["eid"] = sent
        assert client.run_config("eid", "cfg") == "jid-1"
        # one read-back plus the start call
        assert len(_opener(client).requests) == 2
        started = json.loads(_opener(client).requests[1].data.decode())
        assert started["advanceConfigInfos"][0]["confId"] == "assigned-1"
        # the read-back also repairs the cache: the next job needs no read
        client._api._opener.responses.append({"jobId": "jid-2"})
        assert client.run_config("eid", "cfg2") == "jid-2"
        assert len(_opener(client).requests) == 3


class TestRunApproval:
    """The platform drops approvalInfo from the stored config, so starting a
    public job rebuilds it from run_options + the ownership tree."""

    TREE = {"tree": [{
        "id": "1", "name": "部门", "level": "department", "children": [{
            "id": "2", "name": "专项", "level": "special", "children": [{
                "id": "3", "name": "模块", "level": "module", "children": [{
                    "id": "366", "name": "事项", "level": "item", "children": [],
                }],
            }],
        }],
    }]}

    def _document(self, approval=None):
        return {"experimentId": "eid", "experimentName": "exp", "creatorId": "u1",
                "advanceConfigInfos": [{
                    "configName": "cfg", "confId": "conf-1",
                    "resourceConfigList": [{
                        "queueCategory": "QUEUE_CATEGORY_PUBLIC",
                        "queuePriorityMode": approval and "normal",
                        "approvalInfo": approval,
                        "roleInfoList": [{
                            "name": "Master", "replicas": 1,
                            "resourceRequestDetail": {
                                "acceleratorModel": "V100", "acceleratorCount": 2},
                        }],
                    }],
                }]}

    def _options(self):
        return RunOptions(duration_hours=8, usage_desc="d" * 50,
                          queue_priority_mode="normal", ownership="366")

    def _run(self, client, **kwargs):
        client._experiment_cache["eid"] = self._document()
        return client.run_config("eid", "cfg", run_options=self._options(), **kwargs)

    def test_rebuilds_approval_when_the_stored_config_has_none(self):
        client = client_with({"tree": self.TREE["tree"]}, {"jobId": "jid-1"})
        assert self._run(client, queue_category="public") == "jid-1"
        started = json.loads(_opener(client).requests[1].data.decode())
        resource = started["advanceConfigInfos"][0]["resourceConfigList"][0]
        approval = resource["approvalInfo"]
        assert approval["cardCount"] == 2
        assert approval["cardModel"] == "V100"
        assert approval["durationHours"] == 8
        assert approval["ownership"]["itemId"] == "366"
        assert approval["ownership"]["path"] == "部门/专项/模块/事项"
        assert resource["queuePriorityMode"] == "normal"

    def test_reuses_an_approval_already_in_the_config(self):
        client = client_with({"jobId": "jid-1"})
        client._experiment_cache["eid"] = self._document(
            approval={"ownership": {"itemId": "366", "path": "部门/专项/模块/事项"},
                      "cardCount": 2})
        client.run_config("eid", "cfg", run_options=self._options(),
                          queue_category="public")
        # no tree read: the cached config already carries the ownership object
        assert len(_opener(client).requests) == 1

    def test_dedicated_run_drops_the_template_approval(self):
        client = client_with({"jobId": "jid-1"})
        client._experiment_cache["eid"] = self._document(
            approval={"ownership": {"itemId": "366"}})
        client.run_config("eid", "cfg")
        started = json.loads(_opener(client).requests[0].data.decode())
        resource = started["advanceConfigInfos"][0]["resourceConfigList"][0]
        assert "approvalInfo" not in resource
        assert "queuePriorityMode" not in resource

    def test_unknown_ownership_fails_before_starting(self):
        client = client_with({"tree": []})
        with pytest.raises(PlatformError, match="unknown ownership item"):
            self._run(client, queue_category="public")


class TestRemoveConfigs:
    def test_removes_named_configs_only(self):
        client = client_with(
            {"experimentSummaryInfos": [{"experimentId": "eid", "advanceConfigInfos": [
                {"configName": "a"}, {"configName": "b"}, {"configName": "c"}]}]},
            {})
        client.remove_configs("eid", {"a", "c"})
        captured = _written(client, 1)
        assert [c["configName"] for c in captured["advanceConfigInfos"]] == ["b"]

    def test_no_match_no_write(self):
        client = client_with({"experimentSummaryInfos": [
            {"experimentId": "eid", "advanceConfigInfos": [{"configName": "a"}]}]})
        client.remove_configs("eid", {"zzz"})
        assert len(_opener(client).requests) == 1

    def test_write_failure_is_swallowed(self):
        client = client_with(
            {"experimentSummaryInfos": [{"experimentId": "eid",
                                         "advanceConfigInfos": [{"configName": "a"}]}]},
            make_http_error(500, {"message": "boom"}))
        client.remove_configs("eid", {"a"})  # best effort


class TestFindExperiment:
    def test_finds_by_exact_name(self):
        client = client_with({"experimentSummaryInfos": [
            {"experimentId": "eid-1", "experimentName": "my-exp"}]})
        exp = client.find_experiment("my-exp")
        assert exp["experimentId"] == "eid-1"
        request = _opener(client).requests[0]
        assert request.full_url.endswith("/api/v1/experiment/select")
        assert json.loads(request.data.decode())["name"] == "my-exp"

    def test_fuzzy_name_mismatch_returns_none(self):
        # The platform's name filter is fuzzy; jrun matches exactly.
        client = client_with({"experimentSummaryInfos": [
            {"experimentId": "eid-1", "experimentName": "my-exp-2"}]})
        assert client.find_experiment("my-exp") is None

    def test_finds_by_uuid(self):
        eid = "c347c52e-5772-4cfc-b03b-cf3b0499f79e"
        client = client_with({"experimentSummaryInfos": [
            {"experimentId": eid, "advanceConfigInfos": []}]})
        assert client.find_experiment(eid)["experimentId"] == eid
        body = json.loads(_opener(client).requests[0].data.decode())
        assert body["experimentId"] == eid

    def test_not_found_returns_none(self):
        client = client_with({"experimentSummaryInfos": []})
        assert client.find_experiment("missing") is None

    def test_read_failure_returns_none(self):
        client = client_with(make_http_error(403, {"message": "forbidden"}))
        assert client.find_experiment("exp") is None

    def test_by_name_caches_detail_for_submit(self):
        client = client_with({"experimentSummaryInfos": [
            {"experimentId": "eid-1", "experimentName": "my-exp",
             "advanceConfigInfos": []}]})
        client.find_experiment("my-exp")
        client.get_experiment("eid-1")
        assert len(_opener(client).requests) == 1


class TestContext:
    def test_set_context_clears_experiment_cache(self):
        row = {"experimentId": "eid", "advanceConfigInfos": []}
        client = client_with({"experimentSummaryInfos": [row]},
                             {"experimentSummaryInfos": [row]})
        client.set_context("p1", "ps1")
        client.get_experiment("eid")
        client.set_context("p2", "ps2")  # experiment lookups are project-scoped
        client.get_experiment("eid")
        requests = _opener(client).requests
        assert len(requests) == 2
        assert requests[1].headers["Airs-proj-id"] == "p2"
        assert requests[1].headers["Airs-projset-id"] == "ps2"
        assert client.context == ("p2", "ps2")

    def test_context_is_sent_on_every_call(self):
        client = client_with({"jobInfos": []})
        client.get_job_info("j1")
        headers = _opener(client).requests[0].headers
        assert headers["Airs-proj-id"] == "p1"
        assert headers["Airs-projset-id"] == "ps1"


class TestStopAndCancel:
    """job stop -> POST /job/cancel, job cancel -> POST /job/archive."""

    def test_job_stop_posts_cancel(self):
        client = client_with({})
        client.job_stop("j1")
        request = _opener(client).requests[0]
        assert request.get_method() == "POST"
        assert request.full_url.endswith("/api/v1/job/cancel")
        body = json.loads(request.data.decode())
        assert body["jobIds"] == ["j1"]
        # airsctl's gateway envelope: token + project context in the body
        assert body["header"]["context"] == {"projId": "p1", "projsetId": "ps1"}
        assert body["header"]["token"] == "test-token"
        assert body["header"]["trace"]["id"]

    def test_job_cancel_posts_archive(self):
        client = client_with({})
        client.job_cancel("j1")
        request = _opener(client).requests[0]
        assert request.get_method() == "POST"
        assert request.full_url.endswith("/api/v1/job/archive")
        assert json.loads(request.data.decode())["jobIds"] == ["j1"]

    def test_stop_failure_raises_platform_error(self):
        client = client_with(make_http_error(400, {"message": "job not found"}))
        with pytest.raises(PlatformError, match="job not found"):
            client.job_stop("j1")

    def test_stop_failure_keeps_the_request_id(self):
        client = client_with(make_http_error(400, {"message": "job not found"}))
        with pytest.raises(PlatformError) as exc_info:
            client.job_stop("j1")
        sent = _opener(client).requests[0].headers["X-request-id"]
        assert exc_info.value.request_id == sent
        assert f"[request-id: {sent}]" in str(exc_info.value)
        assert str(exc_info.value).count("request-id") == 1

    def test_archive_failure_raises_platform_error(self):
        client = client_with(make_http_error(400, {"message": "job is running"}))
        with pytest.raises(PlatformError, match="job is running"):
            client.job_cancel("j1")

    @pytest.mark.parametrize("method, message", [
        ("job_stop", "job stop"), ("job_cancel", "job cancel")])
    def test_empty_id_rejected(self, method, message):
        client = client_with()
        with pytest.raises(PlatformError, match=message):
            getattr(client, method)("")
        assert _opener(client).requests == []
