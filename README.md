# 多因子量化美股交易可视化系统

> **Multi-Factor US Stock Trading & Visualization System**
> 多策略算法 Agent 协同 · AI 交易员统一编排 · 1% 回撤风控 · 一键触发回测 · 预留实盘接口

一个事件驱动的多因子量化交易系统：多个策略 Agent 独立产出信号，由 **AI 交易员（AITrader）** 统一收集、加权聚合、风控审批并下单；内置 **1% 组合回撤熔断**、单笔风险仓位 sizing、止损止盈等风控；配套 Streamlit 可视化看板，支持参数配置与一键触发。默认走模拟盘（paper trading），并通过抽象 `Broker` 接口预留 Alpaca / IBKR 等实盘对接能力。

---

## ✨ 核心特性

- **多 Agent 协同**：动量 / 均值回归 / 多因子合成 / 因子轮动 四类算法 Agent 并行产信号，AI 交易员统一编排。
- **AI 交易员统一管理**：信号收集 → 目标权重聚合 → 调仓订单 → 风控审批 → 下单执行，全流程单一入口。
- **严格风控**：
  - 组合相对峰值回撤 > 1% → **熔断清仓**，停止新开仓直至权益创新高；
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
├── config.yaml              # 全局配置（股票池/风控/Agent/回测参数）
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
│   ├── broker.py            # Broker 抽象 + 模拟盘（预留实盘）
│   ├── portfolio.py         # 组合记账 + 权益曲线
│   ├── event_bus.py         # 事件总线（Agent 协同）
│   ├── ai_trader.py         # AI 交易员统一编排器
│   ├── backtest.py          # 回测引擎 + 绩效指标 + Agent 归因
│   └── dashboard.py         # Streamlit 可视化看板
├── tests/test_smoke.py      # 全链路冒烟测试
└── scripts/publish_to_github.py  # 发布到 GitHub（可选工具）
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

继承 `quant_system/broker.py` 的 `Broker` 抽象基类，实现 `submit_order`，在 `BacktestEngine` / 交易入口中替换 `SimulatedBroker` 即可。风控与编排逻辑无需改动。

---

## ⚠️ 免责声明

本系统仅供学习、研究与回测验证使用，不构成任何投资建议。历史回测表现不代表未来收益。实盘交易请自行承担风险，并在对接真实资金前充分测试。
