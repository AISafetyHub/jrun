"""Auto queue placement (queue_name: auto)."""

import pytest

from jrun.api import PlatformAPI
from jrun.errors import ApiError, ConfigError
from jrun.models import (ExperimentSpec, Job, ResourceConfig, RoleConfig,
                         job_target)
from jrun.placement import QUEUE, START, WAIT, place_auto_jobs

A100 = "NVIDIA_A100-SXM4-40GB"
V100 = "NVIDIA_V100-PCIE-32GB"


def dedicated_row(name, model, total, used, qid=None, region="北京-大兴", zone="可用区A",
                  strategy=0):
    """queue/select row (usedQuota form); strategy 0 = FIFO, 1 = Traverse, 2 = Smart."""
    return {
        "id": qid or f"id-{name}", "name": name, "projsetName": "ps", "projName": "p",
        "projId": "p1", "projsetId": "ps1", "scheduleStrategy": strategy,
        "usedQuota": {"computing": {model: {"total": {"high": total},
                                            "used": {"high": used}}}},
        "quotaInfoList": [{"clusterDisplayName": region,
                           "zoneQuotaInfoList": [{"zoneDisplayName": zone}]}],
    }


def shared_row(name, model, total, used, qid=None, region="北京-大兴", zone="可用区A"):
    """shared-queue/list row (quota/used form)."""
    return {
        "id": qid or f"id-{name}", "name": name, "acceleratorModel": model,
        "quota": {"acceleratorCount": total}, "used": {"acceleratorCount": used},
        "clusterDisplayName": region, "zoneDisplayName": zone,
    }


class FakeAPI:
    def __init__(self, dedicated=(), shared=(), budgets=None, waiting=None,
                 split_waiting=None, waiting_error=False, waiting_cards=None,
                 shared_cards=None, extra_waiting=None):
        self.dedicated = list(dedicated)
        self.shared = list(shared)
        self.budgets = budgets if budgets is not None else {}
        self.waiting = waiting or {}                # queue_id -> waiting jobs
        self.waiting_cards = waiting_cards or {}    # queue_id -> cards they need
        self.split_waiting = split_waiting or {}  # (category, queue_id) -> waiting
        self.shared_cards = shared_cards or {}      # (category, queue_id) -> cards
        self.waiting_error = waiting_error
        self.extra_waiting = extra_waiting or {}    # queue_id -> extra Pending rows
        self.list_calls = []
        self.budget_calls = 0
        self.waiting_calls = []
        self.shared_waiting_calls = 0
        self.shared_cards_calls = 0

    def resolve_project_context(self, project_set_name=None, project_name=None):
        return ("p1", "ps1") if project_set_name else (None, None)

    def ownership_items(self, proj_id=None, projset_id=None):
        return [{"item_id": "366", "department": "d", "special": "s",
                 "module": "m", "item": "i", "path": "d/s/m/i"}]

    def list_category_queues(self, category, proj_id=None, projset_id=None):
        self.list_calls.append(category)
        return self.dedicated if category == "QUEUE_CATEGORY_DEDICATED" else self.shared

    def shared_queue_budgets(self, proj_id=None, projset_id=None):
        self.budget_calls += 1
        return dict(self.budgets)

    # The real filter (drops preemptible low jobs) on top of the fake rows.
    dedicated_waiting_jobs = PlatformAPI.dedicated_waiting_jobs

    def queue_waiting_jobs(self, queue_id, proj_id=None, projset_id=None):
        self.waiting_calls.append(queue_id)
        if self.waiting_error:
            raise ApiError("job/select", 403, "forbidden")
        count = self.waiting.get(queue_id, 0)
        cards = self.waiting_cards.get(queue_id, count)   # default: 1 card each
        base = ([{"totalAcceleratorCount": cards}]
                + [{"totalAcceleratorCount": 0}] * (count - 1)) if count else []
        return base + list(self.extra_waiting.get(queue_id, []))

    def shared_waiting(self, proj_id=None, projset_id=None):
        self.shared_waiting_calls += 1
        if self.waiting_error:
            raise ApiError("job/select", 500, "boom")
        counts = dict(self.split_waiting)
        return counts, {key: self.shared_cards.get(key, value)
                        for key, value in counts.items()}


