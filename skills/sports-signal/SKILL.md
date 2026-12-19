# sports-signal — Polymarket 体育 0.60–0.80 每日信号表

每日扫描 Polymarket 体育盘口，输出「中间价 0.60–0.80、距截止 0–84 小时、成交量够大」的 YES 信号清单，并记台账、回填结算结果。

## 信号规则（来自已结算非天气市场的 endDate 锚定回测）

| 条件 | 值 |
|---|---|
| 类别 | 体育（事件 tag 含 `sports`/`games`，或事件带 `gameId`/`sport`） |
| 价格 | 中间价 mid = (bestBid + bestAsk)/2 ∈ [0.60, 0.80] |
| 期限 | 距 endDate 0–84 小时 |
| 流动性 | 市场总成交量 volumeNum ≥ $20,000 |
| 方向 | 买 YES（Gamma 的 `outcomes[0]`），按 ask 限价 |

回测（endDate 锚定，1,399 个已结算非天气市场，n=53–56）：
- 截止前 1 天：胜率 77.4%，ROI +15.4%/笔，t=1.8
- 截止前 1.5 天：ROI +19.3%，t=2.3；截止前 3 天：胜率 78.6%，ROI +17.5%，t=2.1
- 截止前 7 天：+2.8%，t=0.3（无优势）→ 所以窗口上限取 84 小时
- 注意：回测用中间价、未扣价差；样本偏小、集中在 2026 年

## 文件

- `signal.py` — 拉 Gamma API 扫描、写 `reports/signals_<日期>.md`、更新 `ledger.csv`
- `ledger.csv` — 每个信号首次出现时的报价；结算后回填 `result`/`exit`/`roi_pct`
- `reports/` — 每日信号表 Markdown

## 每日流程

1. 运行 `python3 -I /Users/bobo/orca/projects/polymarketStrategicAnalysis/skills/sports-signal/signal.py`
   （打印今日信号表，更新 ledger 并回填已结算项）。
2. 用 **mcp-tradingview 只读工具**补充背景（只读，不写）：
   - `mcp-tv-get-economic-calendar`：`date_from` 今天、`date_to` +3 天、`min_importance: 1` → 高重要性宏观事件
   - `mcp-tv-get-symbol-data-batch`：`symbols: ["BINANCE:BTCUSDT","BINANCE:ETHUSDT","OKX:SOLUSDT","TVC:GOLD","FX_IDC:USDCNY"]`，`columns: ["close","change","volume"]`
   - `mcp-tv-list-alerts`：查看是否有活跃的 TradingView 告警
   - 禁止任何写工具：不改自选表、不建/改告警、不改 Pine、不下模拟盘单
3. 把「今日信号表 + TradingView 背景 + 台账统计」作为最终回复发出；无信号也要报告。

说明：TradingView 没有 Polymarket 盘口（搜 Polymarket 只有 NASDAQ:POLYMARKET 股票），所以盘口数据只从 Polymarket Gamma API 取；TradingView MCP 只做背景/参考。

## 定时

Orca 自动化「Polymarket 体育 0.60–0.80 每日信号表」，每天 09:00（Asia/Shanghai），运行在聊天 `630bb8bf-f100-4fc8-9f9f-6a5d23deb4a9`。
