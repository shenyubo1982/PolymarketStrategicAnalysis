#!/usr/bin/env python3
"""Polymarket 体育 0.60–0.80 每日信号表.

规则（来自已结算非天气市场的 endDate 锚定回测）:
  - 体育盘口（sports / games 标签，或事件带 gameId / sport 字段）
  - 中间价 mid = (bestBid + bestAsk) / 2 落在 [0.60, 0.80]
  - 距 endDate 0–84 小时
  - 总成交量 volumeNum >= 20000
  信号方向: 买入 YES（下表“选项”列为 outcomes[0]），按 ask 限价。

数据源: Polymarket Gamma API（只读）。
台账: 同目录 ledger.csv，记录首次出现时的报价，之后回填结算结果。

用法:
  python3 -I signal.py            # 打印今日信号表（Markdown）并更新台账
  python3 -I signal.py --no-ledger  # 只打印，不读写台账
"""
import csv
import gzip
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
LEDGER = os.path.join(HERE, "ledger.csv")
REPORT_DIR = os.path.join(HERE, "reports")

CST = timezone(timedelta(hours=8))
BAND_LO, BAND_HI = 0.60, 0.80
MAX_HOURS = 84.0
MIN_VOLUME = 20000.0
GAMMA = "https://gamma-api.polymarket.com"

LEDGER_FIELDS = [
    "first_seen_utc", "market_id", "slug", "event_slug", "question", "outcome",
    "bid", "ask", "mid", "end_utc", "hours_to_end", "vol_total", "vol_24h",
    "url", "status", "result", "exit", "roi_pct", "resolved_utc",
]


def _get_json(url, tries=3):
    last = None
    for i in range(tries):
        try:
            req = urllib.request.Request(
                url,
                headers={
                    "Accept": "application/json",
                    "Accept-Encoding": "gzip",
                    "User-Agent": "sports-signal/1.0",
                },
            )
            with urllib.request.urlopen(req, timeout=45) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return json.loads(raw)
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(1.0 + i)
    print(f"[warn] GET failed: {url} ({last})", file=sys.stderr)
    return None


def fetch_active_events(max_pages=21):
    """Active, not-closed events ordered by 24h volume."""
    events, seen = [], set()
    for page in range(max_pages):
        url = (
            f"{GAMMA}/events?active=true&closed=false&limit=100"
            f"&offset={page * 100}&order=volume24hr&ascending=false"
        )
        batch = _get_json(url)
        if not isinstance(batch, list) or not batch:
            break
        for e in batch:
            if e.get("id") not in seen:
                seen.add(e.get("id"))
                events.append(e)
        if len(batch) < 100:
            break
    return events


def is_sports_event(e):
    if e.get("sport") or e.get("gameId"):
        return True
    tags = {t.get("slug") for t in (e.get("tags") or []) if isinstance(t, dict)}
    return bool(tags & {"sports", "games"})


def market_kind(q):
    ql = (q or "").lower()
    if "spread:" in ql:
        return "让分"
    if "o/u" in ql or "over/under" in ql:
        return "大小分"
    if "exact score" in ql:
        return "比分"
    if "to advance" in ql or "advance to" in ql:
        return "晋级"
    if ql.startswith("will ") and " win" in ql:
        return "胜负"
    return "其他"


def parse_dt(s):
    try:
        return datetime.strptime(s, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except Exception:  # noqa: BLE001
        return None


def fnum(x):
    try:
        return float(x)
    except Exception:  # noqa: BLE001
        return None


def scan(now):
    events = fetch_active_events()
    rows = []
    for e in events:
        if not is_sports_event(e):
            continue
        for m in e.get("markets") or []:
            if not (m.get("active") and not m.get("closed")
                    and m.get("acceptingOrders") and m.get("enableOrderBook")):
                continue
            bid = fnum(m.get("bestBid"))
            ask = fnum(m.get("bestAsk"))
            if bid is None or ask is None:
                continue
            mid = (bid + ask) / 2.0
            if not (BAND_LO <= mid <= BAND_HI):
                continue
            end = parse_dt(m.get("endDate") or "")
            if end is None:
                continue
            hours = (end - now).total_seconds() / 3600.0
            if not (0 < hours <= MAX_HOURS):
                continue
            vol = fnum(m.get("volumeNum")) or 0.0
            if vol < MIN_VOLUME:
                continue
            try:
                outcomes = json.loads(m.get("outcomes") or "[]")
            except Exception:  # noqa: BLE001
                outcomes = []
            outcome = outcomes[0] if outcomes else "Yes"
            q = m.get("question") or ""
            slug = m.get("slug") or ""
            rows.append({
                "market_id": str(m.get("id")),
                "slug": slug,
                "event_slug": e.get("slug") or "",
                "event_title": e.get("title") or "",
                "question": q,
                "outcome": outcome,
                "kind": market_kind(q),
                "bid": bid, "ask": ask, "mid": mid,
                "end": end, "hours": hours,
                "vol": vol,
                "vol24": fnum(m.get("volume24h")) or fnum(m.get("volume24hr")) or 0.0,
                "url": f"https://polymarket.com/market/{slug}",
            })
    # de-dupe by market id, soonest first
    seen, out = set(), []
    for r in sorted(rows, key=lambda x: (x["end"], -x["vol"])):
        if r["market_id"] in seen:
            continue
        seen.add(r["market_id"])
        out.append(r)
    return out


def _read_ledger():
    if not os.path.exists(LEDGER):
        return []
    with open(LEDGER, newline="", encoding="utf-8") as f:
        return list(csv.DictReader(f))


def _write_ledger(rows):
    with open(LEDGER, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=LEDGER_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, "") for k in LEDGER_FIELDS})