def auto_job(name, models=A100, counts=1, category="public", roles=None, **rc):
    return Job(name=name, resource_config=ResourceConfig(
        queue_name="auto", queue_category=category,
        accelerator_model=models, accelerator_count=counts, roles=roles, **rc))


def place(api, jobs, spec=None):
    placement, queues = place_auto_jobs(api, jobs, spec)
    return placement, queues, {a.job.name: a for a in placement.assignments}


class TestPreference:
    @pytest.mark.parametrize("rank", range(4))
    def test_service_order(self, rank):
        a800 = "LC_NVIDIA_A800-SXM4-80GB"
        api = FakeAPI(
            dedicated=[dedicated_row("D", A100, 1, int(rank > 0)),
                       dedicated_row("unlisted", a800, 8, 0)],
            shared=[shared_row("A8", a800, 8, 0), shared_row("A1", A100, 8, 0),
                    shared_row("V", V100, 8, 0)],
            budgets={(IDL, "A8"): int(rank <= 1), (IDL, "A1"): int(rank <= 2),
                     (IDL, "V"): 1})
        job = auto_job("service", [A100, a800, A100, V100], 1,
                       category=["dedicated", "idle", "idle", "idle"])
        _, _, placed = place(api, [job])
        assert placed["service"].candidate.queue_name == ["D", "A8", "A1", "V"][rank]
        assert placed["service"].status == START
        assert len(api.list_calls) == 2

    def test_inherited_categories_must_match_before_lookup(self):
        api = FakeAPI()
        spec = ExperimentSpec(name="e", queue_category=["idle", "idle", "dedicated"])
        with pytest.raises(ValueError, match="queue_category.*length"):
            place(api, [auto_job("j", [A100, V100], 1, category=None)], spec)
        assert api.list_calls == []

    def test_no_cross_product_even_when_queued(self):
        api = FakeAPI(dedicated=[dedicated_row("wrong", V100, 8, 0)],
                      shared=[shared_row("wrong2", A100, 8, 0)])
        with pytest.raises(ConfigError):
            place(api, [auto_job("j", [A100, V100], [1, 2],
                                 category=["dedicated", "idle"])])

    def test_pair_order_then_fallback_when_full(self):
        api = FakeAPI(shared=[shared_row("A", A100, 8, 0), shared_row("V", V100, 16, 0)])
        jobs = [auto_job(f"j{i}", [A100, V100], [4, 8]) for i in range(3)]
        _, _, by_name = place(api, jobs)
        assert [by_name[n].candidate.queue_name for n in ("j0", "j1", "j2")] == ["A", "A", "V"]
        assert by_name["j2"].count == 8
        assert all(a.status == START for a in by_name.values())

    def test_category_order(self):
        api = FakeAPI(dedicated=[dedicated_row("D", A100, 4, 0)],
                      shared=[shared_row("S", A100, 16, 0)])
        jobs = [auto_job(f"j{i}", A100, 4, category=["dedicated", "public"]) for i in range(2)]
        _, _, by_name = place(api, jobs)
        assert by_name["j0"].candidate.queue_name == "D"
        assert by_name["j1"].candidate.queue_name == "S"
        assert by_name["j1"].candidate.category == "QUEUE_CATEGORY_PUBLIC"

    def test_most_free_queue_first_within_same_preference(self):
        api = FakeAPI(shared=[shared_row("small", A100, 8, 6), shared_row("big", A100, 32, 0)])
        _, _, by_name = place(api, [auto_job("j", A100, 1)])
        assert by_name["j"].candidate.queue_name == "big"

    def test_model_match_is_case_insensitive_and_uses_platform_spelling(self):
        api = FakeAPI(shared=[shared_row("A", A100, 8, 0)])
        _, _, by_name = place(api, [auto_job("j", A100.lower(), 1)])
        assert by_name["j"].model == A100


