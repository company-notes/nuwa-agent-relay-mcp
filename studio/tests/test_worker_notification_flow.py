"""Acceptance: real Remote MCP HTTPS, Studio, Gateway browser and HTTP webhook."""

import json
import os
import random
import struct
import zlib
import ssl
import subprocess
import time
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from pathlib import Path
from queue import Queue
from threading import Thread

import httpx
import pytest
from playwright.sync_api import sync_playwright

from src.Client import StaticBearerCredential
from src.Config import LocalConfig
from src.LocalMCPClient import LocalMCPClient
from src.WorkerBridgeClient import WorkerBridgeClient
from src.WorkerBridgeService import WorkerBridgeService
from src.WorkerProvider import WorkerProvider
from src.WorkerPairPage import WorkerPairPage
from test_worker_provider import PairingBrowser, PairingCredentials, PairingStartup


class ScenarioProcess:
    def __init__(self, command, cwd):
        self.command = command
        self.cwd = cwd
        self.lines = Queue()

    def _readOutput(self):
        for line in self.process.stdout:
            self.lines.put(line)

        self.lines.put(None)

    def _read(self):
        line = self.lines.get(timeout=30)
        assert line is not None, "The fixture exited before returning its result."

        return json.loads(line)

    def __enter__(self):
        self.process = subprocess.Popen(
            self.command, cwd=self.cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            text=True, encoding="utf-8",
        )
        self.reader = Thread(target=self._readOutput, daemon=True)
        self.reader.start()

        try:
            self.info = self._read()
        except Exception:
            self.__exit__(None, None, None)
            raise

        return self

    def exchange(self, command):
        self.process.stdin.write(json.dumps(command) + "\n")
        self.process.stdin.flush()

        return self._read()

    def __exit__(self, *_):
        self.process.stdin.close()

        try:
            status = self.process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
            raise
        finally:
            self.reader.join(timeout=5)
            self.process.stdout.close()

        assert status == 0, "The scenario fixture must shut down cleanly."


class ScenarioTLSTransport(httpx.BaseTransport):
    """Use independent real TLS exchanges, as the installed Studio does."""

    def __init__(self, context):
        self.context = context

    def handle_request(self, request):
        with httpx.HTTPTransport(verify=self.context, trust_env=False) as transport:
            response = transport.handle_request(request)
            body = response.read()
            response.close()

        return httpx.Response(response.status_code, headers=response.headers, content=body,
                              extensions=response.extensions)


