import json
from unittest.mock import MagicMock, patch

import pytest

from jrun.cli import cli
from jrun.errors import ApiError, PlatformError
from jrun.models import RunOptions
from tests.conftest import SAMPLE_QUEUE, SPEC_CONFIG
from tests.test_placement import A100, V100, FakeAPI, shared_row

EXP = "experiment:\n  name: test-exp\n  image: img:1\n  queue_name: jiuding_airs1_h100\n"
JOB_CONFIG = EXP + "job:\n  name: test-job\n  command: echo hello\n"


@pytest.fixture
def platform():
    """Mocked PlatformClient/PlatformAPI with an existing experiment eid-123."""
    with patch("jrun.commands.submit.PlatformClient") as platform_cls, \
            patch("jrun.commands.submit.PlatformAPI") as api_cls:
        client = MagicMock()
        client.find_experiment.return_value = {"experimentId": "eid-123"}
        client.get_experiment.return_value = {"experimentId": "eid-123",
                                              "advanceConfigInfos": [{}]}
        client.run_config.return_value = "uuid-1234-5678"
        client.get_job_status.return_value = "Submitted"
        client.get_job_info.return_value = None
        platform_cls.return_value = client
        api = MagicMock()
        api.find_queue.return_value = SAMPLE_QUEUE
        api_cls.return_value = api
        client.api = api
        yield client


def _write(tmp_path, text, name="job.yaml"):
    path = tmp_path / name
    path.write_text(text)
    return str(path)


def _set_tracker(project_dir, jobs):
    (project_dir / ".jrun" / "jobs.json").write_text(json.dumps({"searches": {}, "jobs": jobs}))


class TestSubmitDryRun:
    def test_dry_run_single_job(self, runner, project_dir, tmp_path, monkeypatch):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "--dry-run"])
        assert result.exit_code == 0
        assert "test-job" in result.output
        assert "Queue: jiuding_airs1_h100 (dedicated)" in result.output

    def test_dry_run_search(self, runner, project_dir, tmp_path, monkeypatch):
        monkeypatch.chdir(project_dir)
        config = _write(tmp_path, EXP + """
search:
  job_template:
    name: job-{lr}
    command: train.py --lr {lr}
  params:
    - name: lr
      values: [0.01, 0.001]
""")
        result = runner.invoke(cli, ["submit", config, "--dry-run"])
        assert result.exit_code == 0
        assert "job-0.01" in result.output
        assert "job-0.001" in result.output

    def test_dry_run_without_experiment_warns(self, runner, project_dir, tmp_path, monkeypatch):
        monkeypatch.chdir(project_dir)
        config = _write(tmp_path, "job:\n  name: j\n  command: c\n")
        result = runner.invoke(cli, ["submit", config, "--dry-run"])
        assert result.exit_code == 0
        assert "no 'experiment:' section" in result.output

    def test_dry_run_local_job_needs_no_experiment(self, runner, project_dir, tmp_path,
                                                   monkeypatch):
        monkeypatch.chdir(project_dir)
        config = _write(tmp_path, "job:\n  name: j\n  command: c\n"
                                  "  resource_config:\n    queue_name: local\n")
        result = runner.invoke(cli, ["submit", config, "--dry-run"])
        assert result.exit_code == 0
        assert "experiment" not in result.output

    @patch("jrun.commands.submit.PlatformAPI")
    def test_dry_run_does_not_touch_api(self, mock_api_cls, runner, project_dir,
                                        tmp_path, monkeypatch):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, SPEC_CONFIG), "--dry-run"])
        assert result.exit_code == 0
        assert "will be created if missing" in result.output
        mock_api_cls.assert_not_called()

    def test_dry_run_validates_public_run_options(self, runner, project_dir, tmp_path,
                                                  monkeypatch):
        monkeypatch.chdir(project_dir)
        config = _write(tmp_path, EXP + """
job:
  name: j
  command: c
  resource_config:
    queue_category: public
    queue_name: Public-Pool
""")
        result = runner.invoke(cli, ["submit", config, "--dry-run"])
        assert result.exit_code == 1
        assert "public queue requires" in result.output