class TestCapacity:
    def test_public_and_idle_share_one_pool(self):
        # Idle ignores the free-card count (the platform's used figure does not
        # count idle usage), so it only holds back when cards are queued ahead.
        api = FakeAPI(shared=[shared_row("S", A100, 8, 0)])
        jobs = [auto_job(f"j{i}", A100, 8, category=["public", "idle"]) for i in range(2)]
        _, _, by_name = place(api, jobs)
        assert by_name["j0"].status == START
        assert by_name["j1"].candidate.category == "QUEUE_CATEGORY_IDLE"
        assert by_name["j1"].status == START

    def test_idle_ignores_free_cards(self):
        # Nothing free on paper, nothing waiting ahead: the idle job goes out and
        # waits on the platform until the pool idles.
        api = FakeAPI(shared=[shared_row("S", A100, 8, 8)])
        _, _, by_name = place(api, [auto_job("j", A100, 4, category="idle")])
        assert by_name["j"].status == START

    def test_idle_is_not_bounded_by_the_public_quota_total(self):
        # A pool whose public quota is 0 (or below the job) still runs idle jobs
        # on the cluster's cards; the public quota total does not bound idle.
        api = FakeAPI(shared=[shared_row("S", A100, 0, 0)])
        _, _, by_name = place(api, [auto_job("j", A100, 16, category="idle")])
        assert by_name["j"].status == START
        with pytest.raises(ConfigError):
            place(FakeAPI(shared=[shared_row("S", A100, 0, 0)]),
                  [auto_job("p", A100, 16, category="public")])

    def test_idle_start_leaves_the_public_free_cards(self):
        # 8 public cards free: an idle start first must not take them from the
        # public job placed after it in the same batch.
        api = FakeAPI(shared=[shared_row("S", A100, 16, 8)])
        jobs = [auto_job("i", A100, 8, category="idle"),
                auto_job("p", A100, 8, category="public")]
        _, _, by_name = place(api, jobs)
        assert by_name["i"].status == START
        assert by_name["p"].status == START

    def test_budget_is_per_mode(self):
        api = FakeAPI(shared=[shared_row("S", A100, 32, 0)],
                      budgets={("QUEUE_CATEGORY_PUBLIC", "S"): 1,
                               ("QUEUE_CATEGORY_IDLE", "S"): 1})
        jobs = [auto_job(f"j{i}", A100, 1, category=["public", "idle"]) for i in range(3)]
        placement, _, by_name = place(api, jobs)
        assert by_name["j0"].candidate.category == "QUEUE_CATEGORY_PUBLIC"
        assert by_name["j1"].candidate.category == "QUEUE_CATEGORY_IDLE"
        assert by_name["j2"].status == WAIT
        assert placement.deferred == {"j2"}

    def test_a_full_queue_does_not_consume_another_queues_slots(self):
        # The limit is per shared queue: 5 jobs running on A must not stop a
        # job from starting on V in the same project set.
        api = FakeAPI(shared=[shared_row("A", A100, 8, 0), shared_row("V", V100, 16, 0)],
                      budgets={("QUEUE_CATEGORY_IDLE", "A"): 0,
                               ("QUEUE_CATEGORY_IDLE", "V"): 5})
        _, _, by_name = place(api, [auto_job("j", [A100, V100], 1, category="idle")])
        assert by_name["j"].candidate.queue_name == "V"
        assert by_name["j"].status == START

    def test_unlimited_budget(self):
        api = FakeAPI(shared=[shared_row("S", A100, 32, 0)], budgets={})
        placement, _, _ = place(api, [auto_job(f"j{i}", A100, 1) for i in range(10)])
        assert placement.counts() == {START: 10, QUEUE: 0, WAIT: 0}

    def test_cards_scale_with_role_replicas(self):
        api = FakeAPI(shared=[shared_row("S", A100, 16, 10)])
        roles = [RoleConfig(name="Master"), RoleConfig(name="Worker", replicas=1)]
        _, _, by_name = place(api, [auto_job("j", A100, 4, roles=roles)])
        assert by_name["j"].cards == 8
        assert by_name["j"].status == QUEUE  # only 6 free

    def test_queue_too_small_is_never_used(self):
        api = FakeAPI(dedicated=[dedicated_row("empty", A100, 0, 0)],
                      shared=[shared_row("S", A100, 8, 8)])
        _, _, by_name = place(api, [auto_job("j", A100, 4, category=["dedicated", "public"])])
        assert by_name["j"].candidate.queue_name == "S"


