#!/usr/bin/env python3
"""Polymarket 交易策略观察筛选器 (observer).

做什么
  1. 从 Polymarket Data API v2 拉排行榜（day/week/month/all × 总榜 + 品类榜）前 N 名钱包；
  2. 对每个钱包拉最近成交样本，算行为特征（交易频率、单笔中位数、买卖方向、价格带、
     成交量分布、市场数），按规则判为某个「策略原型」；
  3. 对 watchlist 里的钱包做「跟看」：拉取自上次以来新出现的成交，记到 ledger。
  只读，不下单。

用法
  python3 -I observe.py                 # 全量扫描：输出 reports/observer_<日期>.md 和 .json
  python3 -I observe.py --top 20        # 每张榜取前 20 名（默认 30）
  python3 -I observe.py --follow        # 只跑 watchlist 跟看，输出新成交
  python3 -I observe.py --follow --scan # 两者都做
"""
import json
import os
import sys
import time
import urllib.parse
import urllib.request
import statistics
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
DATA_API = "https://data-api.polymarket.com"
WATCHLIST = os.path.join(HERE, "watchlist.json")
OBS_LEDGER = os.path.join(HERE, "observations.csv")
REPORT_DIR = os.path.join(HERE, "reports")

CST = timezone(timedelta(hours=8))

PERIODS = ("day", "week", "month", "all")
CATEGORIES = ("overall", "sports", "politics", "crypto")

