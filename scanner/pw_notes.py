"""Display-only notes for the Polymarket scanner page (Dec 3 upgrades). Never changes which picks show
or their order; the page reads emb['pwNotes'] as badges only.

* sm:    Polywhaler Smart Money score (v4, sports=only board) per backer wallet -> [score, tier]
* cl:    Polywhaler coordinated-wallet clusters, only for backer wallets that share a cluster with
         another backer -> [cluster index]. The page flags a "Capper ring" when 2+ backers of one
         pick share an index.
* finds: OrcaLayer screener sports wallets with a proven record that the scanner does not track
         yet -> [resolved, win %, ROI %, profit]. Badge only; never added to the pick pool.
* px:    Polymarket price now for a Kalshi ticker|action (from this scan's own bets; no API call),
         so the page can say "Kalshi 3¢ cheaper".
Budget: Polywhaler calls go through polywhaler.py's daily guard (account usage check, 4,500/day hard
cap across both scanners, 150/day for this scanner). Single-wallet lookups only on full scans.
"""
from __future__ import annotations

import json, os, sys, time, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
os.environ.setdefault("POLYWHALER_CACHE_DIR", os.path.join(HERE, ".cache", "pw"))
os.environ.setdefault("POLYWHALER_DAILY_BUDGET", "150")
os.environ.setdefault("POLYWHALER_RUN_MAX", "12")
sys.path.insert(0, HERE)
import polywhaler as pw  # noqa: E402

SCREENER = {"category": "SPORTS", "min_category_pct": 60, "active_days": 14, "min_resolved": 100, "min_win_rate": 55,
            "min_roi": 5, "min_pnl": 50000, "smart_only": "true", "exclude_farmers": "true", "exclude_bots": "true",
            "sort": "pnl", "limit": 100}
LOOKUPS_PER_SCAN = 8


def _screener():
    """OrcaLayer screener, cached 24 h in the same Actions cache dir (1 Orca call a day)."""
    path = os.path.join(pw.CACHE_DIR, "screener.json")
    try:
        c = json.load(open(path))
        if time.time() - c.get("t", 0) < 86400:
            return c.get("d") or {}
    except Exception:
        pass
    try:
        from orca import orca
        d = orca("/api/v2/business/screener", SCREENER, tries=2, timeout=60) or {}
    except Exception:
        d = {}
    if d.get("wallets"):
        os.makedirs(pw.CACHE_DIR, exist_ok=True)
        json.dump({"t": time.time(), "d": d}, open(path, "w"))
    return d


def _lists(emb):
    for k in ("signals", "fun", "poly", "glue", "props", "longshots", "biggest", "upcoming"):
        for p in emb.get(k) or []:
            yield p


def backer_wallets(emb):
    ws = {}
    for g in emb.get("comingUp") or []:
        if not isinstance(g, dict):
            continue
        for m in g.get("markets") or []:
            for s in m.get("sides") or []:
                for b in s.get("backers") or []:
                    w = (b.get("wallet") or "").lower()
                    if w:
                        ws[w] = max(ws.get(w, 0), float(b.get("cost") or 0))
    for p in _lists(emb):
        for b in p.get("backers") or []:
            w = (b.get("wallet") or "").lower()
            if w:
                ws[w] = max(ws.get(w, 0), float(b.get("cost") or 0))
    return ws


def price_map(emb):
    px = {}
    for b in emb.get("bets") or []:
        k = b.get("kalshi") or {}
        if k.get("ticker") and b.get("now") is not None:
            px["%s|%s" % (k["ticker"], k.get("action") or "")] = round(float(b["now"]), 3)
    for p in _lists(emb):
        k = p.get("kalshi") or {}
        if k.get("ticker") and p.get("price") is not None:
            px.setdefault("%s|%s" % (k["ticker"], k.get("action") or ""), round(float(p["price"]), 3))
    return px


def annotate(emb, full_scan=False):
    t0 = time.time()
    ws = backer_wallets(emb)
    tracked = {w.lower() for w in ((json.load(open(os.path.join(HERE, "tracked_cappers.json"))).get("wallets") or {}) if os.path.exists(os.path.join(HERE, "tracked_cappers.json")) else {})}
    tracked |= {(x.get("wallet") or "").lower() for x in ((emb.get("capperHistory") or {}).get("cappers") or []) if isinstance(x, dict)}
    out = {"v": 4, "ts": int(time.time()), "sm": {}, "cl": {}, "finds": {}, "findList": [], "px": price_map(emb)}
    if pw.available():
        board = pw.smart_board(pages=3)
        by_w = pw.clusters(pages=3)
        look = 0
        for w, cost in sorted(ws.items(), key=lambda x: -x[1]):
            sm = board.get(w)
            if sm is None and full_scan and look < LOOKUPS_PER_SCAN and cost >= 1000:
                look += 1
                sm = pw.wallet_score(w)
            if sm and sm.get("score") is not None:
                out["sm"][w] = [round(sm["score"]), sm.get("tier")]
        # clusters shared by 2+ backer wallets
        cnt = {}
        for w in ws:
            for c in by_w.get(w, []):
                cnt.setdefault(c["id"], set()).add(w)
        shared = {cid: idx for idx, cid in enumerate(sorted(k for k, v in cnt.items() if len(v) >= 2))}
        for cid, idx in shared.items():
            for w in cnt[cid]:
                out["cl"].setdefault(w, []).append(idx)
        out["lookups"] = look
    d = _screener()
    for x in d.get("wallets") or []:
        w = (x.get("wallet") or "").lower()
        if not w or w in tracked or float((x.get("category_mix_pct") or {}).get("esports") or 0) > 15:
            continue
        out["finds"][w] = [x.get("resolved_markets"), x.get("win_rate_pct"), x.get("roi_pct"), round(float(x.get("pnl_usd") or 0))]
        out["findList"].append({"wallet": w, "name": x.get("display_name"), "resolved": x.get("resolved_markets"), "wr": x.get("win_rate_pct"),
                                "roi": x.get("roi_pct"), "pnl": x.get("pnl_usd"), "backingNow": w in ws})
    # carry forward the last notes when this run had no key/budget (e.g. an older job without the secret)
    prev = emb.get("pwNotes") or {}
    for k in ("sm", "cl"):
        if not out[k] and prev.get(k) and not pw.available():
            out[k] = prev[k]
    if not out["finds"] and prev.get("finds"):
        out["finds"], out["findList"] = prev["finds"], prev.get("findList") or []
    pw.save()
    out["stats"] = pw.stats()
    out["secs"] = round(time.time() - t0, 1)
    emb["pwNotes"] = out
    print("pwNotes", json.dumps({"sm": len(out["sm"]), "ringWallets": len(out["cl"]), "finds": len(out["finds"]),
                                 "findsBackingNow": sum(1 for x in out["findList"] if x["backingNow"]), "px": len(out["px"]),
                                 "lookups": out.get("lookups"), "polywhaler": out["stats"], "secs": out["secs"]}), flush=True)
    return out


def safe_annotate(emb, full_scan=False):
    try:
        return annotate(emb, full_scan)
    except Exception as e:  # noqa: BLE001  notes must never break a scan or refresh
        import traceback
        traceback.print_exc()
        print("pwNotes failed:", type(e).__name__, flush=True)
        return None