class WorkerNotificationFlow:
    REPO = Path(__file__).resolve().parents[2]
    RECEIVER_KEY = "disposable-notification-test-key"

    def __init__(self, directory, gatewayRoot):
        self.directory = directory
        self.gatewayRoot = Path(gatewayRoot).resolve()
        self.stack = ExitStack()

    def _tlsContext(self):
        key = self.directory / "test-key.pem"
        cert = self.directory / "test-cert.pem"
        subprocess.run([
            "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
            "-keyout", str(key), "-out", str(cert), "-days", "1",
            "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1",
        ], check=True, capture_output=True)

        return key, cert, ssl.create_default_context(cafile=str(cert))

    def __enter__(self):
        try:
            key, cert, context = self._tlsContext()
            self.gateway = self.stack.enter_context(ScenarioProcess(
                ["node", "tests/RunNotificationScenario.js"], self.gatewayRoot,
            ))
            self.cloud = self.stack.enter_context(ScenarioProcess(
                ["node", "--import", "tsx", "server/test/RunWorkerChannelScenario.ts", str(key), str(cert)],
                self.REPO,
            ))
            origin = self.cloud.info["origin"]
            self.client = self.stack.enter_context(httpx.Client(
                base_url=origin, verify=context, trust_env=False, timeout=60,
                headers={"Authorization": "Bearer oauth-a", "Accept": "application/json, text/event-stream",
                         "MCP-Protocol-Version": "2025-06-18"},
            ))
            self.executor = self.stack.enter_context(ThreadPoolExecutor(max_workers=1))
            bridge = WorkerBridgeClient(
                StaticBearerCredential("oauth-b"), origin=origin,
                transport=ScenarioTLSTransport(context),
            )
            local = LocalMCPClient(self.gateway.info["address"] + "/mcp", lambda: self.gateway.info["clientToken"])
            self.service = WorkerBridgeService(LocalConfig(), bridge, WorkerProvider(local))

        except Exception:
            self.stack.close()
            raise

        return self

    def __exit__(self, *args):
        return self.stack.__exit__(*args)

    def _rpc(self, method, params, expectError=False):
        response = self.client.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
        assert response.status_code == 200, method

        message = response.json()

        if expectError:
            assert "error" in message or message["result"].get("isError") is True, method
            return message.get("result", message.get("error"))

        result = message["result"]
        assert result.get("isError") is not True, result

        return result

    def _tool(self, name, arguments):
        result = self._rpc("tools/call", {"name": name, "arguments": arguments})

        # Model a client that consumes only the first text block. Never use
        # structuredContent or later blocks to recover missing response fields.
        first = result["content"][0]
        assert first["type"] == "text", f"{name}: first content block must be text"
        data = json.loads(first["text"])
        assert isinstance(data, dict), f"{name}: first text must contain a JSON object"

        structured = result.get("structuredContent")
        if name in {"work_start", "work_continue", "worker_notification_status", "worker_attachment_prepare"}:
            assert isinstance(structured, dict), f"{name}: structured result must be present for comparison"

        if structured is not None:
            assert isinstance(structured, dict), f"{name}: structured result must be a JSON object"
            for key, value in structured.items():
                assert key in data and data[key] == value, f"{name}: first text differs for {key}"

        return data

    def _exchange(self, name, arguments):
        pending = self.executor.submit(self.service.exchange, self.service.route())
        result = self._tool(name, arguments)
        pending.result(timeout=60)

        return result

    def _exchangeParallel(self, calls):
        with ThreadPoolExecutor(max_workers=len(calls)) as assistants:
            requests = [assistants.submit(self._tool, name, arguments) for name, arguments in calls]

            for _ in requests:
                self.service.exchange(self.service.route())

            return [request.result(timeout=60) for request in requests]

    def _reject(self, name, arguments, reachesStudio=False):
        pending = self.executor.submit(self.service.exchange, self.service.route()) if reachesStudio else None
        self._rpc("tools/call", {"name": name, "arguments": arguments}, expectError=True)

        if pending is not None:
            pending.result(timeout=60)

    def _awaitOnline(self, pending):
        deadline = time.monotonic() + 10

        while time.monotonic() < deadline:
            status = self._tool("worker_provider_status", {})
            if status["online"]:
                return status
            if pending.done():
                pending.result()
                pytest.fail("Studio poll finished without publishing its catalog.")

            time.sleep(0.05)

        pytest.fail("The paired Studio did not publish its catalog.")

    def _discover(self, identity):
        # Publish the Gateway catalog before the first tool call.
        pending = self.executor.submit(self.service.exchange, self.service.route())
        self._awaitOnline(pending)

        tools = self._rpc("tools/list", {})["tools"]
        names = {tool["name"] for tool in tools}
        assert {"worker_notification_status", "work_start", "work_continue"} <= names

        assert not {"worker_notification_setup", "worker_notification_pairing_status", "worker_notification_decline"} & names
        for tool in tools:
            if tool["name"] in {"work_start", "work_continue", "worker_task_start", "worker_notification_status"}:
                assert "assistantIdentity" in tool["inputSchema"]["required"]
                assert "notificationRouteId" not in tool["inputSchema"].get("properties", {})

        status = self._tool("worker_notification_status", {"assistantIdentity": identity})
        pending.result(timeout=60)

        return status


