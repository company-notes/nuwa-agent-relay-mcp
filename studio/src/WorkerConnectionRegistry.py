"""Private registry for explicitly authorized Worker connections."""

import json
import re
from uuid import uuid4


class WorkerConnectionRegistry:
    def __init__(self, config):
        self.config = config
        self.path = config.workerBridgePath()

    @staticmethod
    def validRoute(route) -> bool:
        return isinstance(route, str) and re.fullmatch(r"[a-f0-9]{64}", route) is not None

    def snapshot(self) -> dict[str, str]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}

        # Preserve the existing owner's single connection on upgrade.
        if isinstance(data, dict) and set(data) == {"route"}:
            data = {"connections": {data["route"]: "legacy"}}

        if not isinstance(data, dict) or set(data) != {"connections"}:
            raise ValueError("Invalid Worker connection registry.")

        connections = data["connections"]

        if not isinstance(connections, dict) or not all(
            self.validRoute(route) and isinstance(revision, str) and
            (revision == "legacy" or re.fullmatch(r"[a-f0-9]{32}", revision))
            for route, revision in connections.items()
        ):
            raise ValueError("Invalid Worker connection registry.")

        return connections

    def require(self, route: str) -> str:
        connections = self.snapshot()
        if route not in connections:
            raise RuntimeError("The selected Worker connection is not authorized locally.")

        return connections[route]

    def add(self, route: str) -> None:
        if not self.validRoute(route):
            raise ValueError("Invalid Worker connection identifier.")

        connections = self.snapshot()
        connections[route] = uuid4().hex
        self.config.writePrivate(self.path, {"connections": connections})

    def remove(self, route: str) -> None:
        connections = self.snapshot()
        del connections[route]

        if connections:
            self.config.writePrivate(self.path, {"connections": connections})
        else:
            self.path.unlink()
