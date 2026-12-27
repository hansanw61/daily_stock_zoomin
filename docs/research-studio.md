# Research Studio（個人研究報告工作台）

`research_studio/` 是獨立於主專案的輕量報告產生工具，直接複用既有的 `data_provider/`、`TwInstitutionalFetcher` 與 `.env` 中的 `GEMINI_API_KEY`，不修改任何上游核心檔案。

## 啟動方式

啟動本機單頁表單服務（預設綁定 `127.0.0.1:8765`）：

```bash
python -m research_studio
```

啟動後以瀏覽器開啟 `http://127.0.0.1:8765`，依序選擇標的、拖放多份 PDF 研究報告（選填）、貼上補充公開網址（選填），點擊「產生報告」即可產出單檔 HTML 報告。

也可用 `--host`、`--port` 覆寫 `targets.yaml` 設定：

```bash
python -m research_studio serve --port 8765
```

## CLI 直接產生報告

```bash
python -m research_studio generate --target tw_2317
python -m research_studio generate --target tw_2317 --pdf report1.pdf --pdf report2.pdf --url https://example.com/news
python -m research_studio generate --target tw_market
```

成功後會印出報告檔案路徑（預設位於 `reports/research/`，已由 `.gitignore` 排除）。

## 設定檔（`research_studio/targets.yaml`）

- `settings.model`：留空時自動沿用 `.env` 的 `LITELLM_MODEL`（若為 `gemini/` 開頭會自動去除前綴），否則退回 `GEMINI_MODEL`。
- `settings.kline_days`：K 線圖表與技術摘要的交易日筆數（預設 `120`）。
- `settings.institutional_days`：台股個股三大法人買賣超查詢天數（預設 `10`）。
- `settings.url_timeout_seconds` / `settings.url_max_chars`：公開網頁抓取逾時與文字截斷長度。
- `settings.inline_pdf_max_mb`：PDF 總大小門檻（預設 `15` MB）。
- `settings.output_dir`：報告輸出目錄（相對 repo 根目錄）。
- `targets[]`：下拉選單標的清單，欄位包含 `id`、`label`、`type`（`market` 或 `stock`）、`market`、`symbol`、`fetch_institutional`、`public_urls`。

本模組**不新增任何環境變數**，僅沿用 `.env` 既有的 `GEMINI_API_KEY`（或 `GEMINI_API_KEYS`）與模型設定。

## PDF 處理方式

- 附件總大小 ≤ `inline_pdf_max_mb`（預設 15 MB）：直接以 Gemini `inlineData` 傳送，免額外上傳與清理。
- 超過門檻：自動改走 Gemini Files API（resumable upload），等待檔案狀態變為 `ACTIVE` 後送出分析，並在產生完成或失敗時於 `finally` 區塊自動刪除遠端暫存檔。
- 驗證規則：僅接受副檔名為 `.pdf` 且檔頭為 `%PDF` 的檔案，單檔上限 50 MB、單次最多 10 份；不合格檔案會自動略過並在報告上方顯示提醒。

## 資料來源與限制

- **K 線與均線**：`type: stock` 複用 `DataFetcherManager.get_daily_data()`；`type: market`（例如 `^TWII`、`^GSPC`）直接呼叫 `yfinance`。
- **台股三大法人**：僅對 `.TW`／`.TWO` 個股且 `fetch_institutional: true` 時抓取；大盤指數無三大法人資料。`.TWO`（上櫃）來源只提供最新一日，查詢歷史日期會自動略過（fail-open）。內建節流約 1.8 秒／次，10 日約需 20 秒。
- **圖表與離線閱讀**：報告為單檔 HTML，數據直接內嵌，但 ECharts 函式庫由 `cdn.jsdelivr.net` 載入，開啟報告時需連網才能顯示互動圖表；點擊右上「列印／另存 PDF」或按 `Ctrl+P` 時會自動將圖表轉為高清靜態圖再列印。
- **費用**：每次產生報告會呼叫一次 Gemini API（含 Google Search Grounding 與附件 token），實際費用依所用模型與 PDF 頁數而定。

## 後續規劃（Phase 2）

預計新增本機分析籃端點與極簡 Chrome Extension，支援將需登入或已開啟分頁的網頁內容一鍵送入本次分析。