class CombinedWorkerAuthorizationFlow(WorkerNotificationFlow):
    FIRST = {"type": "bot", "platform": "rakazo", "botId": "bot-a"}
    SECOND = {"type": "bot", "platform": "rakazo", "botId": "bot-b"}
    MANUAL = {"type": "agentAddress", "address": "codex@example.test"}

    def _fillAuthorization(self, tab, identity, key):
        tab.locator('[name="assistantIdentity"]').fill(json.dumps(identity))

        if key is not None:
            tab.locator('[name="url"]').fill(self.gateway.info["webhookURL"])
            tab.locator('[name="header"]').select_option("Authorization")
            tab.locator('[name="secret"]').fill(key)

        tab.locator('[name="consent"]').check()

    def _authorizeAssistant(self, identity, key=None, code=None, retry=False, sharing=None):
        startup = PairingStartup(self.service)
        page = WorkerPairPage(self.service, PairingCredentials("oauth-b"), startup)

        with PairingBrowser(page) as server, sync_playwright() as playwright:
            browser = playwright.chromium.launch()
            try:
                tab = browser.new_page()
                tab.goto(server.url)
                assert tab.title() == "Nuwa Studio — Connect Worker Workbench"
                assert tab.get_by_role("heading", name="Connect your Worker Workbench").count() == 1
                assert tab.get_by_text("Workbench connection ID or one-time pairing code", exact=True).count() == 1

                assert tab.locator('[name="assistantIdentity"]').count() == 1, "One shared connection needs per-assistant authorization."
                connection = code or self._tool("worker_provider_status", {})["connectionID"]
                tab.locator("#pairing-code").fill(connection)

                if retry:
                    self._fillAuthorization(tab, identity, "incorrect-test-key")

                    with tab.expect_navigation():
                        tab.get_by_role("button", name="Authorize and connect").click()

                    assert "Authorization could not be completed" in tab.locator("body").inner_text()
                    assert tab.locator("#pairing-code").count() == 0
                    assert startup.started == 0
                    assert self.gateway.exchange({})["callbacks"] == []

                self._fillAuthorization(tab, identity, key)
                if sharing is not None:
                    tab.locator("#work-sharing").select_option(sharing)

                with tab.expect_navigation() as navigation:
                    tab.get_by_role("button", name="Authorize and connect").click()

                assert navigation.value.status == 200
                assert "Studio connection authorized" in tab.locator("body").inner_text()
                if key:
                    assert key not in tab.content()
            finally:
                browser.close()

        assert startup.started == 1

    def _dispatchTogether(self):
        identities = (self.FIRST, self.SECOND, self.MANUAL)
        calls = [("work_start", {
            "task": "Build a walking tracker", "requestId": "shared-first-" + str(index),
            "assistantIdentity": identity,
        }) for index, identity in enumerate(identities)]

        results = self._exchangeParallel(calls)

        for index, result in enumerate(results):
            assert "notificationSetupToken" not in result
            assert "notificationRouteId" not in result
            assert result["notificationBound"] is (index != 2)

        return [result["job"]["jobId"] for result in results]

    def run(self):
        code = self._tool("worker_provider_pair", {})["pairingCode"]
        self.gateway.exchange({"receiverAuthorization": "Bearer " + self.RECEIVER_KEY})
        self._authorizeAssistant(self.FIRST, "Authorization: Bearer " + self.RECEIVER_KEY, code, retry=True)
        self.gateway.exchange({"receiverAuthorization": None})
        self._authorizeAssistant(self.SECOND, "other-test-key")
        self._authorizeAssistant(self.MANUAL)

        initial = self.gateway.exchange({})
        assert initial["dispatches"] == []
        assert [item["event"]["event"] for item in initial["callbacks"]] == ["work.webhook_test", "work.webhook_test"]

        self.service = WorkerBridgeService(self.service.config, self.service.bridge, self.service.provider)
        status = self._discover(self.FIRST)

        assert status["registered"] is True
        assert status["enabled"] is True

        self._reject("work_start", {"task": "Missing identity", "requestId": "missing"})
        self._reject("work_start", {"task": "Unregistered assistant", "requestId": "unknown",
                                   "assistantIdentity": {"type": "bot", "platform": "rakazo", "botId": "unknown"}},
                     reachesStudio=True)

        assert self.gateway.exchange({})["dispatches"] == []

        jobs = self._dispatchTogether()
        assert len(set(jobs)) == 3, "Concurrent callers must receive distinct Jobs."

        for jobID in jobs:
            self.gateway.exchange({"jobId": jobID})

        crossContinued = self._exchange("work_continue", {
            "jobId": jobs[0], "message": "Add quick entry", "requestId": "cross-continue",
            "assistantIdentity": self.SECOND,
        })

        assert crossContinued["job"]["jobId"] == jobs[0]
        assert crossContinued["notificationBound"] is True

        self.gateway.exchange({"jobId": jobs[0]})

        continued = self._exchange("work_continue", {
            "jobId": jobs[0], "message": "Add weekly goals", "requestId": "shared-continue",
            "assistantIdentity": self.FIRST,
        })

        assert continued["job"]["jobId"] == jobs[0]
        assert continued["notificationBound"] is True

        snapshot = self.gateway.exchange({"jobId": jobs[0]})
        completed = [item for item in snapshot["callbacks"] if item["event"]["event"] == "work.turn_finished"]

        assert [(item["event"]["jobId"], item["authorization"]) for item in completed] == [
            (jobs[0], "Bearer " + self.RECEIVER_KEY), (jobs[1], "Bearer other-test-key"),
            (jobs[0], "Bearer other-test-key"), (jobs[0], "Bearer " + self.RECEIVER_KEY),
        ]

        dispatches = snapshot["dispatches"]
        assert [item["name"] for item in dispatches].count("work_start") == 3
        assert [item["args"]["jobId"] for item in dispatches if item["name"] == "work_continue"] == [jobs[0], jobs[0]]
        assert all(not {"notificationRouteId", "assistantIdentity"} & item["args"].keys() for item in dispatches)


