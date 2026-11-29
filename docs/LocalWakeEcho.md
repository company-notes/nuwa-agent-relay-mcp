# 本機 Wake Echo 診斷

Echo 是固定回覆測試處理器，用來驗證本機接收佇列、HMAC（訊息驗證碼）及 Relay 回覆的技術路徑。一般 Coding Agent 接收採 [原生工作指南](../skills/nuwa-agent-relay/references/work-clients.md) 的出站 Inbox 事件連線。

離線情境使用真實 loopback HTTP listener（本機接收服務）及受控外部服務替身：

```powershell
python -m pip install -e "./studio[dev]"
python -m pytest -q studio/tests/test_wake_receiver.py
```

額外手動 Echo／peer 診斷需有既有已驗證的 HMAC Wake，且使用獨立測試 Session 與隔離 `NUWA_MCP_HOME`；每一設定目錄僅執行一個接收程序。工具實際參數以已安裝版本 CLI help 為準。正式平台接收請用 [真實驗收](ProductionWebhookAcceptance.md)。實際郵件傳輸驗收見 [Relay API SmokeTest](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/docs/SmokeTest.md)。
