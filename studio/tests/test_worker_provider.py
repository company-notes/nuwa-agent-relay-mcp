"""A local worker catalog and dispatch through the real HTTP protocol."""

import json
import os
import select
import subprocess
import webbrowser
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from queue import Queue
from threading import Event, Thread
from urllib.parse import urlencode
from uuid import uuid4

import httpx
import pytest
from playwright.sync_api import sync_playwright

from src.Client import StaticBearerCredential
from src.Config import LocalConfig
from src.WorkerBridgeClient import WorkerBridgeClient, WorkerBridgeRejected
from src.WorkerBridgeService import WorkerBridgeService
from src.LocalMCPClient import LocalMCPClient, LocalMCPError
from src.WorkerCredential import WorkerCredential
from src.WorkerProvider import WorkerProvider
from src.WorkerPairPage import WorkerPairPage


class WorkerScenario:
    TOKEN = "local-test-credential"
    IDENTITY = {"type": "bot", "platform": "rakazo", "botId": "local-test-bot"}
    SCOPE = "a" * 64
    WEBHOOK = {"url": "https://receiver.invalid/webhook", "secret": "local-test-key", "header": "Authorization"}

    def __init__(self):
        self.calls = []
        self.jobs = {}
        self.started = {}
        self.notificationRouteID = "c" * 64
        self.notificationSetupID = "s" * 32
        self.notificationArguments = []
        self.connectionRoutes = {}
        scenario = self

        class Handler(BaseHTTPRequestHandler):
            def _connection(self):
                if self.headers.get("Authorization") != "Bearer " + scenario.TOKEN:
                    self.send_error(401)
                    return

                route = self.path.rsplit("/", 1)[-1]

                if self.command == "PUT":
                    settings = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                    assert settings["webhook"]["url"] and settings["webhook"]["secret"]
                    scenario.connectionRoutes[route] = scenario.notificationRouteID

                routeID = scenario.connectionRoutes.get(route)
                data = {"registered": routeID is not None, "enabled": routeID is not None}

                if routeID:
                    data["notificationRouteId"] = routeID

                encoded = json.dumps(data).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_GET(self):
                self._connection()

            def do_PUT(self):
                self._connection()

            def do_POST(self):
                if self.headers.get("Authorization") != "Bearer " + scenario.TOKEN:
                    self.send_error(401)
                    return

                request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                method = request["method"]
                scenario.calls.append(method)

                if method == "notifications/initialized":
                    self.send_response(202)
                    self.end_headers()
                    return

                result = scenario.handle(request)
                data = json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": result}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                return

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.thread = Thread(target=self.server.serve_forever, daemon=True)

    def __enter__(self):
        self.thread.start()
        endpoint = f"http://127.0.0.1:{self.server.server_port}/mcp"
        self.provider = WorkerProvider(LocalMCPClient(endpoint, lambda: self.TOKEN))
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def handle(self, request):
        method = request["method"]

        if method == "initialize":
            return {"protocolVersion": "2025-06-18"}

        if method == "tools/list":
            return {"tools": [
                {"name": name, "description": name, "inputSchema": {"type": "object"}}
                for name in ("fleet_status", "work_list", "work_start", "work_status",
                             "work_continue", "worker_notification_setup", "worker_notification_status",
                             "worker_notification_pairing_status", "worker_notification_decline", "arbitrary_shell")
            ]}

        name = request["params"]["name"]
        args = request["params"]["arguments"]

        if name.startswith("worker_notification_") or "notificationRouteId" in args:
            self.notificationArguments.append((name, args))

        if name == "worker_notification_setup":
            data = {"setupId": self.notificationSetupID,
                    "url": "http://127.0.0.1:3791/notifications/setup/" + self.notificationSetupID}
        elif name == "worker_notification_pairing_status":
            data = {"paired": True, "notificationRouteId": self.notificationRouteID}
        elif name == "worker_notification_status":
            data = {"enabled": "notificationRouteId" in args}
        elif name == "worker_notification_decline":
            data = {"enabled": False, "notificationRouteId": self.notificationRouteID}
        elif name == "work_start":
            requestID = args["requestId"]
            created = requestID not in self.started

            if created:
                jobID = "job-" + str(len(self.jobs) + 1)
                self.started[requestID] = jobID
                self.jobs[jobID] = [args["task"]]

            data = {"job": {"jobId": self.started[requestID]}, "created": created}
        elif name == "work_continue":
            self.jobs[args["jobId"]].append(args["message"])
            data = {"job": {"jobId": args["jobId"]}, "replayed": False}
        elif name == "work_list":
            data = {"jobs": list(self.jobs)}
        elif name == "work_status":
            data = {"jobId": args["jobId"], "messages": self.jobs[args["jobId"]]}
        else:
            data = {"reachable": True}

        return {"content": [{"type": "text", "text": json.dumps(data)}], "structuredContent": data}


