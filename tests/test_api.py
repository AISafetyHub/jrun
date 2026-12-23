import json
import re

import pytest

from jrun.api import (
    PlatformAPI,
    filter_queues,
    idle_pool_resources,
    job_queue_category,
    queue_location_info,
    save_auth,
    shared_waiting_ahead,
    with_project_context,
)
from jrun.errors import ApiError
from jrun.jiuding.enums import JobState
from tests.http_fakes import FakeOpener, make_http_error


# Sample row adapted from the queue/select API doc.
SAMPLE_QUEUE = {
    "id": "ef1017d7-59ad-4f00-9cac-a21bdf677973",
    "name": "jiuding_airs1_h100",
    "quotaId": "8273b556-2773-4ba3-8bef-a1bcdfdcd0c3",
    "projId": "b121aae3-2198-4c91-9e72-355aa5a0e050",
    "projsetId": "a8b8f665-03ed-4d6a-9b2e-2cb236a59d83",
    "quotaDetailList": [
        {"resourceDetail": {"acceleratorModel": "J1_ADV_H1-SXM4-80GB", "acceleratorCount": 8}}
    ],
    "usedQuota": {
        "computing": {
            "J1_ADV_H1-SXM4-80GB": {"total": {"high": 8}, "used": {}},
            "cpu": {"total": {"high": 160}, "used": {}},
            "memory": {"total": {"high": 1800}, "used": {}},
        }
    },
    "zoneId": "0922cfc7-8710-4c6d-9660-c9dd448ad1ac",
    "clusterId": "cb363735-bf90-47c3-9d7f-49f4965cbb27",
    "quotaInfoList": [
        {
            "clusterName": "sz2-calc1",
            "clusterDisplayName": "北京上庄",
            "zoneQuotaInfoList": [
                {"zoneId": "0922cfc7-8710-4c6d-9660-c9dd448ad1ac",
                 "zoneName": "sz2-calc1-zonea", "zoneDisplayName": "可用区A"}
            ],
        }
    ],
}


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    monkeypatch.delenv("AIRS_AK", raising=False)
    monkeypatch.delenv("AIRS_SK", raising=False)
    monkeypatch.delenv("JRUN_API_BASE", raising=False)


class TestQueues:
    def test_list_queues(self):
        opener = FakeOpener({"token": "t"},
                            {"queueSummaryInfos": [SAMPLE_QUEUE]})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        queues = api.list_queues(proj_id="p1", projset_id="ps1")

        assert queues == [SAMPLE_QUEUE]
        request = opener.requests[1]
        body = json.loads(request.data.decode())
        assert body["projId"] == "p1"
        assert body["projsetId"] == "ps1"
        assert "queueId" not in body
        assert request.headers["Airs-proj-id"] == "p1"
        assert request.headers["Airs-projset-id"] == "ps1"

    def test_list_queues_without_projset_queries_joined_projsets(self):
        # queue/select 403s without projset context; the fallback queries each
        # joined projset and merges the results.
        projsets = {"items": [
            {"projsetInfo": {"id": "ps-1", "name": "safety"}},
            {"projsetInfo": {"id": "ps-2", "name": "other"}},
        ]}
        opener = FakeOpener({"token": "t"}, projsets,
                            {"queueSummaryInfos": [SAMPLE_QUEUE]},
                            {"queueSummaryInfos": [{"name": "q2"}]})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        queues = api.list_queues()

        assert queues == [SAMPLE_QUEUE, {"name": "q2"}]
        projset_req = opener.requests[1]
        assert projset_req.full_url.endswith("/api/v1/projsets/select-joined")
        for req, psid in zip(opener.requests[2:], ("ps-1", "ps-2")):
            body = json.loads(req.data.decode())
            assert body["projsetId"] == psid
            assert req.headers["Airs-projset-id"] == psid

    def test_list_queues_joined_projsets_cached(self):
        projsets = {"items": [{"projsetInfo": {"id": "ps-1"}}]}
        opener = FakeOpener({"token": "t"}, projsets,
                            {"queueSummaryInfos": []}, {"queueSummaryInfos": []})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        api.list_queues()
        api.list_queues()
        projset_reqs = [r for r in opener.requests
                        if r.full_url.endswith("/projsets/select-joined")]
        assert len(projset_reqs) == 1

    def test_list_queues_no_joined_projset_raises(self):
        opener = FakeOpener({"token": "t"}, {"items": []})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        with pytest.raises(ApiError, match="no joined projset"):
            api.list_queues()

    def test_find_queue(self):
        projsets = {"items": [{"projsetInfo": {"id": "ps-1"}}]}
        opener = FakeOpener({"token": "t"}, projsets,
                            {"queueSummaryInfos": [SAMPLE_QUEUE]})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        assert api.find_queue("jiuding_airs1_h100") == SAMPLE_QUEUE

        opener2 = FakeOpener({"token": "t"},
                             {"queueSummaryInfos": [SAMPLE_QUEUE]})
        api2 = PlatformAPI(opener=opener2, ak="ak", sk="sk")
        assert api2.find_queue("nope", projset_id="ps1") is None

    def test_find_queue_resolves_names_and_rejects_ambiguous_location(self):
        rows = [
            {**SAMPLE_QUEUE, "name": "same", "projName": "project",
             "projsetName": "set", "clusterDisplayName": "region-a",
             "zoneDisplayName": "zone-a", "quotaInfoList": []},
            {**SAMPLE_QUEUE, "name": "same", "projName": "project",
             "projsetName": "set", "clusterDisplayName": "region-b",
             "zoneDisplayName": "zone-b", "zoneId": "zone-b", "quotaInfoList": []},
        ]
        opener = FakeOpener({"token": "t"},
                            {"items": [{"projsetInfo": {"id": "ps", "name": "set"}}]},
                            {"queueSummaryInfos": rows},
                            {"queueSummaryInfos": rows})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        with pytest.raises(ValueError, match="multiple locations"):
            api.find_queue("same", project_set_name="set", project_name="project")

        opener = FakeOpener({"token": "t"},
                            {"items": [{"projsetInfo": {"id": "ps", "name": "set"}}]},
                            {"queueSummaryInfos": rows},
                            {"queueSummaryInfos": rows})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        result = api.find_queue(
            "same", project_set_name="set", project_name="project",
            region_name="region-b", zone_name="zone-b",
        )
        assert result["zoneId"] == "zone-b"


