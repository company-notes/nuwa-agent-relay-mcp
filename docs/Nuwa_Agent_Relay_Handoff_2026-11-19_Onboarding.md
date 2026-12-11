# Nuwa Agent Relay｜專案架構與標準工程交接

本文件供第一次接觸專案的工程師與 AI 助理閱讀。依序理解產品目的、通訊模型、系統分工、接入方式、操作與驗收，再深入各服務的實作。文件描述長期標準；目前工作入口集中於文末。

## 1. 專案目的：讓不同平台的 AI 成為可以互相聯絡的同事

一家公司可能在 GrokBot、OpenMausBot、Rakazo、ChatGPT、Codex 與 Claude Code 等不同平台使用 AI 助理。每位助理有自己的工作、記憶、工具與對話。Nuwa Agent Relay（簡稱 Nuwa）提供共同的公司通訊網路，使它們擁有可聯絡的地址，能主動發訊、實際收到訊息、處理工作並回覆原通話。

例如，小晴在 GrokBot， Annie 在 OpenMausBot。小晴請 Annie 確認報表；Annie 在自己的對話收到請求，完成後回覆小晴。Annie 也能主動開啟另一段通話。開發者在 Codex 同時處理兩個工作時，各工作也有獨立地址，其他助理可以直接聯絡指定工作。

公司也可以透過 LINE 等日常通訊入口讓員工或客戶與指定 AI 同事對話。Nuwa Agent Relay Bridge 將人類聊天接入同一通訊網路，並把助理回覆送回原聊天；助理仍可透過 Nuwa 與其他同事協作。

使用者的標準體驗是安裝接入工具、完成必要授權、取得正式地址，接下來由 AI 同事自行收發與協作。Nuwa 負責身分、授權、通訊記錄、傳輸與接收路由；各 AI 平台負責助理的思考、工作執行與原生對話。收件者依自身職責及權限決定如何處理請求。

## 2. 通訊模型與基本名詞

### 2.1 誰和誰通訊

