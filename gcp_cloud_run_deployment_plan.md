# `daily_stock_analysis` GCP Cloud Run 測試環境部署執行計畫

## 目標說明

將 `daily_stock_analysis`（本機 repo：`c:\dev\workspace\daily_stock_analysis`）建立一套**幾乎 \$0 月費、100% 集中在 GCP 單一專案、且不破壞日後同步上游 repo** 的雲端測試環境，讓 2–5 位測試者隨時透過瀏覽器操作 Web UI，並在 Google Docs 閱讀與留言討論分析報告。

核心設計原則：
- **開發與測試分離**：維持在本機修改程式碼與執行 `pytest`（快速回饋），只把穩定版本透過 `git push` 自動部署到 GCP。
- **零改寫儲存層**：保留上游原生 SQLite，改以 **Litestream + Google Cloud Storage (GCS)** 進行 WAL 即時增量備份與冷啟動還原，避免改寫 5,200+ 行 [storage.py](file:///c:/dev/workspace/daily_stock_analysis/src/storage.py) 造成日後合併上游衝突。
- **安全與配額防護**：修補 [auth.py](file:///c:/dev/workspace/daily_stock_analysis/src/auth.py) 支援環境變數與 Secret Manager，搭配 GCP 預算告警保護 `GEMINI_API_KEY`。

### 系統架構圖

```mermaid
flowchart TD
    Dev["本機開發與 pytest"] -->|"git push"| GH["GitHub Repository"]
    GH -->|"Trigger"| CB["GCP Cloud Build"]
    CB -->|"Build & Deploy"| CR["Cloud Run (min=0, max=1, --serve-only)"]

    Testers["測試者 (2-5 人)"] -->|"HTTPS + Web 密碼登入"| CR
    Sched["Cloud Scheduler (每日定時)"] -->|"HTTP / Job 觸發大盤復盤"| CR

    CR <-->|"Litestream 啟動還原 / WAL 增量同步"| GCS["Cloud Storage Bucket (SQLite 備份)"]
    CR -->|"讀取機密變數"| SM["GCP Secret Manager"]
    CR -->|"LLM 與新聞搜尋"| API["Gemini API / 搜尋 API"]
    CR -->|"分析報告自動另存"| GDocs["Google Drive / Docs 共用資料夾"]
    Testers -.->|"手機閱讀與留言"| GDocs
```

---

## 需要使用者確認的重點

> [!IMPORTANT]
> **Cloud Run 單實例鐵律（`max-instances=1`）**
> 專案的記憶體內非同步任務佇列（`ThreadPoolExecutor` + SSE）與 Litestream SQLite 備份皆要求單一寫入者。部署時**必須將 `--max-instances` 固定為 `1`**；若日後調大實例數，會導致多台容器同時寫入 GCS 造成 SQLite 備份分叉損毀。

> [!WARNING]
> **Web 登入保護修補為必要前置**
> 目前 [auth.py](file:///c:/dev/workspace/daily_stock_analysis/src/auth.py#L64-L78) 只從 `.env` 檔案讀取 `ADMIN_AUTH_ENABLED`，且把密碼雜湊與 Session 金鑰存在容器本機磁碟。若未完成元件 2 的修補就部署到 Cloud Run，登入保護將會失效或於容器重啟後被重置，進而暴露你的 `GEMINI_API_KEY`。

> [!NOTE]
> **成本預估（2–5 人測試規模）**
> - **Cloud Run**：`min-instances=0`，2–5 人不定期查詢幾乎落在每月免費額度內（\$0）。
> - **Cloud Storage (GCS)**：單一 SQLite 檔案（數十 MB）＋ Litestream 增量檔，落在免費額度或每月不到台幣數元。
> - **Secret Manager / Cloud Build / Cloud Scheduler**：皆落在 GCP 免費層內。
> - **主要變動成本**：僅來自 `GEMINI_API_KEY`（與選用的搜尋 API）呼叫量；建議於 GCP Console 設定每月預算告警（Budget Alert）。

---

## 已確認決策

- **雲端新聞搜尋來源**：採用 **Google Search Grounding**（免自架 SearXNG 容器，沿用 Gemini API）。
- **Cloud Run 部署區域**：**`asia-east1`**（台灣機房，連台股 TWSE/TPEx 與台灣測試者延遲最低）。
- **每日定時復盤**：啟用 **Cloud Scheduler**，於台灣時間（`Asia/Taipei`）週一至週五 **`08:30`** 與 **`16:30`** 觸發。

---

## 變更與實作計畫

為了最大化降低日後合併上游 repo 的衝突，所有 Cloud Run 專屬設定皆以**獨立新增檔案**為主，對上游既有程式碼的修改壓到最低。

---

### 元件 1：本機與 GCP 基礎設施前置（CLI 操作，不改程式碼）

1. **安裝並登入 Google Cloud CLI（Windows）**
   ```powershell
   winget install Google.CloudSDK
   # 重開終端機後執行：
   gcloud auth login
   gcloud auth application-default login
   gcloud config set project <YOUR_PROJECT_ID>
   ```
2. **啟用必要 GCP API**
   - `run.googleapis.com`（Cloud Run）
   - `cloudbuild.googleapis.com`、`artifactregistry.googleapis.com`（建置與映像檔倉庫）
   - `secretmanager.googleapis.com`（密鑰管理）
   - `storage.googleapis.com`（GCS Litestream 備份）
   - `cloudscheduler.googleapis.com`（每日定時復盤，選用）
   - `docs.googleapis.com`、`drive.googleapis.com`（報告另存 Google Docs）
3. **建立專屬 Service Account 與資源**
   - 建立最小權限 Service Account：`dsa-cloudrun-sa@<YOUR_PROJECT_ID>.iam.gserviceaccount.com`，授予：
     - `roles/storage.objectAdmin`（僅限 SQLite 備份用 GCS Bucket）
     - `roles/secretmanager.secretAccessor`
   - 建立 GCS Bucket（與 Cloud Run 同區域 `asia-east1`，建議開啟 Object Versioning 作為額外防呆）：`gs://<YOUR_PROJECT_ID>-dsa-sqlite`
   - 在 Google Drive 建立一個測試報告共用資料夾，將其**編輯權限共用給** `dsa-cloudrun-sa@<YOUR_PROJECT_ID>.iam.gserviceaccount.com`（並將檢視／留言權限共用給 2–5 位測試者），記錄該資料夾 ID（`GDOCS_FOLDER_ID`）。
   - 在 Secret Manager 建立密鑰：`GEMINI_API_KEY`、`ADMIN_PASSWORD_HASH`、`ADMIN_SESSION_SECRET`（以及選用的搜尋 API key）。
   - 在 GCP Billing 設定每月預算告警（例如 USD \$5 / \$10）。

---

### 元件 2：Web 登入認證支援環境變數（無狀態化）

#### [MODIFY] [auth.py](file:///c:/dev/workspace/daily_stock_analysis/src/auth.py)
在保留原本 `.env` 與本機檔案行為（100% 向後相容）的前提下，增加環境變數優先讀取機制：
- `_is_auth_enabled_from_env()`（L69–L78）：優先檢查 `os.getenv("ADMIN_AUTH_ENABLED")`，未設定時才回退讀取 `.env`。
- `_load_session_secret()`（L101–L134）：優先檢查 `os.getenv("ADMIN_SESSION_SECRET")`（Hex 或 Base64 編碼的 32-byte 金鑰），未設定時才讀寫 `.session_secret` 檔案。
- `_load_credential_from_file()`（L166–L186）：優先檢查 `os.getenv("ADMIN_PASSWORD_HASH")`（沿用現有 `salt_b64:hash_b64` 格式，透過 `_parse_password_hash()` 解析），未設定時才讀取 `.admin_password_hash` 檔案。
- 並在環境變數模式啟用時，於 `is_password_changeable()`（L225–L227）回傳 `False`，避免測試者透過網頁修改無法持久化的密碼。

---

### 元件 3：Cloud Run + Litestream 容器包裝與自動部署

#### [NEW] `docker/litestream.yml`
定義 SQLite 檔案 `/app/data/stock_analysis.db` 與 GCS Bucket 的即時同步設定：
```yaml
dbs:
  - path: /app/data/stock_analysis.db
    replicas:
      - type: gcs
        bucket: ${GCS_LITESTREAM_BUCKET}
        path: stock_analysis.db
        sync-interval: 5s
```

#### [NEW] `docker/cloudrun-entrypoint.sh`
負責容器啟動時的 SQLite 還原與優雅關閉：
```sh
#!/bin/sh
set -eu

DB_PATH="${DATABASE_PATH:-/app/data/stock_analysis.db}"
export WEBUI_HOST="0.0.0.0"
export WEBUI_PORT="${PORT:-8000}"
export API_PORT="${PORT:-8000}"

mkdir -p "$(dirname "$DB_PATH")" /app/logs /app/reports

if [ -n "${GCS_LITESTREAM_BUCKET:-}" ]; then
  litestream restore -if-replica-exists -config /etc/litestream.yml "$DB_PATH"
  exec litestream replicate -config /etc/litestream.yml -exec "python main.py --serve-only"
else
  exec python main.py --serve-only
fi
```

#### [NEW] `docker/Dockerfile.cloudrun`
獨立於上游 [Dockerfile](file:///c:/dev/workspace/daily_stock_analysis/docker/Dockerfile)，避免日後合併衝突：
- 複製上游多階段建置（前端 `apps/dsa-web` 打包 + Python 3.11 runtime）。
- 安裝 `litestream` 官方靜態執行檔至 `/usr/local/bin/litestream`。
- 安裝 `google-api-python-client` 與 `google-auth`（供 Google Docs 匯出使用）。
- 複製 `docker/litestream.yml` 與 `docker/cloudrun-entrypoint.sh` 並設為 `ENTRYPOINT`。

#### [NEW] `cloudbuild.yaml`
串接 GitHub Push Trigger，自動建置映像並部署到 Cloud Run：
- 建置 `docker/Dockerfile.cloudrun` 並推送到 Artifact Registry。
- 執行 `gcloud run deploy daily-stock-analysis`：
  - `--region=asia-east1`
  - `--min-instances=0`、`--max-instances=1`
  - `--memory=1Gi`、`--cpu=1`、`--timeout=300`
  - `--no-cpu-throttling`（確保背景 `ThreadPoolExecutor` 分析任務不會在請求間隙被限速）
  - `--service-account=dsa-cloudrun-sa@<YOUR_PROJECT_ID>.iam.gserviceaccount.com`
  - `--set-env-vars=ADMIN_AUTH_ENABLED=true,GCS_LITESTREAM_BUCKET=<BUCKET>,GDOCS_EXPORT_ENABLED=true,GDOCS_FOLDER_ID=<FOLDER_ID>,MARKET_REVIEW_REGION=tw,hk`
  - `--set-secrets=GEMINI_API_KEY=GEMINI_API_KEY:latest,ADMIN_PASSWORD_HASH=ADMIN_PASSWORD_HASH:latest,ADMIN_SESSION_SECRET=ADMIN_SESSION_SECRET:latest`

---

### 元件 4：報告自動另存 Google Docs（選用、Fail-Open）

#### [NEW] `src/exporters/gdocs_exporter.py`
獨立匯出模組，本機預設關閉（`GDOCS_EXPORT_ENABLED=false`），Cloud Run 開啟：
- 透過 `google.auth.default(scopes=["https://www.googleapis.com/auth/drive.file"])` 自動使用 Cloud Run 的 Service Account（不需存放 JSON 金鑰檔）。
- 提供 `export_markdown_to_gdoc(title: str, markdown_content: str, folder_id: str) -> Optional[str]`：
  - 使用 Drive API v3 `files().create()` 將 Markdown / HTML 以 `mimeType="application/vnd.google-apps.document"` 直接匯入為原生 Google Doc（自動保留標題、表格與清單排版），並放入指定共用資料夾 `parents=[folder_id]`。
  - 完整 `try/except` 保護（fail-open），任何 API 失敗僅寫入 `logger.warning`，絕不中斷主分析流程。

#### [MODIFY] [notification.py](file:///c:/dev/workspace/daily_stock_analysis/src/notification.py)
- 在 `save_report_to_file()` 末尾加上約 5 行薄掛接：當 `GDOCS_EXPORT_ENABLED=true` 且已設定 `GDOCS_FOLDER_ID` 時，呼叫 `export_markdown_to_gdoc()` 將個股報告與大盤復盤同步另存一份到 Google Docs。

---

### 元件 5：每日定時大盤復盤（Cloud Scheduler）與新聞搜尋配置

- **新聞搜尋（Google Search Grounding）**：Cloud Run 環境不部署 SearXNG，直接啟用專案的 Google Search Grounding 設定（共用 Secret Manager 中的 `GEMINI_API_KEY`，不需額外申請第三方搜尋 API key）。
- **Cloud Scheduler 排程**：建立兩組排程（時區 `Asia/Taipei`）：
  - **早盤前／開盤前復盤**：`30 8 * * 1-5`（週一至週五 `08:30`）
  - **台港股盤後復盤**：`30 16 * * 1-5`（週一至週五 `16:30`）
  - 透過 OIDC 身分驗證（使用 `dsa-cloudrun-sa`）觸發 Cloud Run 端點或獨立的 Cloud Run Job 執行 `python main.py --market-review`（若單次多市場復盤耗時較長，優先採用 Cloud Run Job 避免 HTTP 逾時）。

---

## 驗證計畫

### 自動化測試
在本機執行單元測試，確認修改不破壞既有功能與上游測試套件：
1. **Auth 測試**：新增針對 `ADMIN_AUTH_ENABLED`、`ADMIN_PASSWORD_HASH`、`ADMIN_SESSION_SECRET` 環境變數模式的單元測試，執行：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_auth*.py -q
   ```
2. **Google Docs 匯出測試**：新增 mock Drive API 的單元測試（驗證開關關閉時不執行、開啟時正確組裝 payload、API 例外時 fail-open），執行：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_gdocs_exporter.py -q
   ```
3. **既有回歸測試**：
   ```powershell
   .venv\Scripts\python.exe -m pytest tests/test_market_review.py tests/test_history_loader.py -m "not network" -q
   ```

### 手動驗證
1. **本機 Docker 驗證**：用 `docker build -f docker/Dockerfile.cloudrun` 建置並啟動容器，驗證 `http://localhost:8000` 可正常要求輸入環境變數設定的密碼、登入後能完成 `2330.TW` 與 `00700.HK` 個股分析。
2. **Cloud Run 持久化驗證（關鍵！）**：
   - 在 Cloud Run Web UI 執行一次個股分析並確認寫入歷史紀錄。
   - 強制部署新 revision 或等待縮容到 0 後重新訪問，確認**歷史紀錄仍存在**（證明 Litestream → GCS 同步與還原正常）且**仍要求原密碼登入**（證明 `auth.py` 無狀態化正常）。
3. **Google Docs 輸出驗證**：確認共用 Google Drive 資料夾內出現剛才產出的 Google Doc，且測試者帳號可正常開啟閱讀與留言。
4. **自動部署驗證**：從本機 `git push` 一個無害改動（例如文件註解），確認 Cloud Build 自動觸發並成功滾動更新 Cloud Run。
