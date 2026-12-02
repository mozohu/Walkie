# 安全說明

## 先知道這件事

Walkie 把「在主機上執行 AI agent」交給一個網頁。**能登入的人，就能讓 agent 以那個家目錄的 Linux 帳號
讀寫檔案、執行指令。** 請把 Walkie 當成一個 SSH 入口來看待。

## 預設就有的保護

- **只有 Google 登入、只放行名單裡的帳號**。cookie 用 HMAC 簽章（14 天、HttpOnly、Secure、SameSite=Strict）。
- **服務只聽 127.0.0.1**，由反向代理對外。
- **執行權限預設 `ask`**：agent 每次要改檔、跑指令都要你在網頁上按同意。整台改成全開（`full`）只有管理員能做；
  單一 agent 切全開，一般使用者只能對**用他自己 Linux 帳號執行**的 agent 做（只影響他自己的家目錄），
  跑在服務帳號底下的 agent 只有管理員能切。
- **本機 Bearer token（`WEB_TOKEN`）只收本機直連**：連線必須來自 127.0.0.1／::1，而且沒有代理標頭。
  所以反向代理**一定要帶 `X-Real-IP`**（見 `deploy/nginx.example.conf`）。
- **AI 服務的憑證不經過 Walkie**：訂閱登入存在各人家目錄（`~/.claude/`、`~/.codex/`），Walkie 只是啟動官方 CLI。
- 金鑰中心只存金鑰的 sha256；明文只在發行時顯示一次。擁有者被移出帳號清單，他的金鑰立即失效。
- 不用登入就能用的只有：頁面本身、圖示、manifest、service worker、`/api/version`（版本雜湊）、`/api/config`（Google 用戶端 ID，
  前端本來就要知道）、`POST /share`（分享失敗時的說明頁）、`/healthz`（經代理只回 `{"ok":true}`）。
  `/api/inject` 要金鑰中心發的金鑰。`/api/notify`、`/keys/*`、帶 Bearer 的請求只收本機直連。
- 登入失敗同一個 IP 10 分鐘內 10 次就暫時擋下（429）。

## 你要自己做的

1. **一個訂閱只給一個人用。** 每位使用者綁他自己的 Claude／ChatGPT 訂閱（右上角「訂閱登入」）。
   把服務帳號的訂閱開給整個團隊共用，違反兩家的訂閱條款。
2. **全開權限只給自己用的主機。** `full` 等於「網頁上的人可以不經確認在主機上做任何事」。
3. **多使用者時用各自的 Linux 帳號**（INSTALL.md 第 9 步），服務帳號家目錄設 750；不要讓同事的 agent 跑在服務帳號底下。
4. **`secrets.env` 權限 600**，`data/` 不要放進版本庫或公開位置（裡面有推播金鑰、設定、對話紀錄）。
5. Google OAuth 用戶端的「已授權的 JavaScript 來源」只填你自己的網域。

## 已知限制

- 對話注入 API（`/api/inject`）沒有速率限制（金鑰是 32 字元十六進位，猜不到，但會被消耗資源）。建議在 nginx 加 `limit_req`。
- **「本機直連」包含同一台主機上的所有 Linux 帳號**：多使用者模式下，同事在主機上開 shell 就能連 127.0.0.1——
  看得到 `/healthz` 的完整 agent 清單、呼叫 `/keys/verify` 查驗金鑰（猜不到金鑰，但可以試）。
  `WEB_TOKEN` 只要不外洩，Bearer 仍然用不了。不希望這樣的話，同事不要給 shell（只用網頁）。
- **語音快速判斷器會把語音短句送到第三方**：設了 `JUDGE_API_KEY` 才會啟用，預設端點是 Vercel AI Gateway。
  不想外送就不要設（會退回規則判斷）。
- 前端的 CSP 允許 inline script（`'unsafe-inline'`）。
- 「筆電上的 agent」：主機上的服務帳號若被入侵，入侵者能對筆電上的 claude 送話並按核准。

## 回報漏洞

請**不要**開公開 issue。到 GitHub repo 的 **Security → Report a vulnerability**（私下回報，只有維護者看得到），
附上重現步驟；確認後會回覆處理時程。
