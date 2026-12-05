"""Run the approved local MCP Provider independently of native work threads."""

import logging
import time
from enum import Enum
from threading import Event, Thread
from uuid import UUID

import httpx
from filelock import FileLock

from .LocalMCPClient import LocalMCPError
from .WorkerBridgeClient import WorkerBridgeRejected
from .WorkerConnectionRegistry import WorkerConnectionRegistry


logger = logging.getLogger(__name__)


class WorkerSharingMode(str, Enum):
    KEEP = "keep"
    SHARE = "share"
    ISOLATE = "isolate"


class WorkerBridgeService:
    def __init__(self, config, bridge, provider):
        self.config = config
        self.bridge = bridge
        self.provider = provider
        self.connections = WorkerConnectionRegistry(config)

    def authorizationLock(self) -> FileLock:
        directory = self.config.configDir()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)

        return FileLock(str(directory / "worker-pair.lock"), timeout=0)

    def pair(self, code: str) -> str:
        expected, _ = self.bridge.routeFromCode(code)
        route = self.bridge.pair(code)

        if route != expected:
            raise RuntimeError("Studio pairing returned an unexpected connection.")

        self.connections.add(route)
        return route

    def pairedRoutes(self) -> dict[str, str]:
        return self.connections.snapshot()

    def route(self) -> str:
        routes = self.pairedRoutes()

        if len(routes) != 1:
            raise RuntimeError("Select one explicit Worker connection.")

        return next(iter(routes))

    def authorizeAssistant(self, identity: dict, webhook: dict | None, route: str,
                           sharing: WorkerSharingMode = WorkerSharingMode.KEEP) -> None:
        self.connections.require(route)
        settings = {"webhook": webhook}

        if sharing == WorkerSharingMode.SHARE:
            peers = [peer for peer in self.pairedRoutes() if peer != route]

            if not peers:
                raise LocalMCPError("No other authorized Worker connection is available to share.")

            settings["sharedConnections"] = peers
        elif sharing == WorkerSharingMode.ISOLATE:
            settings["sharedConnections"] = []

        status = self.provider.assistantNotification(route, identity, settings)

        if not status["registered"] or status["enabled"] != (webhook is not None):
            raise LocalMCPError("Gateway did not confirm the assistant registration.")

    def revoke(self, route: str | None = None) -> None:
        selected = self.route() if route is None else route
        self.connections.require(selected)
        self.bridge.revoke(selected)
        self.connections.remove(selected)

    def _catalog(self) -> list[dict]:
        try:
            return self.provider.catalog()
        except (LocalMCPError, httpx.HTTPError, OSError, ValueError) as error:
            logger.warning("Worker Provider unavailable (errorType=%s)", type(error).__name__)

            return []

    def _execute(self, request: dict, route: str, revision: str) -> dict:
        try:
            if self.pairedRoutes().get(route) != revision:
                raise LocalMCPError("The active Worker authorization changed.")

            return self.provider.call(request["name"], request["arguments"], route)
        except LocalMCPError as error:
            logger.warning("Worker tool rejected (errorType=%s)", type(error).__name__)

            return {"isError": True, "content": [{"type": "text", "text": str(error)}]}
        except (httpx.HTTPError, OSError, ValueError) as error:
            logger.warning("Worker tool could not be confirmed (errorType=%s)", type(error).__name__)

            return {"isError": True, "content": [{
                "type": "text",
                "text": "Local Worker operation could not be confirmed. Check existing jobs; "
                        "reuse the original requestId for an uncertain dispatch. If automatic notifications "
                        "are not configured, finish authorization on the local Studio page first.",
            }]}

    def exchange(self, route: str, revision: str | None = None) -> None:
        current = self.connections.require(route)
        if revision is not None and revision != current:
            raise LocalMCPError("The active Worker authorization changed.")

        request = self.bridge.poll(route, self._catalog())

        if request is None:
            return

        if (not isinstance(request, dict) or not isinstance(request.get("requestID"), str) or
                str(UUID(request["requestID"])) != request["requestID"] or
                not isinstance(request.get("name"), str) or not isinstance(request.get("arguments"), dict)):
            raise ValueError("Invalid remote Worker request.")

        result = self._execute(request, route, current)

        self.bridge.result(route, request["requestID"], result)

    def _serveConnection(self, route: str, revision: str, stop: Event) -> None:
        while not stop.is_set() and not self.config.workerStopPath().exists():
            if self.pairedRoutes().get(route) != revision:
                return

            try:
                self.exchange(route, revision)
            except WorkerBridgeRejected as error:
                logger.warning("Worker bridge rejected exchange (status=%s, connection=%s)", error.status, route[:8])

                if error.status in (401, 403):
                    logger.warning("Worker connection authorization expired or was revoked; reconnect from Studio.")
                    return

                stop.wait(2)
            except (httpx.HTTPError, OSError, ValueError, RuntimeError) as error:
                # Reconnect without repeating an uncertain tool invocation.
                logger.warning("Worker bridge exchange interrupted (errorType=%s, connection=%s)",
                               type(error).__name__, route[:8])
                stop.wait(2)

    def serve(self) -> None:
        if not self.pairedRoutes() or self.config.workerStopPath().exists():
            return

        lock = self.config.workerBridgePath().with_suffix(".lock")
        workers: dict[str, tuple[str, Event, Thread]] = {}

        with FileLock(str(lock), timeout=0):
            try:
                while not self.config.workerStopPath().exists():
                    connections = self.pairedRoutes()

                    for route, (revision, stop, worker) in list(workers.items()):
                        if connections.get(route) != revision:
                            stop.set()
                            worker.join()
                            del workers[route]

                    if not connections:
                        return

                    for route, revision in connections.items():
                        if route in workers:
                            continue

                        stop = Event()
                        worker = Thread(target=self._serveConnection, args=(route, revision, stop),
                                        name="nuwa-worker-connection", daemon=True)
                        workers[route] = (revision, stop, worker)
                        worker.start()

                    # Observe local owner authorizations, never poll another grant's remote queue.
                    time.sleep(0.5)
            finally:
                for _, stop, _ in workers.values():
                    stop.set()

                for _, _, worker in workers.values():
                    worker.join()
