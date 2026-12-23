import json
from unittest.mock import MagicMock, patch

from jrun.cli import cli
from tests.conftest import SAMPLE_QUEUE


class TestQueues:
    @staticmethod
    def _use_real_quota_parser(mock_api_cls):
        from jrun.api import PlatformAPI as RealAPI
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_queues_grouped_by_cluster(self, mock_api_cls, runner, tmp_path, monkeypatch):
        self._use_real_quota_parser(mock_api_cls)
        monkeypatch.chdir(tmp_path)  # no .jrun: proj ids fall back to None
        mock_api = MagicMock()
        mock_api.list_queues.return_value = [SAMPLE_QUEUE]
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues"])

        assert result.exit_code == 0
        assert "Cluster: 北京上庄" in result.output
        assert "jiuding_airs1_h100" in result.output
        assert "J1_ADV_H1-SXM4-80GB" in result.output
        # total 8, used 3, free 5
        assert "5" in result.output

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_queues_cjk_location_keeps_model_column_aligned(self, mock_api_cls, runner, tmp_path, monkeypatch):
        from jrun.api import PlatformAPI as RealAPI
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        queue = dict(SAMPLE_QUEUE)
        queue["quotaInfoList"] = [{
            "clusterDisplayName": "北京-大兴",
            "zoneQuotaInfoList": [{"zoneDisplayName": "可用区A"}],
        }]
        mock_api.list_queues.return_value = [queue]
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues", "--category", "dedicated"])

        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        header = next(line for line in lines if "MODEL" in line and "CATEGORY" in line)
        row = next(line for line in lines if "jiuding_airs1_h100" in line)
        from jrun.formatter import display_width
        assert display_width(header[:header.index("MODEL")]) == display_width(
            row[:row.index("J1_ADV_H1-SXM4-80GB")]
        )

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_queues_long_names_keep_number_columns_aligned(self, mock_api_cls, runner,
                                                            tmp_path, monkeypatch):
        # A 26-char model and a 17-wide CJK cluster used to overflow their
        # fixed widths and shift TOTAL..WAIT_CARDS right by that much.
        from jrun.api import PlatformAPI as RealAPI
        from jrun.formatter import display_width
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_shared_queue_job_counts.return_value = [{"queue": {
            "queueId": "s1", "name": "Flagos-Pool-CAMBRICON-MLU590",
            "acceleratorModel": "CAMBRICON_MLU590-M9DE-80GB",
            "quota": {"acceleratorCount": 16}, "used": {"acceleratorCount": 4},
            "clusterDisplayName": "中科大脑-摩尔无锡", "zoneDisplayName": "可用区A",
        }}]
        mock_api.shared_queue_limits.return_value = {}
        mock_api.shared_waiting_counts.return_value = {}
        mock_api.shared_waiting_cards.return_value = {}
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues", "--category", "public"])

        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        header = next(line for line in lines if "WAIT_CARDS" in line)
        row = next(line for line in lines if "Flagos-Pool-CAMBRICON-MLU590" in line)
        assert display_width(header) == display_width(row)
        assert display_width(header[:header.index("TOTAL") + 5]) == \
            display_width(row[:row.index(" 16 ") + 3])

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_queues_all_lists_every_shared_pool(self, mock_api_cls, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_shared_queues.return_value = []
        mock_api.list_queues.return_value = []
        mock_api.list_shared_queue_job_counts.return_value = []
        mock_api.shared_queue_limits.return_value = {}
        mock_api.shared_waiting_counts.return_value = {}
        mock_api.shared_waiting_cards.return_value = {}
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues", "--all", "--category", "public"])

        assert result.exit_code == 0, result.output
        assert all(call.kwargs["all_pools"] is True
                   for call in mock_api.list_shared_queues.call_args_list)

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_queues_default_scopes_shared_pools(self, mock_api_cls, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_shared_queues.return_value = []
        mock_api.list_queues.return_value = []
        mock_api.list_shared_queue_job_counts.return_value = []
        mock_api.shared_queue_limits.return_value = {}
        mock_api.shared_waiting_counts.return_value = {}
        mock_api.shared_waiting_cards.return_value = {}
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues", "--category", "public"])

        assert result.exit_code == 0, result.output
        mock_api.list_shared_queues.assert_not_called()
        assert [c.kwargs["queue_category"]
                for c in mock_api.list_shared_queue_job_counts.call_args_list] == ["public"]

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_queues_ids_flag(self, mock_api_cls, runner, tmp_path, monkeypatch):
        self._use_real_quota_parser(mock_api_cls)
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_queues.return_value = [SAMPLE_QUEUE]
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues", "--ids"])
        assert "qid-1" in result.output
        assert "cid-1" in result.output
        assert "zid-1" in result.output

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_queues_api_error(self, mock_api_cls, runner, tmp_path, monkeypatch):
        from jrun.errors import ApiError
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_queues.side_effect = ApiError("url", 401, "Unauthenticated")
        mock_api_cls.return_value = mock_api
        result = runner.invoke(cli, ["queues"])
        assert result.exit_code == 1
        assert "Unauthenticated" in result.output

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_public_queue_cards_and_category(self, mock_api_cls, runner, tmp_path, monkeypatch):
        from jrun.api import PlatformAPI as RealAPI
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_queues.return_value = []
        mock_api.list_shared_queue_job_counts.return_value = [{
            "queue": {
                "queueId": "shared-q", "name": "Public-Pool-H20",
                "acceleratorModel": "H20", "clusterId": "c", "zoneId": "z",
                "clusterDisplayName": "cluster", "zoneDisplayName": "zone",
                "quota": {"acceleratorCount": 8}, "used": {"acceleratorCount": 3},
            },
            "runningCount": 1,
        }]
        mock_api.shared_queue_limits.return_value = {"max_jobs_per_projset": 4}
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues", "--category", "public"])

        assert result.exit_code == 0, result.output
        assert "public" in result.output
        assert "Public-Pool-H20" in result.output
        assert "1/4" in result.output
        mock_api.list_queues.assert_not_called()

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_default_lists_all_categories_with_idle_limit(self, mock_api_cls, runner,
                                                          tmp_path, monkeypatch):
        from jrun.api import PlatformAPI as RealAPI
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_queues.return_value = [SAMPLE_QUEUE]
        shared = {"queueId": "shared-q", "name": "Public-Pool-H20", "clusterDisplayName": "c",
                  "quota": {"acceleratorCount": 8}, "used": {"acceleratorCount": 3}}
        mock_api.list_shared_queue_job_counts.side_effect = lambda **kw: [
            {"queue": {**shared, "queueCategory":
                       "QUEUE_CATEGORY_" + kw["queue_category"].upper()},
             "runningCount": 2}]
        mock_api.shared_queue_limits.return_value = {
            "max_jobs_per_projset": 4, "max_idle_jobs_per_projset": 5}
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues"])

        assert result.exit_code == 0, result.output
        assert "jiuding_airs1_h100" in result.output
        assert "2/4" in result.output and "2/5" in result.output
        assert {c.kwargs["queue_category"]
                for c in mock_api.list_shared_queue_job_counts.call_args_list} \
            == {"public", "idle"}

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_idle_pools_come_from_job_count_not_list(self, mock_api_cls, runner,
                                                      tmp_path, monkeypatch):
        # shared-queue/list hides pools outside visibleProjsets (6 of 20 idle
        # pools for baai-safety); job-count idle returns all of them, so the
        # pool list must come from there.
        from jrun.api import PlatformAPI as RealAPI
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_queues.return_value = []
        mock_api.list_shared_queues.return_value = []
        mock_api.list_shared_queue_job_counts.return_value = [{"queue": {
            "queueId": "idle-only", "name": "Public-Pool-KUNLUN-P800-96GB-YZ",
            "acceleratorModel": "KUNLUN_P800-96GB", "clusterDisplayName": "北京-亦庄",
            "zoneDisplayName": "可用区A",
        }}]
        mock_api.shared_queue_limits.return_value = {}
        mock_api.shared_waiting_counts.return_value = {}
        mock_api.shared_waiting_cards.return_value = {}
        mock_api.shared_idle_used_cards.return_value = {}
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues", "--category", "idle"])

        assert result.exit_code == 0, result.output
        assert "Public-Pool-KUNLUN-P800-96GB-YZ" in result.output
        mock_api.list_shared_queues.assert_not_called()

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_count_errors_do_not_hide_queues(self, mock_api_cls, runner, tmp_path, monkeypatch):
        from jrun.api import PlatformAPI as RealAPI
        from jrun.errors import ApiError
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_queues.return_value = []
        mock_api.list_shared_queue_job_counts.side_effect = ApiError("u", 403, "forbidden")
        mock_api_cls.return_value = mock_api
        result = runner.invoke(cli, ["queues", "--category", "idle"])
        # The pools come from job-count, so a failed read hides them — but it
        # says so instead of silently printing nothing.
        assert result.exit_code == 0, result.output
        assert "idle shared queues unavailable" in result.output
        assert "forbidden" in result.output


def _waiting_cell(output, queue_name):
    """WAITING column (second to last) of the row naming ``queue_name``."""
    row = next(line for line in output.splitlines() if queue_name in line)
    return row.split()[-2]


def _wait_cards_cell(output, queue_name):
    """WAIT_CARDS column (last) of the row naming ``queue_name``."""
    row = next(line for line in output.splitlines() if queue_name in line)
    return row.split()[-1]


class TestQueuesWaiting:
    @staticmethod
    def _api(mock_api_cls, dedicated=(), shared=()):
        from jrun.api import PlatformAPI as RealAPI
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources
        mock_api = MagicMock()
        mock_api.list_queues.return_value = list(dedicated)
        mock_api.list_shared_queue_job_counts.side_effect = lambda **kw: [
            {"queue": {**q, "queueCategory":
                       "QUEUE_CATEGORY_" + kw["queue_category"].upper()}}
            for q in shared]
        mock_api.shared_queue_limits.return_value = {}
        mock_api.shared_waiting_counts.return_value = {}
        mock_api.shared_waiting_cards.return_value = {}
        mock_api.queue_waiting_jobs.return_value = []
        mock_api.dedicated_waiting_jobs.side_effect = (
            lambda *a, **kw: RealAPI.dedicated_waiting_jobs(mock_api, *a, **kw))
        mock_api.shared_idle_used_cards.return_value = {}
        mock_api_cls.return_value = mock_api
        return mock_api

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_fifo_dedicated_queue_shows_waiting_jobs(self, mock_api_cls, runner):
        api = self._api(mock_api_cls, dedicated=[{**SAMPLE_QUEUE, "scheduleStrategy": 0}])
        api.queue_waiting_jobs.return_value = [
            {"totalAcceleratorCount": 4}, {"totalAcceleratorCount": 4},
            {"totalAcceleratorCount": 2}]
        result = runner.invoke(cli, ["queues", "--category", "dedicated"])
        assert result.exit_code == 0, result.output
        assert "WAITING" in result.output and "WAIT_CARDS" in result.output
        assert _waiting_cell(result.output, "jiuding_airs1_h100") == "3"
        assert _wait_cards_cell(result.output, "jiuding_airs1_h100") == "10"
        api.queue_waiting_jobs.assert_called_once_with(
            "qid-1", proj_id="p1", projset_id="ps1")

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_preemptible_low_jobs_are_left_out(self, mock_api_cls, runner):
        queue = {**SAMPLE_QUEUE, "scheduleStrategy": 0, "usedQuota": {"computing": {
            "NVIDIA_A100-SXM4-40GB": {"total": {"high": 56, "medium": 0},
                                      "used": {"high": 53, "low": 4}}}}}
        api = self._api(mock_api_cls, dedicated=[queue])
        api.queue_waiting_jobs.return_value = [
            {"priority": "low", "totalAcceleratorCount": 8},
            {"priority": "high", "totalAcceleratorCount": 2}]
        result = runner.invoke(cli, ["queues", "--category", "dedicated"])
        assert result.exit_code == 0, result.output
        row = next(l for l in result.output.splitlines() if "jiuding_airs1_h100" in l)
        assert "NVIDIA_A100-SXM4-40GB" in row
        assert row.split()[row.split().index("NVIDIA_A100-SXM4-40GB") + 1:][:3] == \
            ["56", "53", "3"]
        assert _waiting_cell(result.output, "jiuding_airs1_h100") == "1"
        assert _wait_cards_cell(result.output, "jiuding_airs1_h100") == "2"

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_traverse_queue_is_not_counted(self, mock_api_cls, runner):
        api = self._api(mock_api_cls, dedicated=[{**SAMPLE_QUEUE, "scheduleStrategy": 1}])
        result = runner.invoke(cli, ["queues", "--category", "dedicated"])
        assert _waiting_cell(result.output, "jiuding_airs1_h100") == "-"
        api.queue_waiting_jobs.assert_not_called()

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_shared_pool_waiting_is_per_mode(self, mock_api_cls, runner):
        pool = {"queueId": "s", "name": "Public-Pool-A100", "clusterDisplayName": "c",
                "quota": {"acceleratorCount": 8}, "used": {"acceleratorCount": 3}}
        api = self._api(mock_api_cls, shared=[pool])
        api.shared_waiting_counts.return_value = {
            ("QUEUE_CATEGORY_PUBLIC", "s"): 2, ("QUEUE_CATEGORY_IDLE", "s"): 5}
        api.shared_waiting_cards.return_value = {
            ("QUEUE_CATEGORY_PUBLIC", "s"): 64, ("QUEUE_CATEGORY_IDLE", "s"): 8}
        public = runner.invoke(cli, ["queues", "--category", "public"])
        idle = runner.invoke(cli, ["queues", "--category", "idle"])
        assert _waiting_cell(public.output, "Public-Pool-A100") == "2"
        # Idle may use any card of the cluster: only idle jobs wait ahead of it.
        assert _waiting_cell(idle.output, "Public-Pool-A100") == "5"
        assert _wait_cards_cell(public.output, "Public-Pool-A100") == "64"
        assert _wait_cards_cell(idle.output, "Public-Pool-A100") == "8"
        api.shared_waiting_cards.assert_called_with(
            api.shared_waiting_counts.return_value)

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_waiting_errors_show_dash(self, mock_api_cls, runner):
        from jrun.errors import ApiError
        api = self._api(mock_api_cls, dedicated=[{**SAMPLE_QUEUE, "scheduleStrategy": 2}])
        api.queue_waiting_jobs.side_effect = ApiError("job/select", 403, "forbidden")
        result = runner.invoke(cli, ["queues", "--category", "dedicated"])
        assert result.exit_code == 0, result.output
        assert _waiting_cell(result.output, "jiuding_airs1_h100") == "-"
        assert _wait_cards_cell(result.output, "jiuding_airs1_h100") == "-"


def _row(output, category, queue_name):
    """Cells of the table row for ``queue_name`` listed under ``category``."""
    return next(line.split() for line in output.splitlines()
                if queue_name in line and line.split()[0] == category)


class TestQueuesIdleCards:
    """Public rows show the public quota; idle rows only what idle jobs hold.

    Numbers from Public-Pool-Nvidia-H100 on 2026-12-15: public quota 424 with
    400 used, idle jobs holding 58 cards that the pool's ``used`` leaves out.
    """

    POOL = {"queueId": "h100", "name": "Public-Pool-Nvidia-H100",
            "clusterDisplayName": "c", "acceleratorModel": "H100",
            "quota": {"acceleratorCount": 424}, "used": {"acceleratorCount": 400}}

    def _api(self, mock_api_cls):
        api = TestQueuesWaiting._api(mock_api_cls, shared=[self.POOL])
        api.shared_waiting_counts.return_value = {
            ("QUEUE_CATEGORY_PUBLIC", "h100"): 6, ("QUEUE_CATEGORY_IDLE", "h100"): 1}
        api.shared_waiting_cards.return_value = {
            ("QUEUE_CATEGORY_PUBLIC", "h100"): 192, ("QUEUE_CATEGORY_IDLE", "h100"): 4}
        api.shared_idle_used_cards.return_value = {"h100": 58}
        return api

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_public_and_idle_rows_differ(self, mock_api_cls, runner):
        api = self._api(mock_api_cls)
        result = runner.invoke(cli, ["queues"])
        assert result.exit_code == 0, result.output
        # MODEL TOTAL USED FREE RUN/LIMIT WAITING WAIT_CARDS
        assert _row(result.output, "public", "Public-Pool-Nvidia-H100")[-7:] == [
            "H100", "424", "400", "24", "0/-", "6", "192"]
        assert _row(result.output, "idle", "Public-Pool-Nvidia-H100")[-7:] == [
            "H100", "-", "58", "-", "0/-", "1", "4"]
        api.shared_idle_used_cards.assert_called_once_with(["h100"])

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_idle_used_read_failure_shows_dash(self, mock_api_cls, runner):
        from jrun.errors import ApiError
        api = self._api(mock_api_cls)
        api.shared_idle_used_cards.side_effect = ApiError("job/select", 500, "boom")
        result = runner.invoke(cli, ["queues", "--category", "idle"])
        assert result.exit_code == 0, result.output
        assert _row(result.output, "idle", "Public-Pool-Nvidia-H100")[-7:-3] == [
            "H100", "-", "-", "-"]

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_public_only_skips_idle_read(self, mock_api_cls, runner):
        api = self._api(mock_api_cls)
        result = runner.invoke(cli, ["queues", "--category", "public"])
        assert result.exit_code == 0, result.output
        api.shared_idle_used_cards.assert_not_called()

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_idle_json_has_nulls_when_read_fails(self, mock_api_cls, runner):
        from jrun.errors import ApiError
        api = self._api(mock_api_cls)
        api.shared_idle_used_cards.side_effect = ApiError("job/select", 500, "boom")
        result = runner.invoke(cli, ["queues", "--category", "idle", "--json"])
        assert result.exit_code == 0, result.output
        row = json.loads(result.output)["queues"][0]
        assert row["resources"] == [{"model": "H100", "total": None, "used": None,
                                     "free": None}]
        assert (row["waiting"], row["waiting_cards"]) == (1, 4)


class TestGpuUsage:
    SAMPLE_ITEMS = [
        {"jobId": "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "ownerName": "dev1",
         "queueName": "q1", "clusterDisplayName": "北京-大兴", "stateName": "Running",
         "acceleratorReq": 8, "acceleratorUtil": 0.723, "fbmemUtil": 0.456,
         "cpuUtil": 0.1, "memUtil": 0.2},
        {"jobId": "bbbbbbbb-bbbb-cccc-dddd-eeeeeeeeeeee", "ownerName": "dev2",
         "queueName": "q2", "clusterName": "dx-calc1", "stateName": "Cancelled",
         "acceleratorReq": 0, "acceleratorUtil": -1, "cpuUtil": -1, "memUtil": -1},
    ]

    def _mock_api(self, mock_api_cls, items):
        mock_api = MagicMock()
        mock_api.job_snapshots_all.return_value = items
        mock_api_cls.return_value = mock_api
        return mock_api

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_running_only_by_default(self, mock_api_cls, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._mock_api(mock_api_cls, self.SAMPLE_ITEMS)

        result = runner.invoke(cli, ["gpu-usage"])

        assert result.exit_code == 0
        assert "aaaaaaaa" in result.output
        assert "72.3%" in result.output
        assert "45.6%" in result.output  # GMEM% from fbmemUtil
        assert "GMEM%" in result.output
        assert "bbbbbbbb" not in result.output  # Cancelled filtered out

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_all_flag_includes_finished(self, mock_api_cls, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._mock_api(mock_api_cls, self.SAMPLE_ITEMS)

        result = runner.invoke(cli, ["gpu-usage", "--all", "--include-cpu"])
        assert "bbbbbbbb" in result.output
        # acceleratorUtil=-1 renders as '-'
        assert "-" in result.output

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_gpu_only_by_default(self, mock_api_cls, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        cpu_job = {"jobId": "cccccccc-0000-0000-0000-000000000000",
                   "ownerName": "dev3", "queueName": "q1", "stateName": "Running",
                   "acceleratorReq": 0, "acceleratorUtil": -1}
        self._mock_api(mock_api_cls, self.SAMPLE_ITEMS + [cpu_job])

        result = runner.invoke(cli, ["gpu-usage"])
        assert "aaaaaaaa" in result.output
        assert "cccccccc" not in result.output  # CPU-only job hidden

        result = runner.invoke(cli, ["gpu-usage", "--include-cpu"])
        assert "cccccccc" in result.output

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_status_filter(self, mock_api_cls, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        self._mock_api(mock_api_cls, self.SAMPLE_ITEMS)

        result = runner.invoke(cli, ["gpu-usage", "-s", "cancelled", "--include-cpu"])
        assert result.exit_code == 0
        assert "bbbbbbbb" in result.output
        assert "aaaaaaaa" not in result.output

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_sort_by_gpus(self, mock_api_cls, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        items = [
            {"jobId": "11111111-0000-0000-0000-000000000000", "ownerName": "a",
             "queueName": "q", "stateName": "Running", "acceleratorReq": 1,
             "beginTime": "2000"},
            {"jobId": "22222222-0000-0000-0000-000000000000", "ownerName": "b",
             "queueName": "q", "stateName": "Running", "acceleratorReq": 8,
             "beginTime": "1000"},
        ]
        self._mock_api(mock_api_cls, items)

        # Default: newest first (time desc).
        result = runner.invoke(cli, ["gpu-usage"])
        assert result.output.index("11111111") < result.output.index("22222222")

        # Sort by GPU count desc.
        result = runner.invoke(cli, ["gpu-usage", "--sort", "gpus"])
        assert result.output.index("22222222") < result.output.index("11111111")

        # Ascending time: oldest first.
        result = runner.invoke(cli, ["gpu-usage", "--asc"])
        assert result.output.index("22222222") < result.output.index("11111111")

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_fetches_via_job_snapshots_all(self, mock_api_cls, runner, tmp_path, monkeypatch):
        monkeypatch.chdir(tmp_path)
        mock_api = self._mock_api(mock_api_cls, self.SAMPLE_ITEMS)

        result = runner.invoke(cli, ["gpu-usage"])
        assert result.exit_code == 0
        mock_api.job_snapshots_all.assert_called_once()

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_admin_hint_on_403(self, mock_api_cls, runner, tmp_path, monkeypatch):
        from jrun.errors import ApiError
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.job_snapshots_all.side_effect = ApiError("url", 403, "forbidden")
        mock_api_cls.return_value = mock_api
        result = runner.invoke(cli, ["gpu-usage"])
        assert result.exit_code == 1
        assert "admin token" in result.output

    def _category_api(self, mock_api_cls, monkeypatch, tmp_path, items):
        monkeypatch.chdir(tmp_path)
        api = self._mock_api(mock_api_cls, items)
        api.queue_kinds.return_value = {"q-ded": "dedicated", "q-shared": "shared"}
        return api

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_category_column_from_queue_and_priority(self, mock_api_cls, runner,
                                                    tmp_path, monkeypatch):
        api = self._category_api(mock_api_cls, monkeypatch, tmp_path, [
            {"jobId": "aaaaaaaa-1", "queueId": "q-ded", "queueName": "ded-queue",
             "priority": "high", "stateName": "Running", "acceleratorReq": 8},
            {"jobId": "bbbbbbbb-1", "queueId": "q-shared", "queueName": "Public-Pool-H20",
             "priority": "low", "stateName": "Running", "acceleratorReq": 8},
            {"jobId": "cccccccc-1", "queueId": "missing", "queueName": "other",
             "stateName": "Running", "acceleratorReq": 8},
        ])
        result = runner.invoke(cli, ["gpu-usage"])
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        assert "CATEGORY" in lines[0]
        start = lines[0].index("CATEGORY")
        cell = lambda prefix: next(l for l in lines if prefix in l)[start:start + 10].strip()
        # A dedicated queue is dedicated even at priority high; a shared pool
        # follows its pinned priority; an unlisted queue stays unknown.
        assert cell("aaaaaaaa") == "dedicated"
        assert cell("bbbbbbbb") == "idle"
        assert cell("cccccccc") == "-"
        api.queue_kinds.assert_called_once_with(proj_id=None, projset_id=None)

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_category_filter(self, mock_api_cls, runner, tmp_path, monkeypatch):
        self._category_api(mock_api_cls, monkeypatch, tmp_path, [
            {"jobId": "aaaaaaaa-1", "queueId": "q-ded", "queueName": "ded-queue",
             "stateName": "Running", "acceleratorReq": 8},
            {"jobId": "bbbbbbbb-1", "queueId": "q-shared", "queueName": "Public-Pool-H20",
             "priority": "high", "stateName": "Running", "acceleratorReq": 8},
        ])
        result = runner.invoke(cli, ["gpu-usage", "--category", "public"])
        assert result.exit_code == 0, result.output
        assert "bbbbbbbb" in result.output
        assert "aaaaaaaa" not in result.output

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_category_dash_when_queue_list_fails(self, mock_api_cls, runner,
                                                tmp_path, monkeypatch):
        from jrun.errors import ApiError
        api = self._category_api(mock_api_cls, monkeypatch, tmp_path, [
            {"jobId": "aaaaaaaa-1", "queueId": "q-ded", "queueName": "ded-queue",
             "stateName": "Running", "acceleratorReq": 8},
        ])
        api.queue_kinds.side_effect = ApiError("queue/select", 403, "forbidden")
        result = runner.invoke(cli, ["gpu-usage"])
        assert result.exit_code == 0, result.output
        lines = result.output.splitlines()
        start = lines[0].index("CATEGORY")
        assert next(l for l in lines if "aaaaaaaa" in l)[start:start + 10].strip() == "-"

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_category_filter_fails_when_queue_list_fails(self, mock_api_cls, runner,
                                                        tmp_path, monkeypatch):
        from jrun.errors import ApiError
        api = self._category_api(mock_api_cls, monkeypatch, tmp_path, [
            {"jobId": "aaaaaaaa-1", "queueId": "q-ded", "queueName": "ded-queue",
             "stateName": "Running", "acceleratorReq": 8},
        ])
        api.queue_kinds.side_effect = ApiError("queue/select", 403, "forbidden")
        result = runner.invoke(cli, ["gpu-usage", "--category", "public"])
        assert result.exit_code == 1
        assert "forbidden" in result.output


class TestQueuesJson:
    @patch("jrun.commands.inspect.PlatformAPI")
    def test_json_rows(self, mock_api_cls, runner, tmp_path, monkeypatch):
        from jrun.api import PlatformAPI as RealAPI
        mock_api_cls.queue_free_resources = RealAPI.queue_free_resources
        monkeypatch.chdir(tmp_path)
        mock_api = MagicMock()
        mock_api.list_shared_queue_job_counts.return_value = [{
            "queue": {
                "queueId": "shared-q", "name": "Public-Pool-H20",
                "acceleratorModel": "H20", "clusterId": "c", "zoneId": "z",
                "clusterDisplayName": "cluster", "zoneDisplayName": "zone",
                "quota": {"acceleratorCount": 8}, "used": {"acceleratorCount": 3},
            },
            "runningCount": 2}]
        mock_api.shared_queue_limits.return_value = {"max_idle_jobs_per_projset": 5}
        mock_api.shared_waiting_counts.return_value = {}
        mock_api.shared_waiting_cards.return_value = {}
        mock_api.shared_idle_used_cards.return_value = {"shared-q": 6}
        mock_api_cls.return_value = mock_api

        result = runner.invoke(cli, ["queues", "--category", "idle", "--projset-id", "ps-1",
                                     "--json"])

        assert result.exit_code == 0, result.output
        row = json.loads(result.output)["queues"][0]
        assert row["category"] == "idle"
        assert row["queue_name"] == "Public-Pool-H20"
        assert row["queue_id"] == "shared-q"
        # Idle rows: the cluster capacity is unknown, used = cards idle jobs hold.
        assert row["resources"] == [{"model": "H20", "total": None, "used": 6, "free": None}]
        assert (row["running"], row["limit"]) == (2, 5)
        assert mock_api.list_shared_queue_job_counts.call_args.kwargs["projset_id"] == "ps-1"

    @patch("jrun.commands.inspect.PlatformAPI")
    def test_json_empty(self, mock_api_cls, runner):
        mock_api = MagicMock()
        mock_api.list_queues.return_value = []
        mock_api_cls.return_value = mock_api
        result = runner.invoke(cli, ["queues", "--category", "dedicated", "--json"])
        assert json.loads(result.output) == {"queues": []}
