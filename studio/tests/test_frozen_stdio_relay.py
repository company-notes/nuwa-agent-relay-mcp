"""Real subprocess pipes retain protocol bytes and independent diagnostics."""

import subprocess
import sys


class TestFrozenStdioRelay:
    def testProtocolAndExitStatus(self):
        message = '{"jsonrpc":"2.0","id":1,"result":{"text":"工作台"}}\r\n'.encode("utf-8")
        child = (
            "import sys; data=sys.stdin.buffer.read(); "
            "sys.stdout.buffer.write(data); sys.stdout.buffer.flush(); "
            "sys.stderr.buffer.write(b'diagnostic\\n'); sys.exit(7)"
        )
        launcher = (
            "import sys; from src.FrozenStdioRelay import FrozenStdioRelay; "
            "raise SystemExit(FrozenStdioRelay.run(sys.argv[1:]))"
        )

        result = subprocess.run(
            [sys.executable, "-c", launcher, sys.executable, "-u", "-c", child],
            input=message, capture_output=True, timeout=30, check=False,
        )

        assert result.stdout == message
        assert result.stderr == b"diagnostic\n"
        assert result.returncode == 7