class TestSubmitErrors:
    """Config problems must be reported as `Error:` lines, never tracebacks."""

    @pytest.mark.parametrize("text,message", [
        ("job:\n  name: a\n  command: echo $JRUN_TEST_UNDEFINED\n", "undefined variable"),
        ("job:\n  name: a\n  resource_config:\n    queue_id: x\n", "IDs/display names were removed"),
        ("job:\n  name: a\n  resource_config:\n    worker: {replicas: 2}\n", "worker was removed"),
        ("job:\n  name: a\n  experiment_id: e\n", "no longer supported"),
        ("job: [broken\n", "invalid YAML"),
        ("experiment:\n  name: e\n", "neither 'search' nor 'job'"),
    ])
    def test_config_errors_are_clean(self, runner, project_dir, tmp_path, monkeypatch,
                                     text, message):
        monkeypatch.chdir(project_dir)
        monkeypatch.delenv("JRUN_TEST_UNDEFINED", raising=False)
        result = runner.invoke(cli, ["submit", _write(tmp_path, text), "--dry-run"])
        assert result.exit_code == 1
        assert "Error: " in result.output and message in result.output
        assert isinstance(result.exception, SystemExit)  # not an uncaught traceback

    def test_missing_project_is_clean(self, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "--dry-run"])
        assert result.exit_code == 1
        assert "jrun init" in result.output

    def test_no_experiment_block_errors(self, runner, project_dir, tmp_path, monkeypatch,
                                        platform):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, "job:\n  name: j\n  command: c\n")])
        assert result.exit_code == 1
        assert "no 'experiment:' section" in result.output
        platform.modify_configs.assert_not_called()


class TestLocalRun:
    def test_local_job_runs_without_platform(self, runner, project_dir, tmp_path, monkeypatch):
        monkeypatch.chdir(project_dir)
        config = _write(tmp_path, "job:\n  name: j\n  command: exit 4\n"
                                  "  resource_config:\n    queue_name: local\n")
        with patch("jrun.commands.submit.PlatformClient") as platform_cls:
            result = runner.invoke(cli, ["submit", config])
        assert result.exit_code == 4
        platform_cls.assert_not_called()


class TestSubmitSingle:
    def test_submit_records_and_shows_links(self, runner, project_dir, tmp_path,
                                            monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        platform.get_job_info.return_value = {
            "status": "Succeed", "projset_id": "ps1", "proj_id": "p1",
            "creator_id": 319832320808853520, "projset_name": "baai-safety",
            "proj_name": "baai-safety_research", "cluster_name": "dx-calc1",
            "zone_name": "dx-calc1-zonea",
        }
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG)])
        assert result.exit_code == 0, result.output
        assert platform.modify_configs.call_args.args[1] == "eid-123"
        platform.run_config.assert_called_once_with(
            "eid-123", "test-job", run_options=RunOptions(),
            queue_category=None,
        )
        stored = json.loads((project_dir / ".jrun" / "jobs.json").read_text())
        job = stored["jobs"]["uuid-1234-5678"]
        assert job["status"] == "Succeed"
        assert job["experiment_name"] == "test-exp"
        assert job["platform"]["clusterName"] == "dx-calc1"
        assert "platform-multi.baai.ac.cn" in result.output

    def test_overwrite_stops_running_old_job(self, runner, project_dir, tmp_path,
                                             monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"old-uuid": {"name": "test-job", "status": "Running"}})
        platform.get_job_status.return_value = "Running"
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "-o"], input="y\n")
        assert result.exit_code == 0, result.output
        platform.job_stop.assert_called_once_with("old-uuid")
        stored = json.loads((project_dir / ".jrun" / "jobs.json").read_text())
        assert list(stored["jobs"]) == ["uuid-1234-5678"]

    def test_overwrite_stop_failure_aborts(self, runner, project_dir, tmp_path,
                                           monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"old-uuid": {"name": "test-job", "status": "Running"}})
        platform.get_job_status.return_value = "Running"
        platform.job_stop.side_effect = PlatformError("job stop", 1, "denied", "")
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "-o"], input="y\n")
        assert result.exit_code == 1
        assert "denied" in result.output
        platform.modify_configs.assert_not_called()

    def test_overwrite_queued_job_does_not_touch_platform_job(self, runner, project_dir,
                                                              tmp_path, monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"queued-abc123": {"name": "test-job", "status": "Queued"}})
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "-o", "-s", "Queued"],
                               input="y\n")
        assert result.exit_code == 0, result.output
        platform.job_stop.assert_not_called()
        platform.job_cancel.assert_not_called()
        platform.run_config.assert_called_once()

    def test_overwrite_refreshes_status_before_deciding(self, runner, project_dir, tmp_path,
                                                        monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"real-uuid-123": {"name": "test-job", "status": "Running"}})
        platform.get_job_status.return_value = "Succeed"
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "-o", "-s", "Running"])
        platform.get_job_status.assert_called_once_with("real-uuid-123")
        assert "Skipped" in result.output
        platform.modify_configs.assert_not_called()

    def test_config_count_warning_aborts(self, runner, project_dir, tmp_path, monkeypatch,
                                         platform):
        monkeypatch.chdir(project_dir)
        platform.get_experiment.return_value = {"experimentId": "eid-123",
                                                "advanceConfigInfos": [{}] * 150}
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG)], input="n\n")
        assert "Warning" in result.output and "150" in result.output
        assert "Aborted" in result.output
        platform.modify_configs.assert_not_called()

    def test_config_count_warning_continues(self, runner, project_dir, tmp_path, monkeypatch,
                                            platform):
        monkeypatch.chdir(project_dir)
        platform.get_experiment.return_value = {"experimentId": "eid-123",
                                                "advanceConfigInfos": [{}] * 100}
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG)], input="y\n")
        assert "Warning" in result.output
        platform.modify_configs.assert_called_once()


