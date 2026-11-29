# Studio Worker Provider

The Worker Provider allows an authorized remote assistant to use tools on the user's local AI Worker Gateway. This document owns Studio's tool transport, authorization boundary and operational acceptance.

## Boundary

The remote assistant discovers approved tools through the ordinary Nuwa MCP endpoint. Studio alone reads the Windows user's protected Worker credential and invokes the fixed local `http://127.0.0.1:3791/mcp`. The shared `worker-provider.json` allowlist limits both cloud and local execution. The Gateway remains authoritative for project/model selection, workspaces, Job state, Git policy and delivery. The original Session Router Skill remains the routing policy.

The transport is a dedicated authenticated HTTPS long-poll request/result channel, backed by a Cloudflare Durable Object per remote OAuth grant. A Studio request waits up to 20 seconds for work; no idle periodic cloud-to-local HTTP request or public local port is needed. Concurrent remote calls share a bounded FIFO per OAuth grant: one request is offered to Studio at a time, with up to eight waiting requests. Each waiting request has a 30-second queue deadline; an active request has up to five seconds for the next poll and 45 seconds for its result after dispatch. Queue capacity and queue timeout report that the request was not dispatched. A lost execution result reports an unknown outcome and releases undispatched callers without replaying anything. Revocation clears the active and waiting requests, distinguishing a dispatched call from one that never ran. Tool results remain correlated by bridge requestID, and the original Gateway requestId is preserved for its idempotency contract. Studio retains its serial poll/result protocol; this does not serialize independent T3 Jobs.

## 使用者接入

本機安裝及 Worker 派工由 [AI Worker Gateway 安裝指南](https://github.com/company-notes/ai-worker-gateway/blob/main/docs/windows-install.md)、[Session Router Skill](https://github.com/company-notes/ai-worker-gateway/blob/main/.agents/skills/session-router/SKILL.md) 與 [Nuwa Rakazo 指南](../skills/nuwa-agent-relay/references/rakazo.md#optional-worker-delegation-with-automatic-completion-notifications) 維護。實際部署版本及端到端驗收查閱相應發布及 Issue。

## Authorization boundary

The scope is an authenticated OAuth grant and the assistant identity, not a dedicated grant per Bot. Bot ID or Agent Address is caller-supplied routing metadata, not cryptographic proof of identity. Only trusted assistants may share a grant. A client able to supply another registered identity may use that route; the system cannot establish the true Bot behind a shared authorization. Separate grants are isolated. Per-Job read isolation is not provided.

Webhook credentials are entered only on the loopback Studio page and sent to the authenticated local Gateway registry endpoint. Remote MCP cannot register or overwrite receivers or supply raw route capabilities. Gateway derives a scoped private route and encrypts receiver settings. The [Gateway architecture contract](https://github.com/company-notes/ai-worker-gateway/blob/main/docs/architecture.md) owns Job authorization scope and per-turn notification routing. Within a verified shared connection, registered assistants can continue the same idle Job using their own identity; the notification recipient follows the confirmed new turn, not the original creator. Older unbound Jobs are not reassigned automatically. Agent Address manual mode does not invent a notification channel.

## Platform and acceptance

The Windows service uses a separate GUI-subsystem executable and a current-user Task Scheduler logon task, with no administrator privilege or exposed local port. The local authorization page is loopback-only, uses an unpredictable path and accepts same-origin form submissions. Opening or closing a form does not reserve the Worker. Only submission and explicit local revocation share the authorization operation lock. A stale form must be reviewed again if its pairing changed. Pairing codes are not URLs, command-line arguments or logs. The official public landing page contains no code or credentials; the installed current-user protocol handler launches the fixed pairing command without forwarding the URL. The assistant must leave opening the link, code entry and confirmation to the owner.

The current AI Worker Gateway credential contract is Windows DPAPI. macOS and Linux retain their existing Studio messaging support; Worker service installation for those systems requires a supported local Gateway credential contract and verified launchd/systemd user-service integration. Platform support follows the validated local credential and service integration.

The final release gate is the real Rakazo-to-T3 flow, including authorization, same-Job cross-assistant continuation and correct per-turn notification recipients, delivery, combined notification authorization/test/receipt, independent Studio startup, recovery and revocation. The shared connection does not grant per-Job read access isolation.

## Integration ownership and service readiness

Cloud assistants connect to the public Remote MCP; an assistant on the same machine may use the authorized local 3791 MCP directly. Studio uses the fixed local Gateway and protected current-user credential; the local Gateway owns Fleet/T3 state and policy. The separate 3791 inbound and 3790 upstream credentials are not interchangeable. See the [Worker Gateway installation contract](https://github.com/company-notes/ai-worker-gateway/blob/main/docs/windows-install.md).

Provider is the Studio component exposing a local MCP capability. The common local MCP client owns initialize, tools/list, tools/call and protocol errors; the Provider owns its fixed target, authorization and capability configuration. The approved tools and schemas are limited by the shared allowlist and the actual Gateway capability. Keep local execution target and permission constraints on the local side; the cloud bridge is not a general shell, arbitrary URL proxy or unrestricted file service. Tool discovery, version refresh/collision handling and capability revocation must remain consistent with the actual authorized endpoint. Do not infer an unavailable tool from its name or cached schema.

| State | Expected result |
| --- | --- |
| Studio paired/online and authorized local Gateway ready | Nuwa messaging plus approved local work tools |
| Studio online but Gateway absent, unauthorized or stopped | Nuwa messaging remains available; work capability reports the actual blocker |
| Studio offline/revoked | Nuwa messaging remains available; new remote work calls fail with the corresponding state |
| Gateway alive but Fleet/T3 unavailable | Distinguish local endpoint reachability from downstream readiness; report real work failure |

TCP reachability or a local health result with `upstreamChecked=false` does not prove dispatch readiness. Verify authenticated MCP initialization/discovery and actual downstream work. The background Worker service has its own lifecycle independent of individual Codex/Claude Threads; Windows logon-triggered service is not an unattended pre-login system service. Pairing, worker authorization, completion notification and ordinary Nuwa Wake retain distinct responsibilities. Runtime, OAuth and notification routes do not substitute for Job access controls.

For a long-running Job, `work_start` response is submission; query actual Job state and results, and verify the notification binding before promising completion notification. A lost remote response is not permission to create a second Job. Reuse the original idempotency key for the same intended operation under the owning tool contract; inspect existing Job evidence when outcome is uncertain.
