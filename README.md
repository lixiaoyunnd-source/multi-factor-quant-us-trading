# 多因子量化美股交易可视化系统

> **Multi-Factor US Stock Trading & Visualization System**
> 多策略算法 Agent 协同 · AI 交易员统一编排 · 1% 回撤风控 · 一键触发回测 · 预留实盘接口

[![CI](https://github.com/lixiaoyunnd-source/multi-factor-quant-us-trading/actions/workflows/ci.yml/badge.svg)](https://github.com/lixiaoyunnd-source/multi-factor-quant-us-trading/actions/workflows/ci.yml)

一个事件驱动的多因子量化交易系统：多个策略 Agent 独立产出信号，由 **AI 交易员（AITrader）** 统一收集、加权聚合、风控审批并下单；内置 **1% 组合回撤熔断**、单笔风险仓位 sizing、止损止盈等风控；配套 Streamlit 可视化看板，支持参数配置与一键触发。默认走模拟盘（paper trading），并通过抽象 `Broker` 接口预留 Alpaca / IBKR 等实盘对接能力。

---

## ✨ 核心特性

- **多 Agent 协同**：动量 / 均值回归 / 多因子合成 / 因子轮动 四类算法 Agent 并行产信号，AI 交易员统一编排。
- **AI 交易员统一管理**：信号收集 → 目标权重聚合 → 调仓订单 → 风控审批 → 下单执行，全流程单一入口。
- **严格风控**：
  - 组合相对峰值回撤 > 1% → **熔断清仓**；冷却后按 25% → 50% → 100% 分档恢复敞口；
  - 单笔交易风险 ≤ 1% 权益（按止损距离 sizing）；
  - 单票仓位上限、总敞口上限、最大持仓数、纯多头保护；
  - 个股止损 / 止盈自动退出。
- **一键触发**：命令行 `python main.py` 或看板按钮即可跑完整个回测并导出结果。
- **可视化看板**：权益曲线 vs 基准 SPY、回撤、多 Agent 盈亏归因、持仓 / 交易 / 信号 / 风控事件。
- **数据健壮**：默认 Yahoo 真实行情；限流 / 无网络时自动回退到确定性合成行情，系统始终可运行。
- **预留实盘**：`Broker` 抽象层，新增券商只需实现子类。

---

## 🏗️ 系统架构

```
config.yaml ──► Config
                    │
     ┌──────────────┼──────────────┐
     ▼              ▼              ▼
 DataProvider   StrategyAgents   RiskManager
 (yahoo/合成)   (动量/回归/多因子/轮动)  (1%熔断/sizing/止损)
     │              │              │
     └──────────────┼──────────────┘
                    ▼
            AITrader (统一编排 + EventBus)
                    │
                    ▼
            Broker (SimulatedBroker) ──► Portfolio
                    │
                    ▼
          BacktestEngine ──► BacktestResult ──► Streamlit Dashboard / CSV 导出
```

**时序约定（避免未来函数）**：每个交易日收盘后生成信号/订单，下一交易日开盘成交（含滑点与佣金）。

---

## 📦 目录结构

```
.
├── .github/workflows/ci.yml # GitHub Actions：依赖安装 + 编译检查 + 冒烟测试
├── config.yaml              # 全局配置（股票池/风控/Agent/回测/券商）
├── main.py                  # 一键触发入口（CLI）
├── app.py                   # Streamlit 看板入口
├── requirements.txt
├── quant_system/
│   ├── config.py            # 配置加载
│   ├── types.py             # Signal / Order / Fill / Position 等类型
│   ├── data_provider.py     # DataProvider 抽象 + Yahoo + 合成回退
│   ├── factors.py           # 因子库 + 多因子合成
│   ├── agents.py            # 策略 Agent 基类 + 4 个算法 Agent
│   ├── risk_manager.py      # 风控（熔断/sizing/止损止盈）
│   ├── broker.py            # Broker 抽象 + 模拟盘
│   ├── live_broker.py       # Alpaca 实盘适配 + IBKR 占位 + Broker 工厂
│   ├── portfolio.py         # 组合记账 + 权益曲线
│   ├── event_bus.py         # 事件总线（Agent 协同）
│   ├── ai_trader.py         # AI 交易员统一编排器
│   ├── backtest.py          # 回测引擎 + 绩效指标 + Agent 归因
│   └── dashboard.py         # Streamlit 可视化看板
├── tests/
│   ├── test_smoke.py        # 全链路冒烟测试
│   └── test_risk_controls.py # 熔断恢复与止损冷却回归测试
└── scripts/
    ├── tune_params.py       # 参数网格搜索 + 对比报告
    └── publish_to_github.py # 发布到 GitHub（可选工具）
```

---

## 🚀 快速开始

### 1. 安装依赖

```bash
pip install -r requirements.txt
```

### 2. 一键回测（命令行）

```bash
python main.py                          # 按 config.yaml 默认参数运行
python main.py --provider synthetic     # 强制合成数据（离线可跑，验证链路）
python main.py --start 2022-01-01 --end 2024-12-31 --capital 200000
```

结果会打印到终端，并导出到 `output/`（权益曲线、回撤、交易明细、Agent 归因、summary.json）。

### 3. 可视化看板

```bash
python main.py --dashboard
# 或
streamlit run app.py
```

在左侧配置参数 → 点击 **「⚡ 一键触发回测」** → 查看绩效、图表与归因。

### 4. 冒烟测试

```bash
python tests/test_smoke.py
```

---

## 🛡️ 风控参数（config.yaml → risk）

| 参数 | 默认 | 说明 |
|------|------|------|
| `max_drawdown_pct` | 0.01 | 组合回撤超 1% → 熔断清仓 |
| `breaker_cooldown_days` | 5 | 熔断后冷却 5 个交易日，再恢复交易 |
| `recovery_stage_days` | 5 | 每 5 个交易日按 25% → 50% → 100% 恢复敞口 |
| `stop_cooldown_days` | 5 | 个股止损后 5 个交易日内禁止回购该标的 |
| `max_trade_risk_pct` | 0.01 | 单笔最多亏 1% 权益 |
| `max_position_pct` | 0.15 | 单票最大仓位 15% |
| `max_total_exposure` | 1.0 | 总多头敞口上限 |
| `stop_loss_pct` | 0.05 | 个股止损 5% |
| `take_profit_pct` | 0.10 | 个股止盈 10% |
| `allow_short` | false | 是否允许做空 |

---

## ➕ 新增策略 Agent

1. 在 `quant_system/agents.py` 继承 `StrategyAgent`，实现 `generate_signals(as_of, panels)`；
2. 在 `AGENT_REGISTRY` 注册；
3. 在 `config.yaml` 的 `agents:` 下添加配置（`id` / `type` / `allocation` / `top_n`）。

AI 交易员会自动纳入编排，无需改动其他模块。

## 🔌 对接实盘券商

`quant_system/live_broker.py` 已提供三种实现：

| 实现 | 状态 | 说明 |
|---|---|---|
| `SimulatedBroker` | ✅ 可用 | 本地模拟盘，回测与演示默认使用 |
| `AlpacaBroker` | ✅ 可用 | 默认 paper 端点，需密钥；真实资金需双重开关 |
| `IBKRBroker` | 🧩 占位 | 需本地 TWS / IB Gateway + ib_insync，当前仅接口骨架 |

### 配置（config.yaml → broker）

```yaml
broker:
  mode: alpaca               # simulated | alpaca | ibkr
  paper: true                # true = 虚拟资金端点
  allow_live_trading: false  # paper=false 时必须显式置 true 才会真实下单
```

密钥只从环境变量读取，**不要写进配置文件**：

```bash
# PowerShell
$env:ALPACA_API_KEY="你的KeyID"
$env:ALPACA_SECRET_KEY="你的Secret"

# 只读自检：打印账户快照，不会下单
python main.py --live-check
```

安全设计：

- `mode=alpaca` 但缺少任一密钥 → 直接报错，**拒绝任何下单**；
- `paper=false` 且 `allow_live_trading=false` → 拒绝，防止误触真实资金；
- `IBKRBroker.submit_order` 直接抛 `NotImplementedError`；
- 回测路径固定使用 `SimulatedBroker`，与实盘完全隔离。

---

## 📊 参数调优与对比

`scripts/tune_params.py` 用确定性合成行情做网格搜索（3 组 Agent 权重 × 3 档回撤阈值 × 3 种调仓频率 = 27 组），结果导出到 `output/`：

```bash
python scripts/tune_params.py
```

2023-01-01 ~ 2024-12-31（合成数据）实测 Top 5（按夏普排序）：

| 排名 | Agent 权重 | 回撤阈值 | 调仓 | 夏普 | 年化收益 | 最大回撤 | 胜率 | 交易数 |
|---|---|---|---|---|---|---|---|---|
| 1 | balanced | 1% | 10d | 1.73 | +5.64% | -1.40% | 57.6% | 33 |
| 2 | balanced | 3% | 10d | 1.72 | +8.09% | -3.06% | 53.9% | 65 |
| 3 | balanced | 2% | 10d | 1.60 | +6.10% | -2.34% | 52.1% | 48 |
| 4 | multifactor_heavy | 2% | 10d | 1.50 | +5.34% | -2.09% | 52.3% | 44 |
| 5 | multifactor_heavy | 1% | 10d | 1.47 | +4.82% | -1.16% | 54.3% | 35 |

结论与建议：

- **1% 熔断确实把最大回撤硬压在 ~1.4% 以内**，代价是收益空间受限；放宽到 2%~3% 可换取更高年化，但回撤同步放大。
- 在这组合成数据上，**10 日调仓**明显优于 3/5 日（减少噪声交易），`balanced` 权重最稳健。
- ⚠️ 合成数据是确定性随机游走，调优结果只用于**验证参数搜索链路与风控行为**，不代表真实市场收益；接入真实行情后应重新调优。
- `config.yaml` 默认仍保持 `max_drawdown_pct: 0.01`（1% 熔断为硬性要求）与 `rebalance: 5d` 的保守设置。

---

## ✅ 持续集成（GitHub Actions）

`.github/workflows/ci.yml` 在每次 push / PR 时自动运行（Python 3.11 & 3.12）：

1. 安装 `requirements.txt` 依赖；
2. `compileall` 全量语法检查；
3. 用合成数据跑 `tests/test_smoke.py` 全链路冒烟测试（无需网络与密钥）。

---

## ⚠️ 免责声明

本系统仅供学习、研究与回测验证使用，不构成任何投资建议。历史回测表现不代表未来收益。实盘交易请自行承担风险，并在对接真实资金前充分测试。