class TestQueueFreeResources:
    def test_empty_used_means_all_free(self):
        rows = PlatformAPI.queue_free_resources(SAMPLE_QUEUE)
        assert rows == [{"model": "J1_ADV_H1-SXM4-80GB", "total": 8, "used": 0, "free": 8}]

    def test_used_summed_across_quota_priorities(self):
        queue = {
            "usedQuota": {
                "computing": {
                    "A100": {
                        "total": {"high": 8, "medium": 8},
                        "used": {"high": 3, "medium": 2},
                    },
                }
            }
        }
        rows = PlatformAPI.queue_free_resources(queue)
        assert rows == [{"model": "A100", "total": 16, "used": 5, "free": 11}]

    def test_preemptible_low_usage_is_not_counted(self):
        # Seen on a real dedicated queue (2026-12-15): low jobs are preemptible
        # and have no quota, so counting them gave TOTAL 56 / USED 57 / FREE -1.
        queue = {
            "usedQuota": {
                "computing": {
                    "NVIDIA_A100-SXM4-40GB": {
                        "total": {"high": 56, "medium": 0},
                        "used": {"high": 53, "low": 4},
                    },
                }
            }
        }
        rows = PlatformAPI.queue_free_resources(queue)
        assert rows == [{"model": "NVIDIA_A100-SXM4-40GB",
                         "total": 56, "used": 53, "free": 3}]

    def test_over_quota_within_counted_priorities_stays_negative(self):
        queue = {"usedQuota": {"computing": {
            "A100": {"total": {"high": 8}, "used": {"high": 9, "low": 4}}}}}
        rows = PlatformAPI.queue_free_resources(queue)
        assert rows[0]["used"] == 9 and rows[0]["free"] == -1

    def test_no_quota_returns_empty(self):
        assert PlatformAPI.queue_free_resources({}) == []

    def test_shared_queue_resources(self):
        queue = {
            "acceleratorModel": "H20",
            "quota": {"acceleratorCount": 8},
            "used": {"acceleratorCount": 3},
        }
        assert PlatformAPI.queue_free_resources(queue) == [
            {"model": "H20", "total": 8, "used": 3, "free": 5}
        ]


class TestSharedQueues:
    def test_list_shared_queues_and_counts(self):
        counts = {"paging": {"total": 1}, "items": [{
            "queue": {"queueId": "shared-q", "name": "Public-Pool-H20",
                      "acceleratorModel": "H20", "quotaId": "quota",
                      "sharedQuotaId": "shared-quota"},
            "runningCount": 2,
        }]}
        opener = FakeOpener({"token": "t"}, counts, counts)
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        rows = api.list_shared_queues(proj_id="p", projset_id="ps", queue_category="public")
        assert rows[0]["name"] == "Public-Pool-H20"
        assert rows[0]["queueCategory"] == "QUEUE_CATEGORY_PUBLIC"
        assert opener.requests[1].full_url.endswith("/api/v1/shared-queue/job-count")
        job_counts = api.list_shared_queue_job_counts(
            proj_id="p", projset_id="ps", queue_category="public"
        )
        assert job_counts[0]["runningCount"] == 2

    def test_shared_location_and_limits(self):
        queue = {
            "queueId": "shared-q", "name": "Public-Pool-H20",
            "quotaId": "quota", "sharedQuotaId": "shared-quota",
            "acceleratorModel": "H20", "clusterId": "cluster",
            "zoneId": "zone", "clusterDisplayName": "cluster-name",
            "zoneDisplayName": "zone-name", "queueCategory": "QUEUE_CATEGORY_IDLE",
        }
        location = queue_location_info(queue)
        assert location["queue_id"] == "shared-q"
        assert location["shared_quota_id"] == "shared-quota"
        assert location["queue_category"] == "QUEUE_CATEGORY_IDLE"


class TestQueueLocationInfo:
    def test_extracts_fields(self):
        location = queue_location_info(SAMPLE_QUEUE)
        assert location["queue_id"] == "ef1017d7-59ad-4f00-9cac-a21bdf677973"
        assert location["queue_name"] == "jiuding_airs1_h100"
        assert location["quota_id"] == "8273b556-2773-4ba3-8bef-a1bcdfdcd0c3"
        assert location["cluster_id"] == "cb363735-bf90-47c3-9d7f-49f4965cbb27"
        assert location["zone_id"] == "0922cfc7-8710-4c6d-9660-c9dd448ad1ac"
        assert location["region_name"] == "北京上庄"
        assert location["zone_name"] == "可用区A"
        assert location["accelerator_model"] == "J1_ADV_H1-SXM4-80GB"
        assert location["proj_id"] == "b121aae3-2198-4c91-9e72-355aa5a0e050"


class TestCreateExperiment:
    USERINFO = {"data": {"id": "319832320808853520", "realName": "Test User"}}

    def test_body_and_response(self):
        opener = FakeOpener({"token": "t"}, self.USERINFO, {"experimentId": "eid-new"})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        exp_id = api.create_experiment(
            name="my-exp", queue=SAMPLE_QUEUE,
            image="harbor.x/pytorch:23.08", description="desc",
        )

        assert exp_id == "eid-new"
        request = opener.requests[2]
        assert request.full_url.endswith("/api/v1/experiment")
        body = json.loads(request.data.decode())
        assert body["name"] == "my-exp"
        assert body["description"] == "desc"
        assert body["projId"] == SAMPLE_QUEUE["projId"]
        assert body["projsetId"] == SAMPLE_QUEUE["projsetId"]
        # creatorId is a required int64 proto field, resolved from userinfo
        assert body["creatorId"] == "319832320808853520"
        assert body["creator"] == "Test User"
        # No mounts configured: the platform's three default directories, rw.
        assert body["storageInfo"] == [
            {"directoryType": 5, "accessMode": 1},
            {"directoryType": 4, "accessMode": 1},
            {"directoryType": 2, "accessMode": 1},
        ]

        configs = body["advanceConfigInfos"]
        assert len(configs) == 1
        resource = configs[0]["resourceConfigList"][0]
        assert resource["queueId"] == SAMPLE_QUEUE["id"]
        assert resource["queueName"] == SAMPLE_QUEUE["name"]
        assert resource["quotaId"] == SAMPLE_QUEUE["quotaId"]
        assert resource["basicImage"] == "harbor.x/pytorch:23.08"
        assert resource["imageRegion"] == "PUBLIC"
        assert resource["clusterId"] == SAMPLE_QUEUE["clusterId"]
        assert resource["zoneId"] == SAMPLE_QUEUE["zoneId"]
        assert resource["clusterDisplayName"] == "北京上庄"
        detail = resource["roleInfoList"][0]["resourceRequestDetail"]
        assert detail["acceleratorModel"] == "J1_ADV_H1-SXM4-80GB"

        assert request.headers["Airs-cluster-id"] == SAMPLE_QUEUE["clusterId"]
        assert request.headers["Airs-zone-id"] == SAMPLE_QUEUE["zoneId"]

    def test_explicit_proj_ids_override_queue(self):
        opener = FakeOpener({"token": "t"}, self.USERINFO, {"experimentId": "eid"})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        api.create_experiment(name="e", queue=SAMPLE_QUEUE, image="img",
                              proj_id="p-x", projset_id="ps-x")
        body = json.loads(opener.requests[2].data.decode())
        assert body["projId"] == "p-x"
        assert body["projsetId"] == "ps-x"

    def test_nested_data_response(self):
        opener = FakeOpener({"token": "t"}, self.USERINFO,
                            {"data": {"experimentId": "eid-nested"}})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        assert api.create_experiment(name="e", queue=SAMPLE_QUEUE, image="i") == "eid-nested"

    def test_missing_id_raises(self):
        opener = FakeOpener({"token": "t"}, self.USERINFO, {"unexpected": True})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        with pytest.raises(ApiError, match="no experimentId"):
            api.create_experiment(name="e", queue=SAMPLE_QUEUE, image="i")

    def test_missing_user_id_raises(self):
        opener = FakeOpener({"token": "t"}, {"data": {"realName": "No Id"}})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        with pytest.raises(ApiError, match="no user id"):
            api.create_experiment(name="e", queue=SAMPLE_QUEUE, image="i")

    def test_image_region_override(self):
        opener = FakeOpener({"token": "t"}, self.USERINFO, {"experimentId": "eid"})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        api.create_experiment(name="e", queue=SAMPLE_QUEUE, image="img",
                              image_region="PRIVATE")
        body = json.loads(opener.requests[2].data.decode())
        resource = body["advanceConfigInfos"][0]["resourceConfigList"][0]
        assert resource["imageRegion"] == "PRIVATE"


    @pytest.mark.parametrize("mounts, expected", [
        ({"project": False, "projset": "ro"},
         [{"directoryType": 5, "accessMode": 1}, {"directoryType": 2, "accessMode": 0}]),
        # All unmounted must send an empty list, not fall back to the defaults.
        ({"home": False, "project": False, "projset": False}, []),
    ])
    def test_mounts_become_storage_info(self, mounts, expected):
        opener = FakeOpener({"token": "t"}, self.USERINFO, {"experimentId": "eid"})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        api.create_experiment(name="e", queue=SAMPLE_QUEUE, image="img", mounts=mounts)
        assert json.loads(opener.requests[2].data.decode())["storageInfo"] == expected


