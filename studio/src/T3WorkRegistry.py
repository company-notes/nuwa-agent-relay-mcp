"""Private routing registrations for T3 application threads, independent of provider processes."""

import json
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from filelock import FileLock

from .NativeWorkIdentity import NativeWorkIdentity


class T3BindingError(RuntimeError):
    """A trusted local T3 route could not be established or retained."""


@dataclass(frozen=True)
class T3WorkTarget:
    identity: NativeWorkIdentity
    threadID: str
    executable: str
    home: str | None

    SUPPORTED_MODES = frozenset(("claude-code", "codex"))

    def __post_init__(self):
        if self.identity.mode not in self.SUPPORTED_MODES:
            raise T3BindingError("Unsupported T3 native work mode.")

        # T3 uses namespaced IDs for MCP-launched Threads; the host CLI verifies the exact ID.
        if not isinstance(self.threadID, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_:-]{0,127}", self.threadID):
            raise T3BindingError("T3 did not provide a valid application Thread ID.")

        if not isinstance(self.executable, str) or not Path(self.executable).is_absolute():
            raise T3BindingError("An installed T3 CLI is required.")
        if self.home is not None and (not isinstance(self.home, str) or not Path(self.home).is_absolute()):
            raise T3BindingError("T3 service home must be absolute.")


@dataclass(frozen=True)
class T3WorkBinding:
    target: T3WorkTarget
    sessionID: str
    origin: str

    def __post_init__(self):
        NativeWorkIdentity.canonicalID(self.sessionID)

    @classmethod
    def fromJSON(cls, value: dict):
        target = value["target"]
        # Released Claude-only registries have no mode field.
        identity = NativeWorkIdentity(target.get("mode", "claude-code"), target["native_id"])

        return cls(T3WorkTarget(identity, target["thread_id"], target["executable"], target["home"]),
                   value["session_id"], value["origin"])

    def toJSON(self) -> dict:
        return {"target": {"mode": self.identity.mode, "native_id": self.identity.nativeID,
                           "thread_id": self.target.threadID,
                           "executable": self.target.executable, "home": self.target.home},
                "session_id": self.sessionID, "origin": self.origin}

    @property
    def identity(self):
        return self.target.identity


class T3WorkRegistry:
    """One immutable destination per native work; serialize removal against delivery."""

    def __init__(self, config):
        self.config = config
        self.path = config.configDir() / "native-t3-works.json"

    def _lock(self, name: str):
        self.path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

        return FileLock(str(self.path.parent / name), timeout=120)

    def _bindingLock(self, nativeID: str):
        NativeWorkIdentity.canonicalID(nativeID)

        return self._lock("native-t3-" + nativeID + ".lock")

    def bindings(self) -> dict[str, T3WorkBinding]:
        with self._lock("native-t3-registry.lock"):
            return self._readBindings()

    def _readBindings(self) -> dict[str, T3WorkBinding]:
        if not self.path.is_file():
            return {}

        values = json.loads(self.path.read_text(encoding="utf-8"))["bindings"]
        bindings = {}

        for value in values:
            binding = T3WorkBinding.fromJSON(value)
            if self.config.remoteMCPOrigin(binding.origin) != binding.origin:
                raise T3BindingError("Invalid native T3 MCP origin.")

            nativeID = binding.identity.nativeID
            if nativeID in bindings:
                raise T3BindingError("Duplicate native T3 binding.")

            bindings[nativeID] = binding

        if (len({b.target.threadID for b in bindings.values()}) != len(bindings) or
                len({b.sessionID for b in bindings.values()}) != len(bindings)):
            raise T3BindingError("Ambiguous native T3 binding.")

        return bindings

    def _save(self, bindings):
        self.config.writePrivate(self.path, {"bindings": [binding.toJSON() for binding in bindings.values()]})

    def register(self, binding: T3WorkBinding) -> None:
        nativeID = binding.identity.nativeID

        with self._bindingLock(nativeID), self._lock("native-t3-registry.lock"):
            bindings = self._readBindings()
            previous = bindings.get(nativeID)

            if previous and (previous.identity != binding.identity or
                             previous.target.threadID != binding.target.threadID or
                             previous.sessionID != binding.sessionID or previous.origin != binding.origin):
                raise T3BindingError("Existing T3 work route changed. Explicitly suspend it before selecting another.")

            if any(key != nativeID and (row.target.threadID == binding.target.threadID or
                                        row.sessionID == binding.sessionID) for key, row in bindings.items()):
                raise T3BindingError("This T3 Thread or Relay Session already belongs to another registered work.")

            if previous != binding:
                bindings[nativeID] = binding
                self._save(bindings)

    def remove(self, identity: NativeWorkIdentity) -> None:
        nativeID = identity.nativeID

        with self._bindingLock(nativeID), self._lock("native-t3-registry.lock"):
            bindings = self._readBindings()
            binding = bindings.get(nativeID)
            if binding is None:
                return
            if binding.identity != identity:
                raise T3BindingError("The registered T3 work belongs to another native mode.")

            del bindings[nativeID]
            self._save(bindings)

    def verify(self, binding: T3WorkBinding) -> None:
        if self.bindings().get(binding.identity.nativeID) != binding:
            raise T3BindingError("T3 work receiving is no longer registered.")

    @contextmanager
    def guard(self, binding: T3WorkBinding):
        with self._bindingLock(binding.identity.nativeID):
            self.verify(binding)
            yield