class TestSubmitWithSpec:
    def test_submit_auto_creates_experiment(self, runner, project_dir, tmp_path, monkeypatch,
                                            platform):
        monkeypatch.chdir(project_dir)
        platform.find_experiment.return_value = None
        platform.get_experiment.return_value = {"experimentId": "created-eid",
                                                "advanceConfigInfos": [{}]}
        platform.api.create_experiment.return_value = "created-eid"

        result = runner.invoke(cli, ["submit", _write(tmp_path, SPEC_CONFIG), "-y"])

        assert result.exit_code == 0, result.output
        platform.api.create_experiment.assert_called_once()
        kwargs = platform.modify_configs.call_args.kwargs
        assert kwargs["spec"].name == "spec-exp"
        location_key = "QUEUE_CATEGORY_DEDICATED|||jiuding_airs1_h100||"
        assert kwargs["queue_locations"][location_key]["queue_id"] == "qid-1"
        assert platform.modify_configs.call_args.args[1] == "created-eid"
        assert platform.run_config.call_args.args == ("created-eid", "spec-job")

    def test_submit_uses_existing_experiment(self, runner, project_dir, tmp_path, monkeypatch,
                                             platform):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, SPEC_CONFIG), "-y"])
        assert result.exit_code == 0, result.output
        platform.api.create_experiment.assert_not_called()
        assert platform.modify_configs.call_args.args[1] == "eid-123"


