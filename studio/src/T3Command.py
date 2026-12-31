"""Select the T3 CLI that matches the server owning a T3 home."""

import json
import os
import re
from pathlib import Path

from .T3WorkRegistry import T3BindingError, T3WorkTarget


class T3Command:
    """T3 refuses a CLI whose database schema is newer than the running server's.

    Desktop updates the registered launcher together with its own server, while the background
    service keeps running an installed runtime until it is updated separately.
    """

    EXECUTABLE = "t3.exe" if os.name == "nt" else "t3"
    VERSION = re.compile(r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?")

    def __init__(self, target: T3WorkTarget):
        self.registered = target.executable
        self.home = Path(target.home) if target.home is not None else Path.home() / ".t3"

    def _serviceVersion(self) -> str | None:
        path = self.home / "userdata" / "server-runtime.json"
        if not path.is_file():
            return None

        state = json.loads(path.read_text(encoding="utf-8"))
        if state.get("serviceManaged") is not True:
            return None

        version = state.get("serverVersion")
        if not isinstance(version, str) or not self.VERSION.fullmatch(version):
            raise T3BindingError("The T3 background service did not report a valid version.")

        return version

    def resolve(self) -> str:
        version = self._serviceVersion()
        if version is None:
            return self.registered

        executable = self.home / "runtime" / "versions" / version / self.EXECUTABLE
        if not executable.is_file():
            raise T3BindingError(f"The T3 {version} runtime used by the background service is missing.")

        return str(executable)
