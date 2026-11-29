# 本機 Wake Echo 診斷

Echo 是固定回覆測試處理器，用來驗證本機接收佇列、HMAC（訊息驗證碼）及 Relay 回覆的技術路徑。一般 Coding Agent 接收採 [原生工作指南](../skills/nuwa-agent-relay/references/work-clients.md) 的出站 Inbox 事件連線。

離線情境使用真實 loopback HTTP listener（本機接收服務）及受控外部服務替身：

```powershell
python -m pip install -e "./studio[dev]"
python -m pytest -q studio/tests/test_wake_receiver.py
```

額外手動 Echo／peer 診斷需有既有已驗證的 HMAC Wake，且使用獨立測試 Session 與隔離 `NUWA_MCP_HOME`；每一設定目錄僅執行一個接收程序。工具實際參數以已安裝版本 CLI help 為準。正式平台接收請用 [真實驗收](ProductionWebhookAcceptance.md)。實際郵件傳輸驗收見 [Relay API SmokeTest](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/docs/SmokeTest.md)。

## 隔離環境的真實 Echo 診斷

此情境使用兩個不同的測試 Agent／Session、各自的 `NUWA_MCP_HOME` 與同一個隔離 Relay/MailTrigger 環境，使用者明確授權寄送真實測試郵件。接收端須先具備已完成 challenge 驗證的 HMAC subscription；舊版僅呼叫 register 就啟用的流程已不適用。參見 [Relay Wake 認證契約](https://github.com/company-notes/nuwa-agent-relay-api/blob/main/docs/InboundWake.md)。

- 本機 Relay 使用 HTTPS origin；若使用臨時 Tunnel，Relay 與 Echo 各有獨立 HTTPS URL，Echo callback 指向本機 8765 的 `/wake`，其 host 必須在隔離 Relay 的允許範圍。MailTrigger 收件 Route 必須指向該隔離 Relay 的固定 receipt path，使用對應密鑰。測試域名的 SPF/DKIM 或 RelaySMTP 配置缺失是郵件環境問題，先檢查 provider 到件。
- 使用者先以已安裝 CLI 的 login/identity/provision 選定合法測試 Session；現行 CLI 建立身分使用 `identity --create`，不是舊 Work UUID。HMAC 配對完成後以 `wake status` 核對原 Session、啟用及本機私密簽章設定。未驗證前先依真實 challenge 流程完成配對，不得推測 challenge。
- B 啟動 `nuwa-relay-mcp wake listen --echo --port 8765`；A 使用 `nuwa-relay-mcp round-trip --to <B的完整地址> --timeout 45` 送一次並查回原 Message／Thread。此命令的超時是診斷等待，不是再次寄送；核對真實收件 Receipt、簽章 Wake、Echo 佇列完成與原 Thread 回覆。
- 未到件查 MailTrigger 的收件 Route；有到件無 Echo 查實際 subscription、listener、目標 Session 與事件重試。HMAC key 及 callback secret 只留私密設定；同一 profile 只啟動一個 listener。結果不明時先核對原 ID 和回覆，避免重複發訊。結束後明確移除本次測試 subscription（`wake unregister`），保留訊息證據。

這是工程診斷，正式 Native Work 接收使用 [Studio](Studio.md)，真實 Bot 驗收另依 [ProductionWebhookAcceptance.md](ProductionWebhookAcceptance.md)。
