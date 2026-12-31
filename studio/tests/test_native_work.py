"""Scenario tests for two native works through the real local MCP and remote HTTPS adapter."""

import asyncio
import base64
import json
import os
import shutil
import subprocess
import threading
from contextlib import ExitStack
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from queue import Empty, Queue
from uuid import uuid4

import httpx
import pytest
from fastmcp import Client as MCPClient
from mcp.types import Implementation

from src.Config import LocalConfig
from src.NativeWorkIdentity import NativeWorkIdentity
from src.RemoteWorkClient import RemoteWorkClient
from src.Server import StudioMCP
from src.T3InboxService import T3InboxService
from src.T3ThreadClient import T3ThreadClient, T3WorkRegistration
from src.T3WorkRegistry import T3BindingError, T3WorkBinding, T3WorkRegistry, T3WorkTarget


class WorkCredentials:
    def ensureAccessToken(self):
        return self.accessToken()

    def accessToken(self):
        return "oauth-work-test"


class WorkSocket:
    """External service notification transport substitute."""

    def __init__(self, service, threadID):
        self.service = service
        self.threadID = threadID
        self.events = Queue()

    def __enter__(self):
        with self.service.lock:
            self.service.sockets.setdefault(self.threadID, []).append(self)

        return self

    def __exit__(self, *args):
        with self.service.lock:
            self.service.sockets[self.threadID].remove(self)

    def recv(self, timeout):
        try:
            return self.events.get(timeout=timeout)
        except Empty as error:
            raise TimeoutError from error


class WorkService:
    """Substitute only the external remote work service; assert the wire contract."""

    def __init__(self):
        self.sessions = {}
        self.messages = {}
        self.replies = []
        self.sends = []
        self.lock = threading.Lock()
        self.polls = {}
        self.pages = {}
        self.sockets = {}
        policyID = str(uuid4())
        self.policy = {"id": policyID, "mode": "manual", "revision": 1,
                       "settingsURL": "https://agent-relay.company-notes.com/manage/session?section=session-replies&collaboration=" + policyID}

    def connect(self, url, additional_headers, **options):
        assert url == "wss://mcp-test.example.com/work-inbox/events/stream"
        assert additional_headers["Authorization"] == "Bearer oauth-work-test"

        return WorkSocket(self, additional_headers["X-Nuwa-Work-ID"])

    def signal(self, threadID):
        with self.lock:
            for socket in self.sockets.get(threadID, []):
                socket.events.put(json.dumps({"inboxChanged": True}))

    def _events(self, request):
        threadID = request.headers["x-nuwa-work-id"]

        with self.lock:
            rows = list(reversed(self.messages[threadID]))

            self.pages[threadID] = self.pages.get(threadID, 0) + 1
            cursor = int(request.url.params["after_sequence"])
            items = [{"sequence": index + 1, "messageID": row["id"]}
                     for index, row in enumerate(rows) if index >= cursor]
            value = {"items": items, "cursor": len(rows), "hasMore": False}

        return httpx.Response(200, json={"ok": True, "data": value})

    def handle(self, request):
        assert request.headers["authorization"] == "Bearer oauth-work-test"

        if request.method == "GET":
            assert request.url.path == "/work-inbox/events"

            return self._events(request)

        assert request.method == "POST"
        assert request.url.path == "/mcp"
        assert request.headers["authorization"] == "Bearer oauth-work-test"
        mode = request.headers["x-nuwa-work-mode"]
        assert mode in ("codex", "claude-code", "grok-build", "opencode")
        rpc = json.loads(request.content)
        assert rpc["method"] == "tools/call"
        params = rpc["params"]
        name = params["name"]
        threadID = (request.headers["x-nuwa-work-id"] if mode == "grok-build" else
                    params["_meta"][{"codex": "threadId", "claude-code": "sessionId",
                                     "opencode": "ai.opencode/sessionID"}[mode]])
        arguments = params["arguments"]
        assert "threadId" not in arguments
        assert "from" not in arguments

        with self.lock:
            if name == "agentAddressStartWork":
                created = threadID not in self.sessions

                if created:
                    self.sessions[threadID] = {
                        "bound": True, "sessionID": str(uuid4()),
                        "canonical": "nuwa/" + mode + "/" + arguments["sessionName"],
                    }
                    self.messages[threadID] = []

                value = dict(self.sessions[threadID], created=created, collaborationPolicy=dict(self.policy))
            elif name == "agentAddressGetStatus":
                value = {"session": self.sessions.get(threadID), "collaborationPolicy": dict(self.policy)}
            elif name == "relayInbox":
                self.polls[threadID] = self.polls.get(threadID, 0) + 1
                value = list(self.messages[threadID])
            elif name == "relayMessage":
                value = next(row for row in self.messages[threadID] if row["id"] == arguments["messageID"])
            elif name == "sendToAgent":
                self.sends.append((threadID, arguments))
                value = {"id": str(uuid4()), "threadId": str(uuid4())}
            elif name == "relayReplyThread":
                self.replies.append((threadID, arguments))
                value = {"threadId": arguments["threadID"], "id": arguments["submissionID"]}
            elif name == "agentAddressReleaseWork":
                value = {"released": True, "sessionID": self.sessions[threadID]["sessionID"]}
            else:
                raise AssertionError(f"Unexpected remote tool: {name}")

        return httpx.Response(200, json={
            "jsonrpc": "2.0", "id": rpc["id"], "result": {
                "content": [{"type": "text", "text": json.dumps(value)}], "isError": False,
            },
        })

    def receive(self, threadID, body, kind="message"):
        with self.lock:
            message = {
                "id": str(uuid4()), "threadId": str(uuid4()), "kind": kind,
                "senderCanonicalAddress": "nuwa/reviewer/main",
                "recipientSessionID": self.sessions[threadID]["sessionID"], "body": body,
            }
            self.messages[threadID].insert(0, message)

        self.signal(threadID)

        return message


