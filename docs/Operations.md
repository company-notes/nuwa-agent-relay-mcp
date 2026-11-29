# Nuwa Relay MCP｜維運與發布

Remote MCP 是 AI 工具入口，保存授權連線及原 Session 的加密綁定。產品與操作見 [交接](Nuwa_Agent_Relay_Handoff_2026-11-19_Onboarding.md)、[Skill](../skills/nuwa-agent-relay/SKILL.md)。

## 身分綁定

OAuth Refresh 維持原 Grant 的 Session Binding；一般入口的新授權建立新身分，擁有人可透過經授權的 Session 恢復流程選回閒置原 Session。MCP 私密 D1 保存 Runtime／Resume 加密憑證，取得或恢復操作權由 [Agent Address](https://github.com/company-notes/agent-address/blob/main/docs/identity-architecture.md) 定義。專屬 Resource 的設計及驗收由主要交接追蹤。

## 對外入口

- 正式站點：`https://mcp.agent-relay.company-notes.com/`；Remote MCP：`/mcp`。
- 公開 Skill：`/skills/nuwa-agent-relay/SKILL.md`；工具契約以服務實際 `tools/list` 為準。
- 私密 `/session-bindings` 供已授權客戶端管理，與模型工具分離。
- 接入首頁在使用者瀏覽器生成可複製操作指示。

## 正式資源

| Cloudflare 資源 | 正式名稱／用途 |
| --- | --- |
| Worker | `nuwa-agent-relay-mcp` |
| 網域 | `mcp.agent-relay.company-notes.com` |
| D1 Binding | `BINDINGS_DB` → `nuwa-agent-relay-mcp`（只有 MCP 的加密 Session 綁定） |
| Worker Secret | `SESSION_BINDING_KEY`（加密綁定用；只放 Cloudflare Secret） |
| Service Binding | `ADDRESS_WORKER → agent-address` |
| Service Binding | `RELAY_WORKER → nuwa-agent-relay-api` |

**不要**把 Relay API D1、Agent Address D1 與 MCP Bindings D1 混用；不要任意清除加密資料或無計畫旋轉 `SESSION_BINDING_KEY`，否則既有授權綁定將無法恢復。

## 正式發布

唯一部署入口是本倉庫 `.github/workflows/verify.yml`，由 `main` push 觸發：

1. 執行 TypeScript、MCP HTTP、真實本機 Wrangler D1、Studio Linux／Windows、資安依賴與程式風格檢查。
2. `scripts/PrepareProduction.mjs` 用既有 GitHub Cloudflare Secrets 找到**正式原名 D1**，產生單次的部署設定。不要提交 D1 ID 或私密金鑰到 Git。
3. `scripts/GuardBindingD1.mjs` 拒絕錯誤、未知、混合的 D1 schema；只允許正確的 MCP 綁定資料庫遷移。
4. 使用原本的 Worker 與網域發布，保留現有 Worker Secret。
5. `scripts/SmokeProduction.mjs` 驗證首頁／Skill、OAuth Discovery、私密端點拒絕未授權。這些是**線上健康／安全檢查**，不是實際 Bot-to-Bot 通話驗收。

各服務保持既有正式資源與獨立資料庫。MailTrigger 與回執契約由 [Relay API](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/docs/MailTriggerSMTPRouteContract.md) 維護。

## 故障判讀

| 症狀 | 先查什麼 |
| --- | --- |
| 登入後地址錯亂 | OAuth Grant 對應的 Agent／Session、Lease 狀態；不要用 Email 推測身份 |
| 小晴說已發送但大熊看不到 | `relayReceipt` 的配送證據，而不只是 `sendToAgent` 返回 |
| 送達但沒響鈴 | `relayWakeSubscription`、`relayWakeEvents`、平台 Webhook 真正是否觸發 |
| 交換機響了但大熊沒有收到 | 收件 Session Route、平台 Bot ID、內部工具收據、原生 Thread 綁定 |
| 回覆跑到別的話題 | 是否用 `relayReplyThread`、是否混淆 Relay 與平台 native Thread |
| 只有 HTTP Smoke 綠色 | 仍需要真人完成 GrokBot／OpenMausBot 自動接收與互相回覆驗收 |

不知道是否已送達時不要重送；不知道原生 Thread 是否已建立時不要再開一條。


工程流程見 [AGENTS.md](../AGENTS.md)、[TESTING.md](../TESTING.md)。

## Binding recovery and publication checks

For an explicitly authorized owner recovery of an idle Session, use the official `agentAddressSelectSession({address})` flow. The server rotates/reuses the appropriate private capabilities and binds the actual original Session; existing mailbox, Wake, roster and route are preserved. A competing valid Runtime must remain protected. For an ordinary OAuth refresh, the grant fingerprint and Session Binding remain stable; do not reinitialize identity or provision a mailbox per message. See [Agent Address identity contract](https://github.com/company-notes/agent-address/blob/main/docs/identity-architecture.md).

Public onboarding generates instructions in the user's browser; it does not submit the supplied public address, carry out OAuth or act on the platform's Routine. For actual authorized Skill publication changes, use the regeneration and scenario rules in [AGENTS.md](../AGENTS.md). The published release and the source commit should match; a successful deployment smoke verifies discovery/protection, not native execution.