class TestOverflow:
    def test_overflow_prefers_dedicated(self):
        api = FakeAPI(dedicated=[dedicated_row("D", A100, 8, 8)],
                      shared=[shared_row("S", A100, 8, 8)])
        _, _, by_name = place(api, [auto_job("j", A100, 4, category=["public", "dedicated"])])
        assert by_name["j"].candidate.queue_name == "D"
        assert by_name["j"].status == QUEUE

    def test_shared_only_queues_while_slots_remain_then_waits(self):
        api = FakeAPI(shared=[shared_row("S", A100, 8, 8)],
                      budgets={("QUEUE_CATEGORY_PUBLIC", "S"): 1,
                               ("QUEUE_CATEGORY_IDLE", "S"): 0})
        jobs = [auto_job(f"j{i}", A100, 4, category=["public", "idle"]) for i in range(2)]
        placement, _, by_name = place(api, jobs)
        assert (by_name["j0"].status, by_name["j1"].status) == (QUEUE, WAIT)
        assert by_name["j1"].candidate.queue_name == "S"


class TestCandidates:
    def test_no_candidate_lists_available_models(self):
        api = FakeAPI(shared=[shared_row("V", V100, 16, 0)])
        with pytest.raises(ConfigError, match=f"no public queue offers {A100} x1.*{V100}"):
            place(api, [auto_job("j", A100, 1)])

    def test_location_filters_apply(self):
        api = FakeAPI(shared=[shared_row("far", A100, 64, 0, region="北京-亦庄"),
                              shared_row("near", A100, 8, 0)])
        _, _, by_name = place(api, [auto_job("j", A100, 1, region_name="北京-大兴")])
        assert by_name["j"].candidate.queue_name == "near"

    def test_queries_once_per_context_and_category(self):
        api = FakeAPI(shared=[shared_row("S", A100, 64, 0)])
        place(api, [auto_job(f"j{i}", A100, 1, category=["public", "idle"]) for i in range(5)])
        assert sorted(api.list_calls) == ["QUEUE_CATEGORY_IDLE", "QUEUE_CATEGORY_PUBLIC"]
        assert api.budget_calls == 1

    def test_non_auto_jobs_untouched(self):
        api = FakeAPI()
        job = Job(name="fixed", resource_config=ResourceConfig(queue_name="Q"))
        placement, queues = place_auto_jobs(api, [job], None)
        assert placement.assignments == [] and queues == {}
        assert api.list_calls == []


class TestApply:
    def test_job_becomes_concrete_with_envs(self):
        api = FakeAPI(shared=[shared_row("S", V100, 16, 0)])
        job = auto_job("j", [A100, V100], [4, 8], category=["public", "idle"],
                       project_set_name="ps")
        job.envs["KEEP"] = "1"
        _, queues, _ = place(api, [job])
        rc = job.resource_config
        assert (rc.queue_name, rc.queue_category) == ("S", "idle")
        assert (rc.accelerator_model, rc.accelerator_count) == (V100, 8)
        assert (rc.region_name, rc.zone_name) == ("北京-大兴", "可用区A")
        assert not rc.has_choice_lists
        assert job.envs == {"KEEP": "1", "JRUN_QUEUE_NAME": "S",
                            "JRUN_ACCELERATOR_MODEL": V100, "JRUN_ACCELERATOR_COUNT": "8"}
        target = job_target(job, None)
        assert not target.is_auto
        assert queues[target.location_key]["name"] == "S"
        assert queues[target.location_key]["projsetId"] == "ps1"  # project context filled

    def test_experiment_level_auto(self):
        api = FakeAPI(shared=[shared_row("S", A100, 16, 0)])
        spec = ExperimentSpec(name="e", queue_name="auto", queue_category=["public", "idle"])
        job = Job(name="j", resource_config=ResourceConfig(accelerator_model=A100,
                                                           accelerator_count=2))
        place(api, [job], spec)
        assert job_target(job, spec).queue_name == "S"
        assert job_target(job, spec).category == "QUEUE_CATEGORY_PUBLIC"