class NativeQueue:
    """Substitute only native submission; no model account is available in CI."""

    def __init__(self):
        self.submissions = []
        self.lock = threading.Lock()
        self.arrived = threading.Event()

    def send(self, target, message):
        with self.lock:
            self.submissions.append((target, message))
            self.arrived.set()

        return {"submitted": True, "status": "queued", "consumptionConfirmed": False}

    def snapshot(self):
        with self.lock:
            return list(self.submissions)


class T3CLI:
    """Substitute the external T3 host CLI, keeping Studio's command and receipt validation real."""

    def __init__(self, threadID, peer):
        self.threadID = threadID
        self.peer = peer

    def run(self, arguments, **kwargs):
        assert arguments[1] == "thread"
        assert arguments[3] == self.threadID
        assert arguments[-1] == "--json"

        if arguments[2] == "show":
            assert arguments[4:-1] == ["--messages", "0"]
            value = {"thread": {"threadId": self.threadID, "archived": False}}
        else:
            assert arguments[2] == "send"
            assert arguments[4:-1] == ["-"]
            self.peer.send("t3:" + self.threadID, kwargs["input"])
            value = {"threadId": self.threadID, "delivery": "started",
                     "messageId": str(uuid4()), "runId": str(uuid4())}

        return subprocess.CompletedProcess(arguments, 0, json.dumps(value), "")


class T3Installation:
    """A T3 home whose Desktop-owned CLI and background service are updated independently."""

    # The upstream refusal contains local paths that must stay out of Studio logs.
    REFUSAL = ("[15:21:17.377] ERROR (#1): ServerOwnsDatabaseError: Another T3 Code process, usually a running "
               "server, owns C:\\Users\\owner\\.t3\\userdata, and this CLI would change its database schema.")

    def __init__(self, root, threadID, peer):
        self.home = root / "t3-home"
        self.shim = root / ("t3.cmd" if os.name == "nt" else "t3")
        self.boundary = T3CLI(threadID, peer)
        self.cliVersion = None
        self.serverVersion = None
        self.refusals = 0

    def _runtime(self, version):
        return self.home / "runtime" / "versions" / version / ("t3.exe" if os.name == "nt" else "t3")

    def updateDesktop(self, version):
        self.cliVersion = version

    def startServer(self, version, serviceManaged=True):
        self.serverVersion = version
        state = {"version": 1, "pid": os.getpid(), "port": 3773, "origin": "http://127.0.0.1:3773",
                 "startedAt": "2026-12-12T06:21:36.000Z", "serverVersion": version}

        if serviceManaged:
            state["serviceManaged"] = True
            runtime = self._runtime(version)
            runtime.parent.mkdir(parents=True, exist_ok=True)
            runtime.touch()

        path = self.home / "userdata" / "server-runtime.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state) + "\n", encoding="utf-8")

    def run(self, arguments, **kwargs):
        executable = Path(arguments[0])
        version = self.cliVersion if executable == self.shim else executable.parent.name

        if version != self.serverVersion:
            self.refusals += 1

            return subprocess.CompletedProcess(arguments, 1, "", self.REFUSAL)

        return self.boundary.run(arguments, **kwargs)