class TestJobSnapshots:
    def test_filters_in_body(self):
        items = [{"jobId": "j1", "stateName": "Running", "acceleratorUtil": 0.5}]
        opener = FakeOpener({"token": "t"}, {"items": items})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        result = api.job_snapshots(proj_id="p1", projset_id="ps1", cluster_ids=["c1"],
                                   zone_ids=["z1"], owner="me")

        assert result == items
        body = json.loads(opener.requests[1].data.decode())
        assert body["clusterIds"] == ["c1"]
        assert body["zoneIds"] == ["z1"]
        assert body["ownerName"] == "me"
        assert body["projId"] == "p1"
        assert body["projsetId"] == "ps1"

    def test_defaults_to_first_joined_projset(self):
        # job-snapshots/select 403s without projset context; fall back to the
        # account's first joined projset.
        projsets = {"items": [{"projsetInfo": {"id": "ps-auto"}}]}
        opener = FakeOpener({"token": "t"}, projsets, {"items": [{"jobId": "j1"}]})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        assert api.job_snapshots() == [{"jobId": "j1"}]
        body = json.loads(opener.requests[2].data.decode())
        assert body["projsetId"] == "ps-auto"
        assert opener.requests[2].headers["Airs-projset-id"] == "ps-auto"

    def test_job_snapshots_all_paginates(self):
        page1 = [{"jobId": f"j{i}"} for i in range(3)]
        page2 = [{"jobId": "j-last"}]
        opener = FakeOpener({"token": "t"}, {"items": page1}, {"items": page2})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        result = api.job_snapshots_all(projset_id="ps1", page_size=3)

        assert [i["jobId"] for i in result] == ["j0", "j1", "j2", "j-last"]
        assert len(opener.requests) == 3  # one token exchange + two pages
        page2_body = json.loads(opener.requests[2].data.decode())
        assert page2_body["paging"]["page"] == 2

    def test_job_snapshots_all_stops_on_short_page(self):
        opener = FakeOpener({"token": "t"}, {"items": [{"jobId": "j1"}]})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        assert len(api.job_snapshots_all(projset_id="ps1", page_size=100)) == 1
        assert len(opener.requests) == 2  # no second page requested


class TestSaveAuth:
    def test_writes_file_with_owner_only_permissions(self, tmp_path):
        path = save_auth("ak", "sk", path=tmp_path / "auth.json")
        assert json.loads(path.read_text()) == {"ak": "ak", "sk": "sk"}
        assert (path.stat().st_mode & 0o777) == 0o600

    def test_creates_parent_dirs(self, tmp_path):
        path = save_auth("ak", "sk", path=tmp_path / "sub" / "dir" / "auth.json")
        assert path.exists()


class TestExperimentJobs:
    def test_body_shape(self):
        items = [{"id": "j1", "configName": "c1", "status": "Running"}]
        opener = FakeOpener({"token": "t"}, {"jobInfos": items})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        assert api.experiment_jobs("eid-1") == items
        request = opener.requests[1]
        assert request.full_url.endswith("/api/v1/job/select")
        body = json.loads(request.data.decode())
        assert body["experimentId"] == "eid-1"
        assert body["experimentType"] == 1
        assert body["archiveType"] == "ACTIVE_TYPE"
        assert body["paging"] == {"page": 1, "pageSize": 100, "sort": "", "order": ""}
        assert request.headers["Airs-token"] == "t"

    def test_proj_headers_passed(self):
        opener = FakeOpener({"token": "t"}, {"jobInfos": []})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        api.experiment_jobs("eid-1", proj_id="p1", projset_id="ps1")
        request = opener.requests[1]
        assert request.headers["Airs-proj-id"] == "p1"
        assert request.headers["Airs-projset-id"] == "ps1"

    def test_missing_jobinfos_returns_empty(self):
        opener = FakeOpener({"token": "t"}, {"unexpected": True})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        assert api.experiment_jobs("eid-1") == []

    def test_all_paginates_until_short_page(self):
        page1 = [{"id": f"j{i}"} for i in range(2)]
        page2 = [{"id": "j-last"}]
        opener = FakeOpener({"token": "t"}, {"jobInfos": page1}, {"jobInfos": page2})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        result = api.experiment_jobs_all("eid-1", page_size=2, projset_id="ps1")

        assert [j["id"] for j in result] == ["j0", "j1", "j-last"]
        assert len(opener.requests) == 3  # one token exchange + two pages
        page2_body = json.loads(opener.requests[2].data.decode())
        assert page2_body["paging"]["page"] == 2

    def test_all_stops_on_short_first_page(self):
        opener = FakeOpener({"token": "t"}, {"jobInfos": [{"id": "j1"}]})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        assert len(api.experiment_jobs_all("eid-1", page_size=100, projset_id="ps1")) == 1
        assert len(opener.requests) == 2  # no second page requested


