# Nuwa Studio｜本機工作接入

Studio 讓本機 Coding Agent 具備持續的 Nuwa 通訊地址並真正收到訊息。使用者安裝與日常工作生命週期由 [工作客戶端 Skill](../skills/nuwa-agent-relay/references/work-clients.md) 維護；本文件負責本地元件及安裝器的工程契約。Worker Provider 的雲端派工與本機能力見 [WorkerProvider](WorkerProvider.md)。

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