class TestSubmitBatchFlow:
    SEARCH = EXP + """
search:
  name: batch
  job_template:
    name: trial-{x}
    command: echo {x}
  params:
    - name: x
      values: [one, two, three]
"""

    def test_grid_uses_one_modify_and_one_run_per_job(self, runner, project_dir, tmp_path,
                                                      monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        platform.run_config.side_effect = ["id-one", "id-two", "id-three"]
        result = runner.invoke(cli, ["submit", _write(tmp_path, self.SEARCH)])
        assert result.exit_code == 0, result.output
        platform.modify_configs.assert_called_once()
        assert [c.args[:2] for c in platform.run_config.call_args_list] == [
            ("eid-123", "trial-one"), ("eid-123", "trial-two"), ("eid-123", "trial-three"),
        ]

    def test_grid_overwrite_stop_failure_skips_that_job(self, runner, project_dir, tmp_path,
                                                        monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"old-one": {"name": "trial-one", "status": "Running"}})
        platform.get_job_status.return_value = "Running"
        platform.job_stop.side_effect = PlatformError("job stop", 1, "denied", "")
        platform.run_config.side_effect = ["id-two", "id-three"]

        result = runner.invoke(cli, ["submit", _write(tmp_path, self.SEARCH), "-o"], input="y\n")

        assert result.exit_code == 0, result.output
        assert "could not stop old job" in result.output
        names = [j.name for j in platform.modify_configs.call_args.args[0]]
        assert names == ["trial-two", "trial-three"]

    def test_modify_failure_does_not_run_or_change_tracker(self, runner, project_dir, tmp_path,
                                                           monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        platform.modify_configs.side_effect = PlatformError(
            "experiment modify", 1, "modify failed", "")
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG)])
        assert result.exit_code == 1
        assert "modify failed" in result.output
        platform.run_config.assert_not_called()
        tracker = json.loads((project_dir / ".jrun" / "jobs.json").read_text())
        assert tracker == {"searches": {}, "jobs": {}}


AUTO_SEARCH = EXP + """
search:
  name: auto
  job_template:
    name: auto-{x}
    command: echo {x}
    resource_config:
      queue_name: auto
      queue_category: [public, public, idle, idle]
      accelerator_model: [NVIDIA_A100-SXM4-40GB, NVIDIA_V100-PCIE-32GB, NVIDIA_A100-SXM4-40GB, NVIDIA_V100-PCIE-32GB]
      accelerator_count: 8
    run_options: {duration_hours: 1, usage_desc: public queue evaluation benchmark run for the safety research team, queue_priority_mode: normal, ownership: "366"}
  params:
    - name: x
      values: [a, b, c]
"""


def _auto_api():
    return FakeAPI(shared=[shared_row("A", A100, 8, 0), shared_row("V", V100, 8, 0)],
                   budgets={("QUEUE_CATEGORY_PUBLIC", "A"): 1,
                            ("QUEUE_CATEGORY_PUBLIC", "V"): 1,
                            ("QUEUE_CATEGORY_IDLE", "A"): 0,
                            ("QUEUE_CATEGORY_IDLE", "V"): 0})