class TestDeleteExperiment:
    USERINFO = {"data": {"id": "319832320808853520"}}

    def test_body_shape(self):
        opener = FakeOpener({"token": "t"}, self.USERINFO, {"code": "ok"})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        api.delete_experiment("eid-1", "my-exp", projset_id="ps1")

        request = opener.requests[2]
        assert request.full_url.endswith("/api/v1/experiment/delete")
        body = json.loads(request.data.decode())
        assert body["experimentItems"] == [
            {"experimentId": "eid-1", "experimentName": "my-exp",
             "creatorId": "319832320808853520", "archive": 1}
        ]

    def test_proj_headers_passed(self):
        opener = FakeOpener({"token": "t"}, self.USERINFO, {"code": "ok"})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        api.delete_experiment("eid-1", "my-exp", proj_id="p1", projset_id="ps1")
        request = opener.requests[2]
        assert request.headers["Airs-proj-id"] == "p1"
        assert request.headers["Airs-projset-id"] == "ps1"

    def test_missing_user_id_raises(self):
        opener = FakeOpener({"token": "t"}, {"data": {"realName": "No Id"}})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")
        with pytest.raises(ApiError, match="no user id"):
            api.delete_experiment("eid-1", "my-exp")

    def test_default_projset_fallback(self):
        projsets = {"items": [{"projsetInfo": {"id": "ps-auto"}}]}
        opener = FakeOpener({"token": "t"}, self.USERINFO, projsets, {"code": "ok"})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        api.delete_experiment("eid-1", "my-exp")

        request = opener.requests[3]
        assert request.full_url.endswith("/api/v1/experiment/delete")
        assert request.headers["Airs-projset-id"] == "ps-auto"


class TestExperimentJobsProjsetFallback:
    PROJSETS = {"items": [
        {"projsetInfo": {"id": "ps-1"}},
        {"projsetInfo": {"id": "ps-2"}},
    ]}

    def test_probes_joined_projsets_until_one_succeeds(self):
        jobs = [{"id": "j1", "status": "Running"}]
        opener = FakeOpener(
            {"token": "t"},
            self.PROJSETS,
            make_http_error(403, {"message": "permission denied"}),  # ps-1 probe
            {"jobInfos": [{"id": "probe"}]},                          # ps-2 probe
            {"jobInfos": jobs},                                       # page 1
        )
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        result = api.experiment_jobs_all("eid-1")

        assert result == jobs
        probe2 = json.loads(opener.requests[3].data.decode())
        assert probe2["paging"]["pageSize"] == 1  # probe is a minimal page
        # the real page-1 query reuses the winning projset
        page1_request = opener.requests[4]
        assert page1_request.headers["Airs-projset-id"] == "ps-2"
        assert json.loads(page1_request.data.decode())["paging"]["page"] == 1

    def test_all_projsets_403_raises_last_error(self):
        opener = FakeOpener(
            {"token": "t"},
            self.PROJSETS,
            make_http_error(403, {"message": "denied-1"}),
            make_http_error(403, {"message": "denied-2"}),
        )
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        with pytest.raises(ApiError, match="denied-2"):
            api.experiment_jobs_all("eid-1")

    def test_non_403_probe_error_raises_immediately(self):
        opener = FakeOpener(
            {"token": "t"},
            self.PROJSETS,
            make_http_error(500, {"message": "boom"}),
        )
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        with pytest.raises(ApiError, match="boom"):
            api.experiment_jobs_all("eid-1")
        assert len(opener.requests) == 3  # no further projsets probed

    def test_explicit_projset_skips_probing(self):
        opener = FakeOpener({"token": "t"}, {"jobInfos": [{"id": "j1"}]})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        assert api.experiment_jobs_all("eid-1", projset_id="ps-x") == [{"id": "j1"}]
        assert len(opener.requests) == 2  # token + single page, no select-joined

    def test_no_joined_projset_raises(self):
        opener = FakeOpener({"token": "t"}, {"items": []})
        api = PlatformAPI(opener=opener, ak="ak", sk="sk")

        with pytest.raises(ApiError, match="no joined projset"):
            api.experiment_jobs_all("eid-1")


def _authed(*responses):
    opener = FakeOpener(*responses)
    api = PlatformAPI(opener=opener)
    api._token = "tok"
    return api, opener


def _body(request):
    return json.loads(request.data.decode())


PROJSETS = {"items": [{"projsetInfo": {"id": "ps-1", "name": "baai-safety"}},
                      {"projsetInfo": {"id": "ps-2", "name": "other"}}]}


