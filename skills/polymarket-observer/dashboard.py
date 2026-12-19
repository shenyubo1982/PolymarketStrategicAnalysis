#!/usr/bin/env python3
"""Polymarket 观察筛选器 · 本地可视化监控台（只读）。

启动后开一个本地 HTTP 服务（默认 127.0.0.1:8765），后台线程持续采集：
  - 每 15 分钟轮转扫描一张排行榜（day/week/month/all × overall/sports/politics/crypto 共 16 张），
    刷新钱包画像与策略原型；
  - 每 25 秒轮询 watchlist 钱包的新成交，写入 observations.csv，并更新「最新成交」流；
  - 页面每 10 秒自动拉 /api/data 刷新，无需手动刷新。

用法:
  python3 -I dashboard.py                # 前台运行（Ctrl-C 停止）
  python3 -I dashboard.py --port 8765
  后台常驻: nohup python3 -I dashboard.py > dashboard.log 2>&1 &
"""
import json
import os
import sys
import threading
import time
import traceback
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import observe  # noqa: E402

CST = timezone(timedelta(hours=8))
DATA_FILE = os.path.join(HERE, "dashboard_data.json")
HTML_FILE = os.path.join(HERE, "index.html")

import csv  # noqa: E402

LOCK = threading.Lock()
STATE = {
    "generated_utc": None,
    "profiles": [],          # from observe.scan (latest full scan)
    "scan_started_utc": None,
    "scan_progress": {"boards_done": 0, "boards_total": 16, "wallets": 0},
    "watchlist": {},
    "new_trades": [],        # latest follow batch (new since previous poll)
    "trade_stream": [],      # rolling list of recent watchlist trades
    "ledger_totals": {},     # counts by key
    "counters": {"follow_polls": 0, "scan_cycles": 0, "errors": 0, "last_follow_utc": None},
    "signals": [],           # today's sports signal table (from sports-signal report)
}


def now_utc():
    return datetime.now(timezone.utc)


def iso(dt):
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path, default=None):
    try:
        with open(path, encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:  # noqa: BLE001
        return default


def save_state():
    with LOCK:
        payload = dict(STATE)
    tmp = DATA_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False)
    os.replace(tmp, DATA_FILE)


# ---------------- seed from previous observer report ----------------
def seed():
    rep = os.path.join(HERE, "reports")
    if not os.path.isdir(rep):
        return
    files = sorted(f for f in os.listdir(rep) if f.startswith("observer_") and f.endswith(".json"))
    if not files:
        return
    d = load_json(os.path.join(rep, files[-1])) or {}
    for p in d.get("profiles", []):
        # strip big fields from the seed
        p.setdefault("strategy", "no_data")
        p.setdefault("evidence", "")
    STATE["profiles"] = d.get("profiles", [])
    STATE["generated_utc"] = d.get("generated_utc") or iso(now_utc())
    wl = observe.load_watchlist()
    STATE["watchlist"] = {u: {"name": m.get("name") or u, "strategy": m.get("strategy") or "", "note": m.get("note") or ""}
                          for u, m in wl.items()}


def refresh_watchlist():
    wl = observe.load_watchlist()
    with LOCK:
        STATE["watchlist"] = {u: {"name": m.get("name") or u, "strategy": m.get("strategy") or "", "note": m.get("note") or ""}
                              for u, m in wl.items()}


# ---------------- collectors ----------------
BOARDS = [(p, c) for p in observe.PERIODS for c in observe.CATEGORIES]


def board_tick(period, category, top=30):
    rows = observe.leaderboard(period, category, top)
    with LOCK:
        known = {p["user_id"]: p for p in STATE["profiles"]}
    new = []
    for x in rows:
        uid = x.get("user_id")
        if uid and uid not in known:
            new.append(uid)
    return rows, new


def scan_wallet(uid, name, top=30):
    trades = observe.user_trades(uid, pages=2)
    p = observe.profile(uid, name, trades)
    p["strategy"], p["evidence"] = observe.classify(p)
    # fill board info from all boards (cheap: cached leaderboards are not kept; use best available)
    p.setdefault("boards", [])
    p.setdefault("board_rank", None)
    p.setdefault("board_pnl", 0.0)
    p.setdefault("board_volume", 0.0)
    return p


