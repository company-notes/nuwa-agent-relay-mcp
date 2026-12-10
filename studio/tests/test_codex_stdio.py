"""Real Codex app-server discovery of the Windows Relay MCP executable."""

import asyncio
import json
import os
from pathlib import Path

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client


class CodexMCPScenario:
    SERVER = "nuwa-agent-relay-studio"

    @classmethod
    async def discoverDirect(cls, executable, profile):
        params = StdioServerParameters(command=str(executable), args=[], env=profile.env)

        async with stdio_client(params) as (reader, writer):
            async with ClientSession(reader, writer) as session:
                await session.initialize()
                result = await session.list_tools()

                return {tool.name for tool in result.tools}

    @classmethod
    async def verifyCatalog(cls, profile, codex, executable, expected):
        for modern in (False, True):
            scenario = cls(profile, codex, executable, modern)
            discovered = await scenario.discover()
            assert discovered == expected, (
                f"Codex modern={modern} discovered {len(discovered)} of "
                f"{len(expected)} direct SDK tools; missing={sorted(expected - discovered)}"
            )
            print(f"Codex modern={modern}: {len(discovered)} tools")

    def __init__(self, profile, codex, executable, modern):
        self.profile = profile
        self.codex = codex
        self.home = profile.home / ("codex-modern" if modern else "codex-legacy")
        self.home.mkdir()
        self.env = profile.env.copy()
        self.env["CODEX_HOME"] = str(self.home)

        for name in ("CODEX_API_KEY", "CODEX_ACCESS_TOKEN", "OPENAI_API_KEY"):
            self.env.pop(name, None)

        config = (
            "[features]\n"
            f"mcp_2026_07_28 = {str(modern).lower()}\n"
            f"[mcp_servers.{self.SERVER}]\n"
            f"command = {json.dumps(str(executable))}\n"
            "startup_timeout_sec = 60\n"
            f"[mcp_servers.{self.SERVER}.env]\n"
            f"NUWA_MCP_HOME = {json.dumps(self.env['NUWA_MCP_HOME'])}\n"
        )

        if modern:
            config += 'CODEX_MCP_PROTOCOL_VERSION = "2026-07-28"\n'

        (self.home / "config.toml").write_text(config, encoding="utf-8")

    async def _send(self, process, payload):
        process.stdin.write(json.dumps(payload).encode("utf-8") + b"\n")
        await process.stdin.drain()

    async def _request(self, process, requestID, method, params):
        await self._send(process, {"id": requestID, "method": method, "params": params})

        while True:
            line = await process.stdout.readline()
            assert line, f"Codex exited before {method}: {process.returncode}"
            response = json.loads(line)

            if response.get("id") == requestID:
                assert "error" not in response, response
                return response["result"]

    async def discover(self):
        with (self.home / "stderr.log").open("wb") as stderr:
            process = await asyncio.create_subprocess_exec(
                str(self.codex), "app-server", "--listen", "stdio://",
                cwd=self.profile.home, env=self.env,
                stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=stderr, limit=4 * 1024 * 1024,
            )

            try:
                await asyncio.wait_for(self._request(process, 1, "initialize", {
                    "clientInfo": {"name": "nuwa-windows-acceptance", "version": "1.0"},
                    "capabilities": {"experimentalApi": True},
                }), timeout=30)
                await self._send(process, {"method": "initialized"})

                inventory = await asyncio.wait_for(
                    self._request(process, 2, "mcpServerStatus/list", {"detail": "toolsAndAuthOnly"}),
                    timeout=90,
                )
                entry = next((item for item in inventory["data"] if item["name"] == self.SERVER), None)
                assert entry is not None, "Codex did not discover the registered Relay MCP"
                assert isinstance(entry["tools"], dict), "Codex did not return a tool catalog"

                return set(entry["tools"])
            finally:
                process.stdin.close()

                try:
                    await asyncio.wait_for(process.wait(), timeout=10)
                except asyncio.TimeoutError:
                    process.kill()
                    await process.wait()


@pytest.mark.skipif(
    os.name != "nt" or not os.environ.get("NUWA_TEST_RELAY_EXE"),
    reason="Requires the real Windows Relay EXE and pinned native Codex CLI",
)
class TestCodexStdio:
    def testDirectExecutableDiscovery(self, installerProfile):
        executable = Path(os.environ["NUWA_TEST_RELAY_EXE"]).resolve()
        codex = Path(os.environ["NUWA_TEST_CODEX_CLI"]).resolve()
        assert executable.is_file() and codex.is_file()

        expected = asyncio.run(asyncio.wait_for(
            CodexMCPScenario.discoverDirect(executable, installerProfile), timeout=90,
        ))
        assert {"sendToAgent", "relayReplyThread", "agentAddressStartWork"} <= expected

        asyncio.run(CodexMCPScenario.verifyCatalog(installerProfile, codex, executable, expected))