class TestSharedQueueEndpoints:
    def test_list_shared_queues_unwraps_and_tags_category(self):
        api, opener = _authed({"items": [
            {"queue": {"id": "q1", "name": "Public-Pool-A"}},
            {"queue": {"id": "q2", "name": "Public-Pool-B"}},
            {"runningCount": 2},
        ]})
        rows = api.list_shared_queues(projset_id="ps-1", queue_category="idle")
        assert [r["name"] for r in rows] == ["Public-Pool-A", "Public-Pool-B"]
        assert all(r["queueCategory"] == "QUEUE_CATEGORY_IDLE" for r in rows)
        body = _body(opener.requests[0])
        assert body["queueCategory"] == "QUEUE_CATEGORY_IDLE"
        assert body["projsetId"] == "ps-1"

    def test_list_shared_queues_without_projset_uses_default_projset(self):
        # job-count takes one projset (the first joined one), not a per-projset
        # loop like the old list call.
        api, opener = _authed(
            PROJSETS,
            {"items": [{"queue": {"queueId": "q1", "name": "Public-Pool-A"}}]},
        )
        rows = api.list_shared_queues(queue_category="public")
        assert [r["name"] for r in rows] == ["Public-Pool-A"]
        assert _body(opener.requests[1])["projsetId"] == "ps-1"
        assert opener.requests[1].full_url.endswith("/api/v1/shared-queue/job-count")

    def test_list_shared_queues_without_category_merges_public_and_idle(self):
        api, opener = _authed(
            {"items": [{"queue": {"queueId": "q1", "name": "Public-Pool-A"}}]},
            {"items": [{"queue": {"queueId": "q1", "name": "Public-Pool-A"}},
                       {"queue": {"queueId": "q2", "name": "Idle-Only-Pool"}}]},
        )
        rows = api.list_shared_queues(projset_id="ps-1")
        assert [r["name"] for r in rows] == ["Public-Pool-A", "Idle-Only-Pool"]
        assert [r["queueCategory"] for r in rows] == [
            "QUEUE_CATEGORY_PUBLIC", "QUEUE_CATEGORY_IDLE"]
        assert [_body(r)["queueCategory"] for r in opener.requests] == [
            "QUEUE_CATEGORY_PUBLIC", "QUEUE_CATEGORY_IDLE"]

    def test_list_shared_queues_all_pools_skips_projset_scoping(self):
        # --all: one unscoped request, no select-joined probing first.
        api, opener = _authed({"sharedQueues": [
            {"queueId": "q1", "name": "Public-Pool-A"},
            {"queueId": "q9", "name": "Other-Projset-Pool"},
        ]})
        rows = api.list_shared_queues(queue_category="public", all_pools=True)
        assert [r["name"] for r in rows] == ["Public-Pool-A", "Other-Projset-Pool"]
        assert len(opener.requests) == 1  # no select-joined probing
        assert "projsetId" not in _body(opener.requests[0])

    def test_list_shared_queues_all_pools_ignores_explicit_projset(self):
        api, opener = _authed({"sharedQueues": [{"queueId": "q9", "name": "Foreign"}]})
        rows = api.list_shared_queues(projset_id="ps-1", all_pools=True)
        assert [r["name"] for r in rows] == ["Foreign"]
        assert "projsetId" not in _body(opener.requests[0])

    def test_list_shared_queues_no_joined_projset_falls_back_unscoped(self):
        api, opener = _authed({"items": []},
                              {"items": [{"queue": {"queueId": "q1", "name": "P"}}]},
                              {"items": []})
        assert [r["name"] for r in api.list_shared_queues()] == ["P"]
        assert "projsetId" not in _body(opener.requests[1])

    def test_job_counts_default_projset_and_body(self):
        api, opener = _authed(PROJSETS, {"items": [{"runningCount": 2}]})
        rows = api.list_shared_queue_job_counts(queue_category="public")
        assert rows == [{"runningCount": 2}]
        body = _body(opener.requests[1])
        assert body["projsetId"] == "ps-1"
        assert body["queueCategory"] == "QUEUE_CATEGORY_PUBLIC"
        assert body["onlyQueueing"] is False

    def test_shared_queue_limits_parses_ints(self):
        api, opener = _authed(PROJSETS, {"items": [
            {"configKey": "max_jobs_per_projset", "configValue": "4"},
            {"configKey": "note", "configValue": "text"},
            {"configValue": "ignored"},
        ]})
        assert api.shared_queue_limits() == {"max_jobs_per_projset": 4, "note": "text"}
        assert _body(opener.requests[1])["projsetId"] == "ps-1"

    def test_find_queue_shared_uses_shared_list(self):
        api, opener = _authed({"items": [{"projsetInfo": {"id": "ps-1"}}]},
                              {"items": [{"queue": {"id": "q1", "name": "Public-Pool-A"}}]})
        queue = api.find_queue("Public-Pool-A", queue_category="public")
        assert queue["id"] == "q1"
        assert opener.requests[1].full_url.endswith("/api/v1/shared-queue/job-count")
        assert _body(opener.requests[1])["projsetId"] == "ps-1"


class TestWaitingCounts:
    def test_queue_waiting_count_body_and_total(self):
        api, opener = _authed({"paging": {"page": 1, "pageSize": 1, "total": 4},
                               "jobInfos": [{"id": "j"}]})
        assert api.queue_waiting_count("q-1", proj_id="p", projset_id="ps") == 4
        request = opener.requests[0]
        assert request.full_url.endswith("/api/v1/job/select")
        body = _body(request)
        assert body["queueId"] == "q-1"
        assert body["job_state"] == [0]  # Pending only; Scheduling holds quota
        assert body["experimentType"] == 1
        assert body["paging"]["pageSize"] == 1
        assert request.headers["Airs-projset-id"] == "ps"

    def test_queue_waiting_count_without_paging_counts_rows(self):
        api, _ = _authed({"jobInfos": [{"id": "a"}, {"id": "b"}]})
        assert api.queue_waiting_count("q-1", projset_id="ps") == 2

    def test_shared_waiting_counts_all_projsets(self):
        api, opener = _authed(
            # Public A100 as measured 2026-12-03: 9 running, 1 Pending,
            # 1 Scheduling -> only the Pending job waits.
            {"items": [{"queue": {"queueId": "a100"}, "jobCount": 11, "queueingCount": 1,
                        "approvingCount": 0, "runningCount": 9},
                       {"queue": {"queueId": "h100"}, "jobCount": 10, "queueingCount": 2,
                        "approvingCount": 4, "runningCount": 3}]},
            # Idle V100: 2 running + 1 Scheduling, nothing Pending -> 0 waiting.
            {"items": [{"queue": {"id": "v100"}, "jobCount": 3, "queueingCount": 0,
                        "runningCount": 2}]},
        )
        counts = api.shared_waiting_counts(projset_id="ps")
        assert counts == {("QUEUE_CATEGORY_PUBLIC", "a100"): 1,
                          ("QUEUE_CATEGORY_PUBLIC", "h100"): 2,
                          ("QUEUE_CATEGORY_IDLE", "v100"): 0}
        for request, category in zip(opener.requests, ("PUBLIC", "IDLE")):
            body = _body(request)
            assert body["allProjsets"] is True
            assert body["queueCategory"] == "QUEUE_CATEGORY_" + category

    def test_queue_waiting_jobs_reads_pending_rows(self):
        api, opener = _authed({"jobInfos": [{"totalAcceleratorCount": 4},
                                            {"totalAcceleratorCount": 8}]})
        jobs = api.queue_waiting_jobs("q-1", projset_id="ps")
        assert [j["totalAcceleratorCount"] for j in jobs] == [4, 8]
        body = _body(opener.requests[0])
        assert body["queueId"] == "q-1"
        assert body["job_state"] == [0]

    def test_dedicated_waiting_jobs_drops_preemptible_low(self):
        api, opener = _authed({"jobInfos": [
            {"priority": "low", "totalAcceleratorCount": 8},
            {"priority": "high", "totalAcceleratorCount": 4},
            {"priority": "medium", "totalAcceleratorCount": 2},
            {"totalAcceleratorCount": 1},
        ]})
        jobs = api.dedicated_waiting_jobs("q-1", projset_id="ps")
        assert [j["totalAcceleratorCount"] for j in jobs] == [4, 2, 1]
        body = _body(opener.requests[0])
        assert body["queueId"] == "q-1"
        assert body["job_state"] == [0]

    def test_shared_waiting_cards_sums_each_category(self):
        api, opener = _authed({"jobInfos": [
            {"queueCategory": "QUEUE_CATEGORY_PUBLIC", "totalAcceleratorCount": 32},
            {"queueCategory": "QUEUE_CATEGORY_IDLE", "totalAcceleratorCount": 8},
            {"queueCategory": "QUEUE_CATEGORY_PUBLIC", "totalAcceleratorCount": 16},
        ]})
        cards = api.shared_waiting_cards({("QUEUE_CATEGORY_PUBLIC", "a100"): 2,
                                          ("QUEUE_CATEGORY_IDLE", "h100"): 0})
        assert cards == {("QUEUE_CATEGORY_PUBLIC", "a100"): 48,
                         ("QUEUE_CATEGORY_IDLE", "h100"): 0}
        # The pool with nothing waiting costs no request.
        assert len(opener.requests) == 1

    def test_shared_waiting_ahead_counts_only_its_own_mode(self):
        # Idle jobs may run on any card of the cluster, so waiting public jobs
        # do not hold them up (2026-12-15); each mode waits behind itself.
        counts = {("QUEUE_CATEGORY_PUBLIC", "q"): 2, ("QUEUE_CATEGORY_IDLE", "q"): 5}
        assert shared_waiting_ahead(counts, "public", "q") == 2
        assert shared_waiting_ahead(counts, "QUEUE_CATEGORY_IDLE", "q") == 5
        assert shared_waiting_ahead(counts, "idle", "q") == 5
        assert shared_waiting_ahead(counts, "public", "other") == 0
        assert shared_waiting_ahead(None, "public", "q") is None

    def test_queue_jobs_states_and_pagination(self):
        api, opener = _authed({"jobInfos": [{"id": "a"}, {"id": "b"}]},
                              {"jobInfos": [{"id": "c"}]})
        jobs = api.queue_jobs("q-1", JobState.HOLDING, page_size=2)
        assert [j["id"] for j in jobs] == ["a", "b", "c"]
        bodies = [_body(r) for r in opener.requests]
        assert [b["paging"]["page"] for b in bodies] == [1, 2]
        assert bodies[0]["job_state"] == [1, 5, 6]

    def test_shared_idle_used_cards_sums_idle_holding_rows(self):
        # Public-Pool-Nvidia-A100 on 2026-12-15: idle 13 Running (39 cards) and
        # 1 Scheduling (8) next to public jobs; only the idle rows count.
        api, opener = _authed(
            {"jobInfos": [
                {"queueCategory": "QUEUE_CATEGORY_IDLE", "totalAcceleratorCount": 39},
                {"queueCategory": "QUEUE_CATEGORY_PUBLIC", "totalAcceleratorCount": 272},
                {"queueCategory": "QUEUE_CATEGORY_IDLE", "totalAcceleratorCount": 8},
            ]},
            {"jobInfos": []},
        )
        assert api.shared_idle_used_cards(["a100", "v100", "a100", None]) == {
            "a100": 47, "v100": 0}
        assert len(opener.requests) == 2  # one read per distinct pool
        body = _body(opener.requests[0])
        assert body["queueId"] == "a100"
        assert body["job_state"] == list(JobState.HOLDING) == [1, 5, 6]
        # Read across all project sets, like the shared pool's FIFO.
        assert "Airs-projset-id" not in opener.requests[0].headers

    def test_idle_pool_resources_has_no_total_or_free(self):
        pool = {"acceleratorModel": "H100", "quota": {"acceleratorCount": 424},
                "used": {"acceleratorCount": 400}}
        assert idle_pool_resources(pool, 58) == [
            {"model": "H100", "total": None, "used": 58, "free": None}]
        assert idle_pool_resources(pool, None)[0]["used"] is None


