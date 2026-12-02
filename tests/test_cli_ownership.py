import json
from unittest.mock import MagicMock, patch

from jrun.cli import cli
from jrun.errors import ApiError
from tests.test_api import SAMPLE_TREE


def _api(tree=None, error=None):
    api = MagicMock()
    if error is not None:
        api.ownership_tree.side_effect = error
    else:
        api.ownership_tree.return_value = tree if tree is not None else SAMPLE_TREE
    return api


def _invoke(runner, args, api):
    with patch("jrun.commands.ownership.PlatformAPI", return_value=api):
        return runner.invoke(cli, ["ownership"] + args)


class TestOwnershipCommand:
    def test_flat_output_lists_ids_and_name_paths(self, runner):
        result = _invoke(runner, [], _api())
        assert result.exit_code == 0, result.output
        assert "Item A" in result.output
        assert "Dept/Spec/Mod/Item A" in result.output
        assert "Total: 1 item(s) in Dept" in result.output

    def test_tree_output_uses_platform_level_titles(self, runner):
        result = _invoke(runner, ["--tree"], _api())
        assert result.exit_code == 0, result.output
        assert "[部门] Dept" in result.output
        assert "[事项] Item A" in result.output
        assert "(selectable)" in result.output
        assert "EmptyMod" in result.output

    def test_json_shape(self, runner):
        result = _invoke(runner, ["--json"], _api())
        assert result.exit_code == 0, result.output
        payload = json.loads(result.output)
        assert payload["department_name"] == "Dept"
        assert payload["total"] == 1
        assert payload["items"][0]["item_id"] == "4"
        assert payload["items"][0]["path"] == "Dept/Spec/Mod/Item A"
        assert "tree" not in payload

    def test_json_tree_includes_children(self, runner):
        result = _invoke(runner, ["--json", "--tree"], _api())
        payload = json.loads(result.output)
        assert payload["tree"][0]["name"] == "Dept"
        assert payload["tree"][0]["children"][0]["name"] == "Spec"

    def test_context_flags_are_forwarded(self, runner):
        api = _api()
        _invoke(runner, ["--proj-id", "p1", "--projset-id", "ps1"], api)
        api.ownership_tree.assert_called_once_with(proj_id="p1", projset_id="ps1")

    def test_empty_tree_exits_zero(self, runner):
        result = _invoke(runner, [], _api({"tree": [], "levels": []}))
        assert result.exit_code == 0
        assert "No approval items" in result.output

    def test_api_error_is_formatted(self, runner):
        result = _invoke(runner, [], _api(error=ApiError("/tree", 500, "boom")))
        assert result.exit_code == 1
        assert result.output.startswith("Error: ") or "Error: " in result.output
        assert "boom" in result.output

    def test_forbidden_hints_projset_id(self, runner):
        result = _invoke(runner, [], _api(error=ApiError("/tree", 403, "denied")))
        assert result.exit_code == 1
        assert "--projset-id" in result.output
