"""Transparent pipe boundary for the Windows frozen stdio entrypoint."""

import logging
import os
import subprocess
import sys
from threading import Thread

if os.name == "nt":
    import msvcrt


class FrozenStdioRelay:
    """Keep the installed EXE entrypoint while the MCP runtime uses fresh pipes."""

    CHILD_ARGUMENT = "--stdio-worker"
    CHUNK_SIZE = 65536

    @classmethod
    def _binary(cls, descriptor):
        if os.name == "nt":
            msvcrt.setmode(descriptor, os.O_BINARY)

        return descriptor

    @classmethod
    def _copy(cls, source, destination):
        while True:
            data = os.read(source, cls.CHUNK_SIZE)
            if not data:
                return

            pending = memoryview(data)
            while pending:
                written = os.write(destination, pending)
                if written <= 0:
                    raise OSError("Stdio relay made no write progress.")

                pending = pending[written:]

    @classmethod
    def _forwardInput(cls, source, childInput):
        try:
            cls._copy(source, childInput.fileno())
        except BrokenPipeError:
            # The MCP runtime has already closed its input.
            return
        except OSError:
            logging.getLogger(__name__).exception("MCP stdio input relay failed.")
        finally:
            childInput.close()

    @classmethod
    def _forwardErrors(cls, childErrors, destination):
        try:
            cls._copy(childErrors.fileno(), destination)
        except BrokenPipeError:
            # The client no longer reads diagnostics. Keep draining the child.
            while os.read(childErrors.fileno(), cls.CHUNK_SIZE):
                pass
        except OSError:
            logging.getLogger(__name__).exception("MCP stderr relay failed.")

    @classmethod
    def run(cls, command):
        inputFD = cls._binary(sys.stdin.fileno())
        outputFD = cls._binary(sys.stdout.fileno())
        errorFD = cls._binary(sys.stderr.fileno())
        child = subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, bufsize=0,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
        )

        inputThread = Thread(target=cls._forwardInput, args=(inputFD, child.stdin), daemon=True)
        errorThread = Thread(target=cls._forwardErrors, args=(child.stderr, errorFD), daemon=True)
        inputThread.start()
        errorThread.start()

        try:
            cls._copy(child.stdout.fileno(), outputFD)
            return child.wait(timeout=10)
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()

            child.stdout.close()
            errorThread.join(timeout=2)
            if not errorThread.is_alive():
                child.stderr.close()