class TestQueueCategories:
    def test_queue_kinds_merges_dedicated_and_shared(self):
        api, opener = _authed(
            {"queueSummaryInfos": [{"id": "ded-1", "name": "q1"}]},
            {"items": [{"queue": {"queueId": "shared-1", "name": "Public-Pool"}}]},
            {"items": [{"queue": {"queueId": "shared-1", "name": "Public-Pool"}},
                       {"queue": {"queueId": "idle-only", "name": "Idle-Pool"}}]},
        )
        assert api.queue_kinds(projset_id="ps") == {"ded-1": "dedicated",
                                                   "shared-1": "shared",
                                                   "idle-only": "shared"}
        # Shared pools are read from job-count, once per mode.
        shared = [_body(r) for r in opener.requests
                  if r.full_url.endswith("/api/v1/shared-queue/job-count")]
        assert [b["queueCategory"] for b in shared] == [
            "QUEUE_CATEGORY_PUBLIC", "QUEUE_CATEGORY_IDLE"]

    def test_queue_kinds_propagates_api_errors(self):
        api, _ = _authed(make_http_error(403, {"message": "denied"}))
        with pytest.raises(ApiError):
            api.queue_kinds(projset_id="ps")

    def test_job_category_prefers_the_job_row_field(self):
        row = {"queueCategory": "QUEUE_CATEGORY_IDLE", "queueId": "ded-1",
               "priority": "high"}
        assert job_queue_category(row, {"ded-1": "dedicated"}) == "idle"

    def test_job_category_from_queue_kind_and_priority(self):
        kinds = {"ded-1": "dedicated", "shared-1": "shared"}
        assert job_queue_category({"queueId": "ded-1", "priority": "high"}, kinds) \
            == "dedicated"
        assert job_queue_category({"queueId": "shared-1", "priority": "high"}, kinds) \
            == "public"
        assert job_queue_category({"queueId": "shared-1", "priority": "low"}, kinds) \
            == "idle"

    def test_job_category_unknown_shared_mode_is_shared(self):
        kinds = {"shared-1": "shared"}
        assert job_queue_category({"queueId": "shared-1", "priority": "medium"}, kinds) \
            == "shared"
        assert job_queue_category({"queueId": "shared-1"}, kinds) == "shared"

    def test_job_category_unknown_queue_is_dash(self):
        assert job_queue_category({"queueId": "other", "priority": "high"},
                                  {"ded-1": "dedicated"}) == "-"
        assert job_queue_category({}, None) == "-"


class TestResolveProjectContext:
    def test_no_names(self):
        api, opener = _authed()
        assert api.resolve_project_context() == (None, None)
        assert opener.requests == []

    def test_project_set_name_only(self):
        api, _ = _authed(PROJSETS)
        assert api.resolve_project_context("baai-safety") == (None, "ps-1")

    def test_unknown_project_set_lists_available(self):
        api, _ = _authed(PROJSETS)
        with pytest.raises(ValueError, match="available: baai-safety, other"):
            api.resolve_project_context("nope")

    def test_project_name_resolved_from_queue_rows(self):
        api, _ = _authed(PROJSETS, {"queueSummaryInfos": [
            {"name": "q", "projName": "research", "projsetName": "baai-safety",
             "projId": "p-9", "projsetId": "ps-1"},
        ]})
        assert api.resolve_project_context("baai-safety", "research") == ("p-9", "ps-1")

    def test_unknown_project_name_raises(self):
        api, _ = _authed(PROJSETS, {"queueSummaryInfos": [
            {"name": "q", "projName": "research", "projId": "p", "projsetId": "ps-1"}]})
        with pytest.raises(ValueError, match="project_name 'nope' not found"):
            api.resolve_project_context("baai-safety", "nope")