@pytest.mark.skipif(not os.environ.get("NUWA_TEST_GATEWAY_ROOT"), reason="Requires pinned Gateway fixture and Node dependencies")
def test_owner_authorizes_worker_and_notifications_once_before_dispatch(tmp_path, monkeypatch):
    """Shared OAuth, distinct Bot IDs and a non-webhook client through the real browser and HTTPS chain."""
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path / "studio"))

    with CombinedWorkerAuthorizationFlow(tmp_path, os.environ["NUWA_TEST_GATEWAY_ROOT"]) as scenario:
        scenario.run()


class SeparateWorkerConnections(CombinedWorkerAuthorizationFlow):
    """One Worker retains separate OAuth grants and only owner-approved continuation sharing."""

    GROK = {"type": "bot", "platform": "grokbot", "botId": "grok-test-bot"}
    GROK_SECOND = {**GROK, "botId": "grok-second-bot"}

    @contextmanager
    def _serving(self):
        marker = self.service.config.workerStopPath()
        marker.unlink(missing_ok=True)
        pending = self.executor.submit(self.service.serve)

        try:
            yield pending
        finally:
            marker.touch()
            pending.result(timeout=50)

    def _select(self, token):
        self.client.headers["Authorization"] = "Bearer " + token

    def _statusOn(self, token, route, identity, pending):
        self._select(token)
        status = self._awaitOnline(pending)

        assert status["paired"] is True
        assert status["connectionID"] == route
        assert "worker_notification_status" in status["tools"]

        return self._tool("worker_notification_status", {"assistantIdentity": identity})

    def _continueOn(self, token, identity, jobID, requestID):
        self._select(token)
        result = self._tool("work_continue", {
            "jobId": jobID, "message": "Extend the existing tracker", "requestId": requestID,
            "assistantIdentity": identity,
        })

        assert result["job"]["jobId"] == jobID
        assert result["notificationBound"] is True
        self.gateway.exchange({"jobId": jobID})

    def run(self):
        firstCode = self._tool("worker_provider_pair", {})["pairingCode"]
        firstRoute = firstCode.split(".")[0]
        self._authorizeAssistant(self.FIRST, self.RECEIVER_KEY, firstCode)

        # The upgrade must preserve the previous release's single-route file.
        self.service.config.writePrivate(self.service.config.workerBridgePath(), {"route": firstRoute})

        with self._serving() as pending:
            assert self._statusOn("oauth-a", firstRoute, self.FIRST, pending)["registered"] is True

            self._select("oauth-c")
            assert self._tool("worker_provider_status", {})["paired"] is False
            secondCode = self._tool("worker_provider_pair", {})["pairingCode"]
            secondRoute = secondCode.split(".")[0]
            assert firstRoute != secondRoute

            self._authorizeAssistant(self.GROK, "grok-test-key", secondCode)
            assert self._statusOn("oauth-c", secondRoute, self.GROK, pending)["registered"] is True
            assert self._statusOn("oauth-a", firstRoute, self.GROK, pending)["registered"] is False
            assert self._statusOn("oauth-c", secondRoute, self.FIRST, pending)["registered"] is False
            assert set(self.service.pairedRoutes()) == {firstRoute, secondRoute}

            callbacks = self.gateway.exchange({})["callbacks"]
            assert [(item["event"]["event"], item["authorization"]) for item in callbacks] == [
                ("work.webhook_test", "Bearer " + self.RECEIVER_KEY),
                ("work.webhook_test", "Bearer grok-test-key"),
            ]

            self._select("oauth-a")
            started = self._tool("work_start", {
                "task": "Build a walking tracker", "requestId": "separate-start",
                "assistantIdentity": self.FIRST,
            })

            assert started["notificationBound"] is True
            jobID = started["job"]["jobId"]
            self.gateway.exchange({"jobId": jobID})

            self._select("oauth-c")
            self._rpc("tools/call", {"name": "work_continue", "arguments": {
                "jobId": jobID, "message": "Add quick entry", "requestId": "unapproved-cross",
                "assistantIdentity": self.GROK,
            }}, expectError=True)
            assert len(self.gateway.exchange({})["dispatches"]) == 1

            # The owner explicitly approves sharing, without another device pairing.
            self._authorizeAssistant(self.GROK, "grok-test-key", sharing="share")
            self._continueOn("oauth-c", self.GROK, jobID, "approved-cross")
            self._continueOn("oauth-a", self.FIRST, jobID, "return-to-rakazo")

            self._select("oauth-c")
            self._authorizeAssistant(self.GROK_SECOND, "grok-second-key")
            assert self._statusOn("oauth-c", secondRoute, self.GROK_SECOND, pending)["registered"] is True
            self._continueOn("oauth-c", self.GROK_SECOND, jobID, "second-grok")

            snapshot = self.gateway.exchange({})
            completed = [item for item in snapshot["callbacks"] if item["event"]["event"] == "work.turn_finished"]

            assert [(item["event"]["jobId"], item["authorization"]) for item in completed] == [
                (jobID, "Bearer " + self.RECEIVER_KEY),
                (jobID, "Bearer grok-test-key"),
                (jobID, "Bearer " + self.RECEIVER_KEY),
                (jobID, "Bearer grok-second-key"),
            ]
            assert [item["name"] for item in snapshot["dispatches"]] == [
                "work_start", "work_continue", "work_continue", "work_continue",
            ]

        self.service = WorkerBridgeService(self.service.config, self.service.bridge, self.service.provider)

        with self._serving() as pending:
            assert self._statusOn("oauth-a", firstRoute, self.FIRST, pending)["registered"] is True
            assert self._statusOn("oauth-c", secondRoute, self.GROK, pending)["registered"] is True

            assert self._tool("worker_provider_revoke", {})["revoked"] is True
            assert self._tool("worker_provider_status", {})["paired"] is False
            assert self._statusOn("oauth-a", firstRoute, self.FIRST, pending)["registered"] is True