def test_assistant_discovers_starts_and_continues_one_local_job():
    with WorkerScenario() as scenario:
        provider = scenario.provider
        provider.assistantNotification(scenario.SCOPE, scenario.IDENTITY, {"webhook": scenario.WEBHOOK})
        catalog = provider.catalog()

        assert {tool["name"] for tool in catalog} == {
            "fleet_status", "work_list", "work_start", "work_status", "work_continue", "worker_notification_status",
        }
        assert provider.call("fleet_status", {}, scenario.SCOPE)["structuredContent"]["reachable"]
        assert provider.call("work_list", {}, scenario.SCOPE)["structuredContent"]["jobs"] == []

        identity = {"assistantIdentity": scenario.IDENTITY}
        started = provider.call("work_start", {
            "task": "Build a marketing tracker.", "requestId": "marketing-start", "target": {"host": "my-pc"}, **identity,
        }, scenario.SCOPE)
        jobID = started["structuredContent"]["job"]["jobId"]
        provider.call("work_continue", {
            "jobId": jobID, "message": "Add monthly ROAS.", "requestId": "marketing-continue", **identity,
        }, scenario.SCOPE)
        status = provider.call("work_status", {"jobId": jobID}, scenario.SCOPE)["structuredContent"]

        assert status["messages"] == ["Build a marketing tracker.", "Add monthly ROAS."]
        assert list(scenario.jobs) == [jobID]
        before = len(scenario.calls)

        for name, arguments in (
            ("arbitrary_shell", {}), ("work_start", {"notificationRouteId": "private"}),
            ("worker_notification_setup", {"secret": "not accepted"}),
            ("work_continue", {"notificationRouteId": scenario.notificationRouteID}),
        ):
            with pytest.raises(LocalMCPError, match="approved provider scope"):
                provider.call(name, arguments, scenario.SCOPE)

        with pytest.raises(LocalMCPError, match="assistantIdentity is required"):
            provider.call("work_start", {"task": "Missing identity"}, scenario.SCOPE)

        with pytest.raises(LocalMCPError, match="not registered"):
            provider.call("work_start", {"task": "Unknown identity", "assistantIdentity": {
                "type": "bot", "platform": "rakazo", "botId": "other",
            }}, scenario.SCOPE)

        assert len(scenario.calls) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows DPAPI")