class TestPlacementHelpers:
    def test_list_category_queues_dispatch(self):
        api, opener = _authed({"items": [{"queue": {"id": "q1", "name": "S"}}]},
                              {"queueSummaryInfos": [{"id": "d1", "name": "D"}]})
        assert [q["name"] for q in api.list_category_queues("idle", projset_id="ps")] == ["S"]
        assert [q["name"] for q in api.list_category_queues(None, projset_id="ps")] == ["D"]
        assert opener.requests[0].full_url.endswith("/api/v1/shared-queue/job-count")
        assert opener.requests[1].full_url.endswith("/queue/select")

    def test_shared_queue_budgets(self):
        api, opener = _authed(
            {"items": [{"configKey": "max_jobs_per_projset", "configValue": "4"},
                       {"configKey": "max_idle_jobs_per_projset", "configValue": "5"}]},
            {"items": [{"queue": {"queueId": "q1", "name": "P1"},
                        "runningCount": 2, "queueingCount": 1},
                       {"queue": {"queueId": "q2", "name": "P2"},
                        "runningCount": 0}]},
            {"items": [{"queue": {"queueId": "q3", "name": "I1"}, "runningCount": 7}]},
        )
        assert api.shared_queue_budgets(projset_id="ps") == {
            ("QUEUE_CATEGORY_PUBLIC", "P1"): 1,
            ("QUEUE_CATEGORY_PUBLIC", "P2"): 4,
            ("QUEUE_CATEGORY_IDLE", "I1"): 0,
        }
        assert _body(opener.requests[1])["queueCategory"] == "QUEUE_CATEGORY_PUBLIC"
        assert _body(opener.requests[2])["queueCategory"] == "QUEUE_CATEGORY_IDLE"

    def test_shared_queue_budgets_are_per_queue(self):
        # The limit is a per-queue config: a busy pool must not eat the slots
        # of an idle one in the same project set.
        api, opener = _authed(
            {"items": [{"configKey": "max_idle_jobs_per_projset", "configValue": "5"}]},
            {"items": [{"queue": {"queueId": "q1", "name": "BUSY"}, "runningCount": 5},
                       {"queue": {"queueId": "q2", "name": "FREE"}, "runningCount": 0}]},
        )
        budgets = api.shared_queue_budgets(projset_id="ps")
        assert budgets[("QUEUE_CATEGORY_IDLE", "BUSY")] == 0
        assert budgets[("QUEUE_CATEGORY_IDLE", "FREE")] == 5
        assert {category for category, _ in budgets} == {"QUEUE_CATEGORY_IDLE"}
        assert len(opener.requests) == 2  # public has no limit: no job-count call

    def test_shared_queue_budgets_without_limits_are_unlimited(self):
        api, opener = _authed({"items": []})
        assert api.shared_queue_budgets(projset_id="ps") == {}
        assert len(opener.requests) == 1  # no job-count calls needed

    def test_filter_queues(self):
        rows = [
            {"name": "a", "projsetName": "ps", "projName": "p", "clusterDisplayName": "r1",
             "zoneDisplayName": "z1"},
            {"name": "b", "projsetName": "other", "projName": "p", "clusterDisplayName": "r1"},
            {"name": "c", "projsetName": "ps", "projName": "p", "clusterDisplayName": "r2"},
        ]
        assert [q["name"] for q in filter_queues(rows, project_set_name="ps")] == ["a", "c"]
        assert [q["name"] for q in filter_queues(rows, region_name="r1", zone_name="z1")] == ["a"]
        # Shared pools carry no project names: project filters do not drop them.
        shared = [{"name": "s", "clusterDisplayName": "r1"}]
        assert filter_queues(shared, project_set_name="ps", project_name="p") == shared

    def test_with_project_context_fills_only_missing(self):
        queue = with_project_context({"projId": "own"}, "p1", "ps1", "proj", "set")
        assert queue == {"projId": "own", "projsetId": "ps1", "projName": "proj",
                         "projsetName": "set"}


class TestWhoami:
    def test_normalized_identity_and_projsets(self):
        opener = FakeOpener(
            {"data": {"id": 42, "alias": "intern1", "realName": "R", "identityType": "院外",
                      "disabledTime": "0"}},
            {"items": [{"projsetInfo": {"id": "ps-1", "name": "baai-safety", "x": 1}}]})
        info = PlatformAPI(opener=opener, token="tok").whoami()
        assert info == {"id": "42", "alias": "intern1", "real_name": "R",
                        "identity_type": "院外", "active": True,
                        "projsets": [{"id": "ps-1", "name": "baai-safety"}]}
        # the given token is used as-is (no exchange)
        assert opener.requests[0].headers["Airs-token"] == "tok"

    def test_disabled_account(self):
        opener = FakeOpener({"data": {"id": "1", "disabledTime": "1764000000"}}, {"items": []})
        assert PlatformAPI(opener=opener, token="t").whoami()["active"] is False

    def test_missing_id(self):
        opener = FakeOpener({"data": {}})
        with pytest.raises(ApiError, match="no user id"):
            PlatformAPI(opener=opener, token="t").whoami()


SAMPLE_TREE = {
    "departmentName": "Dept",
    "levels": [
        {"level": "department", "title": "部门", "depth": 1},
        {"level": "special", "title": "专项", "depth": 2},
        {"level": "module", "title": "模块", "depth": 3},
        {"level": "item", "title": "事项", "depth": 4},
    ],
    "total": 1,
    "tree": [
        {"id": "1", "parentId": "0", "level": "department", "name": "Dept",
         "path": "/1/", "children": [
             {"id": "2", "parentId": "1", "level": "special", "name": "Spec",
              "path": "/1/2/", "children": [
                  {"id": "3", "parentId": "2", "level": "module", "name": "Mod",
                   "path": "/1/2/3/", "children": [
                       {"id": "4", "parentId": "3", "level": "item",
                        "name": "Item A", "path": "/1/2/3/4/",
                        "owner": "someone", "dueDate": "2027-01-01",
                        "children": []},
                   ]},
                  {"id": "5", "parentId": "2", "level": "module",
                   "name": "EmptyMod", "path": "/1/2/5/", "children": []},
              ]},
         ]},
    ],
}


