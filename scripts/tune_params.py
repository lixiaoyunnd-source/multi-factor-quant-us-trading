"""参数网格搜索：对比不同风控阈值 / 调仓频率 / Agent 权重组合的表现。

为保证可复现，默认使用确定性的合成行情（synthetic），无需联网。
结果输出到 output/（已被 .gitignore 忽略，不进入仓库）：
  - output/tuning_results.csv
  - output/tuning_report.md

用法：
  python scripts/tune_params.py
  python scripts/tune_params.py --start 2023-01-01 --end 2024-12-31
"""

from __future__ import annotations

import argparse
import copy
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from quant_system.backtest import BacktestEngine  # noqa: E402
from quant_system.config import Config  # noqa: E402

# Agent 权重预设：id -> allocation
PRESETS = {
    "balanced": {"momentum": 0.35, "mean_reversion": 0.25, "multi_factor": 0.25, "rotation": 0.15},
    "momentum_heavy": {"momentum": 0.55, "mean_reversion": 0.15, "multi_factor": 0.20, "rotation": 0.10},
    "multifactor_heavy": {"momentum": 0.20, "mean_reversion": 0.15, "multi_factor": 0.50, "rotation": 0.15},
}

DRAWDOWN_GRID = [0.01, 0.02, 0.03]
REBALANCE_GRID = ["3d", "5d", "10d"]


def build_variant(base: Config, preset: str, max_dd: float, rebalance: str) -> Config:
    cfg = copy.deepcopy(base)
    cfg.data.provider = "synthetic"
    cfg.backtest.rebalance = rebalance
    cfg.risk.max_drawdown_pct = max_dd
    for agent in cfg.agents:
        if agent.id in PRESETS[preset]:
            agent.allocation = PRESETS[preset][agent.id]
    return cfg


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="多因子系统参数网格搜索")
    p.add_argument("--config", default="config.yaml")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--output", default="output")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    base = Config.load(args.config)
    base.data.provider = "synthetic"
    if args.start:
        base.data.start = base.backtest.start = args.start
    if args.end:
        base.data.end = base.backtest.end = args.end

    combos = [
        (preset, dd, reb)
        for preset in PRESETS
        for dd in DRAWDOWN_GRID
        for reb in REBALANCE_GRID
    ]
    total = len(combos)
    print(f"共 {total} 组参数 | 期间 {base.data.start} ~ {base.data.end} | 数据源 synthetic")
    print("=" * 84)

    rows = []
    for idx, (preset, dd, reb) in enumerate(combos, 1):
        cfg = build_variant(base, preset, dd, reb)
        t0 = time.perf_counter()
        result = BacktestEngine(cfg).run()
        elapsed = time.perf_counter() - t0
        m = result.metrics
        rows.append({
            "preset": preset,
            "max_drawdown_pct": dd,
            "rebalance": reb,
            "sharpe": round(m["sharpe"], 4),
            "annual_return": round(m["annual_return"] * 100, 2),
            "max_drawdown": round(m["max_drawdown"] * 100, 2),
            "win_rate": round(m["win_rate"] * 100, 2),
            "num_trades": int(m["num_trades"]),
            "breaker_events": len(result.breaker_log),
            "risk_rejections": len(result.rejection_log),
            "seconds": round(elapsed, 1),
        })
        print(f"[{idx:2d}/{total}] {preset:18s} dd={dd:.2f} reb={reb:3s} "
              f"sharpe={m['sharpe']:6.2f} ret={m['annual_return']*100:7.2f}% "
              f"mdd={m['max_drawdown']*100:5.2f}% trades={int(m['num_trades']):3d} "
              f"({elapsed:.1f}s)")

    df = pd.DataFrame(rows).sort_values("sharpe", ascending=False).reset_index(drop=True)
    df.insert(0, "rank", range(1, len(df) + 1))

    out = Path(args.output)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "tuning_results.csv", index=False)

    cols = ["rank", "preset", "max_drawdown_pct", "rebalance", "sharpe",
            "annual_return", "max_drawdown", "win_rate", "num_trades", "breaker_events"]
    lines = [
        "# 参数网格搜索结果",
        "",
        f"- 期间：{base.data.start} ~ {base.data.end}",
        "- 数据源：synthetic（确定性，可复现）",
        f"- 组合数：{total}",
        "",
        "| " + " | ".join(cols) + " |",
        "|" + "|".join(["---"] * len(cols)) + "|",
    ]
    for _, r in df.iterrows():
        lines.append("| " + " | ".join(str(r[c]) for c in cols) + " |")
    lines += [
        "",
        "> 说明：年化收益 / 最大回撤 / 胜率单位为 %；排序依据为夏普比率。",
        "> 1% 回撤熔断会把最大回撤硬性压制在约 1%，放宽阈值可换取更高收益与更大回撤。",
        "",
    ]
    (out / "tuning_report.md").write_text("\n".join(lines), encoding="utf-8")

    print("=" * 84)
    print("Top 5（按夏普排序）：")
    print(df.head(5)[cols].to_string(index=False))
    print(f"\n结果已导出: {out.resolve() / 'tuning_results.csv'}")
    print(f"报告已导出: {out.resolve() / 'tuning_report.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
