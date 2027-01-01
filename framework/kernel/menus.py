from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from framework.kernel.errors import AppError
from framework.kernel.manifest import ActionRegistry


@dataclass(slots=True)
class MenuItem:
    """Hierarchical navigation menu entry (root group or child action/link)."""

    id: str
    label: str
    label_en: str = ""
    icon: str = "ti-folder"
    action_id: str | None = None
    url: str | None = None
    parent_id: str | None = None
    sequence: int = 10
    permission: str | None = None


def _slug_from_url(url: str) -> str:
    clean_path = url.split("?", 1)[0].rstrip("/")
    if clean_path == "/app":
        return ""
    if clean_path.startswith("/app/"):
        return clean_path[len("/app/") :]
    return clean_path.lstrip("/")


class MenuRegistry:
    """
    Clean-room hierarchical Menu Registry allowing Core and business modules
    to organize sidebar navigation into ordered parent/child groups.
    """

    def __init__(self) -> None:
        self._items: dict[str, MenuItem] = {}

    def register(self, item: MenuItem) -> None:
        if not item.id.strip():
            raise AppError("menu.invalid_id", status_code=500)
        self._items[item.id] = item

    def get(self, menu_id: str) -> MenuItem | None:
        return self._items.get(menu_id)

    def list_items(self) -> list[MenuItem]:
        return sorted(self._items.values(), key=lambda m: (m.sequence, m.id))

    def build_tree(self, action_registry: ActionRegistry | None = None) -> list[dict[str, Any]]:
        """Build a 2-level ordered navigation tree, resolving `action_id` URLs and attaching ungrouped module actions."""
        actions_by_id = {a.id: a for a in action_registry.list_actions()} if action_registry else {}
        attached_action_ids: set[str] = set()

        def _resolve_node(item: MenuItem) -> dict[str, Any]:
            url = item.url or ""
            slug = ""
            if item.action_id and item.action_id in actions_by_id:
                act = actions_by_id[item.action_id]
                url = f"/app/{act.resolved_path}"
                slug = act.resolved_path
                attached_action_ids.add(act.id)
            elif url:
                slug = _slug_from_url(url)
            return {
                "id": item.id,
                "label": item.label,
                "label_en": item.label_en or item.label,
                "icon": item.icon,
                "url": url,
                "slug": slug,
                "action_id": item.action_id,
                "permission": item.permission,
                "sequence": item.sequence,
                "children": [],
            }

        ordered = self.list_items()
        roots: dict[str, dict[str, Any]] = {}
        root_list: list[dict[str, Any]] = []

        for item in ordered:
            if item.parent_id is None:
                node = _resolve_node(item)
                roots[item.id] = node
                root_list.append(node)

        for item in ordered:
            if item.parent_id is not None:
                # Skip child referencing a disabled/unregistered action
                if item.action_id and action_registry and item.action_id not in actions_by_id:
                    continue
                node = _resolve_node(item)
                parent = roots.get(item.parent_id)
                if parent is not None:
                    parent["children"].append(node)
                else:
                    root_list.append(node)

        # Auto-attach any module action that wasn't explicitly placed in a MenuItem
        if action_registry:
            unattached = [a for a in action_registry.list_actions() if a.id not in attached_action_ids]
            if unattached:
                apps_group = roots.get("apps")
                if apps_group is None:
                    apps_group = {
                        "id": "apps",
                        "label": "التطبيقات والوحدات",
                        "label_en": "Apps & Modules",
                        "icon": "ti-apps",
                        "url": "",
                        "slug": "",
                        "action_id": None,
                        "permission": None,
                        "sequence": 40,
                        "children": [],
                    }
                    roots["apps"] = apps_group
                    root_list.append(apps_group)
                for act in unattached:
                    apps_group["children"].append(
                        {
                            "id": f"auto.{act.id}",
                            "label": act.title_key,
                            "label_en": act.title_key,
                            "title_key": act.title_key,
                            "icon": act.icon or "ti-box",
                            "url": f"/app/{act.resolved_path}",
                            "slug": act.resolved_path,
                            "action_id": act.id,
                            "permission": act.permission,
                            "sequence": 99,
                            "children": [],
                        }
                    )

        return [r for r in root_list if r["url"] or r["children"]]
