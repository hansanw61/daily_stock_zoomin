# -*- coding: utf-8 -*-
"""
===================================
股票数据相关模型
===================================

职责：
1. 定义股票实时行情模型
2. 定义历史 K 线数据模型
"""

from typing import Dict, Literal, Optional, List

from pydantic import BaseModel, ConfigDict, Field

from api.v1.schemas.history import HistoryItem
from api.v1.schemas.intelligence import IntelligenceItem
from api.v1.schemas.research_artifact import ResearchArtifact

StockProfileStatus = Literal["fresh", "partial", "unavailable"]


class StockQuote(BaseModel):
    """股票实时行情"""
    
    stock_code: str = Field(..., description="股票代码")
    stock_name: Optional[str] = Field(None, description="股票名称")
    current_price: float = Field(..., description="当前价格")
    change: Optional[float] = Field(None, description="涨跌额")
    change_percent: Optional[float] = Field(None, description="涨跌幅 (%)")
    open: Optional[float] = Field(None, description="开盘价")
    high: Optional[float] = Field(None, description="最高价")
    low: Optional[float] = Field(None, description="最低价")
    prev_close: Optional[float] = Field(None, description="昨收价")
    volume: Optional[float] = Field(None, description="成交量（股）")
    amount: Optional[float] = Field(None, description="成交额（元）")
    update_time: Optional[str] = Field(None, description="更新时间")
    
    model_config = ConfigDict(json_schema_extra={
        "example": {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "current_price": 1800.00,
            "change": 15.00,
            "change_percent": 0.84,
            "open": 1785.00,
            "high": 1810.00,
            "low": 1780.00,
            "prev_close": 1785.00,
            "volume": 10000000,
            "amount": 18000000000,
            "update_time": "2024-01-01T15:00:00"
        }
    })


class KLineData(BaseModel):
    """K 线数据点"""
    
    date: str = Field(..., description="日期")
    open: float = Field(..., description="开盘价")
    high: float = Field(..., description="最高价")
    low: float = Field(..., description="最低价")
    close: float = Field(..., description="收盘价")
    volume: Optional[float] = Field(None, description="成交量")
    amount: Optional[float] = Field(None, description="成交额")
    change_percent: Optional[float] = Field(None, description="涨跌幅 (%)")
    
    model_config = ConfigDict(json_schema_extra={
        "example": {
            "date": "2024-01-01",
            "open": 1785.00,
            "high": 1810.00,
            "low": 1780.00,
            "close": 1800.00,
            "volume": 10000000,
            "amount": 18000000000,
            "change_percent": 0.84
        }
    })


class ExtractItem(BaseModel):
    """单条提取结果（代码、名称、置信度）"""

    code: Optional[str] = Field(None, description="股票代码，None 表示解析失败")
    name: Optional[str] = Field(None, description="股票名称（如有）")
    confidence: str = Field("medium", description="置信度：high/medium/low")


class ExtractFromImageResponse(BaseModel):
    """图片股票代码提取响应"""

    codes: List[str] = Field(..., description="提取的股票代码（已去重，向后兼容）")
    items: List[ExtractItem] = Field(default_factory=list, description="提取结果明细（代码+名称+置信度）")
    raw_text: Optional[str] = Field(None, description="原始 LLM 响应（调试用）")


class StockHistoryResponse(BaseModel):
    """股票历史行情响应"""
    
    stock_code: str = Field(..., description="股票代码")
    stock_name: Optional[str] = Field(None, description="股票名称")
    period: str = Field(..., description="K 线周期")
    data: List[KLineData] = Field(default_factory=list, description="K 线数据列表")
    price_adjustment: Optional[Literal["forward", "backward", "unadjusted", "unknown"]] = Field(
        None,
        description="价格复权口径（forward/backward/unadjusted/unknown）",
    )
    ohlc_synthesized: Optional[bool] = Field(
        None,
        description="开高低价是否由收盘价回填合成",
    )
    
    model_config = ConfigDict(json_schema_extra={
        "example": {
            "stock_code": "600519",
            "stock_name": "贵州茅台",
            "period": "daily",
            "data": []
        }
    })


class StockProfileQuoteBlock(BaseModel):
    status: StockProfileStatus
    data: Optional[StockQuote] = None
    limitations: List[str] = Field(default_factory=list)


class StockProfileHistoryBlock(BaseModel):
    status: StockProfileStatus
    period: Literal["daily"] = "daily"
    data: List[KLineData] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)


class StockProfileResearchData(BaseModel):
    latest_report: Optional[HistoryItem] = None
    recent_reports: List[HistoryItem] = Field(default_factory=list)
    structured_report: Optional[ResearchArtifact] = None


class StockProfileResearchBlock(BaseModel):
    status: StockProfileStatus
    data: StockProfileResearchData = Field(default_factory=StockProfileResearchData)
    limitations: List[str] = Field(default_factory=list)


class StockProfileIntelligenceBlock(BaseModel):
    status: StockProfileStatus
    items: List[IntelligenceItem] = Field(default_factory=list)
    limitations: List[str] = Field(default_factory=list)


class StockProfilePortfolioRelation(BaseModel):
    held: bool = False
    matched_markets: List[str] = Field(default_factory=list)


class StockProfilePortfolioBlock(BaseModel):
    status: StockProfileStatus
    data: StockProfilePortfolioRelation = Field(default_factory=StockProfilePortfolioRelation)
    limitations: List[str] = Field(default_factory=list)