PUB, IDL = "QUEUE_CATEGORY_PUBLIC", "QUEUE_CATEGORY_IDLE"


class TestFifo:
    """Queues with jobs already waiting do not start new jobs (FIFO)."""

    def test_fifo_queue_with_waiting_jobs_is_skipped_for_start(self):
        # "busy" shows the most free cards but has a job waiting ahead whose
        # cards do not fit in what is free, so the queue cannot drain.
        api = FakeAPI(dedicated=[dedicated_row("busy", A100, 56, 51),
                                 dedicated_row("quiet", A100, 8, 4)],
                      waiting={"id-busy": 1}, waiting_cards={"id-busy": 8})
        _, _, by_name = place(api, [auto_job("j", A100, 4, category="dedicated")])
        assert by_name["j"].candidate.queue_name == "quiet"
        assert by_name["j"].status == START

    def test_waiting_jobs_that_fit_do_not_block(self):
        # One job ahead asking for 4 cards, 8 free: it drains, so the new job
        # starts with the remaining 4.
        api = FakeAPI(dedicated=[dedicated_row("D", A100, 8, 0)],
                      waiting={"id-D": 1}, waiting_cards={"id-D": 4})
        _, _, by_name = place(api, [auto_job("j", A100, 4, category="dedicated")])
        assert by_name["j"].status == START
        # ... but a job that needs more than what is left has to queue.
        api = FakeAPI(dedicated=[dedicated_row("D", A100, 8, 0)],
                      waiting={"id-D": 1}, waiting_cards={"id-D": 4})
        _, _, by_name = place(api, [auto_job("j", A100, 8, category="dedicated")])
        assert by_name["j"].status == QUEUE
        assert by_name["j"].waiting_cards == 4

    def test_waiting_low_jobs_do_not_block(self):
        # Preemptible low jobs neither block the FIFO queue nor eat its free cards.
        low = [{"priority": "low", "totalAcceleratorCount": 8}]
        api = FakeAPI(dedicated=[dedicated_row("D", A100, 8, 5)],
                      extra_waiting={"id-D": low})
        _, _, by_name = place(api, [auto_job("j", A100, 2, category="dedicated")])
        assert by_name["j"].status == START
        assert by_name["j"].waiting == 0 and by_name["j"].waiting_cards == 0
        # The same queue with a high job asking for 8 cards is blocked.
        high = [{"priority": "high", "totalAcceleratorCount": 8}]
        api = FakeAPI(dedicated=[dedicated_row("D", A100, 8, 5)],
                      extra_waiting={"id-D": high})
        _, _, by_name = place(api, [auto_job("j", A100, 2, category="dedicated")])
        assert by_name["j"].status == QUEUE

    def test_low_usage_does_not_hide_free_cards(self):
        row = dedicated_row("D", A100, 56, 53)
        row["usedQuota"]["computing"][A100]["used"]["low"] = 4
        _, _, by_name = place(FakeAPI(dedicated=[row]),
                              [auto_job("j", A100, 2, category="dedicated")])
        assert by_name["j"].status == START

    def test_traverse_queue_still_starts(self):
        api = FakeAPI(dedicated=[dedicated_row("trav", A100, 8, 0, strategy=1)],
                      waiting={"id-trav": 3})
        _, _, by_name = place(api, [auto_job("j", A100, 4, category="dedicated")])
        assert by_name["j"].status == START
        assert api.waiting_calls == []  # Traverse never needs the count

    def test_smart_counts_as_fifo(self):
        api = FakeAPI(dedicated=[dedicated_row("smart", A100, 8, 0, strategy=2)],
                      waiting={"id-smart": 2}, waiting_cards={"id-smart": 12})
        _, _, by_name = place(api, [auto_job("j", A100, 4, category="dedicated")])
        assert by_name["j"].status == QUEUE
        assert by_name["j"].waiting == 2

    def test_blocked_dedicated_queue_with_fewest_waiting_is_used_for_queue(self):
        # Both cannot drain; rank by the cards they have waiting.
        api = FakeAPI(dedicated=[dedicated_row("long", A100, 8, 0),
                                 dedicated_row("short", A100, 8, 6)],
                      waiting={"id-long": 5, "id-short": 1},
                      waiting_cards={"id-long": 40, "id-short": 8})
        _, _, by_name = place(api, [auto_job("j", A100, 4, category="dedicated")])
        assert by_name["j"].candidate.queue_name == "short"
        assert by_name["j"].status == QUEUE

    def test_shared_pool_with_waiting_public_jobs_is_skipped(self):
        api = FakeAPI(shared=[shared_row("busy", A100, 272, 248),
                              shared_row("quiet", A100, 16, 8)],
                      split_waiting={(PUB, "id-busy"): 7},
                      shared_cards={(PUB, "id-busy"): 32})
        _, _, by_name = place(api, [auto_job("j", A100, 8)])
        assert by_name["j"].candidate.queue_name == "quiet"
        assert by_name["j"].status == START

    def test_public_not_blocked_by_waiting_idle_jobs(self):
        api = FakeAPI(shared=[shared_row("S", A100, 16, 0)],
                      split_waiting={(IDL, "id-S"): 9})
        _, _, by_name = place(api, [auto_job("j", A100, 8, category="public")])
        assert by_name["j"].status == START

    def test_idle_not_blocked_by_waiting_public_jobs(self):
        # Idle may be scheduled on any card of the cluster, so public jobs
        # queued on the public quota do not hold it up (2026-12-15).
        api = FakeAPI(shared=[shared_row("S", A100, 16, 16)],
                      split_waiting={(PUB, "id-S"): 6},
                      shared_cards={(PUB, "id-S"): 192})
        _, _, by_name = place(api, [auto_job("j", A100, 8, category="idle")])
        assert by_name["j"].status == START
        assert by_name["j"].waiting == 0

    def test_idle_blocked_by_waiting_idle_jobs(self):
        api = FakeAPI(shared=[shared_row("S", A100, 16, 0)],
                      split_waiting={(IDL, "id-S"): 2},
                      shared_cards={(IDL, "id-S"): 32})
        _, _, by_name = place(api, [auto_job("j", A100, 8, category="idle")])
        assert by_name["j"].status == QUEUE

    def test_idle_queues_on_waiting_cards_even_with_free_capacity(self):
        # Idle looks at the cards queued ahead, not at what is free: 32 free but
        # a job with 4 cards waiting ahead still means it will not start first.
        api = FakeAPI(shared=[shared_row("S", A100, 32, 0)],
                      split_waiting={(IDL, "id-S"): 1},
                      shared_cards={(IDL, "id-S"): 4})
        _, _, by_name = place(api, [auto_job("j", A100, 8, category="idle")])
        assert by_name["j"].status == QUEUE

    def test_waiting_read_failure_falls_back_to_free_cards(self):
        api = FakeAPI(dedicated=[dedicated_row("D", A100, 8, 0)],
                      shared=[shared_row("S", A100, 8, 0)], waiting_error=True)
        jobs = [auto_job("d", A100, 4, category="dedicated"),
                auto_job("s", A100, 4, category="public")]
        _, _, by_name = place(api, jobs)
        assert by_name["d"].status == START and by_name["d"].waiting == 0
        assert by_name["s"].status == START

    def test_waiting_read_once_per_queue_and_projset(self):
        api = FakeAPI(dedicated=[dedicated_row("D", A100, 64, 0),
                                 dedicated_row("other-model", V100, 64, 0)],
                      shared=[shared_row("S", A100, 64, 0)])
        jobs = [auto_job(f"j{i}", A100, 1, category=["dedicated", "public", "idle"])
                for i in range(4)]
        place(api, jobs)
        # Only the queue offering a wanted model is counted, once.
        assert api.waiting_calls == ["id-D"]
        assert api.shared_waiting_calls == 1