class TestAutoPlacement:
    def test_dry_run_prints_placement(self, runner, project_dir, tmp_path, monkeypatch):
        monkeypatch.chdir(project_dir)
        with patch("jrun.commands.submit.PlatformAPI", return_value=_auto_api()):
            result = runner.invoke(cli, ["submit", _write(tmp_path, AUTO_SEARCH), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "Auto placement: 2 start now, 0 queued, 1 wait" in result.output
        assert (f"auto-a: public A (北京-大兴/可用区A) {A100} x8 - free cards, starts now"
                in result.output)
        assert f"auto-b: public V (北京-大兴/可用区A) {V100} x8" in result.output
        assert "auto-c: public A" in result.output and "waits for a public/idle slot" in result.output
        assert "JRUN_ACCELERATOR_COUNT" in result.output

    def test_dry_run_avoids_fifo_pool_with_waiting_jobs(self, runner, project_dir, tmp_path,
                                                        monkeypatch):
        monkeypatch.chdir(project_dir)
        api = _auto_api()
        api.split_waiting = {("QUEUE_CATEGORY_PUBLIC", "id-A"): 3}
        api.shared_cards = {("QUEUE_CATEGORY_PUBLIC", "id-A"): 24}
        with patch("jrun.commands.submit.PlatformAPI", return_value=api):
            result = runner.invoke(cli, ["submit", _write(tmp_path, AUTO_SEARCH), "--dry-run"])
        assert result.exit_code == 0, result.output
        # Pool A shows 8 free cards but 3 jobs needing 24 wait ahead: auto-a
        # starts on V instead.
        assert f"auto-a: public V (北京-大兴/可用区A) {V100} x8 - free cards, starts now" \
            in result.output
        assert (f"auto-b: public A (北京-大兴/可用区A) {A100} x8 - queued on the platform "
                "(3 waiting ahead, 24 cards)") in result.output

    def test_dry_run_without_credentials_still_previews(self, runner, project_dir, tmp_path,
                                                        monkeypatch):
        monkeypatch.chdir(project_dir)
        api = MagicMock()
        api.resolve_project_context.side_effect = ApiError("/token", None, "no credentials")
        with patch("jrun.commands.submit.PlatformAPI", return_value=api):
            result = runner.invoke(cli, ["submit", _write(tmp_path, AUTO_SEARCH), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "cannot read queue capacity" in result.output
        assert (f"Queue: auto (public {A100} x8 -> public {V100} x8 -> "
                f"idle {A100} x8 -> idle {V100} x8)") in result.output

    def test_submit_places_only_jobs_being_submitted(self, runner, project_dir, tmp_path,
                                                     monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"old-a": {"name": "auto-a", "status": "Succeed"}})
        platform.run_config.side_effect = ["id-b", "id-c"]
        platform.api = _auto_api()
        with patch("jrun.commands.submit.PlatformAPI", return_value=platform.api), \
                patch("jrun.submission.Scheduler"):
            result = runner.invoke(cli, ["submit", _write(tmp_path, AUTO_SEARCH)], input="s\n")
        assert result.exit_code == 0, result.output
        # auto-a is skipped, so b and c get both public slots and both pools.
        assert "Auto placement: 2 start now, 0 queued, 0 wait" in result.output
        installed = platform.modify_configs.call_args.args[0]
        assert [(j.name, j.resource_config.queue_name) for j in installed] == [
            ("auto-b", "A"), ("auto-c", "V")]
        assert installed[1].envs["JRUN_ACCELERATOR_MODEL"] == V100

    def test_full_pool_does_not_block_another_card_type(self, runner, project_dir, tmp_path,
                                                        monkeypatch):
        monkeypatch.chdir(project_dir)
        api = FakeAPI(shared=[shared_row("A", A100, 8, 0), shared_row("V", V100, 16, 0)],
                      budgets={("QUEUE_CATEGORY_IDLE", "A"): 0,
                               ("QUEUE_CATEGORY_IDLE", "V"): 5})
        config = EXP + """
job:
  name: solo
  command: c
  resource_config:
    queue_name: auto
    queue_category: idle
    accelerator_model: [NVIDIA_A100-SXM4-40GB, NVIDIA_V100-PCIE-32GB]
    accelerator_count: [1, 1]
"""
        with patch("jrun.commands.submit.PlatformAPI", return_value=api):
            result = runner.invoke(cli, ["submit", _write(tmp_path, config), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert "Auto placement: 1 start now, 0 queued, 0 wait" in result.output
        assert f"idle V (北京-大兴/可用区A) {V100} x1 - free cards, starts now" in result.output

    def test_single_job_without_slot_fails_cleanly(self, runner, project_dir, tmp_path,
                                                   monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        config = EXP + """
job:
  name: solo
  command: c
  resource_config:
    queue_name: auto
    queue_category: idle
    accelerator_model: NVIDIA_A100-SXM4-40GB
    accelerator_count: 1
"""
        with patch("jrun.commands.submit.PlatformAPI", return_value=_auto_api()):
            result = runner.invoke(cli, ["submit", _write(tmp_path, config)])
        assert result.exit_code == 1
        assert "no public/idle submit slot" in result.output
        assert "on 'A'" in result.output
        platform.modify_configs.assert_not_called()


# --- remote routing, --only, --json ---------------------------------------------

from tests.remote_fakes import URL, FakeRemote, registry  # noqa: E402

REMOTE_GRID = f"""
experiment:
  name: test-exp
  image: img:1
  queue_name: jiuding_airs1_h100
  project_set_name: baai-safety
remote:
  url: {URL}
search:
  name: mixed
  job_template:
    name: j_{{cat}}
    command: echo $$HOME
    resource_config:
      queue_category: "{{cat}}"
    run_options:
      duration_hours: 1
      usage_desc: public queue evaluation benchmark run for the safety research team
      queue_priority_mode: high
      ownership: "366"
  params:
    - name: cat
      values: [public, idle]
"""


@pytest.fixture
def fake_remote():
    fake = FakeRemote()
    with patch("jrun.commands.submit.RemoteRegistry", return_value=registry(fake)):
        yield fake


class TestRemoteSubmit:
    def test_dry_run_shows_routes_without_contacting_service(
            self, runner, project_dir, tmp_path, monkeypatch, fake_remote):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, REMOTE_GRID), "--dry-run"])
        assert result.exit_code == 0, result.output
        assert f"Route: remote ({URL})" in result.output
        assert "Route: local" in result.output
        assert fake_remote.submits == []

    def test_mixed_grid_splits_local_and_remote(self, runner, project_dir, tmp_path,
                                                monkeypatch, platform, fake_remote):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, REMOTE_GRID)])
        assert result.exit_code == 0, result.output
        # the public job went to the service, the idle one ran locally
        assert fake_remote.submits[0]["only"] == ["j_public"]
        assert platform.run_config.call_count == 1
        assert platform.run_config.call_args.args[1] == "j_idle"
        installed = platform.modify_configs.call_args.args[0]
        assert [j.name for j in installed] == ["j_idle"]
        tracker = json.loads((project_dir / ".jrun" / "jobs.json").read_text())
        assert tracker["jobs"]["r-j_public"]["remote"] == URL
        assert "remote" not in tracker["jobs"]["uuid-1234-5678"]
        assert sorted(tracker["searches"]["mixed"]["job_ids"]) == ["r-j_public",
                                                                   "uuid-1234-5678"]

    def test_sent_config_is_the_substituted_yaml(self, runner, project_dir, tmp_path,
                                                 monkeypatch, platform, fake_remote):
        monkeypatch.chdir(project_dir)
        runner.invoke(cli, ["submit", _write(tmp_path, REMOTE_GRID), "--only", "j_public"])
        sent = fake_remote.submits[0]["config"]
        assert "remote" not in sent
        # $$HOME arrives as a literal $HOME (the service must escape it again)
        assert sent["search"]["job_template"]["command"] == "echo $HOME"

    def test_only_limits_the_grid(self, runner, project_dir, tmp_path, monkeypatch,
                                  platform, fake_remote):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, REMOTE_GRID),
                                     "--only", "j_idle"])
        assert result.exit_code == 0, result.output
        assert fake_remote.submits == []
        assert platform.run_config.call_count == 1

    def test_only_unknown_name_is_clean_error(self, runner, project_dir, tmp_path, monkeypatch):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, REMOTE_GRID), "--only", "nope"])
        assert result.exit_code == 1
        assert "no job named nope" in result.output

    def test_remote_job_without_project_set_fails_early(self, runner, project_dir, tmp_path,
                                                        monkeypatch, platform, fake_remote):
        monkeypatch.chdir(project_dir)
        config = REMOTE_GRID.replace("  project_set_name: baai-safety\n", "")
        result = runner.invoke(cli, ["submit", _write(tmp_path, config)])
        assert result.exit_code == 1
        assert "project_set_name" in result.output
        assert fake_remote.submits == [] and platform.run_config.call_count == 0

    def test_remote_failure_in_grid_keeps_local_jobs(self, runner, project_dir, tmp_path,
                                                     monkeypatch, platform, fake_remote):
        from tests.remote_fakes import unreachable
        monkeypatch.chdir(project_dir)
        fake_remote.error = unreachable()
        result = runner.invoke(cli, ["submit", _write(tmp_path, REMOTE_GRID)])
        assert "Remote submit failed" in result.output
        assert platform.run_config.call_count == 1

    def test_single_remote_job_overwrites_remote_job(self, runner, project_dir, tmp_path,
                                                     monkeypatch, platform, fake_remote):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"r-old": {"name": "solo", "status": "Failed",
                                             "remote": URL, "platform": {"userId": "u"}}})
        config = (f"experiment:\n  name: e\n  image: i\n  queue_name: pool\n"
                  f"  project_set_name: ps\n  queue_category: public\n"
                  f"remote:\n  url: {URL}\n"
                  "job:\n  name: solo\n  command: c\n  run_options:\n    duration_hours: 1\n"
                  "    usage_desc: public queue evaluation benchmark run for the safety research team\n"
                  "    queue_priority_mode: high\n    ownership: \"366\"\n")
        result = runner.invoke(cli, ["submit", _write(tmp_path, config), "-o"], input="y\n")
        assert result.exit_code == 0, result.output
        assert fake_remote.submits[0]["only"] == ["solo"]
        jobs = json.loads((project_dir / ".jrun" / "jobs.json").read_text())["jobs"]
        assert set(jobs) == {"r-solo"}
        platform.run_config.assert_not_called()