def scan_cycle(top=30):
    """Full 16-board scan, updating STATE['profiles'] wallet by wallet."""
    t0 = now_utc()
    STATE["scan_started_utc"] = iso(t0)
    seen, board = {}, {}
    idx = 0
    for period, cat in BOARDS:
        rows = observe.leaderboard(period, cat, top)
        for x in rows:
            uid = x.get("user_id")
            if not uid:
                continue
            board.setdefault(uid, {})[f"{period}/{cat}"] = x
            seen[uid] = str(x.get("user_name") or uid)
        idx += 1
        with LOCK:
            STATE["scan_progress"] = {"boards_done": idx, "boards_total": len(BOARDS), "wallets": len(seen)}
        save_state()
    with LOCK:
        old = {p["user_id"]: p for p in STATE["profiles"]}
    # merge board metadata
    profs = []
    for i, (uid, name) in enumerate(seen.items()):
        b = board.get(uid, {})
        best = None
        for k in ("month/overall", "week/overall", "day/overall", "all/overall"):
            if k in b:
                best = b[k]
                break
        if best is None and b:
            best = next(iter(b.values()))
        prev = old.get(uid)
        if prev is not None and prev.get("trades", 0) > 0:
            p = dict(prev)
        else:
            trades = observe.user_trades(uid, pages=2)
            p = observe.profile(uid, name, trades)
            p["strategy"], p["evidence"] = observe.classify(p)
        if best:
            p["board_rank"] = best.get("rank")
            p["board_pnl"] = round(best.get("pnl") or 0.0, 2)
            p["board_volume"] = round(best.get("volume") or 0.0, 2)
        p["boards"] = sorted(b.keys())
        profs.append(p)
        if i % 10 == 0:
            with LOCK:
                STATE["profiles"] = profs + [v for k, v in old.items() if k not in seen]
                STATE["generated_utc"] = iso(now_utc())
    with LOCK:
        STATE["profiles"] = profs
        STATE["generated_utc"] = iso(now_utc())
        STATE["counters"]["scan_cycles"] += 1
    save_state()


def follow_once():
    rows = observe.follow(now_utc())
    with LOCK:
        STATE["counters"]["follow_polls"] += 1
        STATE["counters"]["last_follow_utc"] = iso(now_utc())
        if rows:
            STATE["new_trades"] = rows[:60]
            stream = list(STATE.get("trade_stream") or [])
            for r in rows:
                r2 = dict(r)
                r2["time_cst"] = datetime.fromtimestamp(int(r["ts"]), CST).strftime("%m-%d %H:%M:%S")
                stream.append(r2)
            STATE["trade_stream"] = stream[-300:]
        # ledger totals
        tot = {"trades": 0, "usd": 0.0, "by_wallet": {}}
        try:
            if os.path.exists(observe.OBS_LEDGER):
                with open(observe.OBS_LEDGER, encoding="utf-8") as fh:
                    for r in csv.DictReader(fh):
                        tot["trades"] += 1
                        try:
                            tot["usd"] += float(r.get("usd") or 0)
                        except Exception:  # noqa: BLE001
                            pass
                        w = r.get("name") or r.get("wallet") or "?"
                        tot["by_wallet"][w] = tot["by_wallet"].get(w, 0) + 1
        except Exception:  # noqa: BLE001
            pass
        STATE["ledger_totals"] = tot
    save_state()


def load_signals():
    """Read today's sports-signal report (if any) for the signal panel."""
    rep = os.path.join(os.path.dirname(HERE), "sports-signal", "reports")
    if not os.path.isdir(rep):
        return []
    files = sorted(f for f in os.listdir(rep) if f.startswith("signals_") and f.endswith(".md"))
    if not files:
        return []
    out = []
    with open(os.path.join(rep, files[-1]), encoding="utf-8") as fh:
        for line in fh:
            if line.startswith("|") and not line.startswith("|---") and "盘口" not in line and "规格" not in line:
                cells = [c.strip() for c in line.strip().strip("|").split("|")]
                if len(cells) >= 12 and cells[0].isdigit():
                    out.append({
                        "n": cells[0], "end_cst": cells[1], "hours": cells[2], "kind": cells[3],
                        "event": cells[4], "market": cells[5], "outcome": cells[6],
                        "bid": cells[7], "ask": cells[8], "mid": cells[9],
                        "vol24": cells[10], "vol": cells[11],
                    })
    return out


def collector_loop(follow_every=25.0, scan_every_h=4.0, top=30):
    last_scan = 0.0
    while True:
        try:
            STATE["signals"] = load_signals()
            t0 = time.time()
            if t0 - last_scan > scan_every_h * 3600 or STATE["counters"]["scan_cycles"] == 0:
                refresh_watchlist()
                scan_cycle(top=top)
                last_scan = time.time()
            follow_once()
        except Exception:  # noqa: BLE001
            with LOCK:
                STATE["counters"]["errors"] += 1
            traceback.print_exc()
        time.sleep(follow_every)


# ---------------- HTTP ----------------
class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):  # quiet
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        path = urlparse(self.path).path
        if path in ("/", "/index.html"):
            try:
                with open(HTML_FILE, "rb") as fh:
                    self._send(200, fh.read(), "text/html; charset=utf-8")
            except Exception:  # noqa: BLE001
                self._send(500, b"index.html missing", "text/plain")
        elif path == "/api/data":
            with LOCK:
                payload = dict(STATE)
                payload["server_now_utc"] = iso(now_utc())
                body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")
        elif path == "/api/refresh":
            threading.Thread(target=follow_once, daemon=True).start()
            self._send(200, b'{"ok":true}', "application/json")
        elif path == "/health":
            self._send(200, b"ok", "text/plain")
        else:
            self._send(404, b"not found", "text/plain")


def main():
    port = 8765
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    seed()
    save_state()
    t = threading.Thread(target=collector_loop, daemon=True)
    t.start()
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"[dashboard] http://127.0.0.1:{port}  (Ctrl-C to stop)", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("[dashboard] stopped", flush=True)


if __name__ == "__main__":
    main()
