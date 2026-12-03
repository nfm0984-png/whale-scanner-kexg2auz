#!/usr/bin/env python3
"""Fast refresh trigger (Dec 3): poll OrcaLayer for new trades by tracked cappers and start a Precision
scan right away when one appears. Fallback for OrcaLayer webhooks, which need an always-on public
receiver (no free host could be set up from the bot's tools).

Runs once per light-refresh cycle (about every 5 minutes, 6 AM-midnight PT) from refresh_loop.sh.
* Cost: one /api/v2/whale-alerts call per 50 tracked wallets (4 for the top 200), no Polywhaler calls.
* Trigger: a BUY of $1,000+ on a sports market by a tracked wallet that was not seen before.
* Guard: at most one Precision dispatch every 15 minutes and 40 a day. Never changes pick logic;
  it only makes the next scan start sooner.
Needs WATCH_ORCA_KEY (OrcaLayer key) and GH_TOKEN (SCAN_DISPATCH_TOKEN, Actions write on
precision-scanner). Neither is ever printed.
"""
from __future__ import annotations

import json, os, subprocess, sys, time, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, ".cache", "pw", "trade_watch.json")
MIN_GAP = int(os.environ.get("WATCH_MIN_GAP_SECS", "900"))
MAX_DAY = int(os.environ.get("WATCH_MAX_PER_DAY", "40"))
MIN_USD = 1000


def _state():
    try:
        s = json.load(open(STATE))
    except Exception:
        s = {}
    day = time.strftime("%Y-%m-%d")
    if s.get("day") != day:
        s.update({"day": day, "dispatches": 0, "polls": 0, "calls": 0})
    s.setdefault("seen", [])
    return s


def _save(s):
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    s["seen"] = s["seen"][-3000:]
    json.dump(s, open(STATE, "w"), separators=(",", ":"))


def _alerts(key, wallets, minutes):
    h = {"Authorization": "Bearer " + key, "x-api-key": key, "Accept": "application/json", "User-Agent": "orca-scanner/1.0"}
    p = {"wallets": ",".join(wallets), "minutes": minutes, "min_usd": MIN_USD, "category": "SPORTS", "limit": 500}
    url = "https://orcalayer.com/api/v2/whale-alerts?" + urllib.parse.urlencode(p)
    with urllib.request.urlopen(urllib.request.Request(url, headers=h), timeout=45) as r:
        return (json.load(r) or {}).get("alerts") or []


def main():
    key = (os.environ.get("WATCH_ORCA_KEY") or "").strip()
    if not key:
        print("trade-watch: no OrcaLayer key; skipped")
        return 0
    try:
        tracked = list((json.load(open(os.path.join(HERE, "tracked_cappers.json"))).get("wallets") or {}).keys())
    except Exception:
        tracked = []
    if not tracked:
        print("trade-watch: no tracked wallets")
        return 0
    s = _state()
    first = not s.get("lastPoll")
    seen = set(s["seen"])
    new = []
    calls = 0
    for i in range(0, len(tracked), 50):
        try:
            calls += 1
            for a in _alerts(key, tracked[i:i + 50], 15):
                t = a.get("trade") or {}
                tx = t.get("tx_hash") or "%s:%s" % ((a.get("whale") or {}).get("wallet"), a.get("timestamp"))
                if tx in seen:
                    continue
                seen.add(tx)
                s["seen"].append(tx)
                if (t.get("action") or "").upper() == "BUY" and float(t.get("usd_amount") or 0) >= MIN_USD:
                    new.append({"name": (a.get("whale") or {}).get("name"), "usd": round(float(t.get("usd_amount") or 0)),
                                "q": (a.get("market") or {}).get("question"), "ts": a.get("timestamp")})
        except Exception as e:  # noqa: BLE001
            print("trade-watch: alerts error", type(e).__name__)
    now = time.time()
    s["lastPoll"], s["polls"], s["calls"] = int(now), s.get("polls", 0) + 1, s.get("calls", 0) + calls
    msg = "trade-watch: %d calls, %d new tracked $1k+ buys" % (calls, len(new))
    if first:
        msg += " (first poll: baseline only, no dispatch)"
    elif new:
        gap_ok = now - (s.get("lastDispatch") or 0) >= MIN_GAP
        day_ok = s.get("dispatches", 0) < MAX_DAY
        if gap_ok and day_ok and os.environ.get("GH_TOKEN"):
            r = subprocess.run(["gh", "workflow", "run", "Precision Scan", "--repo", "nfm0984-png/precision-scanner", "--ref", "main"],
                               capture_output=True, text=True, timeout=60)
            if r.returncode == 0:
                s["lastDispatch"], s["dispatches"] = int(now), s.get("dispatches", 0) + 1
                s["lastReason"] = new[:3]
                msg += "; started a Precision scan (%d today) for %s" % (s["dispatches"], ", ".join("%s $%s" % (x["name"], x["usd"]) for x in new[:3]))
            else:
                msg += "; Precision dispatch failed (rc %d)" % r.returncode
        else:
            msg += "; no dispatch (%s)" % ("gap < %d min" % (MIN_GAP // 60) if not gap_ok else "daily cap" if not day_ok else "no GH_TOKEN")
    _save(s)
    print(msg, flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
