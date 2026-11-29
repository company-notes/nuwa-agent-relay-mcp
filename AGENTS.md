# Nuwa Agent Relay MCP contributor guidance

Read [project handoff](docs/Nuwa_Agent_Relay_Handoff_2026-11-19_Onboarding.md) and the owning technical contract. Follow [shared coding principles](CODE_PRINCIPLES.md), [documentation standard](https://github.com/company-notes/agent-address/blob/main/docs/Documentation.md) and [testing principles](https://github.com/company-notes/agent-address/blob/main/docs/TestingPrinciples.md).

## Service boundaries

- `server/src/OAuthResourceServer.ts`: OAuth verification; `APIClients.ts`: authenticated transport; `ToolSet.ts`: shared registration/error handling.
- `AddressTools.ts` and `RelayTools.ts`: tool adapters; `MCPServer.ts`: composition. Domain authorization belongs to the respective backend.
- `studio/src`: local client, installation, native work receive and Worker Provider. See [Studio](docs/Studio.md).
- Use shared Logger and Python logging with safe metadata. Runtime/Resume tokens, webhook credentials and bodies stay private.
- Ordinary Relay calls use one Account Status/Grant snapshot per HTTP request and one authoritative Runtime check/renewal in Relay. MCP binding resumes or refreshes when required and records the returned lease.
- The [Skill](skills/nuwa-agent-relay/) owns model-facing workflows. Generated publications and imported Session Router Skill derive from their canonical source, and CI verifies generation. Keep ordinary office dispatch minimal and preserve explicit first contact.

## Verification and release

[TESTING.md](TESTING.md) owns commands and scenarios; [Operations](docs/Operations.md) owns production release. Verify PR CI and obtain rollout authorization before merging changes that trigger deployment. Integrate concurrent fixes; cross-service release order is Agent Address → Relay API → Relay MCP. Preserve released identity recovery, ordinary messages, existing Wake and office routes.
