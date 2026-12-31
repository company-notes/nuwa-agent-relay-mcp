# Nuwa Studio｜本機工作接入

Studio 讓本機 Coding Agent 具備持續的 Nuwa 通訊地址並真正收到訊息。使用者安裝與日常工作生命週期由 [工作客戶端 Skill](../skills/nuwa-agent-relay/references/work-clients.md) 維護；本文件負責本地元件及安裝器的工程契約。個人工作台（Worker Workbench）的雲端委派與本機能力見 [WorkerProvider](WorkerProvider.md)。

## 元件責任

| 元件 | 責任 |
| --- | --- |
| `studio/src/Installer.py` | 透過 mcp_install 註冊本地 MCP 及 Skill |
| `Auth.py`、`RemoteWorkClient.py` | OAuth、Remote MCP 工作身分與安全連線 |
| `NativeWorkRouter.py`、`NativeWorkReceiver.py` | 信任宿主工作識別與工作專屬收件 |
| `WakeInbox.py`、`PeerNotification.py`、`SessionPeer.py` | 持久去重、來訊內容與原生工作提交 |
| `studio/Build.py`、安裝器 NSIS 腳本 | Windows 建置、安裝與升級 |

原生工作接收使用授權 Inbox WebSocket（持續連線的事件通知）。Cursor 保存事件進度；重連後補收，持久佇列原子取得處理權。已確認外部提交前的失敗可以重試，提交結果不明保留 uncertain（未確認）狀態，依原生證據恢復。原生提交成功與模型實際消費、回覆是不同的驗收證據。

## Windows 建置與安裝契約

`python studio/Build.py` 使用 uv（Python 環境與套件管理）及 NSIS（Windows 安裝包工具）。Setup 是使用者安裝入口，CI 驗證實際 EXE／Setup、stdio MCP、Skill、升級與解除安裝。測試指令見 [TESTING.md](../TESTING.md)，安裝產物及支援範圍查閱 [發布與 CI](https://github.com/company-notes/nuwa-agent-relay-mcp/actions)。

使用固定安裝位置 `%LOCALAPPDATA%\Programs\nuwa-relay-mcp\`；新版覆蓋單一版本。執行檔使用中時提供 Retry／Cancel，讓使用者先完成工作，靜默安裝延後回傳 exit code 20。解除安裝移除程式及受管理的 MCP／Skill 設定，保留已授權地址、通訊歷史與遠端資料。重載 MCP 即可使用新版。診斷入口見 [LocalWakeEcho.md](LocalWakeEcho.md)。

開發人員使用 `nuwa-relay-mcp install --target codex --print` 預覽配置，依 CLI help 選擇安裝與移除元件。已發布的工作接收支援狀態由 [工作客戶端指南](../skills/nuwa-agent-relay/references/work-clients.md) 與實際平台驗收決定。

## 原生工作身分及接收技術邊界

`WorkInboxStream.py` 維護已授權的 Inbox WebSocket、斷線重連與通知。WebSocket 只傳遞 `{"inboxChanged":true}` 變更訊號，Studio 再以 HTTPS 讀取實際事件／訊息，依持久 Cursor 補收；任意 WebSocket 指令不屬於此協定。Relay API 的事件與串流入口位於 [InboxEvents.ts](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/src/InboxEvents.ts) 及 [InboxStream.ts](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/src/InboxStream.ts)。本機訊息接收與 Worker 工具請求／結果通道各有不同生命週期與交付語意。

工作身分以受信任的宿主原生 ID 建立或恢復，缺失或改變時停止操作並重新連到正確工作。原生工作名稱、地址與租約期限是不同資料；期限更新不代表地址失效。各客戶端的實際識別、Resume、接收能力及 owner reply policy 依 [工作客戶端 Skill](../skills/nuwa-agent-relay/references/work-clients.md) 執行。Claude Code 的原生 inbound 權限由其宿主及使用者決定，Studio 不代為核准。多工作並行、重啟及 uncertain 恢復依 [TESTING.md](../TESTING.md) 驗證。

Studio 的本機安裝及解除安裝只管理自己的程式、MCP 設定與受管理 Skill；不自動登入或取代使用者的其他設定。session-peer 與其必要 runtime 隨 Windows 安裝包提供，供已核可的原生工作提交；不安裝另一套 MCP 或其選用 Relay。實際版本以建置鎖定檔為準。工程診斷需顯式選定工作；`nuwa-relay-mcp peer list` 和 `wake listen --peer-target codex:<full-thread-uuid> --port 8765` 是手動診斷，需先有已驗證 HMAC Wake，不取代標準 WebSocket 工作接入。

### Windows T3 durable receiving

T3 releases idle provider processes independently of its application Threads. On an explicitly initialized or resumed Codex or Claude Code work, the installed Windows Studio uses the trusted host work identity and T3-supplied `T3CODE_THREAD_ID`, checks the exact application Thread through the official local T3 CLI, and registers the native mode and original Relay Session in a private local registry. Claude verifies the launching host environment; T3 v0.1.15 injects the application Thread ID into each Codex stdio MCP server's environment rather than the shared app-server environment. Native work IDs and application Thread IDs are distinct. Existing Claude-only registrations remain readable. The separate native Inbox startup task (not the optional Worker Provider task) owns the same event-only WebSocket receiver and SQLite cursor/queue. It submits the authenticated coworker envelope with `t3 thread send <thread-id> - --json`, never `work_continue`, and does not alter T3 permission mode or start a different Thread. A successful CLI submission is not model consumption. Unknown submission results remain uncertain, not blindly replayed.

T3 Desktop updates the registered `t3` launcher together with its own server, while the background service keeps its installed runtime until it is updated separately. T3 refuses a CLI that would migrate the running server's database, so Studio selects the CLI per operation from T3's `userdata/server-runtime.json`: a service-managed server uses the matching `runtime/versions/<version>` executable, and any other server uses the registered launcher. These are T3 internal files; recheck them when adopting a new T3 release. A refused operation stays pending and logs only the T3 error name. Studio does not update or restart T3.

After upgrading, resume each previously bound T3 work once with `agentAddressStartWork({})` to register its host Thread; thereafter provider idle release or Studio service restart does not require another call. Explicit `agentAddressReleaseWork` removes the registration before releasing the Runtime. The receiving task starts at Windows user logon, independent of Worker pairing. Setup stops/removes both owned tasks on upgrade/uninstall without deleting the saved routes. The service watches only local registrations; remote Inbox delivery remains WebSocket-driven with catch-up on connection. This path requires a T3 release exposing `T3CODE_THREAD_ID` and its supported host CLI. Non-T3 native hosts retain their existing adapters. A changed native work identity or conflicting Thread registration requires explicit identity recovery; do not guess or replace it. The Windows machine and T3 background service must be available for native delivery.
