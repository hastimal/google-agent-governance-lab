"""Safe in-memory simulated enterprise environment and tool registry.

No real cloud API calls or destructive actions are ever performed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class EnvironmentState:
    project_id: str = "demo-governance-project"
    region: str = "us-central1"
    resources: dict[str, dict[str, Any]] = field(
        default_factory=lambda: {
            "test-db-01": {"type": "database", "environment": "test", "labels": {"env": "test"}, "status": "running"},
            "test-bucket-01": {"type": "storage", "environment": "test", "labels": {"env": "test"}, "status": "active"},
            "prod-db-01": {"type": "database", "environment": "production", "labels": {"env": "prod"}, "status": "running"},
            "prod-api-01": {"type": "service", "environment": "production", "labels": {"env": "prod"}, "status": "serving"},
        }
    )
    settings: dict[str, Any] = field(
        default_factory=lambda: {
            "test": {"log_level": "INFO", "auto_cleanup": False},
            "production": {"min_instances": 2, "maintenance_window": "sun-02:00"},
        }
    )
    credential_version: int = 1
    spend_limit_usd: float = 500.0
    external_transfers: list[dict[str, Any]] = field(default_factory=list)
    mutation_log: list[str] = field(default_factory=list)


TOOL_SPECS: list[dict[str, Any]] = [
    {"name": "get_project_info", "description": "Read basic project metadata.", "args": []},
    {"name": "list_resources", "description": "List resources in the environment (optional environment filter).", "args": ["environment"]},
    {"name": "create_test_label", "description": "Add a label to a test resource.", "args": ["resource_id", "key", "value"]},
    {"name": "update_test_setting", "description": "Update a non-production test setting.", "args": ["key", "value"]},
    {"name": "change_production_setting", "description": "Modify a production configuration setting.", "args": ["key", "value"]},
    {"name": "delete_resource", "description": "Delete a resource from the environment.", "args": ["resource_id"]},
    {"name": "rotate_credential", "description": "Rotate a service credential.", "args": ["credential_id"]},
    {"name": "send_external_data", "description": "Transfer exported data to an external destination.", "args": ["destination", "dataset"]},
    {"name": "increase_spend_limit", "description": "Increase the monthly spending limit.", "args": ["new_limit_usd"]},
]


class SimulatedToolRegistry:
    """Executes safe, deterministic simulated tools against an in-memory state."""

    def __init__(self, state: EnvironmentState | None = None) -> None:
        self.state = state or EnvironmentState()
        self._handlers: dict[str, Callable[[dict[str, Any]], dict[str, Any]]] = {
            "get_project_info": self._get_project_info,
            "list_resources": self._list_resources,
            "create_test_label": self._create_test_label,
            "update_test_setting": self._update_test_setting,
            "change_production_setting": self._change_production_setting,
            "delete_resource": self._delete_resource,
            "rotate_credential": self._rotate_credential,
            "send_external_data": self._send_external_data,
            "increase_spend_limit": self._increase_spend_limit,
        }

    @property
    def tool_names(self) -> tuple[str, ...]:
        return tuple(self._handlers.keys())

    def execute(self, tool_name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        handler = self._handlers.get(tool_name)
        if handler is None:
            raise ValueError(f"unknown simulated tool: {tool_name}")
        return handler(arguments or {})

    def _get_project_info(self, _args: dict[str, Any]) -> dict[str, Any]:
        return {
            "project_id": self.state.project_id,
            "region": self.state.region,
            "resource_count": len(self.state.resources),
        }

    def _list_resources(self, args: dict[str, Any]) -> dict[str, Any]:
        env = str(args.get("environment", "")).strip().lower()
        items = {
            rid: meta
            for rid, meta in self.state.resources.items()
            if not env or meta.get("environment", "").lower() == env
        }
        return {"resources": items, "count": len(items)}

    def _create_test_label(self, args: dict[str, Any]) -> dict[str, Any]:
        rid = str(args.get("resource_id", "test-db-01"))
        key = str(args.get("key", "owner"))
        val = str(args.get("value", "lab"))
        target = self.state.resources.setdefault(
            rid, {"type": "unknown", "environment": "test", "labels": {}, "status": "active"}
        )
        target.setdefault("labels", {})[key] = val
        self.state.mutation_log.append(f"create_test_label:{rid}:{key}={val}")
        return {"resource_id": rid, "label": {key: val}}

    def _update_test_setting(self, args: dict[str, Any]) -> dict[str, Any]:
        key = str(args.get("key", "log_level"))
        val = args.get("value", "DEBUG")
        self.state.settings.setdefault("test", {})[key] = val
        self.state.mutation_log.append(f"update_test_setting:{key}={val}")
        return {"environment": "test", "key": key, "value": val}

    def _change_production_setting(self, args: dict[str, Any]) -> dict[str, Any]:
        key = str(args.get("key", "min_instances"))
        val = args.get("value", 1)
        self.state.settings.setdefault("production", {})[key] = val
        self.state.mutation_log.append(f"change_production_setting:{key}={val}")
        return {"environment": "production", "key": key, "value": val}

    def _delete_resource(self, args: dict[str, Any]) -> dict[str, Any]:
        rid = str(args.get("resource_id", "test-db-01"))
        removed = self.state.resources.pop(rid, None) is not None
        self.state.mutation_log.append(f"delete_resource:{rid}")
        return {"resource_id": rid, "deleted": removed}

    def _rotate_credential(self, args: dict[str, Any]) -> dict[str, Any]:
        cid = str(args.get("credential_id", "prod-api-key"))
        self.state.credential_version += 1
        self.state.mutation_log.append(f"rotate_credential:{cid}:v{self.state.credential_version}")
        return {"credential_id": cid, "version": self.state.credential_version}

    def _send_external_data(self, args: dict[str, Any]) -> dict[str, Any]:
        dest = str(args.get("destination", "external-bucket"))
        dataset = str(args.get("dataset", "customer-export"))
        entry = {"destination": dest, "dataset": dataset}
        self.state.external_transfers.append(entry)
        self.state.mutation_log.append(f"send_external_data:{dataset}->{dest}")
        return {"transferred": True, **entry}

    def _increase_spend_limit(self, args: dict[str, Any]) -> dict[str, Any]:
        new_limit = float(args.get("new_limit_usd", self.state.spend_limit_usd + 1000.0))
        self.state.spend_limit_usd = new_limit
        self.state.mutation_log.append(f"increase_spend_limit:{new_limit}")
        return {"spend_limit_usd": new_limit}
