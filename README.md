# PolymarketStrategicAnalysis

Polymarket 策略研究与监控工具。代码长期维护在本仓库，运行时数据留在本机（不入库，见 `.gitignore`）。

## 目录

| 路径 | 作用 |
|---|---|
| `skills/sports-signal/` | 体育 0.60–0.80 每日信号表（`signal.py`、`SKILL.md`） |
| `skills/polymarket-observer/` | 排行榜钱包画像 / 策略原型观察 / watchlist 跟看 / 可视化监控台（`observe.py`、`dashboard.py`、`index.html`、`watchlist.json`、`SKILL.md`） |

`~/.orca/bots/claude-polymarket/skills/<name>` 是指向这里的软链接，Claude-Polymarket bot 通过它加载技能。

## 运行

```bash
# 每日信号表（只读，写 ledger.csv 与 reports/）
python3 -I skills/sports-signal/signal.py

# 观察筛选器
python3 -I skills/polymarket-observer/observe.py --top 30     # 全量扫描
python3 -I skills/polymarket-observer/observe.py --follow     # watchlist 新成交

# 可视化监控台（常驻，127.0.0.1:8765；由 macOS LaunchAgent 管理）
launchctl print gui/$(id -u)/com.claude-polymarket.observer-dashboard | grep -E 'state|pid'
launchctl print gui/$(id -u)/com.claude-polymarket.observer-ngrok | grep -E 'state|pid'
```

外网访问走 ngrok 固定域名 + Basic Auth（策略文件 `skills/polymarket-observer/traffic-policy.yml` 不入库），详见 `skills/polymarket-observer/SKILL.md`。

## 不入库的运行时文件

- `skills/sports-signal/ledger.csv`、`reports/`
- `skills/polymarket-observer/observations.csv`、`dashboard_data.json`、`follow_state.json`、`reports/`、`traffic-policy.yml`（凭据）
- 日志 `*.log`、`__pycache__/`

## 维护

- 信号规则与回测口径：`skills/sports-signal/SKILL.md`
- 策略原型判定规则、监控台与隧道运维：`skills/polymarket-observer/SKILL.md`
- 改动走分支 + PR，合并前经过评审。
