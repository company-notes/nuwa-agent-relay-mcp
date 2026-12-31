# Testing Nuwa Agent Relay MCP

Follow the [shared testing principles](https://github.com/company-notes/agent-address/blob/main/docs/TestingPrinciples.md). This document owns the MCP/Studio scenarios and commands.

## Remote MCP

```sh
npm ci
npm run check
npm test
npm run build
```

Use actual MCP HTTP/SDK transport, isolated D1, and controlled backend boundary services. Verify OAuth discovery, exact identity binding and recovery, ordinary send/reply, inbox and Wake pairing, coworker routing and permission isolation, generated Skill/source equality, and real tool schemas.

Verify backend reply failures preserve their structured code, status and safe message; confirm published tool guidance distinguishes enrolled office speaking from independent native-work authorization.

## Studio

Use Python scenario tests for identity and work resume, cursor catch-up, persistent deduplication, native dispatch, Worker Provider authorization and uncertain results. CI runs Linux and Windows Studio and actual Windows Setup install, upgrade, stdio MCP and uninstall. Build and installation contract: [Studio](docs/Studio.md). The Windows installer job provisions the verified Codex 0.174.0 native CLI and compares its legacy and modern MCP inventories with direct SDK discovery, first using the built EXE and then the installed EXE. Run `python -m pytest -q -s studio/tests/test_codex_stdio.py` on Windows with `NUWA_TEST_RELAY_EXE` and `NUWA_TEST_CODEX_CLI` pointing to the two executables. No model request or production credentials are used; the test creates isolated client settings. The installed entrypoint must expose the full catalog, preserve raw protocol bytes and stderr separation, and still pass active-client upgrade deferral. Reboot and actual T3/Codex host acceptance remain separate.

## Native work attachments

The pinned Gateway/Studio scenario `test_remote_screenshot_reaches_the_existing_job_without_ffl` sends a valid PNG larger than the normal MCP envelope through actual Remote MCP HTTPS, browser owner authorization, Studio polling, Gateway and a controlled native Fleet HTTP boundary. Verify full original bytes, MIME, one-use upload, original Job and replay, unauthorized assistant, invalid body, revocation and hidden transport tool. No external model is called by this fixture. Run the existing Studio suite with the workflow's pinned NUWA_TEST_GATEWAY_ROOT. Actual Rakazo/GrokBot access to its attachment bytes and model image interpretation are separate live acceptance.

## Real acceptance

[ProductionWebhookAcceptance.md](docs/ProductionWebhookAcceptance.md) is the cross-platform real Bot scenario authority. Worker Provider acceptance and limitations: [WorkerProvider](docs/WorkerProvider.md). Production Smoke and rollout: [Operations](docs/Operations.md).

## Detailed regression boundaries

- Recover an existing Gateway on a new authorized grant using `agentAddressSelectSession`; prove same Session, original Wake and roster, actual ordinary send and original Thread reply. A valid competing Runtime still blocks takeover.
- Native work: two simultaneous work Sessions keep distinct addresses/queues; reconnect from persisted cursor without losing or duplicating delivery. Missing/changed host identity fails closed. Claude inbound permission remains controlled by the native host; held input is not model consumption. Owner-approved routine reply policy is scoped to the grant/Agent and original message; a denial must not be bypassed.
- Exercise duplicate Wake, simultaneous queue claim, crash after external submission, transient pre-submit failure, uncertain native result and explicit recovery. Confirm the old route and address survive ordinary upgrade, and that a Windows installer with a running executable offers Retry/Cancel or returns the documented defer code in silent mode without partially registering an upgrade.
- Worker Provider: independent service lifetime, missing/downstream-unavailable Worker, bounded queue, undispatched vs unknown execution, revocation, per-assistant notification registration, genuine notification and separate real T3 acceptance. Do not infer per-Job read isolation from shared OAuth. Exercise distinct remote OAuth grants on one Studio through the real browser form, legacy single-route upgrade, live addition and independent service lifetime, exact existing connection selection, default denial and explicit owner-approved cross-connection continuation, original Job and per-turn notifications, independent revocation.
- For an approved change to a behavior-bearing Skill, verify actual platform setup, authentication, ordinary single native forward, long-message full-body recovery, first contact, original-thread reply, and direct/Worker notification behavior affected by the change. Published Skill equality alone is not a behavioral acceptance test.

- Windows T3 durable receiving (Codex and Claude Code, desktop and MCP-launched application Threads): initialize the original native work through MCP; close the provider MCP without explicit suspension; submit a coworker message and assert it is delivered through the exact registered application Thread without a foreground call or Inbox polling. Verify the installed native Inbox task starts independently of Worker pairing and is removed by Setup uninstall. Real T3/Codex and T3/Claude execution still requires the authorized Windows acceptance environment.
- T3 CLI and service version gap: update the Desktop-owned launcher while the service keeps the previous runtime; assert the original work resumes and receives through the matching CLI, still receives after the service catches up or Desktop owns the server, and an actual T3 refusal stays pending with only its error name logged. The T3 executable is a controlled boundary here; delivery through real mismatched T3 releases is a separate Windows acceptance.