class TestSubmitJson:
    def test_dry_run_json(self, runner, project_dir, tmp_path, monkeypatch, fake_remote):
        monkeypatch.chdir(project_dir)
        result = runner.invoke(cli, ["submit", _write(tmp_path, REMOTE_GRID), "--dry-run",
                                     "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert data["dry_run"] is True
        assert data["search_name"] == "mixed"
        rows = {r["name"]: r for r in data["jobs"]}
        assert rows["j_public"]["route"] == "remote"
        assert rows["j_public"]["queue_category"] == "public"
        assert rows["j_public"]["project_set_name"] == "baai-safety"
        assert rows["j_idle"]["route"] == "local"
        assert rows["j_idle"]["auto"] is False

    def test_dry_run_json_marks_auto_jobs(self, runner, project_dir, tmp_path, monkeypatch):
        monkeypatch.chdir(project_dir)
        config = _write(tmp_path, EXP + "job:\n  name: a\n  command: c\n  resource_config:\n"
                        "    queue_name: auto\n    accelerator_model: [H100, A100]\n"
                        "    accelerator_count: [8, 4]\n")
        with patch("jrun.commands.submit.PlatformAPI", side_effect=ApiError("u", 401)):
            result = runner.invoke(cli, ["submit", config, "--dry-run", "--json"])
        assert result.exit_code == 1  # no credentials for placement
        with patch("jrun.commands.submit.place_jobs", return_value=(None, {})), \
                patch("jrun.commands.submit.PlatformAPI"):
            result = runner.invoke(cli, ["submit", config, "--dry-run", "--json"])
        row = json.loads(result.stdout)["jobs"][0]
        assert row["auto"] is True
        assert row["accelerator_choices"] == [["H100", 8], ["A100", 4]]

    def test_real_submit_json_lists_new_jobs_only(self, runner, project_dir, tmp_path,
                                                  monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"other": {"name": "unrelated", "status": "Running"}})
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "--json", "-y"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert [r["job_id"] for r in data["jobs"]] == ["uuid-1234-5678"]
        assert data["jobs"][0]["status"] == "Submitted"
        assert data["experiment"] == {"name": "test-exp", "id": "eid-123"}
        assert data["not_submitted"] == [] and data["errors"] == []

    def test_json_errors_carry_the_request_id(self, runner, project_dir, tmp_path,
                                              monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        platform.run_config.side_effect = PlatformError(
            "job run", 500, "boom", request_id="rid-7")
        config = _write(tmp_path, EXP + """
search:
  name: batch
  job_template:
    name: trial-{x}
    command: echo {x}
  params:
    - name: x
      values: [one]
""", name="search.yaml")
        result = runner.invoke(cli, ["submit", config, "--json", "-y"])
        data = json.loads(result.stdout)
        assert data["jobs"] == []
        assert data["errors"] and "rid-7" in data["errors"][0]

    def test_json_never_prompts(self, runner, project_dir, tmp_path, monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        _set_tracker(project_dir, {"old": {"name": "test-job", "status": "Failed"}})
        platform.get_job_status.return_value = "Failed"
        # no -o: an existing job is skipped instead of prompting
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "--json"])
        assert result.exit_code == 0, result.output
        data = json.loads(result.stdout)
        assert data["jobs"] == [] and data["not_submitted"] == ["test-job"]
        platform.run_config.assert_not_called()

    def test_json_without_yes_declines_experiment_creation(self, runner, project_dir, tmp_path,
                                                           monkeypatch, platform):
        monkeypatch.chdir(project_dir)
        platform.find_experiment.return_value = None
        result = runner.invoke(cli, ["submit", _write(tmp_path, JOB_CONFIG), "--json"])
        assert result.exit_code == 1
        assert "declined" in result.output
