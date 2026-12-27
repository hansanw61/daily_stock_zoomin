# 台股策略分析工作台（`tw_strategy_app`）

`tw_strategy_app/` 是獨立於主系統的輕量 FastAPI 單頁 Web App（比照 `research_studio/` 模式），直接複用本倉庫既有的 `data_provider/`、`src/stock_analyzer.py`、`src/quant_factors.py`、`src/core/config_manager.py` 與 `strategies/*.yaml`，**不修改主系統 `server.py`、`api/`、`apps/dsa-web/` 與 `src/storage.py`**。

## 啟動方式

```bash
.\.venv\Scripts\python.exe -m tw_strategy_app
```

預設監聽 `http://127.0.0.1:8766`（避開主站 `8000` 與 Research Studio `8765`）。

支援啟動參數覆寫：

```bash
.\.venv\Scripts\python.exe -m tw_strategy_app serve --host 127.0.0.1 --port 8766 --provider yfinance
.\.venv\Scripts\python.exe -m tw_strategy_app serve --provider yuanta
```

## 行情資料來源設定（`tw_strategy_app/settings.yaml`）

可直接在 `tw_strategy_app/settings.yaml` 切換台股行情來源：

```yaml
data_source:
  # "yfinance" (Yahoo Finance，預設) 或 "yuanta" (元大 Spark API)
  provider: "yfinance"
  # 僅在 provider="yuanta" 時生效；預設 false 不靜默降級
  fallback_to_yfinance: false
  default_kline_days: 120
  quote_cache_ttl_seconds: 60
  institutional_days: 5
```

- **`provider: "yfinance"`（預設）**：直接呼叫 `YfinanceFetcher`，即使主系統 `.env` 設有 `YT_DISABLE_TW_YFINANCE=true` 也能獨立運作；且若共用 DB 已存有元大或 Yahoo 資料皆可直接複用。
- **`provider: "yuanta"`**：直接呼叫唯讀 `YuantaSparkFetcher`（嚴禁任何下單方法）。預設 `fallback_to_yfinance: false`，遇元大錯誤會清楚回報而不靜默切換 Yahoo；若需要備援可手動設為 `true`。

## 跨系統共用數據快取（`data/stock_analysis.db`）

| 資料類型 | 資料表 | 快取與共享策略 |
| --- | --- | --- |
| 日 K（OHLCV + MA） | 既有 `stock_daily`（WAL 共用） | DB-First + 增量補抓（Delta Fetch）；`yuanta` 模式嚴格僅讀 `YuantaSparkFetcher`、`yfinance` 模式可複用既有 `YuantaSparkFetcher` 或 `YfinanceFetcher` |
| 即時報價與股名 | `tw_shared_quote_cache`（PK: `code, provider`） | 盤中（09:00–13:35）TTL 60 秒；盤後／假日同交易日直接複用 |
| 台股三大法人 | `tw_shared_institutional_cache`（PK: `code, trade_date`） | TWSE/TPEx 官方免費資料；歷史日期永久複用，fail-open 不阻斷分析 |

其他本機工具亦可直接透過 `GET /api/shared-data/{code}` 取得標準化數據，避免重複呼叫外部 API。

## 納入的 12 支核心策略

- **量化因子（5）**：`bollinger_squeeze`、`rsi_mean_reversion`、`turtle_donchian`、`momentum_quality`、`vcp_breakout`
- **趨勢順勢（5）**：`bull_trend`、`ma_golden_cross`、`shrink_pullback`、`volume_breakout`、`dragon_head`
- **形態／反轉（2）**：`one_yang_three_yin`、`bottom_volume`

分析採**混合雙模式**：
1. **即時確定性模式（預設，零 LLM 費用）**：秒出 ECharts 紅漲綠跌多副圖、量化指標與 12 策略逐條規則檢核表。
2. **按需 AI 策略解讀**：點選「AI 策略解讀」後，沿用同一份快取數據與 `.env` LLM 設定，套用選定 `strategies/*.yaml` 原文規則產出繁體中文點評，預設略過新聞搜尋。

## `.env` 自選股自動同步與還原

- 當有效台股（`.TW` / `.TWO`）分析成功且「分析後加入 `.env`」為開啟時，會透過既有 `ConfigManager`（`.env.lock` 檔案鎖＋原子替換）自動去重追加至 `.env` 的 `STOCK_LIST`，完整保留註解與所有敏感憑證。
- 若分析失敗或代碼無效，**絕不寫入 `.env`**。
- 可在介面左側自選股清單點擊「移除」或呼叫 `DELETE /api/watchlist/{code}` 立即還原，亦可直接手動編輯 `.env` 中的 `STOCK_LIST=`。

## API 端點一覽

| 方法與路徑 | 說明 |
| --- | --- |
| `GET /` | 單頁互動看盤介面 |
| `GET /api/health` | 服務、預設資料來源、元大設定狀態、LLM 可用性與 DB 狀態 |
| `GET /api/settings` | 讀取公開設定（不含敏感資訊） |
| `GET /api/strategies` | 取得 12 支策略中繼資料與分類統計 |
| `GET /api/watchlist` | 列出 `.env` 台股清單與本地快取狀態 |
| `DELETE /api/watchlist/{code}` | 從 `.env` `STOCK_LIST` 移除指定台股 |
| `GET /api/shared-data/{code}` | 取得共用快取 K 線、報價與三大法人 JSON |
| `POST /api/analyze` | 執行確定性規則分析並依設定同步 `.env` |
| `POST /api/analyze/ai` | 複用快取執行按需 AI 策略解讀（略過新聞） |
