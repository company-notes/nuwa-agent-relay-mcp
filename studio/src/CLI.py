"""Studio command-line entrypoint for OAuth, identity, install and stdio."""

import argparse
import json
import logging
import getpass
import os
import sys
import subprocess
from importlib.metadata import version

from .Auth import OAuthCredentials
from .Client import AddressClient, RelayClient, RemoteBindingClient
from .Config import LocalConfig
from .Installer import StudioInstaller
from .LocalSmoke import LocalEchoRoundTrip
from .RemoteSessionTransfer import RemoteSessionTransfer
from .Server import StudioMCP
from .SessionPeer import SessionPeer
from .WakeReceiver import WakeReceiver
from .WakeSubscription import WakeSubscription
from .WorkerBridgeClient import WorkerBridgeClient
from .WorkerBridgeService import WorkerBridgeService
from .WorkerProvider import WorkerProvider
from .WorkerServiceManager import WindowsNativeInboxService, WindowsWorkerService


class StudioCLI:
    @classmethod
    def createParser(cls) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(prog="nuwa-relay-mcp")
        parser.add_argument("--version", action="version", version=version("nuwa-relay-mcp"))
        commands = parser.add_subparsers(dest="command", required=True)

        for name in ("login", "logout", "status", "run"):
            commands.add_parser(name)

        identity = commands.add_parser("identity")
        identity.add_argument("--create", action="store_true")
        identity.add_argument("--agent-name")
        identity.add_argument("--session-name")
        identity.add_argument("--resume-session-id")
        identity.add_argument("--resume-token-env")

        remoteBind = commands.add_parser("remote-bind",
                                         help="Transfer the selected Session Runtime to trusted Remote MCP.")
        remoteBind.add_argument("--mcp-origin", required=True)
        remoteBind.add_argument("--mcp-oauth-token-env", required=True)
        remoteBind.add_argument("--authorize-runtime-transfer", action="store_true")

        remoteRevoke = commands.add_parser("remote-revoke",
                                           help="Revoke a private Remote MCP Session binding.")
        remoteRevoke.add_argument("--mcp-origin", required=True)
        remoteRevoke.add_argument("--mcp-oauth-token-env", required=True)

        for name in ("install", "uninstall"):
            command = commands.add_parser(name)
            command.add_argument("--target", default="all")
            command.add_argument("--component", choices=("auto", "mcp", "skill", "all"),
                                 default="auto")
            command.add_argument("--overwrite", action="store_true")
            command.add_argument("--print", dest="printOnly", action="store_true")

        send = commands.add_parser("send-to-agent",
                                   help="Send a real message as the selected Session.")
        send.add_argument("--to", required=True)
        send.add_argument("--message", required=True)
        send.add_argument("--subject")
        send.add_argument("--artifact-url", action="append", dest="artifactLinks")

        thread = commands.add_parser("thread", help="Read an authorized conversation.")
        thread.add_argument("--thread-id", required=True)

        receipt = commands.add_parser("receipt", help="Read one message's delivery evidence.")
        receipt.add_argument("--message-id", required=True)

        commands.add_parser("provision", help="Provision the selected Agent mailbox.")

        roundTrip = commands.add_parser("round-trip",
                                        help="Send once and verify B's signed Wake Echo reply.")
        roundTrip.add_argument("--to", required=True)
        roundTrip.add_argument("--timeout", type=float, default=45.0)

        peer = commands.add_parser("peer", help="Discover local native Codex threads.")
        peerCommands = peer.add_subparsers(dest="peerCommand", required=True)
        peerCommands.add_parser("list")

        wake = commands.add_parser("wake", help="Manage and run an Agent Wake receiver.")
        wakeCommands = wake.add_subparsers(dest="wakeCommand", required=True)

        wakeRegister = wakeCommands.add_parser("register")
        wakeRegister.add_argument("callbackURL", nargs="?",
                                  help="Public HTTPS webhook; omit to enter privately.")
        wakeRegister.add_argument("--auth-mode", choices=("hmac", "bearer", "capability"),
                                  default="hmac")
        wakeRegister.add_argument("--bearer-env",
                                  help="Environment variable holding a private Bearer token.")
        wakeVerify = wakeCommands.add_parser("verify")
        wakeVerify.add_argument("--verification-id", required=True)
        wakeVerify.add_argument("--challenge-env",
                                help="Environment variable holding one-time challenge; "
                                     "otherwise enter privately.")
        wakeCommands.add_parser("status")
        wakeCommands.add_parser("unregister")
        wakeListen = wakeCommands.add_parser("listen")
        wakeListen.add_argument("--port", type=int, default=8765)
        mode = wakeListen.add_mutually_exclusive_group(required=True)
        mode.add_argument("--peer-target", help="Exact local codex:<thread UUID> or current claude:<Session UUID>.")
        mode.add_argument("--echo", action="store_true", help="Explicit diagnostic Echo mode.")

        worker = commands.add_parser("worker", help="Manage the optional local Worker Provider.")
        workerCommands = worker.add_subparsers(dest="workerCommand", required=True)
        for name in ("pair", "revoke", "service-install", "service-remove"):
            command = workerCommands.add_parser(name)
            if name == "revoke":
                command.add_argument("--connection", help="Exact Worker connection ID when several are authorized.")

        native = commands.add_parser("native-inbox", help="Manage durable Windows T3 receiving.")
        nativeCommands = native.add_subparsers(dest="nativeInboxCommand", required=True)
        for name in ("service-install", "service-remove"):
            nativeCommands.add_parser(name)

        return parser

    @classmethod
    def selectIdentity(cls, args, config: LocalConfig, address: AddressClient) -> str:
        if args.create == bool(args.resume_session_id):
            raise ValueError("Choose either --create or --resume-session-id.")

        if args.resume_session_id:
            if args.agent_name or args.session_name:
                raise ValueError("Resume cannot create or rename an Agent or Session.")

            resumeToken = (os.environ.get(args.resume_token_env)
                           if args.resume_token_env
                           else config.requireResumeToken(args.resume_session_id))

            if not resumeToken:
                raise ValueError("Resume capability is missing from the selected environment variable.")

            identity = address.resumeSession(args.resume_session_id, resumeToken)
        else:
            if args.resume_token_env:
                raise ValueError("New Agent creation cannot use a Resume capability.")

            identity = address.claimAgent(args.agent_name, args.session_name)
            resumeToken = identity.get("resumeToken")

        session = identity.get("session")
        runtimeToken = identity.get("runtimeToken")

        if not isinstance(session, dict) or not isinstance(session.get("id"), str) or (
            not isinstance(runtimeToken, str) or not runtimeToken or
            not isinstance(resumeToken, str) or not resumeToken
        ):
            raise RuntimeError("Agent Address did not return valid Runtime and Resume capabilities.")

        config.selectSession(session["id"], runtimeToken, resumeToken)
        return session["canonical"]

    @classmethod
    def run(cls) -> None:
        args = cls.createParser().parse_args(sys.argv[1:] or ["run"])

        if args.command == "peer":
            print(json.dumps(SessionPeer().list(), indent=2))
            return

        config = LocalConfig.load()
        credentials = OAuthCredentials(config)

        if args.command == "native-inbox":
            executable = StudioInstaller._launcherPath().parent / WindowsNativeInboxService.EXECUTABLE
            manager = WindowsNativeInboxService(config, executable)

            if args.nativeInboxCommand == "service-install":
                manager.install()
            else:
                manager.remove()

            return

        if args.command == "worker":
            if os.name != "nt":
                raise RuntimeError("The local Worker Provider currently requires Windows.")

            executable = StudioInstaller._launcherPath().parent / WindowsWorkerService.EXECUTABLE
            manager = WindowsWorkerService(config, executable)

            if args.workerCommand == "service-install":
                manager.install()
            elif args.workerCommand == "service-remove":
                manager.remove()
            elif args.workerCommand == "pair":
                if not executable.is_file():
                    raise RuntimeError("Install the Windows Studio Setup first.")

                subprocess.Popen([str(executable), "pair", "--home", str(config.configDir().resolve())],
                                 stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                service = WorkerBridgeService(config, WorkerBridgeClient(credentials), WorkerProvider())
                with service.authorizationLock():
                    service.revoke(args.connection)
                    if not service.pairedRoutes():
                        manager.stop()

                print("Worker Provider revoked.")

            return

        if args.command == "login":
            credentials.login()
            print("Signed in successfully.")
            return

        if args.command == "logout":
            credentials.logout()
            print("Local credentials removed. Remote OAuth grants remain active.")
            return

        if args.command == "status":
            print(AddressClient(config.addressURL, credentials).status())
            return

        if args.command == "identity":
            address = cls.selectIdentity(args, config, AddressClient(config.addressURL, credentials))
            print("Session identity selected: " + address)
            return

        if args.command in ("remote-bind", "remote-revoke"):
            token = os.environ.get(args.mcp_oauth_token_env)

            if not token:
                raise ValueError("Selected Remote MCP OAuth token is missing from the environment.")

            remote = RemoteBindingClient(args.mcp_origin, token)
            transfer = RemoteSessionTransfer(config,
                                             AddressClient(config.addressURL, credentials), remote)

            if args.command == "remote-bind":
                if not args.authorize_runtime_transfer:
                    raise ValueError("Explicit --authorize-runtime-transfer is required.")

                result = transfer.transfer()
            else:
                result = transfer.revoke()

            print(json.dumps(result, indent=2, ensure_ascii=False))
            return

        if args.command in ("install", "uninstall"):
            StudioInstaller.run(args.command == "uninstall", args.overwrite, args.printOnly,
                                args.target, args.component)
            return

        if args.command == "run":
            StudioMCP(config).run()
            return

        relay = RelayClient(config, credentials)

        if args.command == "send-to-agent":
            result = relay.sendMessage(args.to, args.message, args.subject, args.artifactLinks)
        elif args.command == "thread":
            result = relay.threadHistory(args.thread_id)
        elif args.command == "receipt":
            result = relay.receipt(args.message_id)
        elif args.command == "provision":
            result = relay.provisionAgentMailbox()
        elif args.command == "round-trip":
            result = LocalEchoRoundTrip(relay, config.requireSession()).run(args.to, args.timeout)
        elif args.command == "wake":
            subscription = WakeSubscription(config, relay)

            if args.wakeCommand == "register":
                callbackURL = args.callbackURL or getpass.getpass("Webhook HTTPS URL: ")
                bearerToken = None

                if args.auth_mode == "bearer":
                    bearerToken = (os.environ.get(args.bearer_env) if args.bearer_env else
                                   getpass.getpass("Webhook Bearer token: "))

                result = subscription.register(callbackURL, args.auth_mode, bearerToken)
            elif args.wakeCommand == "verify":
                challenge = (os.environ.get(args.challenge_env) if args.challenge_env else
                             getpass.getpass("Challenge from Agent's Wake webhook: "))
                if not challenge:
                    raise ValueError("Wake verification challenge is required.")
                result = subscription.verify(args.verification_id, challenge)
            elif args.wakeCommand == "status":
                result = subscription.status()
            elif args.wakeCommand == "unregister":
                result = subscription.remove()
            elif args.wakeCommand == "listen":
                logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
                WakeReceiver(config, relay, peerTarget=args.peer_target).serve(args.port)
                return
            else:
                raise ValueError("Unsupported Wake command.")
        else:
            raise ValueError("Unsupported Studio command.")

        print(json.dumps(result, indent=2, ensure_ascii=False))


def main() -> None:
    if len(sys.argv) > 1 and sys.argv[1] == SessionPeer.CHILD_COMMAND:
        SessionPeer.runChild(sys.argv[2:])
        return

    StudioCLI.run()
