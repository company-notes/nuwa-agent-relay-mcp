"""Keep T3 Inbox receivers alive independently of native MCP and Worker Provider sessions."""

import logging
from threading import Event

from filelock import FileLock

from .NativeWorkReceiver import NativeWorkReceiver
from .RemoteWorkClient import RemoteWorkClient
from .T3ThreadClient import T3ThreadClient
from .T3WorkRegistry import T3BindingError, T3WorkRegistry


logger = logging.getLogger(__name__)


class T3WorkReceiver(NativeWorkReceiver):
    def __init__(self, config, remote, registry, binding, peer, reconnectDelay):
        self.registry = registry
        self.binding = binding
        super().__init__(config, remote, peer, binding.identity, binding.sessionID, reconnectDelay)

    def _verifyHost(self) -> None:
        self.registry.verify(self.binding)

    def _operation(self):
        return self.registry.guard(self.binding)

    def _openStream(self):
        if self.remote.origin != self.binding.origin:
            raise T3BindingError("The registered T3 work belongs to another MCP origin.")

        status = RemoteWorkClient.value(self.remote.call(
            self.identity.nativeID, "agentAddressGetStatus", {}, mode=self.identity.mode,
        ))
        session = status.get("session")
        if not isinstance(session, dict) or session.get("sessionID") != self.sessionID or session.get("bound") is not True:
            raise T3BindingError("The original T3 work Session is no longer authorized.")

        return super()._openStream()


class T3InboxService:
    """Watch local registrations, then reuse the existing event-only receiver for each."""

    def __init__(self, config, remote, registry=None, clientFactory=T3ThreadClient, reconnectDelay=5):
        self.config = config
        self.remote = remote
        self.registry = registry or T3WorkRegistry(config)
        self.clientFactory = clientFactory
        self.reconnectDelay = reconnectDelay
        self.receivers = {}

    def _stop(self, nativeID):
        receiver = self.receivers[nativeID]
        receiver.stop()
        # Do not replace or exit an active receiver while native submission is in progress.
        receiver.worker.join()
        del self.receivers[nativeID]

    def _reconcile(self):
        bindings = self.registry.bindings()

        for nativeID, receiver in list(self.receivers.items()):
            if bindings.get(nativeID) != receiver.binding:
                self._stop(nativeID)

        for nativeID, binding in bindings.items():
            if nativeID in self.receivers:
                continue

            receiver = T3WorkReceiver(self.config, self.remote, self.registry, binding,
                                      self.clientFactory(binding.target), self.reconnectDelay)
            receiver.start()
            self.receivers[nativeID] = receiver

    def serve(self, stopEvent: Event | None = None) -> None:
        stop = stopEvent or Event()
        directory = self.config.configDir()
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)

        with FileLock(str(directory / "native-t3-service.lock"), timeout=0):
            logger.info("T3 native Inbox service started.")

            try:
                while not stop.is_set() and not self.config.nativeInboxStopPath().exists():
                    self._reconcile()
                    # Local configuration wait only. Inbox traffic remains WebSocket-driven.
                    stop.wait(0.5)
            finally:
                for nativeID in list(self.receivers):
                    self._stop(nativeID)