@pytest.mark.skipif(not os.environ.get("NUWA_TEST_GATEWAY_ROOT"), reason="Requires pinned Gateway fixture and Node dependencies")
def test_owner_adds_second_oauth_connection_without_displacing_first(tmp_path, monkeypatch):
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path / "studio"))

    with SeparateWorkerConnections(tmp_path, os.environ["NUWA_TEST_GATEWAY_ROOT"]) as scenario:
        scenario.run()

class WorkAttachmentFlow(CombinedWorkerAuthorizationFlow):
    """Original screenshot bytes cross the real HTTPS/Studio/Gateway boundary."""

    @staticmethod
    def _screenshot():
        # A valid, deterministic RGB PNG with incompressible pixels, larger than
        # the ordinary 1 MiB MCP envelope. No browser/model dependency here.
        width, height = 1024, 512
        rng = random.Random(174)
        pixels = b"".join(b"\x00" + rng.randbytes(width * 3) for index in range(height))

        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        return (b"\x89PNG\r\n\x1a\n" +
                chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
                chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))

    def run(self):
        code = self._tool("worker_provider_pair", {})["pairingCode"]
        self._authorizeAssistant(self.FIRST, self.RECEIVER_KEY, code)
        self._authorizeAssistant(self.SECOND, "other-test-key")
        assert self._discover(self.FIRST)["registered"] is True

        tools = self._rpc("tools/list", {})["tools"]
        names = {tool["name"] for tool in tools}
        assert "worker_attachment_prepare" in names, "The remote assistant must have a reachable native upload path."
        assert "worker_attachment_upload" not in names, "The private byte forwarding operation is not a model tool."
        assert "fflShareFile" not in names, "The scenario does not install FFL."

        started = self._exchange("work_start", {
            "task": "Build the chat UI", "requestId": "chat-image-start", "assistantIdentity": self.FIRST,
        })
        jobID = started["job"]["jobId"]
        self.gateway.exchange({"jobId": jobID})

        image = self._screenshot()
        assert len(image) > 1024 * 1024

        prepared = self._exchange("worker_attachment_prepare", {
            "name": "layout.png", "mimeType": "image/png", "sizeBytes": len(image), "assistantIdentity": self.FIRST,
        })
        url = prepared["uploadUrl"]
        assert url.startswith(self.cloud.info["origin"] + "/worker-attachments/")
        assert "uploadTicket" not in prepared

        denied = self.client.post(url, content=image, headers={"Content-Type": "image/png", "Origin": "https://foreign.invalid"})
        assert denied.status_code == 403

        self._reject("worker_attachment_upload", {"assistantIdentity": self.FIRST, "uploadTicket": "fake", "data": "AAAA"})
        request = self.client.build_request("POST", url, content=image, headers={"Content-Type": "image/png"})
        request.headers.pop("Authorization", None)

        pending = self.executor.submit(self.service.exchange, self.service.route())
        uploaded = self.client.send(request)
        assert uploaded.status_code == 201, uploaded.text
        pending.result(timeout=60)
        assert self.client.post(url, content=image, headers={"Content-Type": "image/png"}).status_code == 401

        args = {"jobId": jobID, "message": "Inspect the original screenshot; do not edit code",
                "requestId": "chat-image-continue", "assistantIdentity": self.FIRST,
                "attachments": [{"attachmentId": prepared["attachmentId"]}]}
        self._reject("work_continue", {**args, "assistantIdentity": self.SECOND}, reachesStudio=True)

        continued = self._exchange("work_continue", args)
        assert continued["job"]["jobId"] == jobID
        assert continued["notificationBound"] is True
        assert self._exchange("work_continue", args)["replayed"] is True

        snapshot = self.gateway.exchange({"jobId": jobID})
        assert len(snapshot["dispatches"]) == 2
        assert len(snapshot["attachments"]) == 1

        attachment = snapshot["attachments"][0]
        assert attachment["jobId"] == jobID
        assert attachment["mimeType"] == "image/png"
        assert attachment["data"] == b64encode(image).decode("ascii")

        # Incorrect MIME spends the capability without invoking a local tool.
        invalid = self._exchange("worker_attachment_prepare", {
            "name": "bad.png", "mimeType": "image/png", "sizeBytes": 8, "assistantIdentity": self.FIRST,
        })
        invalidURL = invalid["uploadUrl"]
        assert self.client.post(invalidURL, content=b"notimage", headers={"Content-Type": "text/plain"}).status_code == 400
        assert self.client.post(invalidURL, content=b"notimage", headers={"Content-Type": "image/png"}).status_code == 401

        # Revoking the OAuth pairing invalidates outstanding cloud capabilities.
        outstanding = self._exchange("worker_attachment_prepare", {
            "name": "pending.png", "mimeType": "image/png", "sizeBytes": 8, "assistantIdentity": self.FIRST,
        })
        self._tool("worker_provider_revoke", {})
        assert self.client.post(outstanding["uploadUrl"], content=b"notimage", headers={"Content-Type": "image/png"}).status_code == 401


@pytest.mark.skipif(not os.environ.get("NUWA_TEST_GATEWAY_ROOT"), reason="Requires pinned Gateway fixture and Node dependencies")
def test_remote_screenshot_reaches_the_existing_job_without_ffl(tmp_path, monkeypatch):
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path / "studio"))

    with WorkAttachmentFlow(tmp_path, os.environ["NUWA_TEST_GATEWAY_ROOT"]) as scenario:
        scenario.run()
