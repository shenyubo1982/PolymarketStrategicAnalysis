# polymarket-observer — Polymarket 交易策略观察筛选器

观察 Polymarket 上的交易策略：拉排行榜 → 算每个钱包的行为特征 → 归类到「策略原型」；对 watchlist 里的钱包做新成交跟看。

## 文件

- `observe.py` — 主脚本（只读，不下单）
- `watchlist.json` — 要跟看的钱包（`{"wallets": {"0x...": {"name": "...", "strategy": "...", "note": ""}}}`）
- `observations.csv` — 跟看到的新成交台账
- `follow_state.json` — 每个 watchlist 钱包上次看到的时间戳
- `reports/observer_<日期>.md` / `.json` — 扫描报告

## 用法

```bash
python3 -I observe.py --top 30        # 扫描：16 张榜（day/week/month/all × overall/sports/politics/crypto）前 30
python3 -I observe.py --follow        # 跟看：watchlist 钱包自上次以来的新成交
python3 -I observe.py --follow --scan # 两者都做
```

## 策略原型判定（基于最近成交样本，规则在 observe.py 的 classify）

| 原型 | 条件（概要） |
|---|---|
| 做市/扫单bot | 成交数 ≥ 300、≥ 5 笔/时、中位单笔 ≤ $2,000 |
| 长尾No收割 | 买入 ≥ 70% 且买 0.95+ 占比高（≥ 55%，或 ≥ 30% 且中位单笔 ≤ $500） |
| 事件重注 | 中位单笔 ≥ $5,000、≤ 300 笔、≤ 10 个市场 |
| 单场中价大单 | 买入 ≥ 75%、0.30–0.70 资金 ≥ 40%、中位单笔 ≥ $500 或 ≥ 200 笔 |
| 卖出落袋型 | 卖出多且卖出 0.99+ 占比高 |
| 方向性买入 | 买入 ≥ 60% |
| 其他 | 其余 |

注意：样本是 API 给的最新至多 2×500 笔成交，不是完整历史；排行榜是前 N 名，不是全市场。

## 每日流程（可挂 Orca 自动化）

1. `observe.py --scan` → 看 `reports/observer_<日期>.md` 的原型统计与代表钱包；
2. 有新出现的疑似优质钱包，把它加入 `watchlist.json`（名字 + 原型）；
3. `observe.py --follow` → 列出 watchlist 新成交；把值得跟的盘口和我们自己的信号表 / 台账对照。

## 可视化监控台（dashboard.py）

持续运行的本地网页面板：开后台线程采集、前台 HTTP 服务（127.0.0.1:8765），页面每 10 秒自动刷新。

```bash
# 后台常驻
nohup python3 -I dashboard.py --port 8765 > dashboard.log 2>&1 &
# 浏览器打开
open http://127.0.0.1:8765
# 停止
pkill -f 'dashboard.py'
```

采集逻辑：
- 每 25 秒跟看一次 watchlist 新成交（写入 `observations.csv`，面板显示「新成交」与「成交流」最近 300 笔）；
- 启动时先载入上一次的 `reports/observer_*.json`，随后做一次全量 16 榜扫描（约 10 分钟），之后每 4 小时再扫一轮，钱包画像持续更新；
- 页面面板：概览数字块、策略原型分布条形图（点击筛选）、钱包画像表（搜索 / 原型 / 榜单周期 / 最低单笔筛选）、Watchlist 新成交、成交流、今日体育 0.60–0.80 信号表。
- `dashboard_data.json` 是服务端状态快照；`dashboard.log` 是运行日志。

### 开机自启（LaunchAgent，推荐）

已安装 `~/Library/LaunchAgents/com.claude-polymarket.observer-dashboard.plist`（RunAtLoad + KeepAlive，崩溃或退出后自动拉起，重启后也在）。

```bash
# 查看状态
launchctl print gui/$(id -u)/com.claude-polymarket.observer-dashboard | grep -E 'state|pid'
# 停止 / 卸载
launchctl bootout gui/$(id -u)/com.claude-polymarket.observer-dashboard
# 重新加载
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.claude-polymarket.observer-dashboard.plist
```

注意：在 Bash 工具里用 `nohup ... &` 起的进程会随该工具调用结束被回收，不能常驻；请用 LaunchAgent（或从你自己的终端前台运行）。

### 外网访问（ngrok，LaunchAgent）

已安装 `~/Library/LaunchAgents/com.claude-polymarket.observer-ngrok.plist`：常驻执行
`ngrok http 8765 --url https://unfrank-unextirpated-august.ngrok-free.dev`（账号保留的 dev domain），
与 dashboard 的 LaunchAgent 一起开机自启、崩溃自恢复。

- 公网地址：**https://unfrank-unextirpated-august.ngrok-free.dev**（等价于本机 http://127.0.0.1:8765）
- authtoken 存放在 `~/Library/Application Support/ngrok/ngrok.yml`（由主人配置；不要读取或输出）
- 重要：本机 shell 设置了 `HTTP_PROXY/HTTPS_PROXY=http://127.0.0.1:7897`，ngrok 用代理是付费功能，
  会报 `Running the agent with an http/s proxy is a Pay-as-you-go feature`。LaunchAgent 不继承 shell 环境变量，
  所以能正常运行；在终端里手动跑要先 `env -u HTTP_PROXY -u HTTPS_PROXY -u http_proxy -u https_proxy ngrok http 8765 ...`
- 日志：`tunnel.log` / `tunnel.err.log`
- 运维：
  ```bash
  launchctl print gui/$(id -u)/com.claude-polymarket.observer-ngrok | grep -E 'state|pid'
  launchctl bootout gui/$(id -u)/com.claude-polymarket.observer-ngrok     # 停止/卸载
  launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/com.claude-polymarket.observer-ngrok.plist
  curl -s https://unfrank-unextirpated-august.ngrok-free.dev/health       # 应返回 ok
  ```
- 安全：dashboard 只读，但 `/api/refresh` 会触发一次 watchlist 轮询；公网 anyone 可看。
  ngrok 侧如需加 Basic Auth / IP 策略，可在 ngrok 后台或 MCP 的 Traffic Policy 配置。

### Basic Auth（ngrok Traffic Policy）

- 策略文件：`traffic-policy.yml`（权限 0600，含 `basic-auth` 凭据，**不要提交或外传**）；用户名 `observer`，密码在文件里
- ngrok LaunchAgent 已加 `--traffic-policy-file <该文件>`；未带凭据访问公网地址返回 401（`WWW-Authenticate: Basic realm="Polymarket Observer"`）
- 改密码：编辑 `traffic-policy.yml` 里 `credentials` 一行，然后
  `launchctl kickstart -k gui/$(id -u)/com.claude-polymarket.observer-ngrok`
- 本机 `http://127.0.0.1:8765` 不走 ngrok，不需要认证