def update_ledger(rows, now):
    """Append new signals (first seen), then settle matured ones."""
    led = _read_ledger()
    have = {r["market_id"] for r in led}
    iso = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    added = 0
    for r in rows:
        if r["market_id"] in have:
            continue
        led.append({
            "first_seen_utc": iso, "market_id": r["market_id"], "slug": r["slug"],
            "event_slug": r["event_slug"], "question": r["question"], "outcome": r["outcome"],
            "bid": f"{r['bid']:.4f}", "ask": f"{r['ask']:.4f}", "mid": f"{r['mid']:.4f}",
            "end_utc": r["end"].strftime("%Y-%m-%dT%H:%M:%SZ"),
            "hours_to_end": f"{r['hours']:.2f}",
            "vol_total": f"{r['vol']:.0f}", "vol_24h": f"{r['vol24']:.0f}",
            "url": r["url"], "status": "open", "result": "", "exit": "", "roi_pct": "",
            "resolved_utc": "",
        })
        added += 1
    # settle: past endDate and still open; gamma `closed` + final outcomePrices confirm
    for r in led:
        if r.get("status") != "open":
            continue
        end = parse_dt(r.get("end_utc") or "")
        if end is None or now < end:
            continue
        data = _get_json(f"{GAMMA}/markets?slug={r['slug']}&closed=true", tries=2)
        if not isinstance(data, list) or not data:
            continue
        m = data[0]
        if not m.get("closed"):
            continue
        try:
            op = [float(x) for x in json.loads(m.get("outcomePrices") or "[]")]
        except Exception:  # noqa: BLE001
            continue
        if len(op) < 2 or not ({round(op[0]), round(op[1])} <= {0, 1} and abs(op[0] - op[1]) > 0.5):
            continue
        won = op[0] > 0.5
        try:
            ask = float(r.get("ask") or 0)
        except Exception:  # noqa: BLE001
            ask = 0.0
        r["status"] = "settled"
        r["result"] = "WIN" if won else "LOSS"
        r["exit"] = "1" if won else "0"
        r["roi_pct"] = f"{((1.0 if won else 0.0) - ask) / ask * 100:.1f}" if ask > 0 else ""
        r["resolved_utc"] = now.strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_ledger(led)
    return led, added


def ledger_stats(led):
    s = [r for r in led if r.get("status") == "settled" and r.get("roi_pct")]
    if not s:
        return None
    n = len(s)
    wins = sum(1 for r in s if r.get("result") == "WIN")
    roi = sum(float(r["roi_pct"]) for r in s) / n
    return n, wins, wins / n * 100, roi


def fmt_cst(dt):
    return dt.astimezone(CST).strftime("%m-%d %H:%M")


def render(rows, now, stats, added):
    lines = []
    lines.append(f"# 体育 0.60–0.80 每日信号表 · {now.astimezone(CST).strftime('%Y-%m-%d %H:%M')} CST")
    lines.append("")
    lines.append(
        f"规则：体育盘口 · 中间价 0.60–0.80 · 距截止 0–84 小时 · 总成交量 ≥ $20,000。"
        f"方向：买 YES（“选项”列），按 ask 限价。")
    lines.append("")
    if not rows:
        lines.append("**今日无符合条件的信号。**")
    else:
        lines.append("| # | 截止 CST | 剩余h | 类型 | 赛事 | 盘口 | 选项 | bid | ask | mid | 24h量$ | 总量$ | 链接 |")
        lines.append("|---:|---|---:|---|---|---|---|---:|---:|---:|---:|---:|---|")
        for i, r in enumerate(rows, 1):
            lines.append(
                f"| {i} | {fmt_cst(r['end'])} | {r['hours']:.1f} | {r['kind']} | "
                f"{r['event_title'][:28]} | {r['question'][:52]} | {r['outcome'][:14]} | "
                f"{r['bid']:.3f} | {r['ask']:.3f} | {r['mid']:.3f} | "
                f"{r['vol24']:,.0f} | {r['vol']:,.0f} | [链接]({r['url']}) |")
    lines.append("")
    lines.append(f"今日信号：{len(rows)} 条；台账新增：{added} 条。")
    if stats:
        n, w, wr, roi = stats
        lines.append(f"台账已结算：{n} 条，胜率 {wr:.1f}%，平均 ROI {roi:+.1f}%（按首次信号 ask 价）。")
    else:
        lines.append("台账已结算：0 条。")
    lines.append("")
    lines.append("> 仅为信号记录，不构成投资建议。")
    return "\n".join(lines) + "\n"


def main():
    use_ledger = "--no-ledger" not in sys.argv
    now = datetime.now(timezone.utc)
    rows = scan(now)
    stats, added = None, 0
    if use_ledger:
        led, added = update_ledger(rows, now)
        stats = ledger_stats(led)
    text = render(rows, now, stats, added)
    os.makedirs(REPORT_DIR, exist_ok=True)
    with open(os.path.join(REPORT_DIR, f"signals_{now.astimezone(CST).strftime('%Y-%m-%d')}.md"),
              "w", encoding="utf-8") as f:
        f.write(text)
    sys.stdout.write(text)


if __name__ == "__main__":
    main()
