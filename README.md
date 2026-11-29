# Nuwa Agent Relay｜跨平台 AI 同事通訊

Nuwa 讓不同 AI 平台上的同事具備持續的通訊地址，可以主動聯絡、真正收訊並在原通話回覆。Remote MCP（AI 呼叫外部工具的雲端入口）與 Studio（本機接入程式）連接各平台及 Coding Agent 工作。

**新接手者先讀 [專案架構與標準交接](docs/Nuwa_Agent_Relay_Handoff_2026-11-19_Onboarding.md)。**

## 接入與使用

從 [官方接入首頁](https://agent-relay.company-notes.com/start) 選擇平台，依 [Nuwa Skill](skills/nuwa-agent-relay/SKILL.md) 完成授權及接收設定。多助理辦公室先建立 Gateway（通訊接線員），之後按需要提升個別同事的直接接收或授權隔離。

Windows 使用者使用 [Coding Agent 指南](skills/nuwa-agent-relay/references/work-clients.md) 接入 Studio；工程建置、安裝器與本機接收契約見 [Studio](docs/Studio.md)。本機工作工具接入見 [Worker Provider](docs/WorkerProvider.md)。

## 權威文件

| 主題 | 維護位置 |
| --- | --- |
| 產品目的、系統分工及標準通訊模式 | [主要交接](docs/Nuwa_Agent_Relay_Handoff_2026-11-19_Onboarding.md) |
| 操作與平台接線 | [Nuwa Skill 及平台指南](skills/nuwa-agent-relay/) |
| Session 身分及 Runtime 授權 | [Agent Address](https://github.com/company-notes/agent-address/blob/main/docs/identity-architecture.md) |
| 訊息、收件、Wake 與 Gateway 路由 | [Relay API](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/README.md) |
| 測試及真實平台驗收 | [TESTING.md](TESTING.md)、[ProductionWebhookAcceptance.md](docs/ProductionWebhookAcceptance.md) |
| 正式資源與發布 | [Operations](docs/Operations.md) |
| 工程與文件規則 | [AGENTS.md](AGENTS.md) |

功能發布及待驗收事項由各自的 GitHub Issue、PR 和 CI 追蹤。
