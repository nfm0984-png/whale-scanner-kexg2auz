#!/usr/bin/env python3
"""Display-only line-move alerts for the Polymarket scanner.

Built from OrcaLayer whale-alerts already fetched in the full scan (and, when
rate limits allow, a small follow-up fetch of proven/smart wallets). Does not
change Golden / Ranked / Coming Up pick selection.
"""
from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone

PT = timezone(timedelta(hours=-8))
MIN_USD = 1000          # "big" bets; same floor Noel uses on the scanners
MAX_AGE_S = 12 * 3600   # surface the last 12 hours
MAX_ROWS = 40
FETCH_EVERY_S = 20 * 60  # light refresh: at most one extra whale-alerts pull / 20 min


def _pt(ts):
    if not ts:
        return ""
    return datetime.fromtimestamp(int(ts), PT).strftime("%a %b %-d · %-I:%M %p PT")


def _ago(ts, now):
    if not ts:
        return ""
    d = max(0, int(now) - int(ts))
    if d < 60:
        return "%ds ago" % d
    if d < 3600:
        return "%dm ago" % (d // 60)
    if d < 86400:
        return "%dh %dm ago" % (d // 3600, (d % 3600) // 60)
    return "%dd ago" % (d // 86400)


def _norm_w(w):
    return (w or "").strip().lower()


def _lens_sets(emb):
    lenses = emb.get("orcaLenses") or {}
    out = {"proven": set(), "smart": set()}
    for key in out:
        for item in lenses.get(key) or []:
            if isinstance(item, str):
                w = _norm_w(item)
            else:
                w = _norm_w((item or {}).get("wallet") or (item or {}).get("address"))
            if w.startswith("0x") and len(w) == 42:
                out[key].add(w)
    return out


def _is_proven_smart(buy, proven, smart):
    w = _norm_w(buy.get("wallet"))
    if w in proven or w in smart:
        return True
    oc = buy.get("orca") or {}
    if oc.get("proven") or oc.get("smart"):
        return True
    # Skill / Golden whales are the same quality band the site already highlights.
    if buy.get("skill") or buy.get("golden"):
        return True
    return False


def _kalshi_of(buy):
    k = buy.get("kalshi") if isinstance(buy.get("kalshi"), dict) else {}
    if not k:
        if buy.get("kPrice") is not None or buy.get("kAct") or buy.get("kContract"):
            k = {
                "status": "ok" if buy.get("kPrice") is not None or buy.get("kContract") else None,
                "action": buy.get("kAct"),
                "price": buy.get("kPrice"),
                "contract": buy.get("kContract"),
                "ticker": buy.get("kTicker") or buy.get("ticker"),
                "why": buy.get("kWhy"),
            }
    status = (k.get("status") or "")
    price = k.get("price")
    ticker = k.get("ticker") or k.get("contract")
    ok = status == "ok" or (price is not None and ticker)
    return {
        "ok": bool(ok),
        "action": k.get("action"),
        "price": price,
        "ticker": ticker,
        "contract": k.get("contract") or ticker,
        "why": k.get("why") if not ok else None,
    }


def _row(buy, now, lens):
    k = _kalshi_of(buy)
    ts = int(buy.get("ts") or buy.get("firstTs") or 0)
    game = buy.get("game") if isinstance(buy.get("game"), dict) else {}
    return {
        "id": "%s|%s|%s|%s" % (_norm_w(buy.get("wallet")), buy.get("cid") or "", buy.get("side") or "", ts),
        "ts": ts,
        "at": _pt(ts),
        "fresh": _ago(ts, now),
        "name": buy.get("name") or ((buy.get("wallet") or "")[:8] + "…"),
        "wallet": _norm_w(buy.get("wallet")),
        "lens": lens,
        "usd": int(round(float(buy.get("usd") or 0))),
        "side": buy.get("side") or "",
        "label": buy.get("label") or buy.get("q") or "",
        "question": buy.get("q") or "",
        "league": (buy.get("league") or "").upper(),
        "kind": buy.get("kind") or "",
        "entry": buy.get("price"),
        "polyNow": buy.get("now"),
        "game": game.get("name") or buy.get("gName") or "",
        "startTs": buy.get("startTs"),
        "kalshi": k,
        "fills": int(buy.get("fills") or 1),
    }


def _lens_label(buy, proven, smart):
    w = _norm_w(buy.get("wallet"))
    tags = []
    if w in proven or (buy.get("orca") or {}).get("proven"):
        tags.append("Proven")
    if w in smart or (buy.get("orca") or {}).get("smart"):
        tags.append("Smart")
    if buy.get("golden") and "Proven" not in tags:
        tags.append("Golden")
    if buy.get("skill") and "Proven" not in tags and "Smart" not in tags:
        tags.append("Skill")
    return " · ".join(tags) or "Tracked"


def build_from_buys(emb, now=None):
    """Pure filter of already-loaded buys. No network."""
    now = int(now or time.time())
    sets = _lens_sets(emb)
    proven, smart = sets["proven"], sets["smart"]
    out, seen = [], set()
    for buy in emb.get("buys") or []:
        if not _is_proven_smart(buy, proven, smart):
            continue
        try:
            usd = float(buy.get("usd") or 0)
        except (TypeError, ValueError):
            continue
        if usd < MIN_USD:
            continue
        ts = int(buy.get("ts") or buy.get("firstTs") or 0)
        if not ts or (now - ts) > MAX_AGE_S:
            continue
        if buy.get("hedged") or buy.get("twoSided"):
            continue
        row = _row(buy, now, _lens_label(buy, proven, smart))
        if row["id"] in seen:
            continue
        seen.add(row["id"])
        out.append(row)
    out.sort(key=lambda r: -int(r.get("ts") or 0))
    return out[:MAX_ROWS]


def _remaining():
    try:
        import orca as _orca
        raw = _orca.CALLS.get("last_remaining")
        return int(raw) if raw not in (None, "") else None
    except Exception:
        return None


def maybe_fetch_fresh(emb, now=None, force=False, log=print):
    """Optional extra whale-alerts pull for proven/smart wallets only.

    Skipped when a fetch ran in the last 20 minutes, when the last known
    remaining quota is 0, or when no API key is present. Never prints the key.
    """
    now = int(now or time.time())
    prev = emb.get("alerts") or {}
    last = int(prev.get("fetchedTs") or 0)
    if not force and last and (now - last) < FETCH_EVERY_S:
        return []
    rem = _remaining()
    if rem is not None and rem <= 2:
        log("alerts: skip fresh fetch (rate limit remaining=%s)" % rem)
        return []
    try:
        import orca as _orca
    except Exception as e:
        log("alerts: orca import failed (%s)" % type(e).__name__)
        return []
    if not getattr(_orca, "_K", None):
        return []
    sets = _lens_sets(emb)
    wallets = sorted(sets["proven"] | sets["smart"])
    if not wallets:
        return []
    fresh = []
    # Cap chunks so a light refresh never turns into a leaderboard crawl.
    for i in range(0, min(len(wallets), 150), 50):
        chunk = wallets[i:i + 50]
        ra = _orca.orca("/api/v2/whale-alerts", {
            "wallets": ",".join(chunk),
            "minutes": 180,
            "min_usd": MIN_USD,
            "limit": 200,
            "category": "SPORTS",
        }, units=1, tries=2, timeout=30, wait202=False)
        if not isinstance(ra, dict) or ra.get("_pending"):
            continue
        for r in ra.get("alerts") or []:
            tr, wh, mkt = r.get("trade") or {}, r.get("whale") or {}, r.get("market") or {}
            if (tr.get("action") or "").upper() != "BUY":
                continue
            try:
                usd = float(tr.get("usd_amount") or 0)
            except (TypeError, ValueError):
                continue
            if usd < MIN_USD:
                continue
            ts = r.get("timestamp") or r.get("ts")
            try:
                ts = int(ts)
            except (TypeError, ValueError):
                continue
            if now - ts > MAX_AGE_S:
                continue
            w = _norm_w(wh.get("wallet"))
            lens = "Proven" if w in sets["proven"] else ("Smart" if w in sets["smart"] else "Tracked")
            q = mkt.get("question") or mkt.get("title") or ""
            side = (tr.get("side") or "").lower()
            fresh.append({
                "ts": ts, "wallet": w, "name": wh.get("name") or (w[:8] + "…" if w else "whale"),
                "usd": usd, "side": side, "label": side.upper(), "q": q,
                "league": (mkt.get("league") or mkt.get("category") or "").upper(),
                "kind": mkt.get("kind") or "", "price": tr.get("price"), "now": None,
                "cid": mkt.get("condition_id") or mkt.get("id") or "",
                "kalshi": {}, "game": {"name": mkt.get("event") or ""},
                "startTs": None, "fills": 1, "orca": {"proven": w in sets["proven"], "smart": w in sets["smart"]},
                "golden": False, "skill": False,
            })
    log("alerts: fresh whale-alerts %d rows from %d proven/smart wallets (remaining=%s)" % (
        len(fresh), len(wallets), _remaining()))
    return fresh


def _merge(primary, extra, now, proven, smart):
    by_id = {r["id"]: r for r in primary}
    for buy in extra:
        if not _is_proven_smart(buy, proven, smart):
            continue
        row = _row(buy, now, _lens_label(buy, proven, smart))
        prev = by_id.get(row["id"])
        if prev is None or int(row.get("ts") or 0) >= int(prev.get("ts") or 0):
            # Keep a better Kalshi match if the existing row already has one.
            if prev and prev.get("kalshi", {}).get("ok") and not row.get("kalshi", {}).get("ok"):
                row["kalshi"] = prev["kalshi"]
            by_id[row["id"]] = row
    rows = sorted(by_id.values(), key=lambda r: -int(r.get("ts") or 0))
    return rows[:MAX_ROWS]


def refresh_kalshi_prices(rows, fetch_market):
    """Update matched Kalshi ask prices in place. fetch_market(ticker) -> market dict."""
    n = 0
    for r in rows:
        k = r.get("kalshi") or {}
        tk = k.get("ticker") or k.get("contract")
        if not tk or not k.get("ok"):
            continue
        try:
            m = fetch_market(tk) or {}
        except Exception:
            continue
        act = (k.get("action") or "").upper()
        key = "yes_ask_dollars" if "YES" in act else ("no_ask_dollars" if "NO" in act else None)
        if not key:
            continue
        try:
            px = float(m.get(key))
        except (TypeError, ValueError):
            continue
        k["price"] = round(px, 4)
        r["kalshi"] = k
        n += 1
    return n


def build(emb, now=None, fetch=False, force_fetch=False, log=print, kalshi_fetch=None):
    now = int(now or time.time())
    sets = _lens_sets(emb)
    rows = build_from_buys(emb, now)
    fetched_ts = int((emb.get("alerts") or {}).get("fetchedTs") or 0)
    if fetch:
        extra = maybe_fetch_fresh(emb, now, force=force_fetch, log=log)
        if extra:
            rows = _merge(rows, extra, now, sets["proven"], sets["smart"])
            fetched_ts = now
    if kalshi_fetch:
        try:
            refresh_kalshi_prices(rows, kalshi_fetch)
        except Exception as e:
            log("alerts: kalshi price refresh failed (%s)" % type(e).__name__)
    payload = {
        "updatedAt": _pt(now),
        "updatedTs": now,
        "fetchedTs": fetched_ts or int((emb.get("alerts") or {}).get("fetchedTs") or 0),
        "rule": "New $1,000+ sports buys by Orca Proven or Smart whales in the last 12 hours, from whale-alerts. Display only — does not change Golden or Ranked picks. Kalshi price is the live matched contract when we have one.",
        "count": len(rows),
        "alerts": rows,
    }
    emb["alerts"] = payload
    log("alerts: %d proven/smart $1k+ buys in the last 12h" % len(rows))
    return payload
