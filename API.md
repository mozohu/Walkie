# Walkie 對外 API

給其他程式用的兩組 API：**對話注入**（把訊息送進某個 agent）與**通知**（推播到使用者的手機）。
網頁本身用的 `/api/*` 是內部介面，可能隨版本改變，不在這裡列。

## 對話注入（`/api/inject`）

不用 Google 登入，用金鑰中心發的金鑰把一段話送進指定的 agent session。送進去之後和在網頁上按送出完全一樣：
agent 正在工作就直接插進目前這一輪，閒著就開新的一輪。可以從別台主機呼叫（經你的 HTTPS 網址）。

**取得金鑰**：管理員在「管理介面 → 金鑰」發行，勾「對話注入」（`agent-inject`）服務、擁有者選一個帳號。
明文只顯示一次。

| 方法 | 路徑 | 內容 |
|---|---|---|
| `GET` | `/api/inject/sessions` | 這把金鑰能注入哪些 session（id、名稱、provider、狀態）與預設 session |
| `POST` | `/api/inject` | body `{ "session"?: "<agent id>", "text": "…", "from"?: "<來源標示>" }`；`session` 不給就用發行時填的代號 |

```bash
curl -X POST https://walkie.example.com/api/inject \
  -H "Authorization: Bearer $WALKIE_KEY" -H 'Content-Type: application/json' \
  -d '{"session":"claude","text":"幫我看一下今天的部署紀錄","from":"cron"}'
# → {"ok":true,"session":"claude","name":"Claude Code","status":"working","injected":true}
```

- **能注入誰**：金鑰擁有者在網頁上看得到的 agent；別人的一律 `404`。擁有者被移出帳號清單，金鑰立即失效。
- **錯誤**：`401`（沒帶／不認得的金鑰、`revoked`、`expired`、`wrong_service`、`owner_disabled`）、
  `404`（看不到這個 session）、`413`（超過 `INJECT_MAX_CHARS`，預設 8000 字）、
  `429`（要另外啟動一個 agent 但同時執行數已滿；已在工作的 session 不受限制）。
- 畫面上這則訊息會標出 `from`。每次呼叫記在用量紀錄（不存內容）與金鑰稽核。

## 通知（`/api/notify`）

**只收本機直連**（同一台主機上的服務；經反向代理來的一律拒絕），用 `secrets.env` 的 `WEB_TOKEN`。

```bash
curl -X POST http://127.0.0.1:3960/api/notify \
  -H "Authorization: Bearer $WEB_TOKEN" -H 'X-Agent-Web: 1' -H 'Content-Type: application/json' \
  -d '{"title":"備份完成","body":"今天的備份 3.2 GB，花了 4 分鐘","to":"you@example.com","tag":"backup","source":"backup-script"}'
# → {"id":"…","devices":2,"sent":2,"failed":0,"removed":0}
```

| 欄位 | 說明 |
|---|---|
| `title`、`body` | 標題與內文。推播只帶前 400 字，全文留在網頁「通知」清單 |
| `to` | 帳號 email 或陣列；不給＝所有管理員 |
| `url` | 點通知要開的網址（選用） |
| `tag` | 同一個 tag 的新通知蓋掉舊的（選用） |
| `source` | 來源標示，顯示在清單上（選用） |

使用者要先在網頁右上角「通知」開啟這台裝置的推播（iPhone 要先加入主畫面、從主畫面打開）。

## 金鑰查驗（`/keys/verify`，本機）

同台的其他服務可以拿 Walkie 的金鑰中心當自己的認證：**只收本機直連**，不用 token。

```bash
curl -X POST http://127.0.0.1:3960/keys/verify -H 'Content-Type: application/json' \
  -d '{"token":"mk_alice_…","service":"kb"}'
# → {"known":true,"ok":true,"keyId":"…","agentId":"alice","owner":"alice@example.com","role":"agent","services":["kb"]}
# 認得但不放行：{"known":true,"ok":false,"reason":"revoked|expired|wrong_service|owner_disabled"}；不認得：{"known":false}
```

服務名稱先在 `secrets.env` 的 `KEY_SERVICES` 登記，發行金鑰時才勾得到。
