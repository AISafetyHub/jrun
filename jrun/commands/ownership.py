"""Approval-item command: the 审批事项 list for public-queue submissions."""

import click

from jrun.api import PlatformAPI, flatten_ownership
from jrun.commands import echo_json, fail
from jrun.errors import ApiError
from jrun.formatter import display_width, pad


def register(cli):
    cli.add_command(ownership)


@click.command()
@click.option("--proj-id", default=None, help="Project ID header (default: none)")
@click.option("--projset-id", default=None,
              help="Project set ID (default: first joined project set)")
@click.option("--tree", "as_tree", is_flag=True,
              help="Show the department/special/module/item tree")
@click.option("--json", "as_json", is_flag=True, help="Print the approval items as JSON")
def ownership(proj_id, projset_id, as_tree, as_json):
    """List approval items (审批事项) and their IDs for run_options.ownership."""
    api = PlatformAPI()
    try:
        tree = api.ownership_tree(proj_id=proj_id, projset_id=projset_id)
    except ApiError as e:
        if e.status_code == 403:
            fail(f"{e} (try --projset-id)")
        fail(e)
    items = flatten_ownership(tree)
    if as_json:
        payload = {
            "department_name": tree.get("departmentName") or "",
            "total": len(items),
            "levels": tree.get("levels") or [],
            "items": items,
        }
        if as_tree:
            payload["tree"] = _tree_json(tree.get("tree"))
        echo_json(payload)
        return
    if as_tree:
        _print_tree(tree, items)
        return
    if not items:
        click.echo("No approval items for this account.")
        return
    width = max([display_width(item["item_id"]) for item in items] + [2])
    click.echo(f"  {pad('ID', width)}  PATH")
    for item in items:
        click.echo(f"  {pad(item['item_id'], width)}  {item['path']}")
    department = tree.get("departmentName") or "unknown department"
    click.echo(f"\nTotal: {len(items)} item(s) in {department}")


def _print_tree(tree: dict, items: list[dict]):
    selectable = {item["item_id"] for item in items}
    titles = {level.get("level"): level.get("title") or level.get("level")
              for level in tree.get("levels") or [] if isinstance(level, dict)}

    def walk(nodes, depth):
        for node in nodes or []:
            if not isinstance(node, dict):
                continue
            level = node.get("level")
            label = titles.get(level, level)
            marker = "  (selectable)" if str(node.get("id")) in selectable else ""
            click.echo("  " * depth + f"[{label}] {node.get('name')}  "
                       f"({node.get('id')}){marker}")
            walk(node.get("children"), depth + 1)

    walk(tree.get("tree"), 0)
    if not tree.get("tree"):
        click.echo("No approval items for this account.")


def _tree_json(nodes) -> list[dict]:
    return [
        {"id": node.get("id"), "level": node.get("level"), "name": node.get("name"),
         "children": _tree_json(node.get("children"))}
        for node in nodes or [] if isinstance(node, dict)
    ]
