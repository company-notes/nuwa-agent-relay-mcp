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

Use Python scenario tests for identity and work resume, cursor catch-up, persistent deduplication, native dispatch, Worker Provider authorization and uncertain results. CI runs Linux and Windows Studio and actual Windows Setup install, upgrade, stdio MCP and uninstall. Build and installation contract: [Studio](docs/Studio.md).

## Real acceptance

[ProductionWebhookAcceptance.md](docs/ProductionWebhookAcceptance.md) is the cross-platform real Bot scenario authority. Worker Provider acceptance and limitations: [WorkerProvider](docs/WorkerProvider.md). Production Smoke and rollout: [Operations](docs/Operations.md).
