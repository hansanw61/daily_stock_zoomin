# -*- coding: utf-8 -*-
"""
CLI tool for multi-year stock technical analysis consensus and backtest.

Usage:
    python scripts/tw_ta_advisor.py --stock 2317.TW --years 5
    python scripts/tw_ta_advisor.py --stock 2317.TW --years 10 --mode standard --json
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any, Dict

# Allow running directly as `python scripts/tw_ta_advisor.py`
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from src.services.multi_year_ta_service import analyze_multi_year_ta  # noqa: E402


def _fmt_opt(value: Any, suffix: str = "", signed: bool = False) -> str:
    if value is None:
        return "-"
    num = float(value)
    if signed:
        return f"{num:+.2f}{suffix}"
    return f"{num:.2f}{suffix}"


def _format_text_report(result: Dict[str, Any]) -> str:
    lines = []
    mode_label = "保守風控" if result["conservative_mode"] else "標準模式"
    lines.append("=" * 72)
    lines.append(
        f"多年期技術共識分析 | 標的: {result['stock_code']} | 區間: {result['years']}Y "
        f"({result['bars_count']} 根日線, 來源: {result['data_source']})"
    )
    lines.append(f"資料截止日: {result['as_of_date']} | 模式: {mode_label}")
    lines.append("=" * 72)
    lines.append(
        f"明日建議: {result['rating_label']} ({result['rating']}) | 綜合分數: {result['score']:.1f} / 100"
    )
    if result["guardrail_triggered"]:
        lines.append(f"（原始評級: {result['raw_rating']}，已觸發保守風控調整）")
        for note in result["guardrail_notes"]:
            lines.append(f"  [!] {note}")

    rp = result["risk_plan"]
    lines.append("")
    lines.append("【風險與點位參考】")
    lines.append(
        f"  最新收盤: {rp['latest_close']:.2f} | ATR(14): {rp['atr14']:.2f} ({rp['atr_pct']:.2f}%) "
        f"| 年線 MA240: {_fmt_opt(rp['ma240'])}"
    )
    lines.append(
        f"  停損參考 (-2 ATR): {rp['stop_loss']:.2f} | 停利目標 (2R / +4 ATR): {rp['take_profit_2r']:.2f}"
    )
    lines.append(
        f"  MA20 乖離率: {_fmt_opt(rp['bias_ma20_pct'], '%', signed=True)} | "
        f"區間分位: {_fmt_opt(rp['price_percentile_pct'], '%')} | "
        f"距高點回撤: {_fmt_opt(rp['drawdown_from_high_pct'], '%', signed=True)}"
    )

    lines.append("")
    lines.append("【五大維度評分明細】")
    for dim in result["dimensions"]:
        weight_pct = int(round(dim["weight"] * 100))
        lines.append(f"  - {dim['name']} ({weight_pct}%): {dim['score']:.1f} 分 [{dim['signal']}]")
        for reason in dim["reasons"]:
            lines.append(f"      · {reason}")

    bt = result["backtest"]
    lines.append("")
    lines.append(
        f"【無前視偏差歷史回測】{bt['period_start']} ~ {bt['period_end']} "
        f"（共評估 {bt['evaluated_days']} 個交易日，Buy & Hold 報酬: {bt['buy_and_hold_return_pct']:+.2f}%）"
    )
    header = f"{'評級':<10} {'訊號數':>6} | {'T+1 勝率/均報':>16} | {'T+5 勝率/均報':>16} | {'T+10 勝率/均報':>16} | {'T+20 勝率/均報':>16}"
    lines.append(header)
    lines.append("-" * len(header))
    for row in bt["by_rating"]:
        cols = []
        for h in row["horizons"]:
            if h["count"] == 0 or h["win_rate_pct"] is None or h["avg_return_pct"] is None:
                cols.append(f"{'-':>16}")
            else:
                cols.append(f"{h['win_rate_pct']:>5.1f}%/{h['avg_return_pct']:>+6.2f}%")
        lines.append(
            f"{row['label']:<10} {row['total_signals']:>6} | " + " | ".join(cols)
        )

    lines.append("")
    lines.append(f"免責聲明：{result['disclaimer']}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="多年期台股/美股技術分析共識與無前視偏差回測工具"
    )
    parser.add_argument("--stock", required=True, help="股票代碼，例如 2317.TW")
    parser.add_argument("--years", type=int, default=5, help="回溯年數（1-20，預設 5）")
    parser.add_argument(
        "--mode",
        choices=("conservative", "standard"),
        default="conservative",
        help="評級風控模式（預設 conservative）",
    )
    parser.add_argument("--json", action="store_true", help="僅輸出 JSON 格式")
    args = parser.parse_args(argv)

    result = analyze_multi_year_ta(
        args.stock,
        years=args.years,
        conservative=(args.mode == "conservative"),
    )
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        print(_format_text_report(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