# ---------- HTTP ----------
def _get_json(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(
                url, headers={"Accept": "application/json", "User-Agent": "polymarket-observer/1.0"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read())
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(0.8 * (i + 1))
    print(f"[warn] GET failed: {url} ({last})", file=sys.stderr)
    return None


def leaderboard(period, category, limit):
    url = (f"{DATA_API}/v2/leaderboard?timePeriod={urllib.parse.quote(period)}"
           f"&category={urllib.parse.quote(category)}&limit={limit}")
    d = _get_json(url)
    return d.get("data", []) if isinstance(d, dict) else []


def user_trades(uid, pages=2, page_size=500):
    """Most recent trades for a wallet (cursor pagination)."""
    out, cur = [], None
    for _ in range(pages):
        url = f"{DATA_API}/v2/trades?user={uid}&limit={page_size}"
        if cur:
            url += "&cursor=" + urllib.parse.quote(cur)
        d = _get_json(url)
        if not isinstance(d, dict) or "data" not in d:
            break
        out.extend(d["data"])
        cur = (d.get("pagination") or {}).get("next_cursor")
        if not cur:
            break
    return out


# ---------- features ----------
def f(t, k, default=0.0):
    try:
        v = t.get(k)
        return float(v) if v is not None else default
    except Exception:  # noqa: BLE001
        return default


def profile(uid, name, trades):
    n = len(trades)
    if n == 0:
        return {"user_id": uid, "name": name, "trades": 0, "strategy": "no_data"}
    ts = [int(f(t, "timestamp")) for t in trades]
    t0, t1 = min(ts), max(ts)
    span_h = max((t1 - t0) / 3600.0, 1e-6)
    usd = [f(t, "size") * f(t, "price") for t in trades]
    total_usd = sum(usd) or 1.0
    buy = [t for t in trades if t.get("side") == "BUY"]
    sell = [t for t in trades if t.get("side") == "SELL"]
    buy_usd = sum(f(t, "size") * f(t, "price") for t in buy)
    sell_usd = sum(f(t, "size") * f(t, "price") for t in sell)
    # volume shares (USD)
    bins = [(0.0, 0.1), (0.1, 0.3), (0.3, 0.5), (0.5, 0.7),
            (0.7, 0.85), (0.85, 0.95), (0.95, 0.99), (0.99, 1.01)]
    hist = {}
    for lo, hi in bins:
        v = sum(f(t, "size") * f(t, "price") for t in trades
                if lo <= f(t, "price") < hi)
        hist[f"{lo:.2f}-{hi:.2f}"] = round(v / total_usd * 100, 1)
    buy_hi = sum(f(t, "size") * f(t, "price") for t in buy
                 if f(t, "price") >= 0.95) / (buy_usd or 1.0)
    buy_mid = sum(f(t, "size") * f(t, "price") for t in buy
                  if 0.30 <= f(t, "price") < 0.70) / (buy_usd or 1.0)
    sell_hi = sum(f(t, "size") * f(t, "price") for t in sell
                  if f(t, "price") >= 0.99) / (sell_usd or 1.0) if sell_usd else 0.0
    titles = Counter((t.get("title") or "")[:60] for t in trades)
    markets = len({t.get("condition_id") for t in trades if t.get("condition_id")})
    return {
        "user_id": uid, "name": name, "trades": n,
        "first_ts": t0, "last_ts": t1, "span_h": round(span_h, 2),
        "trades_per_h": round((n - 1) / span_h, 2) if n > 1 else 0.0,
        "markets": markets,
        "usd_total": round(total_usd, 2),
        "usd_median": round(statistics.median(usd), 2),
        "usd_max": round(max(usd), 2),
        "buy_share": round(len(buy) / n * 100, 1),
        "sell_share": round(len(sell) / n * 100, 1),
        "buy_hi_share": round(buy_hi * 100, 1),
        "buy_mid_share": round(buy_mid * 100, 1),
        "sell_hi_share": round(sell_hi * 100, 1),
        "price_hist": hist,
        "top_titles": titles.most_common(3),
    }


def classify(p):
    """Rule-based archetype from the trade profile."""
    if p.get("trades", 0) == 0:
        return "no_data", "无成交样本"
    n = p["trades"]
    tph = p["trades_per_h"]
    med = p["usd_median"]
    hi = p["buy_hi_share"]
    sell_hi = p["sell_hi_share"]
    buy_share = p["buy_share"]
    mid = p["buy_mid_share"]
    # 1) 高频做市 / 扫单: 笔数多、速度快、单笔小
    if n >= 300 and tph >= 5 and med <= 2000:
        speed = "极高" if tph >= 100 else ("高" if tph >= 20 else "中")
        return "做市/扫单bot", f"{tph} 笔/时，中位 ${med:,.0f}/笔，覆盖 {p['markets']} 个市场"
    # 2) 长尾 No 收割: 主要买 0.95+ 的高价一侧，单笔小
    if buy_share >= 70 and hi >= 55:
        return "长尾No收割", f"买入占 {buy_share:.0f}%，其中 {hi:.0f}% 资金在 0.95+"
    if buy_share >= 70 and hi >= 30 and med <= 500:
        return "长尾No收割", f"买入占 {buy_share:.0f}%，{hi:.0f}% 资金在 0.95+，中位 ${med:,.0f}/笔"
    # 3) 事件重注: 单笔大、笔数少、市场集中
    if med >= 5000 and n <= 300 and p.get("markets", 99) <= 10:
        return "事件重注", f"中位 ${med:,.0f}/笔，最大 ${p['usd_max']:,.0f}，仅 {n} 笔 / {p.get('markets', 0)} 个市场"
    # 4) 单场中价大单: 主要买 0.3–0.7，单笔大或笔数多
    if buy_share >= 75 and mid >= 40 and (med >= 500 or n >= 200):
        return "单场中价大单", f"买入占 {buy_share:.0f}%，{mid:.0f}% 资金在 0.30–0.70，中位 ${med:,.0f}/笔"
    # 5) 混合 / 其他
    if sell_hi >= 20 and sell_hi >= p.get("sell_count_share", 100):
        return "卖出落袋型", f"卖出占 {p['sell_share']:.0f}%，其中 {sell_hi:.0f}% 在 0.99+"
    if buy_share >= 60:
        return "方向性买入", f"买入占 {buy_share:.0f}%，中位 ${med:,.0f}/笔"
    return "其他", f"买 {buy_share:.0f}% / 卖 {p['sell_share']:.0f}%，中位 ${med:,.0f}/笔"


# ---------- scan ----------
def scan(top):
    seen, board = {}, {}
    for period in PERIODS:
        for cat in CATEGORIES:
            for x in leaderboard(period, cat, top):
                uid = x.get("user_id")
                if not uid:
                    continue
                board.setdefault(uid, {}).setdefault(period + "/" + cat, x)
                if uid not in seen:
                    seen[uid] = str(x.get("user_name") or uid)
    print(f"[scan] {len(seen)} wallets from {len(PERIODS) * len(CATEGORIES)} boards", file=sys.stderr)
    profiles = []
    for i, (uid, name) in enumerate(seen.items()):
        trades = user_trades(uid)
        p = profile(uid, name, trades)
        # best leaderboard entry (prefer month/all)
        best = None
        for k in ("month/overall", "week/overall", "day/overall", "all/overall"):
            if k in board[uid]:
                best = board[uid][k]
                break
        if best is None:
            best = next(iter(board[uid].values()))
        p["board_rank"] = best.get("rank")
        p["board_pnl"] = round(best.get("pnl") or 0.0, 2)
        p["board_volume"] = round(best.get("volume") or 0.0, 2)
        p["boards"] = sorted(board[uid].keys())
        p["strategy"], p["evidence"] = classify(p)
        profiles.append(p)
        if i % 20 == 0:
            print(f"[scan] {i}/{len(seen)}", file=sys.stderr)
    return profiles


def render_scan(profiles, now):
    by = defaultdict(list)
    for p in profiles:
        by[p["strategy"]].append(p)
    order = ["做市/扫单bot", "长尾No收割", "事件重注", "单场中价大单", "卖出落袋型", "方向性买入", "其他", "no_data"]
    lines = [f"# Polymarket 策略观察筛选器 · {now.astimezone(CST).strftime('%Y-%m-%d %H:%M')} CST", ""]
    lines.append("扫描：排行榜 day/week/month/all × overall/sports/politics/crypto，对每个钱包取最近成交样本。")
    lines.append("")
    lines.append("## 原型统计")
    lines.append("")
    lines.append("| 策略原型 | 钱包数 |")
    lines.append("|---|---:|")
    for k in order:
        if by.get(k):
            lines.append(f"| {k} | {len(by[k])} |")
    lines.append("")
    for k in order:
        rows = by.get(k)
        if not rows:
            continue
        lines.append(f"## {k}（{len(rows)}）")
        lines.append("")
        lines.append("| 钱包 | 榜单名次/PNL | 成交数 | 笔/时 | 中位单笔$ | 买% | 买0.95+% | 买0.30-0.70% | 卖0.99+% | 依据 |")
        lines.append("|---|---|---:|---:|---:|---:|---:|---:|---:|---|")
        for p in sorted(rows, key=lambda x: -(x.get("board_pnl") or 0))[:12]:
            lines.append(
                f"| {str(p['name'])[:30]} | #{p.get('board_rank')}/{p.get('board_pnl', 0):,.0f} | {p['trades']} | "
                f"{p.get('trades_per_h', 0)} | {p.get('usd_median', 0):,.0f} | {p.get('buy_share', 0):.0f} | "
                f"{p.get('buy_hi_share', 0):.0f} | {p.get('buy_mid_share', 0):.0f} | {p.get('sell_hi_share', 0):.0f} | {p.get('evidence', '')} |")
        lines.append("")
    return "\n".join(lines)


# ---------- follow ----------
def load_watchlist():
    if not os.path.exists(WATCHLIST):
        return {}
    with open(WATCHLIST, encoding="utf-8") as fh:
        d = json.load(fh)
    return d.get("wallets", {})


def follow(now):
    """New trades since last follow for each watched wallet."""
    wl = load_watchlist()
    if not wl:
        return []
    state_path = os.path.join(HERE, "follow_state.json")
    state = {}
    if os.path.exists(state_path):
        try:
            state = json.load(open(state_path, encoding="utf-8"))
        except Exception:  # noqa: BLE001
            state = {}
    import csv
    ledger_exists = os.path.exists(OBS_LEDGER)
    seen_keys = set()
    if ledger_exists:
        with open(OBS_LEDGER, encoding="utf-8") as fh:
            for r in csv.DictReader(fh):
                seen_keys.add(r.get("key", ""))
    new_rows = []
    for uid, meta in wl.items():
        last_seen = state.get(uid)
        trades = user_trades(uid, pages=1, page_size=200)
        if not trades:
            continue
        latest = max(int(f(t, "timestamp")) for t in trades)
        for t in trades:
            ts = int(f(t, "timestamp"))
            if last_seen is not None and ts <= last_seen:
                continue
            key = f"{uid}|{t.get('transaction_hash')}|{t.get('side')}|{t.get('size')}|{t.get('price')}"
            if key in seen_keys:
                continue
            seen_keys.add(key)
            new_rows.append({
                "key": key, "ts": ts, "time_cst": datetime.fromtimestamp(ts, CST).strftime("%Y-%m-%d %H:%M"),
                "wallet": uid, "name": meta.get("name") or t.get("name") or "",
                "strategy": meta.get("strategy") or "",
                "side": t.get("side"), "outcome": t.get("outcome"), "price": t.get("price"),
                "size": t.get("size"), "usd": round(f(t, "size") * f(t, "price"), 2),
                "title": (t.get("title") or "")[:80], "slug": t.get("slug") or "",
                "condition_id": t.get("condition_id") or "",
            })
        state[uid] = max(latest, last_seen or 0)
    # write ledger
    fields = ["key", "ts", "time_cst", "wallet", "name", "strategy", "side", "outcome", "price",
              "size", "usd", "title", "slug", "condition_id"]
    with open(OBS_LEDGER, "a", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=fields)
        if not ledger_exists:
            w.writeheader()
        w.writerows(new_rows)
    with open(state_path, "w", encoding="utf-8") as fh:
        json.dump(state, fh)
    new_rows.sort(key=lambda r: -r["ts"])
    return new_rows


def render_follow(rows, now):
    lines = [f"## Watchlist 跟看（{now.astimezone(CST).strftime('%Y-%m-%d %H:%M')} CST）", ""]
    if not rows:
        lines.append("自上次以来，watchlist 钱包无新成交。")
        return "\n".join(lines)
    lines.append(f"新成交 {len(rows)} 笔（按时间倒序，最多列 40 笔）：")
    lines.append("")
    lines.append("| 时间 CST | 钱包 | 原型 | 方向 | 结果 | 价格 | 股数 | $ | 盘口 |")
    lines.append("|---|---|---|---|---|---:|---:|---:|---|")
    for r in rows[:40]:
        lines.append(
            f"| {r['time_cst']} | {str(r['name'])[:24]} | {r['strategy']} | {r['side']} | {str(r['outcome'])[:12]} | "
            f"{float(r['price']):.3f} | {float(r['size']):,.0f} | {r['usd']:,.0f} | {r['title'][:50]} |")
    return "\n".join(lines)


def main():
    args = sys.argv[1:]
    top = 30
    if "--top" in args:
        top = int(args[args.index("--top") + 1])
    do_scan = ("--follow" not in args) or ("--scan" in args)
    do_follow = "--follow" in args
    now = datetime.now(timezone.utc)
    os.makedirs(REPORT_DIR, exist_ok=True)
    stamp = now.astimezone(CST).strftime("%Y-%m-%d")
    parts = []
    profiles = []
    if do_scan:
        profiles = scan(top)
        parts.append(render_scan(profiles, now))
        with open(os.path.join(REPORT_DIR, f"observer_{stamp}.json"), "w", encoding="utf-8") as fh:
            json.dump({"generated_utc": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "profiles": profiles}, fh, ensure_ascii=False, indent=1)
    new_rows = []
    if do_follow:
        new_rows = follow(now)
        parts.append(render_follow(new_rows, now))
    text = "\n\n".join(parts) + "\n"
    out_name = f"observer_{stamp}.md" if do_scan else f"observer_follow_{stamp}.md"
    with open(os.path.join(REPORT_DIR, out_name), "w", encoding="utf-8") as fh:
        fh.write(text)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