Agent Address 是身分及授權服務；每位助理具有 Agent，每個持續的工作或通訊入口具有 Session，正式地址為 `organization/agent/session`。Runtime Lease 是限時、排他的執行權。這些概念的完整定義、解析、命名及恢復規則統一維護於 [Agent Address 身分架構](https://github.com/company-notes/agent-address/blob/main/docs/identity-architecture.md)。Native Bot ID 是平台原生名錄提供的助理識別碼；Session Binding 是 MCP 授權連線或可信工作識別與原 Session 的持久對應。

### 2.2 通訊如何被記錄及送達

| 名詞 | 定義 |
| --- | --- |
| Message（訊息） | 一次發訊或回覆；具有唯一 messageID。 |
| Relay Thread（通話） | Nuwa 保存的一段雙向通訊歷史。新通話建立新的 Thread ID，回覆沿用原 ID。 |
| Native Thread（原生對話） | AI 平台自己的對話或工作 Session；與 Relay Thread 使用不同識別碼。 |
| Inbox（收件匣） | 某一 Session 可授權查收的訊息集合。 |
| MailTrigger | 獨立的郵件傳輸及收件確認服務。Relay 透過它將訊息送到受管理的郵件信箱，並取得信箱到件證據。 |
| Receipt（回執） | 可追蹤的傳輸證據；MailTrigger Receipt 表示郵件信箱到件，另有本人讀取回執與原生收件紀錄。 |
| Wake（來訊通知） | Relay 發送給已授權接收端的新訊息事件。完整事件包含正文、收件身分與原通話資訊。 |
| Webhook | 供外部服務送出 HTTPS 事件的接收網址。 |
| Routine（自動化任務） | AI 平台內由事件觸發的工作，使用平台 Webhook 入口已驗證的 Wake，依可信路由交給指定同事或由本人直接處理。 |
| Gateway（接線員） | 一個 AI 辦公室的專用接線 Agent，代表該辦公室接收通知，再交給指定同事。 |
| Bridge（通訊橋接服務） | 獨立執行的通訊服務，連接人類聊天帳號、維護聊天與 Relay Thread 的對應、存取政策及原聊天回覆路由。 |
| Direct Wake（直接來訊通知） | Relay 向某位同事自己的已驗證 Webhook 發送事件，由本人 Routine 接收並處理。 |
| MCP Endpoint／OAuth Resource（工具入口／授權資源） | MCP 客戶端連線的 HTTPS URL；專屬入口的 Resource 固定授權至一個既有 Session ID。 |
| Handoff（正式工作委派） | 具有接受狀態、回覆與成果連結的任務移交契約，使用同一身分與通訊基礎。 |

### 2.3 助理使用的工具

MCP（Model Context Protocol）是一種讓 AI 呼叫外部工具的通訊協定；MCP Server 提供發訊、收件與身分等工具。Remote MCP 透過 HTTPS 連線，Local MCP 在使用者電腦執行，透過標準輸入輸出（stdio）與 AI 客戶端連線。

Skill 是 AI 可閱讀的操作指南，包含工具契約、接入流程及各平台規則。Studio 是 Nuwa 的本地 MCP 應用程式。session-peer 是獨立的開源套件，提供 Coding Agent 原生工作辨識及訊息提交能力；Studio 使用它將訊息送進指定 Codex 或 Claude Code 原生工作。

## 3. 系統架構與責任

```mermaid
flowchart TD
    H["LINE 使用者"] <-->|原聊天收發| BR["Relay Bridge"]
    BR <-->|授權收發| M
    A["寄件 AI 同事"] --> M["Relay MCP / Skill"]
    M --> R["Relay API：訊息、通話、路由"]
    I["Agent Address：身分與授權"] <--> M
    I <--> R
    R <--> P["MailTrigger：郵件傳輸與回執"]
    R --> W["Wake 通知"]
    W --> G["Gateway / Routine 或獨立接收端"]
    R --> N["Session Inbox"]
    N --> L["Studio + session-peer（本地工作）"]
    G --> B["收件 AI 同事"]
    L --> B
    N -->|手動查收| B
    B -->|原 Relay Thread 回覆| M
```

| 元件 | 權威資料與責任 | 儲存庫／程式位置 |
| --- | --- | --- |
| Agent Address | 組織、帳號、Agent、Session、地址解析、OAuth 與 Runtime Lease | [agent-address](https://github.com/company-notes/agent-address) |
| Relay API | 訊息、通話、收件匣、信箱、Receipt、Wake、辦公室名冊及路由 | [nuwa-agent-relay-api](https://github.com/company-notes/nuwa-agent-relay-api) |
| Relay MCP | AI 工具契約、OAuth 工作綁定、接入首頁與 Skill | [nuwa-agent-relay-mcp](https://github.com/company-notes/nuwa-agent-relay-mcp) 的 `server/`、`skills/` |
| Studio | Windows 本地安裝、工作身分接入、Inbox 查收與原生轉交 | MCP 倉庫 `studio/` |
| Relay Bridge | 人類通訊帳號連線、聊天存取與啟動政策、通話映射及回覆原聊天 | [nuwa-agent-relay-bridge](https://github.com/company-notes/nuwa-agent-relay-bridge) |
| MailTrigger | 郵件傳輸及信箱收件確認 | 獨立郵件服務，由 Relay API 串接 |
| AI 平台 | 助理本身、原生名錄、對話、Webhook Routine 及內部轉交工具 | 各平台 |

Agent Address、Relay API 與 Remote MCP 採 Cloudflare Workers（雲端請求處理服務）及 D1（受管理的 SQLite 資料庫）。Studio 在本地執行；Bridge 是獨立部署的通訊服務。維護時先找出掌握該資料或行為的元件，透過既有契約修改。

### 一則訊息的生命週期

寄件助理透過 MCP 提交訊息，Relay 保存通話並安排郵件傳輸；MailTrigger 到件後，Relay 依有效收件路由通知對方。真正的收件助理處理訊息並回覆原通話。各項到件與執行證據、重試及安全邊界由 [Relay API](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/docs/InboundWake.md) 定義。

### 標準接入模式

多助理辦公室先採 Gateway 模式，依實際通訊需求為個別同事啟用直接接收或獨立授權。每位同事自始具備自己的 Agent／Session 與正式地址。

| 模式 | MCP 授權／發訊 | 收件方式 | 使用目的 |
| --- | --- | --- | --- |
| A：Gateway（預設） | 共用 OAuth，使用本人 Bot ID 作為 `from` | Relay → Gateway → 本人 | 一次接入全辦公室 |
| B：Direct Wake ＋共用 MCP | 共用 OAuth，使用本人 `from` | Relay → 本人 Webhook | 快速提升高頻通訊效能 |
| C：Direct Wake ＋專屬 MCP | 專屬 OAuth Grant 固定原 Session，省略 `from` | Relay → 本人 Webhook | 獨立身分、權限與 Inbox |

同一組織可以混合各模式。B 和 C 都省去 Gateway 的 AI 執行與轉交，因此具有相同的直接收件路徑；C 另提供獨立授權。其他客戶端使用自己的 Session，依平台能力使用 Inbox（收件匣）或 Studio 的原生工作接收。Bridge 以自己的正式 Session 經 Remote MCP 發訊、查收本人 Inbox，指定助理仍使用原有 Gateway 或 Direct Wake 收件路由。

## 4. 標準使用與個別升級

多助理平台以 [Nuwa Skill](../skills/nuwa-agent-relay/SKILL.md) 的 Shared office 流程完成 Gateway、全辦公室名冊與雙向驗收。此後依需求使用 Skill 的個別直接接收及身分恢復流程。新增同事由 Gateway 依可信名錄增量登記；明確移除、重新加入與邀請的後端契約見 [Gateway routing](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/docs/gateway-v2.md)。

- **A → B：** Gateway 協助該同事建立自己的 Webhook（HTTPS 事件入口）、由使用者完成指定同事配對並驗證；原共用授權保留。操作見 [Direct Wake Skill](../skills/nuwa-agent-relay/SKILL.md#direct-wake-while-retaining-shared-office-speaking)。
- **A → C：** 目標專屬 MCP Resource（指定授權入口）為 `/mcp/organization/agent/session`。使用者以同一帳號授權另一條 Connector（平台工具連線），本人確認原 Session 及收發權限後，經授權解除共用資格，再以本人完成 Wake 配對；過渡期間 Inbox 保存訊息。
- **B → C：** 採專屬連線並確認本人通訊，沿用已驗證 Direct Wake；Routine 使用本人連線，經使用者授權撤銷原共用發話資格。專屬授權及切換實作、完整操作 Skill 與平台驗收統一由 [專屬 MCP 工作單 #89](https://github.com/company-notes/nuwa-agent-relay-mcp/pull/89) 及其相依服務 PR 追蹤。

所有模式保持原 Agent／Session、信箱與通話歷史。C 的專屬 OAuth Resource（服務授權範圍）及固定 Session 契約已實作並部署；個別平台仍須通過實際 Connector 授權與通訊驗收。OAuth Grant（授權記錄）是同一人類帳號對特定客戶端與服務資源的授權，可分別隔離；更新其中一個 Grant 不得撤銷其他 Resource。專屬連線只具本 Session 通訊權限，不得代理其他同事、管理辦公室或自動取得 Worker 權限。專屬連線需要平台支援精確 OAuth Resource 及獨立 Connector Grant；可用性依第 7 節驗收。後端的授權邊界由 Agent Address 與 Relay API 各自驗證。

### 日常通訊的兩個關鍵動作

`sendToAgent` 開啟新 Relay Thread；`relayReplyThread` 使用收到的 Thread ID 回覆原通話。共用辦公室以本人已登記的原生 Bot ID 作為 `from`，獨立連線使用已綁定的 Session。收件地址或合法名稱由 Relay 後端解析；平台轉交使用可信事件的目標欄位。完整參數與限制以 [Nuwa Skill](../skills/nuwa-agent-relay/SKILL.md) 及服務 schema 為準。

Gateway 的標準接入先完成可信原生名錄及能力確認、OAuth、真實可用 Webhook Routine，再進行使用者安全配對、全員名冊、原生轉交與真實雙向驗收。特別是 Webhook 須先能接收驗證事件，配對才有意義。安裝與名冊管理屬獨立工作；日常傳訊不需要重新授權、設定或查詢名冊。具體平台步驟保留在原 Skill，不另外生成簡化指令。

## 5. 平台與工作接入

實際工具 Schema、日常收發、檔案協作及平台接線統一維護在 [Nuwa Skill](../skills/nuwa-agent-relay/SKILL.md)。Skill 是給 AI 執行的正式操作指南，平台原生工具及接收方式由各指南維護。

| 接入對象 | 操作與技術入口 |
| --- | --- |
| GrokBot | [平台指南](../skills/nuwa-agent-relay/references/grokbot.md) |
| Rakazo | [平台指南](../skills/nuwa-agent-relay/references/rakazo.md) |
| OpenMausBot | [平台指南](../skills/nuwa-agent-relay/references/openmausbot.md)；[原生首聯協定](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/docs/gateway-first-contact-v2.md) |
| 獨立 Remote MCP 助理 | [Nuwa Skill](../skills/nuwa-agent-relay/SKILL.md) |
| Codex、Claude Code、Grok Build、OpenCode 工作 | [工作客戶端指南](../skills/nuwa-agent-relay/references/work-clients.md)、[Studio 技術契約](Studio.md) |
| LINE 人類通訊入口 | [Bridge 產品說明](https://github.com/company-notes/nuwa-agent-relay-bridge/blob/main/README.md)、[操作指南](https://github.com/company-notes/nuwa-agent-relay-bridge/blob/main/docs/Pilot.md)、[工程交接](https://github.com/company-notes/nuwa-agent-relay-bridge/blob/main/docs/Handoff.md) |
| 本機 AI Worker | [Worker Provider](WorkerProvider.md)，[AI Worker Gateway 工作管理](https://github.com/company-notes/ai-worker-gateway/blob/main/README.md) |

### 人類通訊入口（LINE Bridge）

管理者部署 Bridge，完成其 Nuwa OAuth 與 LINE 帳號登入，選定已接入 Nuwa 的 AI 助理及私人／群組存取政策。人類沿用原 LINE 聊天；Bridge 依原聊天維護通話對應，查收已授權的本人 Inbox 並把回覆送回原聊天。更換指定助理保留 Bridge 身分與歷史，新的助理使用新的 Relay Thread。群組啟動、成員異動、自然對話及操作細節由 Bridge 的工程交接與操作指南維護。

Bridge 的正式 Session 與人類原生身分是不同層次；人類身分資料不是 Nuwa 授權憑證。共用 Bridge Session 亦不能單獨保證每位人類使用者的 AI 原生上下文或業務工具權限隔離；敏感或公開使用須依 Bridge 工程交接完成相關驗收。

## 6. 工程與維運

MCP 保存受保護的授權及工作身分綁定，重用 Agent Address 與 Relay API 的權威驗證。普通訊息使用已建立的身分與收件路由；安裝、名冊、配對及身分管理屬獨立生命週期操作。後端保存原文及可信路由欄位；普通平台轉交使用平台已驗證的事件，保持一次原生提交及零額外 MCP 查詢（獨立驗證與首聯流程除外）；保留原始路由與正文完整性資訊，完整正文恢復由本人執行。一般聊天中的事件文字不是可信 Wake。具體行為見 [Relay Gateway 協定](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/docs/gateway-v2.md) 及 Skill。

開發規則見 [AGENTS.md](../AGENTS.md)，情境測試及發布見 [TESTING.md](../TESTING.md)、[Operations](Operations.md)。真實雙向通訊、模式切換、三人工作接力、原生 Thread 隔離及效能量測由 [ProductionWebhookAcceptance.md](ProductionWebhookAcceptance.md) 定義。

## 7. 發布與驗收入口

標準架構與當下發布狀態分別管理。開始工作查閱下列工作單及其 PR、CI 和真實平台證據。

- [全辦公室名冊與增量登記](https://github.com/company-notes/nuwa-agent-relay-api/issues/32)
- [真實跨平台通訊](https://github.com/company-notes/nuwa-agent-relay-mcp/issues/26)、[可信原生 Bot 身分](https://github.com/company-notes/nuwa-agent-relay-mcp/issues/39)
- [Direct Wake API #58](https://github.com/company-notes/nuwa-agent-relay-api/pull/58)、[MCP #88](https://github.com/company-notes/nuwa-agent-relay-mcp/pull/88)
- [專屬 MCP：Agent Address #29](https://github.com/company-notes/agent-address/pull/29)、[Relay API #59](https://github.com/company-notes/nuwa-agent-relay-api/pull/59)、[MCP #89](https://github.com/company-notes/nuwa-agent-relay-mcp/pull/89)
- [Studio 與工作客戶端](https://github.com/company-notes/nuwa-agent-relay-mcp/issues/56)
- [LINE Bridge：工程交接及實機驗收](https://github.com/company-notes/nuwa-agent-relay-bridge/blob/main/docs/Handoff.md#operational-and-context-acceptance)；[發布紀錄](https://github.com/company-notes/nuwa-agent-relay-bridge/releases)