def test_installed_worker_credential_uses_real_windows_secure_string(tmp_path, monkeypatch):
    root = tmp_path / "AIWorkerGateway"
    root.mkdir()
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    script = r"""
$ErrorActionPreference = 'Stop'
$secret = ConvertTo-SecureString -String 'local-test-credential' -AsPlainText -Force
$cipher = ConvertFrom-SecureString -SecureString $secret
$file = Join-Path $env:LOCALAPPDATA 'AIWorkerGateway\client-token.dpapi'
[IO.File]::WriteAllText($file, $cipher, [Text.Encoding]::ASCII)
"""
    encoded = b64encode(script.encode("utf-16-le")).decode("ascii")
    environment = {key: value for key, value in os.environ.items() if key.upper() != "PSMODULEPATH"}
    powershell = os.path.join(os.environ["SystemRoot"], "System32", "WindowsPowerShell", "v1.0", "powershell.exe")
    result = subprocess.run([powershell, "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded],
                            capture_output=True, env=environment)
    assert result.returncode == 0, result.stderr.decode("utf-8", errors="replace")
    assert WorkerCredential.read() == WorkerScenario.TOKEN


class RemoteWorkerScenario:
    ROUTE = "a" * 64
    CODE = ROUTE + "." + "b" * 64
    OAUTH = "studio-oauth-test"

    def __init__(self):
        self.requests = []
        self.results = []
        self.rejectResult = False
        self.catalog = []
        self.client = WorkerBridgeClient(StaticBearerCredential(self.OAUTH),
                                         transport=httpx.MockTransport(self.handle))

    def handle(self, request):
        assert request.headers["Authorization"] == "Bearer " + self.OAUTH
        assert WorkerScenario.TOKEN not in request.content.decode()
        assert request.url.host == "mcp.agent-relay.company-notes.com"
        data = json.loads(request.content)
        assert data["route"] == self.ROUTE
        operation = request.url.path.rsplit("/", 1)[-1]

        if operation == "pair":
            assert data["secret"] == "b" * 64
            return httpx.Response(200, json={"paired": True})

        if operation == "poll":
            self.catalog = data["tools"]
            pending = self.requests.pop(0) if self.requests else None
            return httpx.Response(200, json={"request": pending})

        if operation == "result":
            self.results.append(data)

            if self.rejectResult:
                return httpx.Response(503)

            return httpx.Response(200, json={"accepted": True})

        assert operation == "revoke"
        return httpx.Response(200, json={"revoked": True})

    def send(self, name, args):
        self.requests.append({"requestID": str(uuid4()), "name": name, "arguments": args})


def test_studio_reconnects_without_replaying_an_uncertain_dispatch(tmp_path, monkeypatch):
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
    remote = RemoteWorkerScenario()
    args = {"task": "Build a marketing tracker.", "requestId": "marketing-start", "target": {"host": "my-pc"},
            "assistantIdentity": WorkerScenario.IDENTITY}

    with WorkerScenario() as local:
        service = WorkerBridgeService(LocalConfig(), remote.client, local.provider)
        service.pair(remote.CODE)
        service.authorizeAssistant(local.IDENTITY, local.WEBHOOK, remote.ROUTE)
        assert service.route() == remote.ROUTE

        remote.send("work_start", args)
        remote.rejectResult = True

        with pytest.raises(WorkerBridgeRejected, match="503"):
            service.exchange(service.route())

        assert len(local.jobs) == 1
        assert local.calls.count("tools/call") == 1
        assert "work_start" in {tool["name"] for tool in remote.catalog}
        assert "arbitrary_shell" not in {tool["name"] for tool in remote.catalog}

        remote.rejectResult = False
        service = WorkerBridgeService(LocalConfig(), remote.client, local.provider)
        service.exchange(service.route())
        assert local.calls.count("tools/call") == 1

        remote.send("work_list", {})
        service.exchange(service.route())
        assert remote.results[-1]["result"]["structuredContent"]["jobs"] == list(local.jobs)

        remote.send("work_start", args)
        service.exchange(service.route())
        assert remote.results[-1]["result"]["structuredContent"]["created"] is False
        assert len(local.jobs) == 1

        service.revoke()
        assert not LocalConfig.workerBridgePath().exists()


def test_paired_studio_routes_only_registered_assistant_work(tmp_path, monkeypatch):
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
    remote = RemoteWorkerScenario()

    with WorkerScenario() as local:
        service = WorkerBridgeService(LocalConfig(), remote.client, local.provider)
        service.pair(remote.CODE)
        identity = {"assistantIdentity": local.IDENTITY}

        remote.send("work_start", {"task": "Unregistered assistant", "requestId": "unregistered", **identity})
        service.exchange(service.route())

        assert remote.results[-1]["result"]["isError"] is True
        assert local.jobs == {}

        service.authorizeAssistant(local.IDENTITY, local.WEBHOOK, remote.ROUTE)
        remote.send("worker_notification_status", identity)
        service.exchange(service.route())

        assert remote.results[-1]["result"]["structuredContent"] == {
            "registered": True, "enabled": True, "managedByStudio": True,
        }

        remote.send("work_start", {"task": "Build a travel planner", "requestId": "travel-start", **identity})
        service.exchange(service.route())

        assert not remote.results[-1]["result"].get("isError")
        assert len(local.jobs) == 1
        assert local.notificationArguments == [("work_start", {
            "task": "Build a travel planner", "requestId": "travel-start",
            "notificationRouteId": local.notificationRouteID,
        })]


class PairingCredentials(StaticBearerCredential):
    def ensureAccessToken(self):
        return self.accessToken()


class PairingStartup:
    def __init__(self, service):
        self.service = service
        self.started = 0

    def start(self):
        assert self.service.config.workerBridgePath().is_file()
        self.started += 1


class PairingBrowser:
    def __init__(self, page):
        self.page = page
        self.server = page.createServer()
        self.thread = Thread(target=self.server.serve_forever, daemon=True)
        self.origin = f"http://127.0.0.1:{self.server.server_port}"
        self.url = self.origin + page.path

    def __enter__(self):
        self.thread.start()
        self.client = httpx.Client(trust_env=False)
        return self

    def __exit__(self, *args):
        self.client.close()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join()

    def submit(self, fields, origin=None):
        return self.client.post(self.url, data=fields, headers={"Origin": origin or self.origin})

    def submitSlowly(self, fields, origin):
        """Send the form after its headers, as a browser may; return the early answer and the final status."""
        body = urlencode(fields).encode("ascii")
        connection = HTTPConnection("127.0.0.1", self.server.server_port, timeout=5)

        with closing(connection):
            connection.putrequest("POST", self.page.path)
            connection.putheader("Origin", origin)
            connection.putheader("Content-Type", "application/x-www-form-urlencoded")
            connection.putheader("Content-Length", str(len(body)))
            connection.endheaders()
            answeredEarly = bool(select.select([connection.sock], [], [], 0.5)[0])

            connection.send(body)

            return answeredEarly, connection.getresponse().status


def test_owner_authorizes_through_local_page_and_worker_restarts_without_a_terminal(tmp_path, monkeypatch):
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
    remote = RemoteWorkerScenario()

    with WorkerScenario() as local:
        service = WorkerBridgeService(LocalConfig(), remote.client, local.provider)
        startup = PairingStartup(service)
        credentials = PairingCredentials(remote.OAUTH)
        page = WorkerPairPage(service, credentials, startup)

        with PairingBrowser(page) as browser:
            form = browser.client.get(browser.url)
            assert form.status_code == 200
            assert 'type="password"' in form.text
            assert remote.CODE not in form.text

            denied = browser.submit({"code": remote.CODE, "consent": "yes"}, "https://untrusted.invalid")
            assert denied.status_code == 403

            # Regression #120: answering before the form arrives makes Windows abort the connection.
            answeredEarly, status = browser.submitSlowly({"code": remote.CODE, "consent": "yes"},
                                                         "https://untrusted.invalid")
            assert not answeredEarly, "The page must receive the whole form before it rejects the origin."
            assert status == 403

            assert browser.submit({"code": remote.CODE}).status_code == 200
            assert not LocalConfig.workerBridgePath().exists()
            assert startup.started == 0

            authorized = browser.submit({"code": remote.CODE, "consent": "yes",
                                         "url": "https://receiver.invalid/webhook", "secret": "local-test-key",
                                         "header": "Authorization", "assistantIdentity": json.dumps(local.IDENTITY)})

            assert "Studio connection authorized" in authorized.text
            assert remote.CODE not in authorized.text
            assert startup.started == 1
            assert service.route() == remote.ROUTE

        resumed = WorkerBridgeService(LocalConfig(), remote.client, local.provider)
        remote.send("work_start", {
            "task": "Build a marketing tracker.", "requestId": "desktop-start", "target": {"host": "my-pc"},
            "assistantIdentity": local.IDENTITY,
        })
        originalResult = resumed.bridge.result

        def finishExchange(route, requestID, result):
            originalResult(route, requestID, result)
            LocalConfig.workerStopPath().touch()

        monkeypatch.setattr(resumed.bridge, "result", finishExchange)
        resumed.serve()

        assert len(local.jobs) == 1
        assert LocalConfig.workerBridgePath().is_file()
        assert LocalConfig.workerStopPath().is_file()
        before = len(local.calls)
        resumed.serve()

        assert len(local.calls) == before


def test_owner_cancels_pairing_without_starting_worker(tmp_path, monkeypatch):
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
    remote = RemoteWorkerScenario()

    with WorkerScenario() as local:
        service = WorkerBridgeService(LocalConfig(), remote.client, local.provider)
        startup = PairingStartup(service)
        page = WorkerPairPage(service, PairingCredentials(remote.OAUTH), startup)

        with PairingBrowser(page) as browser:
            cancelled = browser.submit({"cancel": "yes"})
            assert "Authorization cancelled" in cancelled.text

        assert page.finished
        assert not LocalConfig.workerBridgePath().exists()
        assert startup.started == 0
        assert local.calls == []


class PairingLaunches:
    """Run the actual desktop page lifecycle, intercepting only OS browser launch."""

    def __init__(self, monkeypatch):
        self.urls = Queue()
        self.pages = []
        self.executor = ThreadPoolExecutor(max_workers=3)
        monkeypatch.setattr(webbrowser, "open", self._open)

    def _open(self, url):
        self.urls.put(url)

        return True

    def _finished(self, result):
        if result.exception() is not None:
            self.urls.put(result.exception())

    def launch(self, page):
        self.pages.append(page)
        result = self.executor.submit(page.run)
        result.add_done_callback(self._finished)
        opened = self.urls.get(timeout=10)

        assert isinstance(opened, str), f"An open or abandoned form must not block another launch: {type(opened).__name__}"

        return opened, result

    def __enter__(self):
        return self

    def __exit__(self, *args):
        for page in self.pages:
            page.finished = True

        self.executor.shutdown(wait=True)


class PairingForm:
    def __init__(self, browser, url):
        self.tab = browser.new_page()
        self.tab.goto(url)

    def fill(self, identity, code=None):
        if code is not None:
            self.tab.locator("#pairing-code").fill(code)

        self.tab.locator('[name="assistantIdentity"]').fill(json.dumps(identity))
        self.tab.locator('[name="url"]').fill("https://receiver.invalid/webhook")
        self.tab.locator('[name="secret"]').fill("local-test-key")
        self.tab.locator('input[name="consent"]').check()

    def submit(self):
        with self.tab.expect_navigation() as navigation:
            self.tab.get_by_role("button", name="Authorize and connect").click()

        assert navigation.value.status == 200, "A real same-origin form submission must not return HTTP 403."

        return self.tab.locator("body").inner_text()


def test_owner_reopens_abandoned_authorization_and_registers_another_assistant(tmp_path, monkeypatch):
    """Regression: closing an unsubmitted form blocked every new launch for five minutes."""
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
    remote = RemoteWorkerScenario()

    with WorkerScenario() as local, PairingLaunches(monkeypatch) as launches, sync_playwright() as playwright:
        service = WorkerBridgeService(LocalConfig(), remote.client, local.provider)
        startup = PairingStartup(service)
        credentials = PairingCredentials(remote.OAUTH)
        browser = playwright.chromium.launch()

        try:
            abandoned, abandonedRun = launches.launch(WorkerPairPage(service, credentials, startup))
            PairingForm(browser, abandoned).tab.close()

            assert not abandonedRun.done(), "Closing the tab does not notify the desktop process."

            reopened, firstRun = launches.launch(WorkerPairPage(service, credentials, startup))
            first = PairingForm(browser, reopened)
            first.fill(local.IDENTITY, remote.CODE)

            another, secondRun = launches.launch(WorkerPairPage(service, credentials, startup))
            second = PairingForm(browser, another)
            secondIdentity = {**local.IDENTITY, "botId": "second-test-bot"}
            second.fill(secondIdentity, remote.CODE)

            assert "Studio connection authorized" in first.submit()
            firstRun.result(timeout=10)

            assert service.route() == remote.ROUTE, "The authorized pairing must be persisted."
            assert startup.started == 1

            # A form opened before the first authorization must not reuse a stale code.
            assert "Studio connection authorized" not in second.submit()
            assert second.tab.locator("#pairing-code").count() == 1
            assert startup.started == 1

            second.fill(secondIdentity, remote.ROUTE)
            assert "Studio connection authorized" in second.submit()
            secondRun.result(timeout=10)

            assert service.route() == remote.ROUTE
            assert startup.started == 2
            assert len(local.connectionRoutes) == 2, "Each assistant must have its own registered receiver."
        finally:
            browser.close()


class PausedPairingScenario(RemoteWorkerScenario):
    """Hold the external pairing response while another owner submits a form."""

    def __init__(self):
        self.pairEntered = Event()
        self.releasePair = Event()
        self.pairCount = 0
        super().__init__()

    def handle(self, request):
        response = super().handle(request)

        if request.url.path.endswith("/pair"):
            self.pairCount += 1
            self.pairEntered.set()
            assert self.releasePair.wait(timeout=10), "The test must release the pending pairing response."

        return response


def test_concurrent_authorization_submissions_report_busy_without_replacing_the_pairing(tmp_path, monkeypatch):
    monkeypatch.setenv("NUWA_MCP_HOME", str(tmp_path))
    remote = PausedPairingScenario()

    with WorkerScenario() as local, ThreadPoolExecutor(max_workers=1) as executor:
        service = WorkerBridgeService(LocalConfig(), remote.client, local.provider)
        startup = PairingStartup(service)
        credentials = PairingCredentials(remote.OAUTH)
        firstPage = WorkerPairPage(service, credentials, startup)
        secondPage = WorkerPairPage(service, credentials, startup)
        fields = {"code": remote.CODE, "consent": "yes",
                  "url": "https://receiver.invalid/webhook", "secret": "local-test-key",
                  "header": "Authorization", "assistantIdentity": json.dumps(local.IDENTITY)}
        secondFields = {**fields, "assistantIdentity": json.dumps({**local.IDENTITY, "botId": "second-test-bot"})}

        with PairingBrowser(firstPage) as first, PairingBrowser(secondPage) as second:
            assert first.client.get(first.url).status_code == 200
            assert second.client.get(second.url).status_code == 200

            pending = executor.submit(first.submit, fields)

            try:
                assert remote.pairEntered.wait(timeout=5), "The first authorization must reach the external pairing boundary."

                busy = second.submit(secondFields)
                assert "Another authorization is being submitted" in busy.text
                assert not LocalConfig.workerBridgePath().exists()
                assert startup.started == 0
            finally:
                remote.releasePair.set()

            assert "Studio connection authorized" in pending.result(timeout=10).text

            assert second.client.get(second.url).status_code == 200
            secondFields["code"] = remote.ROUTE

            assert "Studio connection authorized" in second.submit(secondFields).text

            assert remote.pairCount == 1
            assert service.route() == remote.ROUTE
            assert startup.started == 2
            assert len(local.connectionRoutes) == 2