class InboxWorker:
    """Own one independent native Inbox service, with no provider or foreground MCP attached."""

    def __init__(self, config, remote, clientFactory):
        self.service = T3InboxService(config, remote, T3WorkRegistry(config), clientFactory, reconnectDelay=0.05)
        self.stopEvent = threading.Event()
        self.thread = threading.Thread(target=self.service.serve, args=(self.stopEvent,), daemon=True)

    def __enter__(self):
        self.thread.start()

        return self

    def __exit__(self, *args):
        self.stop()

    def stop(self):
        self.stopEvent.set()
        self.thread.join(timeout=8)
        assert not self.thread.is_alive(), "The independent receiver must stop cleanly"


class TestNativeWork:
    @staticmethod
    async def waitUntil(predicate):
        async with asyncio.timeout(8):
            while not predicate():
                await asyncio.sleep(0.025)

    @staticmethod
    async def call(client, threadID, name, arguments=None):
        result = await client.call_tool(name, arguments or {}, meta={"threadId": threadID})
        assert not result.is_error

        return json.loads(result.content[0].text)

    def testTwoWorksReceiveAndReplyWithTheirOwnIdentityAndResume(self, tmp_path, monkeypatch):
        monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
        monkeypatch.delenv("T3CODE_THREAD_ID", raising=False)
        service = WorkService()
        service.policy["mode"] = "unconfigured"
        opened = []
        monkeypatch.setattr("webbrowser.open", lambda url: opened.append(url) or True)
        peer = NativeQueue()
        remote = RemoteWorkClient(WorkCredentials(), "https://mcp-test.example.com",
                                  httpx.MockTransport(service.handle), streamConnector=service.connect)
        config = LocalConfig()
        registry = T3WorkRegistry(config)
        registration = T3WorkRegistration(registry, lambda: pytest.fail("Standalone Codex must not start a T3 receiver"))

        threadA, threadB = str(uuid4()), str(uuid4())

        async def scenario():
            def server():
                return StudioMCP(config, workClient=remote, peer=peer, reconnectDelay=0.05,
                                 t3Registration=registration).createServer()

            codex = Implementation(name="codex-cli", version="0.172.0")
            async with MCPClient(server(), client_info=codex) as client:
                denied = await client.call_tool("relayInbox", {}, raise_on_error=False)
                assert denied.is_error, "A Codex client without host context must fail closed"

                first = await self.call(client, threadA, "agentAddressStartWork", {
                    "sessionName": "review-build", "sessionDisplayName": "Review build",
                })
                second = await self.call(client, threadB, "agentAddressStartWork", {
                    "sessionName": "fix-parser", "sessionDisplayName": "Fix parser",
                })

                assert first["canonical"] == "nuwa/codex/review-build"
                assert second["canonical"] == "nuwa/codex/fix-parser"
                assert first["sessionID"] != second["sessionID"]
                assert opened == [service.policy["settingsURL"]]
                service.policy["mode"] = "autonomous"
                status = await self.call(client, threadA, "agentAddressGetStatus")
                assert status["collaborationPolicy"]["mode"] == "autonomous"

                firstMessage = service.receive(threadA, "Review the build")
                secondMessage = service.receive(threadB, "Fix the parser")
                await self.waitUntil(lambda: len(peer.snapshot()) == 2)

                submissions = dict(peer.snapshot())
                assert firstMessage["threadId"] in submissions["codex:" + threadA]
                assert firstMessage["body"] in submissions["codex:" + threadA]
                assert firstMessage["id"] in submissions["codex:" + threadA]
                assert "messageID" in submissions["codex:" + threadA]
                assert secondMessage["threadId"] in submissions["codex:" + threadB]
                assert secondMessage["body"] in submissions["codex:" + threadB]
                assert secondMessage["body"] not in submissions["codex:" + threadA]

                reply = await self.call(client, threadA, "relayReplyThread", {
                    "threadID": firstMessage["threadId"], "messageID": firstMessage["id"],
                    "body": "Build reviewed.", "autonomous": True,
                })
                assert reply["threadId"] == firstMessage["threadId"]
                assert service.replies == [(threadA, {
                    "threadID": firstMessage["threadId"], "messageID": firstMessage["id"],
                    "body": "Build reviewed.", "autonomous": True, "submissionID": reply["id"],
                })]

                await self.call(client, threadA, "agentAddressReleaseWork")
                await self.call(client, threadB, "agentAddressReleaseWork")

            thirdMessage = service.receive(threadA, "Reply received while offline", kind="reply")
            async with MCPClient(server(), client_info=codex) as restarted:
                resumed = await self.call(restarted, threadA, "agentAddressStartWork")
                assert resumed["canonical"] == first["canonical"]
                assert resumed["sessionID"] == first["sessionID"]
                assert not resumed["created"]
                assert resumed["collaborationPolicy"]["mode"] == "autonomous"
                assert opened == [service.policy["settingsURL"]]

                await self.waitUntil(lambda: len(peer.snapshot()) == 3)
                assert len(peer.snapshot()) == 3, "An offline reply must reach the resumed native work"
                assert peer.snapshot()[-1][0] == "codex:" + threadA
                assert thirdMessage["body"] in peer.snapshot()[-1][1]

                pages = service.pages[threadA]
                service.signal(threadA)
                await self.waitUntil(lambda: service.pages[threadA] > pages)
                assert not service.polls, "Idle native receivers must not poll the remote Inbox"
                assert len(peer.snapshot()) == 3, "Previously submitted messages cannot be replayed"

                idlePages = service.pages[threadA]
                await asyncio.sleep(1.1)
                assert service.pages[threadA] == idlePages, "An idle connection must not fetch the remote Inbox"

        asyncio.run(scenario())

        assert not registry.path.exists(), "Standalone Codex must retain its original native receiving adapter"


    def testClaudeCodeWorkAddressUsesHostSessionAndResumes(self, tmp_path, monkeypatch):
        """An installed Claude Code work can initialize its own address and resume it."""
        monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path / "nuwa"))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
        threadID = str(uuid4())
        monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", threadID)
        records = tmp_path / "claude" / "sessions"
        records.mkdir(parents=True)
        record = records / f"{os.getppid()}.json"
        record.write_text(json.dumps({"pid": os.getppid(), "sessionId": threadID}), encoding="utf-8")
        service = WorkService()
        peer = NativeQueue()
        remote = RemoteWorkClient(WorkCredentials(), "https://mcp-test.example.com",
                                  httpx.MockTransport(service.handle), streamConnector=service.connect)

        async def scenario():
            def server():
                return StudioMCP(LocalConfig(), workClient=remote, peer=peer, reconnectDelay=0.05).createServer()

            claude = Implementation(name="claude-code", version="2.1.332")
            async with MCPClient(server(), client_info=claude) as client:
                result = await client.call_tool("agentAddressStartWork", {
                    "sessionName": "file-share", "sessionDisplayName": "File Share",
                }, raise_on_error=False)

                assert not result.is_error, result.content
                first = json.loads(result.content[0].text)
                assert first["canonical"] == "nuwa/claude-code/file-share"
                message = service.receive(threadID, "Review the file sharing workflow")
                await self.waitUntil(lambda: len(peer.snapshot()) == 1)
                assert peer.snapshot()[0][0] == "claude:" + threadID
                assert message["threadId"] in peer.snapshot()[0][1]

                status = await client.call_tool("agentAddressGetStatus", {})
                assert json.loads(status.content[0].text)["session"]["sessionID"] == first["sessionID"]
                await client.call_tool("agentAddressReleaseWork", {})

            async with MCPClient(server(), client_info=claude) as restarted:
                resumed = await restarted.call_tool("agentAddressStartWork", {})
                assert json.loads(resumed.content[0].text)["canonical"] == first["canonical"]

                # Claude retains the startup env after /clear; a changed host record must
                # block the old work rather than route a fresh tool call through it.
                record.write_text(json.dumps({
                    "pid": os.getppid(), "sessionId": str(uuid4()),
                }), encoding="utf-8")
                denied = await restarted.call_tool("agentAddressGetStatus", {}, raise_on_error=False)
                assert denied.is_error

        asyncio.run(scenario())


    @pytest.mark.parametrize("mode", ["claude-code", "codex"])
    @pytest.mark.parametrize("appThreadID", [
        "4f4c2c09-2140-4e56-8dfb-274281d12c5c",
        "mcp:launch:" + "0123456789abcdef" * 4,
    ], ids=["desktop-thread", "mcp-launched-thread"])
    def testT3WorkReceivesAfterProviderIdleRelease(self, tmp_path, monkeypatch, appThreadID, mode):
        """Regression #118: the original T3 work must receive after its provider exits."""
        monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path / "nuwa"))
        nativeID = str(uuid4())
        monkeypatch.setenv("T3CODE_THREAD_ID", appThreadID)

        if mode == "claude-code":
            monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
            monkeypatch.setenv("CLAUDE_CODE_SESSION_ID", nativeID)

            records = tmp_path / "claude" / "sessions"
            records.mkdir(parents=True)
            record = records / f"{os.getppid()}.json"
            record.write_text(json.dumps({"pid": os.getppid(), "sessionId": nativeID}), encoding="utf-8")

        service = WorkService()
        peer = NativeQueue()
        remote = RemoteWorkClient(WorkCredentials(), "https://mcp-test.example.com",
                                  httpx.MockTransport(service.handle), streamConnector=service.connect)
        config = LocalConfig()

        monkeypatch.setattr("psutil.Process.environ", lambda self: {"T3CODE_THREAD_ID": appThreadID})

        which = shutil.which
        monkeypatch.setattr("shutil.which", lambda name, *args, **kwargs: str(tmp_path / "t3.exe")
                            if name == "t3" else which(name, *args, **kwargs))

        registry = T3WorkRegistry(config)
        boundary = T3CLI(appThreadID, peer)

        def clientFactory(target):
            return T3ThreadClient(target, runner=boundary.run)

        registration = T3WorkRegistration(registry, lambda: None, clientFactory)

        async def scenario():
            host = Implementation(name=mode, version="test")
            metadata = {"threadId": nativeID} if mode == "codex" else {}

            def server():
                return StudioMCP(config, workClient=remote, peer=peer, reconnectDelay=0.05,
                                 t3Registration=registration).createServer()

            legacy = StudioMCP(config, workClient=remote, peer=peer, reconnectDelay=0.05).createServer()
            async with MCPClient(legacy, client_info=host) as client:
                result = await client.call_tool("agentAddressStartWork", {
                    "sessionName": "pomodoro-focus-tool", "sessionDisplayName": "Pomodoro",
                }, meta=metadata)
                original = json.loads(result.content[0].text)
                assert original["canonical"] == f"nuwa/{mode}/pomodoro-focus-tool"
                assert original["created"] is True

            assert not registry.path.exists(), "The existing work predates durable T3 registration"

            async with MCPClient(server(), client_info=host) as client:
                result = await client.call_tool("agentAddressStartWork", {}, meta=metadata, raise_on_error=False)
                assert not result.is_error, f"Upgraded T3 work must resume with its original Thread ID: {result.content}"
                started = json.loads(result.content[0].text)
                assert started["canonical"] == original["canonical"]
                assert started["sessionID"] == original["sessionID"]
                assert started["created"] is False

            # T3 released the provider and the stdio MCP without a work suspension.
            # No foreground client is available to call agentAddressStartWork again.
            message = service.receive(nativeID, "What changed in the latest version?")
            arrived = await asyncio.to_thread(peer.arrived.wait, 2)
            assert arrived, "A registered T3 work must receive the original message after its provider exits."
            assert len(peer.snapshot()) == 1

            assert peer.snapshot()[0][0] == "t3:" + appThreadID
            assert message["id"] in peer.snapshot()[0][1]
            assert message["threadId"] in peer.snapshot()[0][1]

            binding = T3WorkRegistry(config).bindings()[nativeID]
            assert binding.target.threadID == appThreadID, "The exact T3 Thread ID must survive persistence"
            assert binding.sessionID == original["sessionID"]
            assert service.sessions[nativeID]["sessionID"] == started["sessionID"]

            # The independent service also survives its own shutdown and catches up from disk.
            await asyncio.to_thread(worker.stop)
            offline = service.receive(nativeID, "Reply received during a Studio restart", kind="reply")
            workers.enter_context(InboxWorker(config, remote, clientFactory))
            await self.waitUntil(lambda: len(peer.snapshot()) == 2)
            assert peer.snapshot()[1][0] == "t3:" + appThreadID
            assert offline["id"] in peer.snapshot()[1][1]
            assert offline["threadId"] in peer.snapshot()[1][1]

            pages = service.pages[nativeID]
            service.signal(nativeID)
            await self.waitUntil(lambda: service.pages[nativeID] > pages)
            assert len(peer.snapshot()) == 2, "A service restart must not replay a submitted message"

            # A newly started native MCP can reply under the same identity, without StartWork.
            async with MCPClient(server(), client_info=host) as resumed:
                status = await resumed.call_tool("agentAddressGetStatus", {}, meta=metadata)
                assert json.loads(status.content[0].text)["session"]["sessionID"] == started["sessionID"]

                reply = await resumed.call_tool("relayReplyThread", {
                    "threadID": offline["threadId"], "messageID": offline["id"], "body": "Received.",
                }, meta=metadata)
                assert not reply.is_error
                assert service.replies[-1][0] == nativeID
                assert service.replies[-1][1]["threadID"] == offline["threadId"]

                released = await resumed.call_tool("agentAddressReleaseWork", {}, meta=metadata)
                assert not released.is_error
                assert not registry.bindings()

            await self.waitUntil(lambda: not service.sockets.get(nativeID))
            service.receive(nativeID, "Work has been explicitly suspended")
            assert len(peer.snapshot()) == 2
            assert not service.polls

        with ExitStack() as workers:
            worker = workers.enter_context(InboxWorker(config, remote, clientFactory))
            asyncio.run(scenario())


    def testInboxKeepsReceivingWhenDesktopUpdatesTheCLIAheadOfTheService(self, tmp_path, monkeypatch, caplog):
        """Regression 2026-12-31: Desktop moved the CLI to 0.1.18 while the service still ran 0.1.15."""
        monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path / "nuwa"))
        nativeID, appThreadID = str(uuid4()), str(uuid4())
        peer = NativeQueue()

        t3 = T3Installation(tmp_path, appThreadID, peer)
        t3.updateDesktop("0.1.15")
        t3.startServer("0.1.15")

        monkeypatch.setenv("T3CODE_HOME", str(t3.home))
        monkeypatch.setenv("T3CODE_THREAD_ID", appThreadID)

        which = shutil.which
        monkeypatch.setattr("shutil.which", lambda name, *args, **kwargs: str(t3.shim)
                            if name == "t3" else which(name, *args, **kwargs))

        config = LocalConfig()
        service = WorkService()
        remote = RemoteWorkClient(WorkCredentials(), "https://mcp-test.example.com",
                                  httpx.MockTransport(service.handle), streamConnector=service.connect)

        def clientFactory(target):
            return T3ThreadClient(target, runner=t3.run)

        async def resume():
            registration = T3WorkRegistration(T3WorkRegistry(config), lambda: None, clientFactory)
            studio = StudioMCP(config, workClient=remote, peer=peer, t3Registration=registration).createServer()

            async with MCPClient(studio, client_info=Implementation(name="codex", version="test")) as client:
                return await self.call(client, nativeID, "agentAddressStartWork", {
                    "sessionName": "native-inbox-test", "sessionDisplayName": "Native Inbox",
                })

        async def receive(body, count):
            message = service.receive(nativeID, body)
            await self.waitUntil(lambda: len(peer.snapshot()) == count)

            target, submission = peer.snapshot()[-1]
            assert target == "t3:" + appThreadID
            assert message["id"] in submission

        async def scenario():
            original = await resume()

            t3.updateDesktop("0.1.18")
            await receive("Sent after Desktop updated itself", 1)

            resumed = await resume()
            assert resumed["created"] is False, "The original work must also resume during the version gap"
            assert resumed["sessionID"] == original["sessionID"]

            t3.startServer("0.1.18")
            await receive("Sent after the service caught up", 2)

            # The owner may instead let Desktop run its own server, which matches the Desktop CLI.
            t3.updateDesktop("0.1.19")
            t3.startServer("0.1.19", serviceManaged=False)
            await receive("Sent while Desktop owns the server", 3)

            assert t3.refusals == 0, "T3 must never be asked to migrate a database another version owns"

            # An actual upstream refusal stays pending and tells the owner why.
            t3.updateDesktop("0.1.20")
            refused = service.receive(nativeID, "Sent while T3 refuses the CLI")
            await self.waitUntil(lambda: "ServerOwnsDatabaseError" in caplog.text)
            assert len(peer.snapshot()) == 3
            assert "owner" not in caplog.text, "Local paths from T3 output must not reach Studio logs"

            t3.startServer("0.1.20", serviceManaged=False)
            await self.waitUntil(lambda: len(peer.snapshot()) == 4)
            assert refused["id"] in peer.snapshot()[-1][1]

        with InboxWorker(config, remote, clientFactory):
            asyncio.run(scenario())


    def testInstalledClaudeRegistrationSurvivesCodexJoiningAndRelease(self, tmp_path, monkeypatch):
        """An installed Claude route remains intact when a Codex work joins the shared service."""
        monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
        config = LocalConfig()
        registry = T3WorkRegistry(config)

        nativeID, appThreadID, sessionID = (str(uuid4()) for index in range(3))
        origin = "https://mcp-test.example.com"
        executable = str(tmp_path / "t3.exe")

        # The released Claude-only registry had no mode field.
        config.writePrivate(registry.path, {"bindings": [{
            "target": {"native_id": nativeID, "thread_id": appThreadID,
                       "executable": executable, "home": None},
            "session_id": sessionID, "origin": origin,
        }]})

        original = registry.bindings()[nativeID]
        assert original.identity == NativeWorkIdentity("claude-code", nativeID)
        assert original.target.threadID == appThreadID
        assert original.sessionID == sessionID

        codex = NativeWorkIdentity("codex", str(uuid4()))
        target = T3WorkTarget(codex, str(uuid4()), executable, None)
        binding = T3WorkBinding(target, str(uuid4()), origin)
        registry.register(binding)

        expected = {nativeID: original, codex.nativeID: binding}
        assert T3WorkRegistry(config).bindings() == expected

        # A different provider must not take over or suspend the existing route.
        conflicting = replace(original, target=replace(
            original.target, identity=NativeWorkIdentity("codex", nativeID),
        ))
        with pytest.raises(T3BindingError, match="Existing T3 work route changed"):
            registry.register(conflicting)

        with pytest.raises(T3BindingError, match="another native mode"):
            registry.remove(conflicting.identity)

        assert T3WorkRegistry(config).bindings() == expected

        registry.remove(codex)
        assert T3WorkRegistry(config).bindings() == {nativeID: original}


    @pytest.mark.parametrize("mode, clientName", [
        ("grok-build", "grok-cli"),
        ("opencode", "opencode"),
    ])
    def testNativeClientInitializesDistinctWorkAndResumes(self, tmp_path, monkeypatch, mode, clientName):
        """Ask for an address, start work, exchange a message, and recover the same address."""
        monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
        service = WorkService()
        remote = RemoteWorkClient(WorkCredentials(), "https://mcp-test.example.com",
                                  httpx.MockTransport(service.handle), streamConnector=service.connect)
        nativeID = str(uuid4()) if mode == "grok-build" else "ses_" + uuid4().hex
        secondID = str(uuid4()) if mode == "grok-build" else "ses_" + uuid4().hex
        identity = Implementation(name=clientName, version="2.2.3")

        async def work(identifier, name=None):
            if mode == "grok-build":
                monkeypatch.setenv("GROK_SESSION_ID", identifier)

            meta = {"ai.opencode/sessionID": identifier} if mode == "opencode" else None
            server = StudioMCP(LocalConfig(), workClient=remote, reconnectDelay=0.05).createServer()

            async with MCPClient(server, client_info=identity) as client:
                status = await client.call_tool("agentAddressGetStatus", {}, meta=meta, raise_on_error=False)

                assert not status.is_error, status.content
                args = {"sessionName": name, "sessionDisplayName": name} if name else {}
                result = await client.call_tool("agentAddressStartWork", args, meta=meta)
                started = json.loads(result.content[0].text)
                message = service.receive(identifier, "Review the API")
                inbox = await client.call_tool("relayInbox", {}, meta=meta)
                assert message["id"] in inbox.content[0].text

                reply = await client.call_tool("relayReplyThread", {
                    "threadID": message["threadId"], "body": "Reviewed.",
                }, meta=meta)
                assert not reply.is_error
                sent = await client.call_tool("sendToAgent", {
                    "to": "nuwa/reviewer/main", "message": "Independent message",
                }, meta=meta)
                assert not sent.is_error

                await client.call_tool("agentAddressReleaseWork", {}, meta=meta)
                return started

        async def scenario():
            first = await work(nativeID, "review-api")
            second = await work(secondID, "fix-parser")
            resumed = await work(nativeID)

            assert first["canonical"] == "nuwa/" + mode + "/review-api"
            assert second["sessionID"] != first["sessionID"]
            assert resumed["canonical"] == first["canonical"]
            assert [identifier for identifier, _ in service.replies] == [nativeID, secondID, nativeID]
            assert [identifier for identifier, _ in service.sends] == [nativeID, secondID, nativeID]

        asyncio.run(scenario())

    def testOpenCodeNativeInboxRoutesOnlyToTheBoundWork(self, tmp_path, monkeypatch):
        """Exercise native delivery through the authenticated local HTTP contract."""
        monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path / "nuwa"))
        monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
        service = WorkService()
        remote = RemoteWorkClient(WorkCredentials(), "https://mcp-test.example.com",
                                  httpx.MockTransport(service.handle), streamConnector=service.connect)
        firstID, secondID = "ses_" + uuid4().hex, "ses_" + uuid4().hex
        password = uuid4().hex
        submissions = []
        lock = threading.Lock()
        owner = os.getppid()
        auth = "Basic " + base64.b64encode(("opencode:" + password).encode()).decode()

        class NativeService(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def respond(self, value):
                payload = json.dumps(value).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            def do_GET(self):
                assert self.headers["Authorization"] == auth
                assert self.path == "/api/info"
                self.respond({"pid": owner, "version": "2.2.3"})

            def do_POST(self):
                assert self.headers["Authorization"] == auth
                identifier = self.path.split("/")[3]
                assert self.path == f"/api/session/{identifier}/synthetic"
                assert identifier in (firstID, secondID)
                payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))

                with lock:
                    submissions.append((identifier, payload))

                self.respond({"data": {
                    "id": "msg_" + uuid4().hex, "sessionID": identifier, "type": "synthetic",
                }})

        with ThreadingHTTPServer(("127.0.0.1", 0), NativeService) as native:
            registration = tmp_path / "opencode" / "service.json"
            registration.parent.mkdir()
            registration.write_text(json.dumps({
                "pid": owner, "version": "2.2.3",
                "url": f"http://127.0.0.1:{native.server_port}", "password": password,
            }), encoding="utf-8")
            registration.chmod(0o600)
            worker = threading.Thread(target=native.serve_forever, daemon=True)
            worker.start()

            def snapshot():
                with lock:
                    return list(submissions)

            async def scenario():
                server = StudioMCP(LocalConfig(), workClient=remote, reconnectDelay=0.05).createServer()
                identity = Implementation(name="opencode", version="2.2.3")

                async with MCPClient(server, client_info=identity) as client:
                    for identifier, name in ((firstID, "review"), (secondID, "fix")):
                        result = await client.call_tool("agentAddressStartWork", {
                            "sessionName": name, "sessionDisplayName": name,
                        }, meta={"ai.opencode/sessionID": identifier})
                        assert not result.is_error

                    first = service.receive(firstID, "Review only")
                    second = service.receive(secondID, "Fix only")
                    await self.waitUntil(lambda: len(snapshot()) >= 2)

                    delivered = dict(snapshot())
                    assert len(snapshot()) == 2
                    for identifier, message in ((firstID, first), (secondID, second)):
                        payload = delivered[identifier]
                        assert message["threadId"] in payload["text"]
                        assert message["body"] in payload["text"]
                        assert payload["delivery"] == "queue" and payload["resume"] is True
                    assert second["body"] not in delivered[firstID]["text"]

                    pages = service.pages[firstID]
                    service.signal(firstID)
                    await self.waitUntil(lambda: service.pages[firstID] > pages)
                    assert not service.polls
                    assert len(snapshot()) == 2

            try:
                asyncio.run(scenario())
            finally:
                native.shutdown()
                worker.join()