class StockProfileMonitorData(BaseModel):
    total_rule_count: int = 0
    enabled_rule_count: int = 0
    rule_ids: List[int] = Field(default_factory=list)


class StockProfileMonitorBlock(BaseModel):
    status: StockProfileStatus
    data: StockProfileMonitorData = Field(default_factory=StockProfileMonitorData)
    limitations: List[str] = Field(default_factory=list)


class StockProfileEvidenceQuality(BaseModel):
    status: StockProfileStatus
    blocks: Dict[str, StockProfileStatus] = Field(default_factory=dict)
    limitations: List[str] = Field(default_factory=list)


class StockProfileResponse(BaseModel):
    requested_code: str
    canonical_code: str
    market: Literal["cn", "hk", "us", "jp", "kr", "tw", "au"]
    as_of: str
    quote: StockProfileQuoteBlock
    history: StockProfileHistoryBlock
    research: StockProfileResearchBlock
    intelligence: StockProfileIntelligenceBlock
    portfolio: StockProfilePortfolioBlock
    monitors: StockProfileMonitorBlock
    evidence_quality: StockProfileEvidenceQuality


MultiYearTaRating = Literal["strong_buy", "buy", "neutral", "sell", "strong_sell"]
MultiYearTaSignal = Literal["bullish", "neutral", "bearish"]


class MultiYearTaDimension(BaseModel):
    """單一技術共識維度評分與說明"""

    key: str = Field(..., description="維度識別鍵")
    name: str = Field(..., description="維度名稱")
    weight: float = Field(..., description="維度權重（0-1）")
    score: float = Field(..., description="維度得分（0-100）")
    signal: MultiYearTaSignal = Field(..., description="方向判讀")
    reasons: List[str] = Field(default_factory=list, description="關鍵依據清單")


class MultiYearTaRiskPlan(BaseModel):
    """保守風控點位參考"""

    latest_close: float = Field(..., description="最新收盤價")
    atr14: float = Field(..., description="ATR(14) 絕對值")
    atr_pct: float = Field(..., description="ATR(14) 百分比")
    stop_loss: float = Field(..., description="停損參考價（-2 ATR）")
    take_profit_2r: float = Field(..., description="2R 停利目標價（+4 ATR）")
    risk_reward_ratio: float = Field(2.0, description="風險報酬比")
    ma240: Optional[float] = Field(None, description="年線 MA240")
    bias_ma20_pct: Optional[float] = Field(None, description="MA20 乖離率 (%)")
    price_percentile_pct: Optional[float] = Field(None, description="多年期價格百分位 (%)")
    drawdown_from_high_pct: Optional[float] = Field(None, description="距區間高點回撤 (%)")


class MultiYearTaHorizonStats(BaseModel):
    """單一持有期間之回測統計"""

    horizon_days: int = Field(..., description="未來觀察交易日數")
    count: int = Field(..., description="有效樣本數")
    win_rate_pct: Optional[float] = Field(None, description="勝率 (%)")
    avg_return_pct: Optional[float] = Field(None, description="平均報酬率 (%)")
    median_return_pct: Optional[float] = Field(None, description="中位數報酬率 (%)")
    worst_return_pct: Optional[float] = Field(None, description="最差報酬率 (%)")


class MultiYearTaRatingBacktest(BaseModel):
    """單一評級區間之歷史回測彙總"""

    rating: MultiYearTaRating = Field(..., description="評級代碼")
    label: str = Field(..., description="評級顯示名稱")
    total_signals: int = Field(..., description="總訊號數")
    horizons: List[MultiYearTaHorizonStats] = Field(default_factory=list, description="各持有天期統計")


class MultiYearTaBacktestSummary(BaseModel):
    """無前視偏差歷史回測摘要"""

    period_start: str = Field(..., description="回測起始日")
    period_end: str = Field(..., description="回測結束日")
    evaluated_days: int = Field(..., description="回測評估天數")
    buy_and_hold_return_pct: float = Field(..., description="同期買入持有報酬率 (%)")
    by_rating: List[MultiYearTaRatingBacktest] = Field(default_factory=list, description="各評級統計")


class MultiYearTaResponse(BaseModel):
    """多年期技術共識與明日投資建議回應"""

    stock_code: str = Field(..., description="股票代碼")
    as_of_date: str = Field(..., description="資料截止日")
    years: int = Field(..., description="回溯年數")
    bars_count: int = Field(..., description="有效日線筆數")
    data_source: str = Field(..., description="資料來源")
    conservative_mode: bool = Field(..., description="是否啟用保守風控")
    score: float = Field(..., description="綜合技術共識分數（0-100）")
    raw_rating: MultiYearTaRating = Field(..., description="原始評級")
    rating: MultiYearTaRating = Field(..., description="最終評級")
    rating_label: str = Field(..., description="最終評級顯示名稱")
    guardrail_triggered: bool = Field(False, description="是否觸發保守風控降級")
    guardrail_notes: List[str] = Field(default_factory=list, description="保守風控說明")
    summary_reasons: List[str] = Field(default_factory=list, description="核心結論摘要")
    dimensions: List[MultiYearTaDimension] = Field(default_factory=list, description="五大維度明細")
    risk_plan: MultiYearTaRiskPlan = Field(..., description="風控與點位參考")
    backtest: MultiYearTaBacktestSummary = Field(..., description="歷史回測摘要")
    disclaimer: str = Field(..., description="風險揭露與免責聲明")
