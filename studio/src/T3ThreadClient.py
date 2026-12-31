"""Submit a verified external message through T3's public host CLI."""

import json
import logging
import os
import re
import shutil
import subprocess
from pathlib import Path

import psutil

from .NativeWorkIdentity import ClaudeHost, NativeWorkIdentity
from .SessionPeer import PeerSubmissionUncertain, SessionPeer
from .T3Command import T3Command
from .T3WorkRegistry import T3BindingError, T3WorkBinding, T3WorkTarget


logger = logging.getLogger(__name__)


class T3ThreadClient:
    TIMEOUT = 45
    ERROR_NAME = re.compile(r"\b[A-Z][A-Za-z0-9]*Error\b")

    def __init__(self, target: T3WorkTarget, runner=subprocess.run):
        self.target = target
        self.command = T3Command(target)
        self.runner = runner

    @classmethod
    def _result(cls, result) -> dict:
        if result.returncode != 0:
            # T3 output can contain local paths and message text; only its error name is safe to report.
            errorName = cls.ERROR_NAME.search(result.stderr)
            reason = errorName.group() if errorName else "unspecified error"

            logger.warning("T3 CLI refused the operation (exit=%s, reason=%s)", result.returncode, reason)
            raise T3BindingError(f"T3 CLI did not confirm the operation ({reason}).")

        value = json.loads(result.stdout)
        if not isinstance(value, dict):
            raise T3BindingError("T3 CLI returned an invalid response.")

        return value

    def _invoke(self, executable: str, operation: str, *arguments: str, message: str | None = None):
        environment = os.environ.copy()
        environment.pop("T3CODE_HOME", None)
        if self.target.home is not None:
            environment["T3CODE_HOME"] = self.target.home

        stdin = {"stdin": subprocess.DEVNULL} if message is None else {"input": message}

        return self.runner(
            [executable, "thread", operation, self.target.threadID, *arguments, "--json"],
            **stdin, text=True, encoding="utf-8", errors="strict",
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=self.TIMEOUT, check=False,
            env=environment, creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

    def _verifiedCommand(self) -> str:
        """Return the executable that just confirmed the exact Thread."""
        try:
            executable = self.command.resolve()
            result = self._result(self._invoke(executable, "show", "--messages", "0"))

            thread = result.get("thread")
            if (not isinstance(thread, dict) or thread.get("threadId") != self.target.threadID or
                    thread.get("archived") is not False):
                raise T3BindingError("The registered T3 Thread is missing or archived.")
        except (OSError, ValueError, subprocess.TimeoutExpired) as error:
            raise T3BindingError("The registered T3 Thread could not be verified.") from error

        return executable

    def verify(self) -> None:
        self._verifiedCommand()

    def send(self, target: str, message: str) -> dict:
        if target != self.target.identity.target:
            raise T3BindingError("Native submission does not match the registered T3 work.")
        if not message or len(message.encode("utf-8")) > SessionPeer.MAX_MESSAGE_BYTES:
            raise ValueError("Native session message exceeds the UTF-8 size limit.")

        executable = self._verifiedCommand()

        try:
            value = self._result(self._invoke(executable, "send", "-", message=message))
            if (value.get("threadId") != self.target.threadID or value.get("delivery") not in ("started", "queued") or
                    not isinstance(value.get("messageId"), str) or not value["messageId"] or
                    not isinstance(value.get("runId"), str) or not value["runId"]):
                raise T3BindingError("T3 CLI did not confirm the exact native submission.")
        except (OSError, ValueError, T3BindingError, subprocess.TimeoutExpired) as error:
            raise PeerSubmissionUncertain("T3 submission outcome is unknown.") from error

        return {"submitted": True, "status": value["delivery"], "consumptionConfirmed": False}


class T3WorkRegistration:
    """Register the application Thread supplied by the native work's trusted host context."""

    def __init__(self, registry, startService, clientFactory=T3ThreadClient):
        self.registry = registry
        self.startService = startService
        self.clientFactory = clientFactory

    def _hostEnvironment(self, identity: NativeWorkIdentity, threadID: str):
        if identity.mode != "claude-code":
            # T3 sets this per stdio MCP server; the shared Codex app-server has no per-work environment.
            return os.environ

        host = ClaudeHost.current(identity.nativeID)
        environment = psutil.Process(host.pid).environ()
        if environment.get("T3CODE_THREAD_ID") != threadID:
            raise T3BindingError("The Claude host did not confirm this T3 Thread.")

        return environment

    def prepare(self, identity: NativeWorkIdentity) -> T3WorkTarget | None:
        if identity.mode not in T3WorkTarget.SUPPORTED_MODES:
            return None

        bindings = self.registry.bindings()
        previous = bindings.get(identity.nativeID)
        if previous and previous.identity != identity:
            raise T3BindingError("The registered T3 work belongs to another native mode.")

        if "T3CODE_THREAD_ID" not in os.environ:
            if previous:
                raise T3BindingError("The previously registered T3 Thread is not present in this native host.")
            return None

        threadID = os.environ["T3CODE_THREAD_ID"]
        environment = self._hostEnvironment(identity, threadID)

        executable = shutil.which("t3")
        if not executable:
            raise T3BindingError("Install the official T3 CLI before enabling durable T3 receiving.")

        target = T3WorkTarget(identity, threadID, str(Path(executable).absolute()),
                              environment.get("T3CODE_HOME"))

        if previous and previous.target.threadID != target.threadID:
            raise T3BindingError("The verified T3 Thread differs from this work's registered route.")
        if any(key != identity.nativeID and binding.target.threadID == target.threadID
               for key, binding in bindings.items()):
            raise T3BindingError("This T3 Thread already belongs to another registered work.")

        self.clientFactory(target).verify()

        return target

    def register(self, target: T3WorkTarget, sessionID: str, origin: str) -> None:
        self.registry.register(T3WorkBinding(target, sessionID, origin))
        self.startService()

    def release(self, identity: NativeWorkIdentity) -> None:
        if identity.mode in T3WorkTarget.SUPPORTED_MODES:
            self.registry.remove(identity)