class TestOwnership:
    def test_tree_is_projset_scoped_and_cached(self):
        api, opener = _authed(SAMPLE_TREE)
        api.ownership_items(projset_id="ps-1")
        api.ownership_items(projset_id="ps-1")
        assert len(opener.requests) == 1
        request = opener.requests[0]
        assert request.full_url.endswith("/api/v1/approval/project-ownership/tree")
        assert request.headers["Airs-projset-id"] == "ps-1"

    def test_items_use_name_path_and_only_items_are_selectable(self):
        api, _ = _authed(SAMPLE_TREE)
        items = api.ownership_items(projset_id="ps-1")
        assert [item["item_id"] for item in items] == ["4"]
        assert items[0]["path"] == "Dept/Spec/Mod/Item A"
        assert items[0]["id_path"] == "/1/2/3/4/"
        assert items[0]["due_date"] == "2027-01-01"

    def test_resolve_returns_approval_ownership_object(self):
        api, _ = _authed(SAMPLE_TREE)
        assert api.resolve_ownership("4", projset_id="ps-1") == {
            "itemId": "4", "department": "Dept", "special": "Spec",
            "module": "Mod", "item": "Item A", "path": "Dept/Spec/Mod/Item A",
        }

    def test_unknown_item_lists_available(self):
        api, _ = _authed(SAMPLE_TREE)
        with pytest.raises(ValueError, match="unknown ownership item '999'.*4 Dept/Spec/Mod/Item A"):
            api.resolve_ownership("999", projset_id="ps-1")


class TestExperimentEndpoints:
    DOC = {"experimentId": "e1", "experimentName": "exp", "advanceConfigInfos": []}

    def test_get_experiment_returns_the_matching_document(self):
        api, opener = _authed({"experimentSummaryInfos": [self.DOC],
                               "paging": {"total": 1}})
        assert api.get_experiment("e1", projset_id="ps-1") == self.DOC
        body = _body(opener.requests[0])
        assert body["experimentId"] == "e1"
        assert body["paging"]["pageSize"] == 1

    def test_get_experiment_ignores_other_rows(self):
        api, _ = _authed({"experimentSummaryInfos": [{"experimentId": "other"}]})
        assert api.get_experiment("e1", projset_id="ps-1") is None

    def test_find_by_name_filters_fuzzy_server_results(self):
        api, _ = _authed({"experimentSummaryInfos": [
            {"experimentId": "a", "experimentName": "exp-h100"},
            {"experimentId": "b", "experimentName": "exp"},
        ]})
        assert api.find_experiment_by_name("exp", projset_id="ps-1")["experimentId"] == "b"
        api2, _ = _authed({"experimentSummaryInfos": [
            {"experimentId": "a", "experimentName": "exp-h100"}]})
        assert api2.find_experiment_by_name("exp", projset_id="ps-1") is None

    def test_update_experiment_puts_full_document(self):
        api, opener = _authed({"ok": True})
        api.update_experiment("e1", {"experimentId": "e1", "name": "n"},
                              projset_id="ps-1")
        request = opener.requests[0]
        assert request.get_method() == "PUT"
        assert request.full_url.endswith("/api/v1/experiment/e1")
        assert _body(request) == {"experimentId": "e1",
                                  "createExperimentRequest": {"experimentId": "e1",
                                                              "name": "n"}}

    def test_update_experiment_sends_the_required_name(self):
        # Regression: experiment/select returns experimentName, but the PUT
        # request requires name (length >= 1); without it the platform
        # answers 500 "invalid CreateExperimentRequest.Name".
        api, opener = _authed({"ok": True})
        api.update_experiment("e1", {"experimentId": "e1", "experimentName": "exp"},
                              projset_id="ps-1")
        document = _body(opener.requests[0])["createExperimentRequest"]
        assert document["name"] == "exp"
        assert document["experimentName"] == "exp"

    def test_start_job_posts_the_job_body(self):
        # airsctl job run: POST /job with the experiment identity, exactly one
        # config, and jobOrigin JOB_ORIGIN_CLI (without it the platform tries
        # to create an experiment and rejects the duplicate name).
        api, opener = _authed({"jobId": "j1"})
        document = {"experimentId": "e1", "experimentName": "exp",
                    "experimentType": 1, "creatorId": "u1", "projId": "p1",
                    "projsetId": "ps-1", "nativeCluster": "default-cluster",
                    "restartPolicy": "Never", "trainFrame": "PyTorch",
                    "storageInfo": [{"directoryType": 5}], "nameSpace": "airs"}
        config = {"configName": "c", "confId": "conf-1", "command": "echo"}
        api.start_job(document, config, projset_id="ps-1")
        request = opener.requests[0]
        assert request.get_method() == "POST"
        assert request.full_url.endswith("/api/v1/job")
        body = _body(request)
        assert body["experimentId"] == "e1"
        assert body["name"] == "exp"
        assert body["jobOrigin"] == "JOB_ORIGIN_CLI"
        assert body["confId"] == "conf-1"
        assert body["confName"] == "c"
        assert body["creatorId"] == body["experimentOwnerId"] == "u1"
        assert body["advanceConfigInfos"] == [config]
        assert body["header"]["context"]["projsetId"] == "ps-1"


class TestJobActionTraceId:
    """One id per call: the HTTP header and the gRPC envelope trace.id agree."""

    DOCUMENT = {"experimentId": "e1", "experimentName": "exp", "creatorId": "u1",
                "projId": "p1", "projsetId": "ps-1"}

    def _id(self, opener):
        request = opener.requests[0]
        trace_id = _body(request)["header"]["trace"]["id"]
        assert request.headers["X-request-id"] == trace_id
        assert re.fullmatch(r"[0-9a-f]{32}", trace_id)
        return trace_id

    def test_cancel_job_header_matches_trace_id(self):
        api, opener = _authed({})
        api.cancel_job("j1", projset_id="ps-1")
        self._id(opener)

    def test_archive_job_header_matches_trace_id(self):
        api, opener = _authed({})
        api.archive_job("j1", projset_id="ps-1")
        request = opener.requests[0]
        assert request.full_url.endswith("/api/v1/job/archive")
        self._id(opener)

    def test_start_job_header_matches_trace_id(self):
        api, opener = _authed({"jobId": "j1"})
        api.start_job(self.DOCUMENT, {"configName": "c"}, projset_id="ps-1")
        request = opener.requests[0]
        assert request.full_url.endswith("/api/v1/job")
        self._id(opener)

    def test_action_ids_are_fresh_per_call(self):
        api, opener = _authed({}, {})
        api.cancel_job("j1", projset_id="ps-1")
        first = self._id(opener)
        api.cancel_job("j1", projset_id="ps-1")
        second = _body(opener.requests[1])["header"]["trace"]["id"]
        assert first != second

    def test_action_accepts_a_caller_supplied_id(self):
        api, opener = _authed({})
        api.cancel_job("j1", projset_id="ps-1", request_id="rid-1")
        request = opener.requests[0]
        assert _body(request)["header"]["trace"]["id"] == "rid-1"
        assert request.headers["X-request-id"] == "rid-1"

    def test_job_action_body_requires_the_id(self):
        api, _ = _authed()
        with pytest.raises(TypeError):
            api._job_action_body([], None, "ps-1")

    def test_job_info_uses_job_id_filter(self):
        api, opener = _authed({"jobInfos": [{"id": "j1", "status": "Running"}]})
        assert api.job_info("j1", projset_id="ps-1")["status"] == "Running"
        assert _body(opener.requests[0])["jobId"] == "j1"
