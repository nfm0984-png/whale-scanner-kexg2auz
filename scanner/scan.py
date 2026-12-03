#!/usr/bin/env python3
"""OrcaLayer whale scanner (snapshot). Whale data: OrcaLayer API only. Kalshi: contract match + price. ESPN: schedule/scores.
Usage: python3 scan.py [--cappers 200 (any positive integer)] [--min 1000]
Whales = top N sports whales by all-time P&L (OrcaLayer /api/v2/whales/leaderboard?sort=pnl; pnl-leaderboard only supports window=7|30), processed #1 first."""
import json, time, math, re, sys, os, argparse, urllib.request, collections, datetime as dt, hashlib
from concurrent.futures import ThreadPoolExecutor
from orca import orca, CALLS
HERE = os.path.dirname(os.path.abspath(__file__))
ap = argparse.ArgumentParser(); ap.add_argument('--cappers', type=int, default=200); ap.add_argument('--min', type=float, default=1000)
ap.add_argument('--markets', type=int, default=60); ap.add_argument('--wallets', type=int, default=2)
ap.add_argument('--tiered', action='store_true', help='hourly tiered scan: reuse the last discovery roster instead of walking the leaderboards (capper_tiers.py)')
A = ap.parse_args()
if A.cappers < 1: sys.exit('--cappers must be a positive integer')  # presets 20/40/60/80/100/200/400 or any custom number; default 200
T0 = time.time(); NOW = int(T0)
PT = dt.timezone(dt.timedelta(hours=-8))
def pt(ts): return dt.datetime.fromtimestamp(ts, PT).strftime('%a %b %-d · %-I:%M %p PT')
ESPORTS = ('cs2', 'dota2', 'lol', 'val', 'r6siege', 'rl', 'cod', 'ow', 'mlbb', 'hok', 'kog', 'sc2', 'apex', 'pubg', 'fortnite')
def pub(url):
    for i in range(4):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'orca-scanner/1.0'}), timeout=30) as r: return json.load(r)
        except Exception: time.sleep(2 * (i + 1))
    return None
# ---------- 1. Whale universe: top N SPORTS whales ranked by ALL-TIME P&L, processed in rank order (#1 first) ----------
# Verified 2026-11-12: /api/v2/business/pnl-leaderboard only accepts window=7 or 30 (window=all/0/90/365/9999 -> 400/422; omit window defaults to 7).
# All-time realized P&L is GET /api/v2/whales/leaderboard?sort=pnl&filter=all (same ranking as /api/leaderboard?period=All Time).
# Walk from all-time #1 down; open positions are loaded 20 wallets at a time in that order.
# A wallet counts as a sports whale when >= 50% of its open position cost is in SPORTS markets.
# 30-day P&L is fetched once afterwards (cheap: pnl-leaderboard window=30) as secondary info only.
cappers, POS = {}, {}
LB = dict(endpoint='/api/v2/whales/leaderboard', params='sort=pnl, filter=all (all-time P&L)', asOf=None, start=None, end='all-time', scanned=0, skippedNonSports=0, skippedNoPositions=0, deepestRank=0, pendingRetried=0, unavailable=0)
def fetch_pos(ws, wait):
    d = orca('/api/v2/wallets/positions', body={'wallets': ws}, tries=2 if wait else 1, timeout=60, wait202=wait)
    if d is None or d.get('_pending'): return None
    return {(x.get('wallet') or '').lower(): ((x.get('data') or {}).get('positions') or []) for x in d.get('results', []) if x.get('status') == 'ok'}
def lb_rows(raw, offset):
    out = []
    for i, r in enumerate(raw):
        res = r.get('resolved_markets') or 0; won = r.get('wins') or r.get('resolved_won') or 0
        wr = r.get('win_rate')
        if wr is None and res: wr = round(100 * won / res, 1)
        out.append(dict(rank=offset + i + 1, wallet=r['wallet'], name=r.get('name') or r.get('display_name'),
                        pnl_usd=r.get('total_pnl') if r.get('total_pnl') is not None else r.get('pnl_usd'),
                        volume_usd=r.get('total_volume') if r.get('total_volume') is not None else r.get('volume_usd'),
                        trades=r.get('total_trades') or r.get('trades'), resolved_markets=res, resolved_won=won,
                        win_rate=wr, profit_factor=r.get('profit_factor'), skill_badge=r.get('skill_badge'),
                        skill_edge_cents=r.get('skill_edge_cents'), market_win_rate=r.get('market_win_rate'),
                        last_trade_ts=r.get('last_trade_ts'), avg_entry_price=r.get('avg_entry_price')))
    return out
CAND, PENDING = [], []
def classify(r, ps):
    LB['scanned'] += 1
    ps = [p for p in ps if not p.get('closed')]
    tot = sum(p.get('cost') or p.get('initial_value') or 0 for p in ps)
    sp = sum(p.get('cost') or p.get('initial_value') or 0 for p in ps if p.get('category') == 'SPORTS')
    if not ps or tot <= 0: LB['skippedNoPositions'] += 1; return
    # Orca Proven wallets with any open sports positions stay in the pool even if
    # sports is under 50% of their book, so they are not crowded out as "non-sports".
    if sp / tot < 0.5:
        if (r.get('src') == 'orca-proven') and sp > 0:
            CAND.append((r, ps, round(100 * sp / tot, 1)))
            return
        LB['skippedNonSports'] += 1
        return
    CAND.append((r, ps, round(100 * sp / tot, 1)))
# Dec 3: position batches run 8 at a time (OrcaLayer Premium allows 600 calls/min). Same chunks, same order of
# classification, same stop rule (stop once N sports whales are found); only the waiting is overlapped.
WAVE = 8
def _walk_chunks(chunks, label):
    for k in range(0, len(chunks), WAVE):
        if len(CAND) >= A.cappers: return
        wave = chunks[k:k + WAVE]; _t = time.time()
        with ThreadPoolExecutor(max_workers=WAVE) as _ex:
            res = list(_ex.map(lambda ch: fetch_pos([r['wallet'] for r in ch], False), wave))
        for chunk, got in zip(wave, res):
            if len(CAND) >= A.cappers: return
            if got is None: PENDING.append(chunk); print(f"  {label(chunk)}: OrcaLayer still computing, will retry", flush=True); continue
            for r in chunk: classify(r, got.get(r['wallet'].lower(), []))
        print(f"  {label(wave[0])} .. {label(wave[-1])}: {len(wave)} batches in {time.time()-_t:.0f}s, sports whales so far {len(CAND)}", flush=True)
# ---- Capper pool (Noel, Nov 15 9 PM): all-time + monthly + weekly leaderboards, deduped; cappers already known to fail
# pick eligibility (14d/30d not green, all-time ROI < +5% or year down, market maker/bot, mostly non-Kalshi, 90c+ favorites) are skipped,
# known-eligible cappers are scanned first, then unknown (new) ones. Same positions calls as before; a few leaderboard calls more.
ELIG, POOL_STATS = {}, dict(sources={}, eligibleKnown=0, unknown=0, skippedIneligible=0, skipReasons={})
try:
    import capper_history as _chE
    for _c in _chE.summarize(_chE.load(), None, None):
        ELIG[(_c.get('wallet') or '').lower()] = [x for x in _chE.eligibility(_c) if x != 'Kalshi share unknown']
except Exception as _e:
    print('eligibility preload failed (scanning by leaderboard order):', _e, flush=True)
POOL, _seen = [], set()
def _pool_add(rows, src):
    n = 0
    for r in rows:
        w = (r.get('wallet') or '').lower()
        if not w or w in _seen: continue
        _seen.add(w); r['src'] = src; r['ord'] = len(POOL); POOL.append(r); n += 1
    POOL_STATS['sources'][src] = n
# OrcaLayer Pro core pool: every Sports Proven wallet first, then Smart / Copyable / Niche,
# then all-time sports PnL whales fill the remaining slots (Noel, Nov 25).
try:
    import orca_lenses as _ol_pool
    _ol_pool.refresh()
    def _lens_rows(name):
        out = []
        for i, w in enumerate((_ol_pool.state().get(name) or [])):
            w = (w or '').lower()
            if not w or _ol_pool.skip(w):
                continue
            out.append(dict(rank=i + 1, wallet=w, name=None, pnl_usd=None, volume_usd=None,
                            trades=None, resolved_markets=0, resolved_won=0, win_rate=None))
        return out
    _pool_add(_lens_rows('proven'), 'orca-proven')
    _pool_add(_lens_rows('smart'), 'orca-smart')
    _pool_add(_lens_rows('copyable'), 'orca-copyable')
    _pool_add(_lens_rows('niche'), 'orca-niche')
    print('orca lens pool: proven %d, smart %d, copyable %d, niche %d' % (
        POOL_STATS['sources'].get('orca-proven', 0), POOL_STATS['sources'].get('orca-smart', 0),
        POOL_STATS['sources'].get('orca-copyable', 0), POOL_STATS['sources'].get('orca-niche', 0)), flush=True)
except Exception as _e:
    print('orca lens pool failed (falling back to leaderboard order):', _e, flush=True)
# ---- Dec 3 rotating tiers (capper_tiers.py). --tiered reuses the last discovery roster (Tier 1 + Tier 2 rows exactly
# as the leaderboard walk built them, so rank/record fields and pool order are unchanged) plus recent $5k+ sports
# bettors already in the pool; it skips the ~200-call leaderboard walk. A missing or >36h roster falls back to the walk.
TIERS, _ct, TIER_STATS = None, None, {}
# Tier 1 core: Orca Proven lens + every capper already clearing the record floor + screener promotions (+ hot, below).
_T1 = {w for w, why in ELIG.items() if why == []}
try:
    _T1 |= {(w or '').lower() for w in (_ol_pool.state().get('proven') or []) if w and not _ol_pool.skip(w)}
except Exception:
    pass
try:
    import capper_tiers as _ct
    if A.tiered:
        TIERS = _ct.load()
        _T1 |= set(TIERS.get('promoted') or {})
        if not _ct.roster_fresh(TIERS):
            print('tiers: roster missing or older than 36h, running the full discovery walk', flush=True)
            TIERS = None
except Exception as _e:
    print('tiers: unavailable, running the full discovery walk:', _e, flush=True)
    TIERS = None
if TIERS is not None:
    _troster = [dict(r) for r in TIERS.get('roster') or []]
    _tset = {r['wallet'] for r in _troster}
    for r in _troster:
        if r['wallet'] not in _seen:
            _seen.add(r['wallet']); r.setdefault('src', 'all-time'); r['ord'] = len(POOL); POOL.append(r)
    POOL_STATS['sources']['roster'] = len(_troster)
    _hot = {}
    try:
        _hot = _ct.hot_wallets(orca)
    except Exception as _e:
        print('tiers: hot wallets failed:', _e, flush=True)
    _known = {p[0] for p in (TIERS.get('pool') or [])} | _tset | set(TIERS.get('promoted') or {})
    _hot_rows, _hot_q = [], 0
    for w, usd in sorted(_hot.items(), key=lambda kv: -kv[1]):
        if w in _seen: continue
        if w in _known:
            _hot_rows.append(dict(rank=None, wallet=w, name=None, pnl_usd=None, volume_usd=None, trades=None, resolved_markets=0, resolved_won=0, win_rate=None))
        elif not ELIG.get(w):
            TIERS['hotQueue'][w] = dict(ts=NOW, usd=round(usd)); _hot_q += 1
    _pool_add(_hot_rows, 'hot')
    _rot = [r for r in _ct.rotation_slice(TIERS, _seen) if not ELIG.get(r['wallet'])]
    for r in _rot:
        _seen.add(r['wallet']); r['ord'] = len(POOL); r['rot'] = True; POOL.append(r)
    POOL_STATS['sources']['rotation'] = len(_rot)
    TIERS['t1'] = sorted(_T1 | {r['wallet'] for r in _hot_rows})
    TIER_STATS = dict(roster=len(_troster), hot=len(_hot), hotKnown=len(_hot_rows), hotQueued=_hot_q, rotation=len(_rot), rotationInfo=TIERS.get('lastRotation'))
    print('tiers: roster %d, %d wallets with $5k+ sports buys in 4h (%d known added, %d queued for the next sweep), rotation %d pool wallets %s' % (
        len(_troster), len(_hot), len(_hot_rows), _hot_q, len(_rot), TIERS.get('lastRotation')), flush=True)
    try:
        _ct.save(TIERS)
    except Exception as _e:
        print('tiers: save failed:', _e, flush=True)
else:
    _rows_all = []
    for _o in range(0, 1000, 100):
        d = orca('/api/v2/whales/leaderboard', {'sort': 'pnl', 'filter': 'all', 'limit': 100, 'offset': _o, 'min_markets': 0})
        raw = (d or {}).get('whales') or []
        if not raw: break
        _rows_all += lb_rows(raw, _o)
        if len(raw) < 100: break
    _pool_add(_rows_all, 'all-time')
    for _win, _src in ((30, 'month'), (7, 'week')):
        _rw = []
        for _o in range(0, 1000, 500):
            dw = orca('/api/v2/business/pnl-leaderboard', {'window': _win, 'order': 'desc', 'limit': 500, 'offset': _o})
            rows_w = (dw or {}).get('rows') or []
            for r in rows_w:
                _rw.append(dict(rank=r.get('rank'), wallet=r.get('wallet'), name=r.get('name') or r.get('display_name'), pnl_usd=None, volume_usd=None,
                                trades=None, resolved_markets=r.get('resolved_markets') or 0, resolved_won=r.get('resolved_won') or 0, win_rate=None))
            if len(rows_w) < 500: break
        _pool_add(_rw, _src)
    # Polymarket sports-category boards (week / month / all-time PNL). Public Data API v2, deduped into the same pool.
    def _poly_sports_board(period, limit=400):
        rows, cursor = [], None
        while len(rows) < limit:
            if cursor:
                url = 'https://data-api.polymarket.com/v2/leaderboard?cursor=' + urllib.parse.quote(cursor)
            else:
                url = 'https://data-api.polymarket.com/v2/leaderboard?category=sports&time_period=' + period + '&sort_by=PNL&limit=' + str(min(200, limit - len(rows)))
            d = pub(url) or {}
            batch = d.get('data') or []
            if not batch:
                break
            for r in batch:
                w = (r.get('user_id') or '').lower()
                if not w:
                    continue
                rows.append(dict(rank=r.get('rank'), wallet=w, name=r.get('user_name'), pnl_usd=r.get('pnl'), volume_usd=r.get('volume'),
                                 trades=None, resolved_markets=0, resolved_won=0, win_rate=None))
            pag = d.get('pagination') or {}
            cursor = pag.get('next_cursor')
            if not pag.get('has_more') or not cursor:
                break
        return rows
    for _period, _src in (('all', 'sports-all'), ('month', 'sports-month'), ('week', 'sports-week')):
        try:
            _pool_add(_poly_sports_board(_period), _src)
        except Exception as _e:
            print('sports leaderboard', _src, 'failed:', _e, flush=True)
_LENS_PRIO = {'orca-proven': -4, 'orca-smart': -3, 'orca-copyable': -2, 'orca-niche': -1}
_ordered = []
for r in POOL:
    why = ELIG.get(r['wallet'].lower())
    src = str(r.get('src') or '')
    sports = src.startswith('sports')
    if why:
        POOL_STATS['skippedIneligible'] += 1
        for x in why: POOL_STATS['skipReasons'][x] = POOL_STATS['skipReasons'].get(x, 0) + 1
        continue
    if src in _LENS_PRIO:
        r['prio'] = _LENS_PRIO[src]
        if why is None: POOL_STATS['unknown'] += 1
        else: POOL_STATS['eligibleKnown'] += 1
    elif why is None:
        r['prio'] = 1 if sports else 2
        POOL_STATS['unknown'] += 1
    else:
        r['prio'] = 0
        POOL_STATS['eligibleKnown'] += 1
    _ordered.append(r)
_ordered.sort(key=lambda r: (bool(r.get('rot')), r['prio'], r['ord']))  # rotation rows (tiered only) fill after the roster
print(f"capper pool: {len(POOL)} leaderboard wallets {POOL_STATS['sources']}; {POOL_STATS['eligibleKnown']} known-eligible first, {POOL_STATS['unknown']} new/unknown, skipped {POOL_STATS['skippedIneligible']} known-ineligible {POOL_STATS['skipReasons']}", flush=True)
_pchunks = [_ordered[i:i + 20] for i in range(0, len(_ordered), 20)]
for chunk in _pchunks:
    if any(r.get('src') == 'all-time' for r in chunk): LB['deepestRank'] = max(LB['deepestRank'], max((r.get('rank') or 0) for r in chunk if r.get('src') == 'all-time'))
_pidx = {id(c): i * 20 for i, c in enumerate(_pchunks)}
_walk_chunks(_pchunks, lambda ch: f"pool {_pidx[id(ch)] + 1}-{_pidx[id(ch)] + len(ch)}")
# Fallback: keep walking the all-time leaderboard past rank 1000 if the pool did not fill N.
_off = 1000; _FB_ROWS = []
_lb_pages = {}  # Dec 3: leaderboard pages are prefetched 4 at a time; processed in the same order as before
def _lb_page(o): return orca('/api/v2/whales/leaderboard', {'sort': 'pnl', 'filter': 'all', 'limit': 100, 'offset': o, 'min_markets': 0})
while TIERS is None and len(CAND) < A.cappers and _off < 5000:
    if _off not in _lb_pages:
        _offs = [o for o in range(_off, min(_off + 400, 5000), 100)]
        with ThreadPoolExecutor(max_workers=4) as _ex:
            _lb_pages = dict(zip(_offs, _ex.map(_lb_page, _offs)))
    d = _lb_pages.pop(_off, None)
    raw = (d or {}).get('whales') or []
    if not raw: break
    rows = [r for r in lb_rows(raw, _off) if r['wallet'].lower() not in _seen]
    for r in rows: _seen.add(r['wallet'].lower()); r['src'] = 'all-time'; r['prio'] = 2; r['ord'] = 10 ** 6 + r['rank']
    _FB_ROWS += rows
    _off += len(raw)
    _fch = [rows[i:i + 20] for i in range(0, len(rows), 20)]
    if _fch and len(CAND) < A.cappers: LB['deepestRank'] = _fch[-1][-1]['rank']
    _walk_chunks(_fch, lambda ch: f"all-time ranks {ch[0]['rank']}-{ch[-1]['rank']}")
    if len(raw) < 100: break
for chunk in PENDING:  # higher-ranked wallets that were still being computed: retry (waiting this time), split if needed
    LB['pendingRetried'] += len(chunk)
    got = fetch_pos([r['wallet'] for r in chunk], True)
    if got is None:
        got = {}
        for j in range(0, len(chunk), 5):
            g2 = fetch_pos([r['wallet'] for r in chunk[j:j + 5]], True)
            if g2 is None: LB['unavailable'] += len(chunk[j:j + 5])
            else: got.update(g2)
    for r in chunk:
        if r['wallet'].lower() in got: classify(r, got[r['wallet'].lower()])
    print(f"  retried all-time ranks {chunk[0]['rank']}-{chunk[-1]['rank']}: sports whales so far {len(CAND)}", flush=True)
CAND.sort(key=lambda c_: (bool(c_[0].get('rot')), c_[0].get('prio', 2), c_[0].get('ord', 10 ** 7)))
# Keep every Orca Proven sports wallet that classified, then fill remaining slots up to --cappers.
_proven_c = [c for c in CAND if (c[0].get('src') == 'orca-proven')]
_rest_c = [c for c in CAND if c[0].get('src') != 'orca-proven']
_chosen = _proven_c + _rest_c[:max(0, A.cappers - len(_proven_c))]
print('scan pool selected: %d Orca Proven + %d others (cap %d)' % (len(_proven_c), len(_chosen) - len(_proven_c), A.cappers), flush=True)
if TIERS is None and _ct is not None:  # full discovery walk: save the roster the hourly --tiered scans reuse
    try:
        _T1 |= set(_ct.promoted_wallets())
        _ct.update_from_walk([r for r, ps, spct in _chosen], [r for r in POOL + _FB_ROWS if not ELIG.get(r['wallet'].lower())], _T1)
    except Exception as _e:
        print('tiers: roster save failed:', _e, flush=True)
for r, ps, spct in _chosen:  # Proven first, then Smart/Copyable/Niche, then leaderboard whales
    w = r['wallet'].lower(); res = r.get('resolved_markets') or 0; won = r.get('resolved_won') or 0
    cappers[w] = dict(wallet=w, name=r.get('name'), rank=len(cappers) + 1, rankAll=r['rank'] if r.get('src', 'all-time') == 'all-time' else None, rank30=None, poolSrc=r.get('src'), pnl30=None,
                      total_pnl=r.get('pnl_usd'), total_volume=r.get('volume_usd'),
                      win_rate=r.get('win_rate') if r.get('win_rate') is not None else (round(100 * won / res, 1) if res else None),
                      resolved_markets=res, wins=won, losses=(res - won) if res else None, sports_pct=spct, trades=r.get('trades'),
                      profit_factor=r.get('profit_factor'), skill_badge=r.get('skill_badge'), skill_edge_cents=r.get('skill_edge_cents'),
                      market_win_rate=r.get('market_win_rate'), last_trade_ts=r.get('last_trade_ts'), avg_entry_price=r.get('avg_entry_price'))
    POS[w] = ps
# Tracked cappers (auto-discovered Hot/Proven whales) are always scanned, even off the top-N leaderboard.
TRACKED_ADDED = 0
try:
    _trk = json.load(open(os.path.join(HERE, 'tracked_cappers.json'))).get('wallets') or {}
except Exception:
    _trk = {}
# Every known proven-floor (eligible) capper is always scanned too, even outside the top-N.
_tw = [w for w in list(_trk) + sorted(w for w, why in ELIG.items() if why == []) + (_ct.promoted_wallets() if _ct else []) if w not in cappers]
_tw = list(dict.fromkeys(_tw))
_twc = [_tw[i:i + 20] for i in range(0, len(_tw), 20)]
with ThreadPoolExecutor(max_workers=WAVE) as _ex:  # Dec 3: batches fetched in parallel, applied in the same order
    _twg = list(_ex.map(lambda ch: fetch_pos(ch, True), _twc))
for _chunk, _got in zip(_twc, _twg):
    _got = _got or {}
    for w in _chunk:
        ps = [p for p in (_got.get(w) or []) if not p.get('closed')]
        if not ps: continue
        tr = _trk.get(w) or {}
        cappers[w] = dict(wallet=w, name=tr.get('name'), rank=len(cappers) + 1, rankAll=None, rank30=None, pnl30=None, total_pnl=None, total_volume=None,
                          win_rate=None, resolved_markets=0, wins=0, losses=None, sports_pct=None, trades=None, profit_factor=None, skill_badge=None,
                          skill_edge_cents=None, market_win_rate=None, last_trade_ts=None, avg_entry_price=None, tracked=True)
        POS[w] = ps; TRACKED_ADDED += 1
if _tw: print(f"tracked cappers: {TRACKED_ADDED} of {len(_tw)} off-leaderboard tracked whales have open positions and were added", flush=True)
# Guarantee every Orca Proven wallet is position-scanned, even if it missed the capped walk.
try:
    import orca_lenses as _ol_rest
    _prov_rest = [(w or '').lower() for w in ((_ol_rest.state().get('proven') or [])) if w and not _ol_rest.skip(w) and (w or '').lower() not in cappers]
    _prov_rest = list(dict.fromkeys(_prov_rest))
    _prov_added = 0
    for i in range(0, len(_prov_rest), 20):
        _chunk = _prov_rest[i:i + 20]
        _got = fetch_pos(_chunk, True) or {}
        for w in _chunk:
            ps = [p for p in (_got.get(w) or []) if not p.get('closed')]
            if not ps:
                continue
            sp = sum(p.get('cost') or p.get('initial_value') or 0 for p in ps if p.get('category') == 'SPORTS')
            if sp <= 0:
                continue
            tot = sum(p.get('cost') or p.get('initial_value') or 0 for p in ps) or 1
            cappers[w] = dict(wallet=w, name=None, rank=len(cappers) + 1, rankAll=None, rank30=None, poolSrc='orca-proven', pnl30=None,
                              total_pnl=None, total_volume=None, win_rate=None, resolved_markets=0, wins=0, losses=None,
                              sports_pct=round(100 * sp / tot, 1), trades=None, profit_factor=None, skill_badge=True,
                              skill_edge_cents=None, market_win_rate=None, last_trade_ts=None, avg_entry_price=None, tracked=True)
            POS[w] = ps
            _prov_added += 1
    if _prov_rest:
        print('orca proven rest: added %d of %d remaining Proven wallets with open sports positions' % (_prov_added, len(_prov_rest)), flush=True)
except Exception as _e:
    print('orca proven rest failed:', _e, flush=True)

# Noel Nov 27: always scan pinned sports cappers + the last Top 100 roster.
try:
    import top_cappers as _tc
    _tc.ensure_pinned_resolved()
    _pin_added = 0
    _already = set(cappers)
    for _w in list(_tc.pinned_wallets()) + [c.get('wallet') for c in (_tc.load_store().get('cappers') or [])]:
        w = (_w or '').lower()
        if not w or w in _already:
            continue
        cappers[w] = dict(wallet=w, name=None, rank=len(cappers) + 1, rankAll=None, rank30=None, poolSrc='pinned-top100', pnl30=None)
        _already.add(w)
        _pin_added += 1
    if _pin_added:
        print('top 100 / pinned: added %d wallets to this scan' % _pin_added, flush=True)
except Exception as _e:
    print('top 100 / pinned attach failed:', _e, flush=True)

# Cheap secondary: 30-day PnL/rank for wallets that appear on the 30-day leaderboard (a few calls, not per-wallet).
PNL30 = {}
for off in range(0, 2000, 500):
    d30 = orca('/api/v2/business/pnl-leaderboard', {'window': 30, 'order': 'desc', 'limit': 500, 'offset': off})
    rows30 = (d30 or {}).get('rows') or []
    if not rows30: break
    for r in rows30:
        PNL30[(r.get('wallet') or '').lower()] = dict(rank=r.get('rank'), pnl=r.get('pnl_usd'),
                                                      resolved=r.get('resolved_markets'), won=r.get('resolved_won'))
    if len(rows30) < 500: break
for w, c in cappers.items():
    x = PNL30.get(w)
    if x:
        c['rank30'] = x.get('rank'); c['pnl30'] = x.get('pnl')
print(f"whales: {len(cappers)} sports whales from all-time ranks 1-{LB['deepestRank']} (skipped {LB['skippedNonSports']} non-sports, {LB['skippedNoPositions']} with no open positions); 30d PnL attached for {sum(1 for c in cappers.values() if c.get('pnl30') is not None)}")
try:
    _t2n = len([w for w in cappers if w not in _T1 and cappers[w].get('poolSrc') not in (None, 'hot', 'pinned-top100') and not cappers[w].get('tracked')])
    TIER_STATS.update(mode='tiered' if TIERS is not None else 'walk', tier1Core=len(_T1), tier1InScan=sum(1 for w in cappers if w in _T1),
                      tier2InScan=_t2n, cappersTotal=len(cappers), promoted=len(_ct.promoted_wallets()) if _ct else 0)
    print('tiers: %s' % TIER_STATS, flush=True)
except Exception as _e:
    print('tiers: stats failed:', _e, flush=True)
def qualifies(c): return bool(c)  # only the top-N all-time sports whales count
def golden(c): return bool(c) and ((c.get('rank') or 999) <= 10 or ((c.get('win_rate') or 0) >= 60 and (c.get('resolved_markets') or 0) >= 20))
def qual_h(wallet, wr=None, pnl=None, known=True): return (wallet or '').lower() in cappers
def gold_h(wallet, wr=None, pnl=None, skill=False): return golden(cappers.get((wallet or '').lower()))
def wname(w):
    c = cappers.get((w or '').lower()) or {}
    return c.get('name') or ((w or '')[:6] + '…' + (w or '')[-4:])

# ---------- 2. Markets: OrcaLayer search (sports, 2+ whales, ending within 3 days) ----------
mk = []
for off in range(0, 500, 100):
    d = orca('/api/v2/markets/search', {'category': 'SPORTS', 'min_whales': 2, 'max_days': 3, 'limit': 100, 'offset': off})
    if not d: break
    mk += d['markets']
    if len(d['markets']) < 100: break
found_markets = len(mk); MK_ALL = {m['id']: m for m in mk}
def ets(x): return dt.datetime.fromisoformat(x.replace(' ', 'T').replace('Z', '+00:00')).timestamp()
WIN_H = 36  # Nov 15: was 12h; 36h keeps overnight/early-morning and next-day games (Asia, Europe, esports, tennis)
LEAN_MIN = 1000  # Noel Nov 25: one $1,000 minimum everywhere (was 500)
WIN_END = NOW + WIN_H * 3600; WIN_START = NOW - 5 * 3600
mk = [m for m in mk if re.search(r'-20\d\d-\d\d-\d\d', m['slug']) and WIN_START <= ets(m['end_date']) <= WIN_END]
in_window = len(mk)

# ---------- 3. Parse market type / sides ----------
def parse(m):
    slug, q = m['slug'], m['question']
    mm = re.match(r'([a-z0-9]+)-(.+?)-(20\d\d-\d\d-\d\d)(?:-(.*))?$', slug)
    league, mid, date, tail = mm.group(1), mm.group(2), mm.group(3), (mm.group(4) or '')
    codes = mid.split('-')
    info = dict(league=league, codes=codes, date=date, tail=tail, kind='other')
    _parts = [re.sub(r'^[^:]*:\s*', '', q), re.sub(r':.*$', '', q)] if league in ESPORTS else [re.sub(r':.*$', '', q), re.sub(r'^[^:]*:\s*', '', q)]
    base = next((p_ for p_ in _parts if re.search(r'\svs\.?\s', p_)), _parts[0])
    base = re.sub(r'\s*\(BO\d\).*$|\s+-\s+.*$', '', base)
    teams = [t.strip() for t in re.split(r'\s+vs\.?\s+', base)] if ' vs' in base else []
    info['teams'] = teams
    tm_ = re.fullmatch(r'total-(\d+(?:pt\d+)?)', tail)
    if tm_:
        info.update(kind='total', line=float(tm_.group(1).replace('pt', '.')), yes='OVER', no='UNDER')
    elif tail.startswith('total'):
        pass
    elif re.fullmatch(r'spread-(home|away)-\d+(pt\d+)?', tail):
        sm = re.match(r'Spread:\s*(.+?)\s*\(([+-]?[\d.]+)\)', q)
        side = 'home' if 'home' in tail else 'away'
        # slug spread-home / spread-away names the team the Polymarket line is about (codes[0] = home).
        named_code = codes[0] if side == 'home' or len(codes) < 2 else codes[1]
        other_code = codes[1] if named_code == codes[0] and len(codes) > 1 else (codes[0] if len(codes) else named_code)
        named = sm.group(1) if sm else '?'
        raw_line = float(sm.group(2)) if sm else None
        line = abs(raw_line) if raw_line is not None else None
        named_is_fav = True if raw_line is None or raw_line <= 0 else False
        fav = named if named_is_fav else None
        favcode = named_code if named_is_fav else other_code
        dogcode = other_code if named_is_fav else named_code
        if named_is_fav:
            yes = f"{named} -{line:g}" if line is not None else named
            no = f"{named} +{line:g} or better for the other side" if line is not None else named
        else:
            yes = f"{named} +{line:g}" if line is not None else named
            no = f"{named} -{line:g} or better for the other side" if line is not None else named
        info.update(kind='spread', line=line, fav=fav or named, favcode=favcode, dogcode=dogcode,
                    named=named, named_code=named_code, named_is_fav=named_is_fav, yes=yes, no=no)
    elif tail == '' and len(teams) == 2:
        info.update(kind='moneyline', yes=teams[0], no=teams[1])
    elif league in ESPORTS and re.fullmatch(r'game(\d+)', tail) and len(teams) == 2 and re.search(r'(?i)\b(map|game)\s*\d+\s*winner', q):
        info.update(kind='map', mapno=int(tail[4:]), yes=teams[0], no=teams[1])  # Map N winner: Kalshi lists these as KX<GAME>MAP series
    elif tail == 'draw':
        info.update(kind='draw', yes='DRAW', no='NO DRAW')
    elif re.fullmatch(r'[a-z0-9]+', tail or '') and q.lower().startswith('will '):
        tm = re.match(r'Will (.+?) win', q); info.update(kind='teamwin', team=tm.group(1) if tm else tail, code=tail,
                                                          yes=(tm.group(1) if tm else tail) + ' WIN', no=(tm.group(1) if tm else tail) + ' NOT TO WIN')
    if info.get('kind') == 'other':
        prop = parse_prop(q, tail, teams)
        if prop:
            info.update(kind='prop', **prop)
    if 'yes' not in info and len(teams) == 2 and not q.lower().startswith('will '):
        info.update(yes=teams[0], no=teams[1])
    return info
# ---------- 8. Recent buys by OUR whales (OrcaLayer whale-alerts filtered to the top-N wallets, 24h, >= min) ----------
RAW_BUYS, RAW_ALL = [], []
_wl = list(cappers.keys())
for i in range(0, len(_wl), 50):
    ra = orca('/api/v2/whale-alerts', {'wallets': ','.join(_wl[i:i + 50]), 'minutes': 1440, 'min_usd': 50, 'limit': 500, 'category': 'SPORTS'})
    for r in (ra or {}).get('alerts', []):
        tr, wh, mkt = r.get('trade') or {}, r.get('whale') or {}, r.get('market') or {}
        w = (wh.get('wallet') or '').lower()
        if w not in cappers: continue
        if wh.get('name') and not cappers[w].get('name'): cappers[w]['name'] = wh['name']
        row = dict(ts=r['timestamp'], wallet=w, name=None, wr=cappers[w].get('win_rate'), wpnl=cappers[w].get('total_pnl'), action=(tr.get('action') or '').upper(),
                   side=(tr.get('side') or '').lower(), price=tr.get('price'), usd=round(tr.get('usd_amount') or 0), shares=tr.get('shares'),
                   pos=(tr.get('position_now') or {}), market_id=mkt.get('id'), condition_id=mkt.get('condition_id'), q=mkt.get('question'), slug=mkt.get('slug') or '', now=mkt.get('price_now'))
        RAW_ALL.append(row)
        if row['action'] == 'BUY' and row['usd'] >= A.min: RAW_BUYS.append(row)
for r in RAW_ALL: r['name'] = wname(r['wallet'])
FLOW = collections.defaultdict(lambda: [0.0, 0.0])
for r in RAW_ALL: FLOW[(r['wallet'], r['condition_id'], r['side'])][1 if r['action'] == 'SELL' else 0] += r['usd']

# ---------- 9. Kalshi: contract match + price only ----------
KSER = {'nba': ('KXNBAGAME', 'KXNBATOTAL', 'KXNBASPREAD'), 'nfl': ('KXNFLGAME', 'KXNFLTOTAL', 'KXNFLSPREAD'),
        'nhl': ('KXNHLGAME', 'KXNHLTOTAL', 'KXNHLSPREAD'), 'cfb': ('KXNCAAFGAME', 'KXNCAAFTOTAL', 'KXNCAAFSPREAD'),
        'cbb': ('KXNCAAMBGAME', 'KXNCAAMBTOTAL', 'KXNCAAMBSPREAD'), 'cwbb': ('KXNCAAWBGAME', 'KXNCAAWBTOTAL', 'KXNCAAWBSPREAD'),
        'epl': ('KXEPLGAME', 'KXEPLTOTAL', 'KXEPLSPREAD'),
        'ucl': ('KXUCLGAME', 'KXUCLTOTAL', 'KXUCLSPREAD'), 'uel': ('KXUELGAME', 'KXUELTOTAL', 'KXUELSPREAD'), 'uecl': ('KXUECLGAME', 'KXUECLTOTAL', 'KXUECLSPREAD'),
        'lal': ('KXLALIGAGAME', 'KXLALIGATOTAL', 'KXLALIGASPREAD'),
        'unl': ('KXUEFANLGAME', 'KXUEFANLTOTAL', 'KXUEFANLSPREAD'), 'fif': ('KXFIFAGAME', 'KXFIFATOTAL', 'KXFIFASPREAD'), 'ifr': ('KXINTLFRIENDLYGAME', None, None),
        'cdr': ('KXCOPADELREYGAME', 'KXCOPADELREYTOTAL', 'KXCOPADELREYSPREAD'), 'uwcl': ('KXUCLWGAME', None, None),
        'bun': ('KXBUNDESLIGAGAME', 'KXBUNDESLIGATOTAL', 'KXBUNDESLIGASPREAD'), 'bl2': ('KXBUNDESLIGA2GAME', 'KXBUNDESLIGA2TOTAL', 'KXBUNDESLIGA2SPREAD'),
        'sea': ('KXSERIEAGAME', 'KXSERIEATOTAL', 'KXSERIEASPREAD'), 'itb': ('KXSERIEBGAME', 'KXSERIEBTOTAL', 'KXSERIEBSPREAD'),
        'fl1': ('KXLIGUE1GAME', 'KXLIGUE1TOTAL', 'KXLIGUE1SPREAD'), 'fl2': ('KXLIGUE2GAME', 'KXLIGUE2TOTAL', 'KXLIGUE2SPREAD'),
        'ere': ('KXEREDIVISIEGAME', 'KXEREDIVISIETOTAL', 'KXEREDIVISIESPREAD'), 'por': ('KXLIGAPORTUGALGAME', 'KXLIGAPORTUGALTOTAL', 'KXLIGAPORTUGALSPREAD'),
        'mex': ('KXLIGAMXGAME', 'KXLIGAMXTOTAL', 'KXLIGAMXSPREAD'), 'bra': ('KXBRASILEIROGAME', 'KXBRASILEIROTOTAL', 'KXBRASILEIROSPREAD'),
        'arg': ('KXARGPREMDIVGAME', 'KXARGPREMDIVTOTAL', 'KXARGPREMDIVSPREAD'), 'spl': ('KXSAUDIPLGAME', 'KXSAUDIPLTOTAL', 'KXSAUDIPLSPREAD'),
        'efl': ('KXEFLCHAMPIONSHIPGAME', 'KXEFLCHAMPIONSHIPTOTAL', 'KXEFLCHAMPIONSHIPSPREAD'), 'elc': ('KXEFLCHAMPIONSHIPGAME', 'KXEFLCHAMPIONSHIPTOTAL', 'KXEFLCHAMPIONSHIPSPREAD'),
        'efa': ('KXFACUPGAME', 'KXFACUPTOTAL', 'KXFACUPSPREAD'), 'facup': ('KXFACUPGAME', 'KXFACUPTOTAL', 'KXFACUPSPREAD'),
        'lcup': ('KXEFLCUPGAME', 'KXEFLCUPTOTAL', 'KXEFLCUPSPREAD'), 'tur': ('KXSUPERLIGGAME', 'KXSUPERLIGTOTAL', 'KXSUPERLIGSPREAD'),
        'sco': ('KXSCOTTISHPREMGAME', 'KXSCOTTISHPREMTOTAL', 'KXSCOTTISHPREMSPREAD'), 'bel': ('KXBELGIANPLGAME', 'KXBELGIANPLTOTAL', 'KXBELGIANPLSPREAD'),
        'den': ('KXDENSUPERLIGAGAME', 'KXDENSUPERLIGATOTAL', 'KXDENSUPERLIGASPREAD'), 'nor': ('KXELITESERIENGAME', 'KXELITESERIENTOTAL', 'KXELITESERIENSPREAD'),
        'swe': ('KXALLSVENSKANGAME', 'KXALLSVENSKANTOTAL', 'KXALLSVENSKANSPREAD'), 'jap': ('KXJLEAGUEGAME', 'KXJLEAGUETOTAL', 'KXJLEAGUESPREAD'),
        'kor': ('KXKLEAGUEGAME', 'KXKLEAGUETOTAL', 'KXKLEAGUESPREAD'), 'aus': ('KXALEAGUEGAME', 'KXALEAGUETOTAL', 'KXALEAGUESPREAD'),
        'lib': ('KXCONMEBOLLIBGAME', 'KXCONMEBOLLIBTOTAL', 'KXCONMEBOLLIBSPREAD'), 'sud': ('KXCONMEBOLSUDGAME', 'KXCONMEBOLSUDTOTAL', 'KXCONMEBOLSUDSPREAD'),
        'cof': ('KXCOUPEDEFRANCEGAME', 'KXCOUPEDEFRANCETOTAL', 'KXCOUPEDEFRANCESPREAD'), 'dfb': ('KXDFBPOKALGAME', 'KXDFBPOKALTOTAL', 'KXDFBPOKALSPREAD'),
        'itc': ('KXCOPPAITALIAGAME', 'KXCOPPAITALIATOTAL', 'KXCOPPAITALIASPREAD'), 'nwsl': ('KXNWSLGAME', 'KXNWSLTOTAL', 'KXNWSLSPREAD'),
        'mls': ('KXMLSGAME', 'KXMLSTOTAL', 'KXMLSSPREAD'), 'wnba': ('KXWNBAGAME', 'KXWNBATOTAL', 'KXWNBASPREAD'), 'mlb': ('KXMLBGAME', 'KXMLBTOTAL', 'KXMLBSPREAD'),
        'kbo': ('KXKBOGAME', 'KXKBOTOTAL', 'KXKBOSPREAD'), 'npb': ('KXNPBGAME', 'KXNPBTOTAL', 'KXNPBSPREAD'), 'khl': ('KXKHLGAME', None, None), 'shl': ('KXSHLGAME', None, None), 'ahl': ('KXAHLGAME', None, None),
        'euroleague': ('KXEUROLEAGUEGAME', 'KXEUROLEAGUETOTAL', 'KXEUROLEAGUESPREAD'), 'euro': ('KXEUROLEAGUEGAME', 'KXEUROLEAGUETOTAL', 'KXEUROLEAGUESPREAD'),
        'acb': ('KXACBGAME', 'KXACBTOTAL', 'KXACBSPREAD'), 'nbl': ('KXNBLGAME', 'KXNBLTOTAL', 'KXNBLSPREAD'), 'cba': ('KXCBAGAME', 'KXCBATOTAL', 'KXCBASPREAD'),
        'atp': ('KXATPMATCH', None, None), 'wta': ('KXWTAMATCH', None, None), 'ufc': ('KXUFCFIGHT', None, None), 'mma': ('KXMMAFIGHT', None, None), 'box': ('KXBOXINGFIGHT', None, None),
        'cs2': ('KXCS2GAME', None, None), 'dota2': ('KXDOTA2GAME', None, None), 'lol': ('KXLOLGAME', None, None), 'val': ('KXVALORANTGAME', None, None),
        'r6siege': ('KXR6GAME', None, None), 'cod': ('KXCODGAME', None, None), 'ow': ('KXOWGAME', None, None), 'rl': ('KXROCKETLEAGUEGAME', None, None),
        'cricipl': ('KXIPLGAME', None, None), 'afl': ('KXAFLGAME', None, None), 'cfl': ('KXCFLGAME', 'KXCFLTOTAL', 'KXCFLSPREAD'), 'nrl': ('KXRUGBYNRLMATCH', None, None),
        # golf / racing / darts: verified series (open or real past tickers). Player/driver markets use NAME_ONLY.
        'pga': ('KXGOLFTOURN', None, None), 'golf': ('KXGOLFTOURN', None, None), 'lpga': ('KXLPGATOUR', None, None),
        'f1': ('KXF1H2H', None, None), 'nascar': ('KXNASCARRACE', None, None), 'indycar': ('KXINDYCARRACE', None, None), 'indy': ('KXINDYCARRACE', None, None),
        'darts': ('KXDARTSMATCH', None, None), 'motogp': ('KXMOTOGPRACE', None, None),
        # Nov 15: non-US leagues whales bet that Kalshi lists (Polymarket slug prefix -> Kalshi series)
        'itf': ('KXITFMATCH', None, None), 'es2': ('KXLALIGA2GAME', 'KXLALIGA2TOTAL', 'KXLALIGA2SPREAD'),
        'conl': ('KXCONCACAFNLGAME', None, None), 'el1': ('KXEFLL1GAME', None, None), 'el2': ('KXEFLL2GAME', None, None),
        'per1': ('KXPERLIGA1GAME', None, None), 'uru1': ('KXURYPDGAME', None, None), 'ecu1': ('KXECULPGAME', None, None), 'bol1': ('KXBOLPDIVGAME', None, None),
        'argpn': ('KXARGNACBGAME', None, None), 'ja2': ('KXJ2LEAGUEGAME', None, None), 'ja3': ('KXJ3LEAGUEGAME', None, None),
        'chi': ('KXCHNSLGAME', None, None), 'chi1': ('KXCHNL1GAME', None, None), 'afcq': ('KXAFCONGAME', None, None),
        'hr1': ('KXHNLGAME', None, None), 'lva1': ('KXLVAVIRGAME', None, None), 'ned2': ('KXEERSTEDIVGAME', None, None), 'uslc': ('KXUSLGAME', None, None),
        'liiga': ('KXLIIGAGAME', None, None),
        'bkjpn': ('KXJBLEAGUEGAME', None, None), 'bkkbl': ('KXKBLGAME', 'KXKBLTOTAL', 'KXKBLSPREAD'), 'bknbl': ('KXNBLGAME', 'KXNBLTOTAL', 'KXNBLSPREAD'),
        'bkbbl': ('KXBBLGAME', None, None), 'bkbsl': ('KXBSLGAME', 'KXBSLTOTAL', 'KXBSLSPREAD'), 'bkaba': ('KXABAGAME', 'KXABATOTAL', 'KXABASPREAD'),
        'bkfr1': ('KXLNBELITEGAME', 'KXLNBELITETOTAL', 'KXLNBELITESPREAD'), 'bkarg': ('KXARGLNBGAME', None, None), 'bknbb': ('KXNBBGAME', None, None),
        'bkligend': ('KXACBGAME', 'KXACBTOTAL', 'KXACBSPREAD'), 'bkcba': ('KXCBAGAME', 'KXCBATOTAL', 'KXCBASPREAD'), 'bkvtb': ('KXVTBGAME', 'KXVTBTOTAL', 'KXVTBSPREAD')}
# tennis / MMA / boxing: Kalshi lists both singles and fights under one series; extra series tried in order when the first has no event
# F1: H2H first for two-driver markets; KXF1RACE (multi-runner) is only used for "will X win" teamwin
KALT = {'itf': ('KXITFWMATCH',), 'bkjpn': ('KXBLEAGUEONEGAME',), 'atp': ('KXATPCHALLENGERMATCH',), 'wta': ('KXWTACHALLENGERMATCH',), 'ufc': ('KXMMAFIGHT',), 'cs2': ('KXCSGOGAME',), 'lol': ('KXLOLLONGGAME', 'KXLOLSHORTGAME'), 'rl': ('KXRLGAME',),
        'f1': ('KXF1RACE',), 'pga': ('KXGOLFTOURN',), 'golf': ('KXGOLFTOURN',), 'lpga': ('KXLPGATOUR',)}
NAME_ONLY = ('atp', 'wta', 'itf', 'ufc', 'mma', 'box', 'pga', 'golf', 'lpga', 'f1', 'nascar', 'indycar', 'indy', 'darts', 'motogp')  # player/fighter/driver markets: match by name, not slug code
KM = {}
try:
    import kalshi_leagues as _kl
    _miss = set(KSER) - set(_kl.KALSHI_LEAGUES)
    if _miss: print('kalshi_leagues.py is missing', sorted(_miss), flush=True)
except Exception as _e:
    print('kalshi_leagues check failed:', _e)

# Per-game player-prop series (title like "Ryan Rollins: 20+ points"). Not awards, season leaders, or protected/ladder variants.
KPROP = {
    'nba': {'points': 'KXNBAPTS', 'rebounds': 'KXNBAREB', 'assists': 'KXNBAAST', 'pra': 'KXNBAPRA', 'pr': 'KXNBAPR', 'pa': 'KXNBAPA', 'ra': 'KXNBARA', 'threes': 'KXNBA3PT', 'blocks': 'KXNBABLK', 'steals': 'KXNBASTL', 'stocks': 'KXNBASTOCK'},
    'wnba': {'points': 'KXWNBAPTS', 'rebounds': 'KXWNBAREB', 'assists': 'KXWNBAAST', 'threes': 'KXWNBA3PT'},
    'nfl': {'passing_yards': 'KXNFLPASSYDS', 'rushing_yards': 'KXNFLRSHYDS', 'receiving_yards': 'KXNFLRECYDS', 'rush_rec_yards': 'KXNFLRRYDS', 'passing_tds': 'KXNFLPASSTDS', 'touchdowns': 'KXNFLTD', 'receptions': 'KXNFLREC', 'first_td': 'KXNFLFIRSTTD'},
    'nhl': {'points': 'KXNHLPTS', 'assists': 'KXNHLAST', 'goals': 'KXNHLGOAL', 'anytime_goal': 'KXNHLANYGOAL', 'first_goal': 'KXNHLFIRSTGOAL'},
    'mlb': {'hits': 'KXMLBHIT', 'home_runs': 'KXMLBHR', 'strikeouts': 'KXMLBKS'},
    'epl': {'anytime_goal': 'KXEPLANYGOAL', 'goals': 'KXEPLGOAL', 'first_goal': 'KXEPLFIRSTGOAL', 'assists': 'KXEPLAST'},
    'ucl': {'anytime_goal': 'KXUCLGOAL', 'goals': 'KXUCLGOAL', 'first_goal': 'KXUCLFIRSTGOAL', 'assists': 'KXUCLAST', 'shots': 'KXUCLSHOT'},
}
STAT_PAT = [
    ('pra', r'points?\s*\+\s*rebounds?\s*\+\s*assists?|pts\s*\+\s*reb(?:ounds?)?\s*\+\s*ast|\bpra\b'),
    ('pr', r'points?\s*\+\s*rebounds?|pts\s*\+\s*reb'),
    ('pa', r'points?\s*\+\s*assists?|pts\s*\+\s*ast'),
    ('ra', r'rebounds?\s*\+\s*assists?|reb\s*\+\s*ast'),
    ('rush_rec_yards', r'rush(?:ing)?\s*(?:and|&|\+)\s*receiv(?:ing)?\s*yards'),
    ('passing_yards', r'passing yards|pass(?:ing)? yds'),
    ('rushing_yards', r'rushing yards|rush(?:es|ing)? yds|rushes for'),
    ('receiving_yards', r'receiving yards|rec(?:eiving)? yds'),
    ('passing_tds', r'passing touchdowns?|pass(?:ing)? tds?'),
    ('rushing_tds', r'rushing touchdowns?|rush(?:ing)? tds?'),
    ('receiving_tds', r'receiving touchdowns?|rec(?:eiving)? tds?'),
    ('receptions', r'\breceptions?\b'),
    ('anytime_td', r'anytime\s+(?:td|touchdown)|to score a touchdown'),
    ('first_td', r'first touchdown|first td'),
    ('first_goal', r'first goal(?:scorer)?'),
    ('anytime_goal', r'anytime goal(?:scorer)?'),
    ('touchdowns', r'\btouchdowns?\b|\btds?\b'),
    ('threes', r'three[-\s]?pointers?|\bthrees?\b|\b3[-\s]?pt(?:s|ers?)?\b'),
    ('points', r'\bpoints?\b|\bpts\b'),
    ('rebounds', r'\brebounds?\b|\brebs?\b'),
    ('assists', r'\bassists?\b|\basts?\b'),
    ('steals', r'\bsteals?\b'),
    ('blocks', r'\bblocks?\b'),
    ('stocks', r'steals?\s*(?:and|&|\+)\s*blocks?|\bstocks?\b'),
    ('hits', r'\bhits\b'),
    ('home_runs', r'home runs?|\bhrs?\b'),
    ('strikeouts', r'strikeouts?|\bks\b'),
    ('goals', r'\bgoals?\b'),
    ('shots', r'shots on goal|\bshots\b'),
]
STAT_WORDS = {k: k.replace('_', ' ') for k, _pat in STAT_PAT}
STAT_WORDS.update(pra='points + rebounds + assists', pr='points + rebounds', pa='points + assists', ra='rebounds + assists',
                  rush_rec_yards='rushing and receiving yards', passing_yards='passing yards', rushing_yards='rushing yards',
                  receiving_yards='receiving yards', passing_tds='passing touchdowns', rushing_tds='rushing touchdowns',
                  receiving_tds='receiving touchdowns', anytime_td='a touchdown', first_td='first touchdown',
                  first_goal='first goal', anytime_goal='a goal', threes='threes', home_runs='home runs', stocks='steals + blocks')

def is_btts(q):
    return bool(re.search(r'(?i)both teams to score', q or ''))

def match_stat(text):
    t = text or ''
    for key, pat in STAT_PAT:
        if re.search(pat, t, re.I):
            return key
    return None

def parse_prop(q, tail, teams):
    if is_btts(q):
        return None
    if re.search(r'(?i)\b(o/?u|over/under|total)\b', q or '') and not re.search(r'(?i)points|rebounds|assists|yards|touchdown|receptions|threes|strikeouts|home runs|hits|steals|blocks', q or ''):
        return None
    stat = match_stat(q) or match_stat((tail or '').replace('-', ' '))
    if not stat:
        return None
    line = None
    m = re.search(r'(\d+(?:\.\d+)?)\s*\+', q or '') or re.search(r'(?i)(?:o/?u|over/under|over|under)\s*(\d+(?:\.\d+)?)', q or '')
    if m:
        line = float(m.group(1))
    if line is None and tail:
        tm = re.search(r'(\d+)pt(\d+)', tail)
        if tm:
            line = float(tm.group(1) + '.' + tm.group(2))
        else:
            tm = re.search(r'(\d+(?:\.\d+)?)$', tail)
            if tm:
                line = float(tm.group(1))
    player = None
    qm = re.match(r'^(.+?)\s*:\s*', q or '')
    if qm:
        head = qm.group(1).strip()
        if re.search(r'\svs\.?\s', head) and teams:
            rest = (q or '')[qm.end():]
            pm = re.match(r'(.+?)\s+(?:o/?u|over|under|\d)', rest, re.I) or re.match(r'(.+?)\s*$', rest)
            if pm and not match_stat(pm.group(1)):
                player = pm.group(1).strip()
        elif not re.search(r'\svs\.?\s', head):
            player = head
    if not player:
        pm = re.match(r'^(.+?)\s+(?:\d+\+?|over|under|o/?u|rushes|rushing|receiving|passing|records)', q or '', re.I)
        if pm and not re.search(r'\svs\.?\s', pm.group(1)):
            player = pm.group(1).strip()
    if not player and tail:
        parts = re.split(r'-(?:points?|pts|rebounds?|reb|assists?|ast|pra|threes?|3pt|yards?|yds|rushing|receiving|passing|touchdowns?|tds?|receptions?|hits|hrs?|ks|goals?|shots?)-', tail, maxsplit=1)
        if parts and parts[0] and not parts[0].startswith('total') and not parts[0].startswith('spread'):
            player = parts[0].replace('-', ' ').strip()
    if not player:
        return None
    if teams and any(player.lower() == t.lower() or player.lower() in t.lower() or t.lower() in player.lower() for t in teams) and stat in ('points', 'goals') and re.search(r'(?i)o/?u|over/under|total', q or ''):
        return None
    word = STAT_WORDS.get(stat, stat.replace('_', ' '))
    if line is not None and float(line) == int(line):
        ln = f"{int(line)}+"
        yes = f"{player} {ln} {word}"
        no = f"{player} under {int(line)} {word}"
    elif line is not None:
        yes = f"{player} over {line:g} {word}"
        no = f"{player} under {line:g} {word}"
    else:
        yes = f"{player} {word}"
        no = f"{player} not {word}"
    return dict(stat=stat, line=line, player=player, yes=yes, no=no)

def kmarkets(series):

    if not series: return []
    if series not in KM:
        out, cur = [], None
        for _ in range(8):
            d = pub(f"https://api.elections.kalshi.com/trade-api/v2/markets?series_ticker={series}&status=open&limit=1000" + (f"&cursor={cur}" if cur else ''))
            if not d: break
            out += d.get('markets', []); cur = d.get('cursor')
            if not cur: break
        KM[series] = out
    return KM[series]
MON = {m: i + 1 for i, m in enumerate(['JAN', 'FEB', 'MAR', 'APR', 'MAY', 'JUN', 'JUL', 'AUG', 'SEP', 'OCT', 'NOV', 'DEC'])}
def kdate(evt):
    mm = re.search(r'-(\d\d)([A-Z]{3})(\d\d)', evt)
    return dt.date(2000 + int(mm.group(1)), MON[mm.group(2)], int(mm.group(3))) if mm else None
def occ_date(ms):
    for m in ms:
        occ = m.get('occurrence_datetime')
        if not occ: continue
        try: return dt.datetime.fromisoformat(occ.replace('Z', '+00:00')).date()
        except Exception: pass
    return None
def find_event(series, info, kind=None):
    if not series: return None
    pd = dt.date.fromisoformat(info['date']); codes = [c.upper() for c in info['codes']]
    ev = collections.defaultdict(list)
    for m in kmarkets(series): ev[m['event_ticker']].append(m)
    best = None
    names = list(info.get('teams') or [])
    if info.get('team') and info['team'] not in names: names.append(info['team'])
    if info.get('fav') and info['fav'] not in names: names.append(info['fav'])  # spread/total questions carry one team name only (Polymarket codes differ from Kalshi's)
    kind = kind or info.get('kind')
    esp = info['league'] in ESPORTS or info['league'] in NAME_ONLY
    window = 4 if esp else 1  # golf tournaments / race weekends can span a few days vs the Polymarket slug date
    for e, ms in ev.items():
        kd = kdate(e) or occ_date(ms)
        if not kd or abs((kd - pd).days) > window: continue
        # Two-player moneyline (X vs Y) must not match a multi-runner field (F1 race with 20 drivers, golf tournament, etc.)
        if kind == 'moneyline' and esp and len(ms) > 3: continue
        teampart = e.split('-')[1][7:] if len(e.split('-')) > 1 and len(e.split('-')[1]) > 7 else ''
        hits = 0 if esp else sum(1 for c in codes if teampart.startswith(c) or teampart.endswith(c) or any(m['ticker'].endswith('-' + c) for m in ms))
        if not hits and names:
            subs = [norm(m.get('yes_sub_title') or '') for m in ms]
            hits = sum(1 for t in names if any(namematch(t, x) for x in subs))
            need = 2 if len(info.get('teams') or []) >= 2 else 1
            if hits < need: hits = 0
        if hits and (not best or hits > best[0]): best = (hits, e, ms)
    return best
def norm(x): return re.sub(r'[^a-z0-9 ]', '', (x or '').lower()).strip()
import kalshi_names as _knames
def namematch(a, b):
    return _knames.name_hit(a, b)
def suffix(m): return m['ticker'].rsplit('-', 1)[1]
def fp(x):
    try: return float(x)
    except Exception: return None
def kalshi(s):
    info = s['info']; ser = KSER.get(info['league'])
    if not ser: return dict(status='none', why=f"Kalshi doesn't list {info['league'].upper()}")
    event_title = None; opp_ticker = None; opp_contract = None; opp_action = None; opp_price = None
    gm, tot, spr = ser
    if info['kind'] in ('moneyline', 'teamwin', 'draw'):
        ev = find_event(gm, info, info['kind'])
        for alt in KALT.get(info['league'], ()):
            if ev: break
            ev = find_event(alt, info, info['kind'])
        if not ev: return dict(status='none', why='No open Kalshi game market found for this matchup')
        hits, e, ms = ev
        codes = [c.upper() for c in info['codes']]
        def mfor(code):
            for m in ms:
                if suffix(m) == code: return m
            return None
        if info['kind'] == 'moneyline':
            yes_code, no_code = codes[0], codes[-1]
            m_yes, m_no = mfor(yes_code), mfor(no_code)
            if info['league'] in ESPORTS or info['league'] in NAME_ONLY: m_yes = m_no = None
            if hits == 1 and len(ms) >= 2 and info['league'] not in ESPORTS and info['league'] not in NAME_ONLY:
                if m_yes and not m_no: m_no = next((m for m in ms if m is not m_yes and suffix(m) != 'TIE'), None)
                if m_no and not m_yes: m_yes = next((m for m in ms if m is not m_no and suffix(m) != 'TIE'), None)
            if not (m_yes and m_no) and len(info.get('teams', [])) == 2:
                byname = lambda t: next((m for m in ms if namematch(t, m.get('yes_sub_title'))), None)
                m_yes = m_yes or byname(info['teams'][0]); m_no = m_no or byname(info['teams'][1])
            target = m_yes if s['side'] == 'yes' else m_no
            if (info['league'] in ESPORTS or info['league'] in NAME_ONLY) and target and not namematch(info['teams'][0 if s['side'] == 'yes' else 1], target.get('yes_sub_title')): target = None
            if not target: return dict(status='none', why='Kalshi event found but team contract not matched')
            # Prefer Yes on the backed team's own contract. Only use No on the
            # opponent's contract when this team has no Yes ask.
            yes_px = fp(target.get('yes_ask_dollars'))
            if yes_px and yes_px > 0:
                act, m, p = 'BUY YES', target, yes_px
            else:
                other = m_no if s['side'] == 'yes' else m_yes
                no_px = fp(other.get('no_ask_dollars')) if other else None
                if not (other and no_px and no_px > 0):
                    return dict(status='none', why='Kalshi market matched but has no ask right now')
                act, m, p = 'BUY NO', other, no_px
            peer = m_no if s['side'] == 'yes' else m_yes
            if peer:
                opp_ticker = peer.get('ticker')
                opp_contract = peer.get('yes_sub_title') or peer.get('title')
                opp_action = 'BUY YES'
                opp_price = fp(peer.get('yes_ask_dollars'))
            names = [x.get('yes_sub_title') for x in (m_yes, m_no) if x and x.get('yes_sub_title')]
            if len(names) == 2:
                event_title = names[0] + ' vs ' + names[1] + ' winner'
        elif info['kind'] == 'teamwin':
            m = mfor(info['code'].upper())
            if not m and info.get('team'):
                m = next((x for x in ms if namematch(info['team'], x.get('yes_sub_title'))), None)
            if not m: return dict(status='none', why='Kalshi event found but team contract not matched')
            act = 'BUY YES' if s['side'] == 'yes' else 'BUY NO'; p = fp(m['yes_ask_dollars' if act == 'BUY YES' else 'no_ask_dollars'])
        else:
            m = mfor('TIE')
            if not m: return dict(status='none', why='No Kalshi tie contract')
            act = 'BUY YES' if s['side'] == 'yes' else 'BUY NO'; p = fp(m['yes_ask_dollars' if act == 'BUY YES' else 'no_ask_dollars'])
    elif info['kind'] == 'total':
        ev = find_event(tot, info)
        if not ev: return dict(status='none', why='No open Kalshi total market for this game')
        ms = ev[2]; m = next((x for x in ms if fp(x.get('floor_strike')) == info['line']), None)
        if not m:
            lines = sorted(fp(x.get('floor_strike')) for x in ms if fp(x.get('floor_strike')) is not None)
            near = min(lines, key=lambda l: abs(l - info['line'])) if lines else None
            return dict(status='none', why=f"No Kalshi total at {info['line']:g}" + (f" (nearest {near:g})" if near is not None else ''))
        act = 'BUY YES' if s['side'] == 'yes' else 'BUY NO'; p = fp(m['yes_ask_dollars' if act == 'BUY YES' else 'no_ask_dollars'])
    elif info['kind'] == 'spread':
        ev = find_event(spr, info)
        if not ev: return dict(status='none', why='No open Kalshi spread market for this game')
        ms = ev[2]; fc = (info.get('favcode') or '').upper()
        def spread_team(t):
            return re.sub(r'\s+wins by (?:over|more than).*$', '', t or '', flags=re.I)
        name_hits = [x for x in ms if fp(x.get('floor_strike')) == info['line'] and namematch(info.get('fav'), spread_team(x.get('yes_sub_title') or x.get('title') or ''))]
        code_hits = [x for x in ms if fp(x.get('floor_strike')) == info['line'] and suffix(x).rstrip('0123456789') == fc]
        cand = name_hits or code_hits
        if not cand: return dict(status='none', why=f"No Kalshi line for {info.get('fav')} by over {info['line']:g}")
        m = cand[0]
        # Poly YES on a favorite (negative line) = BUY YES on that team's "wins by over N".
        # Poly YES on a dog (positive line, e.g. Real Madrid +1.5) = BUY NO on the favorite's line.
        invert = not info.get('named_is_fav', True)
        if s['side'] == 'yes':
            act = 'BUY NO' if invert else 'BUY YES'
        else:
            act = 'BUY YES' if invert else 'BUY NO'
        p = fp(m['yes_ask_dollars' if act == 'BUY YES' else 'no_ask_dollars'])
    elif info['kind'] == 'prop':
        series = (KPROP.get(info['league']) or {}).get(info.get('stat'))
        if not series:
            return dict(status='none', why="No Kalshi " + (info.get('stat') or 'player') + " prop series for " + info['league'].upper())
        ev = find_event(series, info, 'prop')
        if not ev:
            return dict(status='none', why="No open Kalshi " + STAT_WORDS.get(info.get('stat'), 'player prop') + " market for this game")
        ms = ev[2]
        player = info.get('player') or ''
        def mtitle(m):
            return m.get('title') or m.get('yes_sub_title') or ''
        cands = [m for m in ms if namematch(player, re.sub(r':\s*.*$', '', mtitle(m))) or namematch(player, mtitle(m))]
        if not cands:
            return dict(status='none', why="No Kalshi line for " + player)
        def mline(m):
            tm = re.search(r'(\d+(?:\.\d+)?)\s*\+', mtitle(m))
            if tm: return float(tm.group(1))
            fs = fp(m.get('floor_strike'))
            if fs is None: return None
            return fs + 0.5 if (m.get('strike_type') == 'greater' and abs(fs - int(fs) - 0.5) < 0.01) else fs
        line = info.get('line')
        if line is not None:
            exact = [m for m in cands if mline(m) is not None and min(abs(mline(m) - line), abs(mline(m) - 0.5 - line), abs(mline(m) + 0.5 - line)) < 0.06]
            if exact:
                cands = exact
            else:
                near = min((mline(m) for m in cands if mline(m) is not None), default=None, key=lambda l: abs(l - line))
                return dict(status='none', why="No Kalshi " + STAT_WORDS.get(info.get('stat'), 'prop') + " line at " + f"{line:g}" + " for " + player + ((" (nearest " + f"{near:g}" + ")") if near is not None else ''))
        m = cands[0]
        act = 'BUY YES' if s['side'] == 'yes' else 'BUY NO'
        p = fp(m['yes_ask_dollars' if act == 'BUY YES' else 'no_ask_dollars'])
    elif info['kind'] == 'map':
        MAPSER = {'cs2': 'KXCS2MAP', 'dota2': 'KXDOTA2MAP', 'val': 'KXVALORANTMAP', 'lol': 'KXLOLMAP'}
        mser = MAPSER.get(info['league'])
        if not mser: return dict(status='none', why='Kalshi has no map-winner series for ' + info['league'].upper())
        pd = dt.date.fromisoformat(info['date']); tms = list(info.get('teams') or [])
        evs = collections.defaultdict(list)
        for x in kmarkets(mser): evs[x['event_ticker']].append(x)
        pick = None
        for e, ms in evs.items():
            if not e.endswith('-%d' % info['mapno']): continue
            kd = kdate(e) or occ_date(ms)
            if not kd or abs((kd - pd).days) > 4: continue
            sub = lambda t: next((x for x in ms if namematch(t, x.get('yes_sub_title'))), None)
            a_, b_ = sub(tms[0]), sub(tms[1])
            if a_ and b_ and a_ is not b_: pick = (a_, b_); break
        if not pick: return dict(status='none', why='No open Kalshi map winner market for this map')
        m_yes, m_no = pick
        target = m_yes if s['side'] == 'yes' else m_no
        other = m_no if s['side'] == 'yes' else m_yes
        yes_px = fp(target.get('yes_ask_dollars'))
        if yes_px and yes_px > 0: act, m, p = 'BUY YES', target, yes_px
        else:
            no_px = fp(other.get('no_ask_dollars'))
            if not (no_px and no_px > 0): return dict(status='none', why='Kalshi market matched but has no ask right now')
            act, m, p = 'BUY NO', other, no_px
        opp_ticker = other.get('ticker'); opp_contract = other.get('yes_sub_title'); opp_action = 'BUY YES'; opp_price = fp(other.get('yes_ask_dollars'))
        event_title = (m_yes.get('yes_sub_title') or tms[0]) + ' vs ' + (m_no.get('yes_sub_title') or tms[1]) + ' map %d winner' % info['mapno']
    else:
        return dict(status='none', why='Market type has no Kalshi equivalent')
    if not p: return dict(status='none', why='Kalshi market matched but has no ask right now')
    rule = m.get('rules_primary') or ''
    sel = (m.get('title') if info.get('kind') == 'prop' else None) or m.get('yes_sub_title') or ''
    edge = round((s['avg_entry'] - p) * 100, 1) if s['avg_entry'] else None
    yes_ask = fp(m.get('yes_ask_dollars'))
    no_ask = fp(m.get('no_ask_dollars'))
    market_title = m.get('title') or sel
    out = dict(status='ok', occ=m.get('occurrence_datetime'), action=act, price=p, ticker=m['ticker'], contract=sel, rule=rule[:260], url=f"https://kalshi.com/markets/{m['event_ticker'].split('-')[0].lower()}",
                edge_vs_whales=edge, edge_vs_poly=round((s['price'] - p) * 100, 1),
                light='green' if edge is not None and edge >= 0 else ('yellow' if edge is not None and edge >= -5 else 'red'),
                yesAsk=yes_ask, noAsk=no_ask, marketTitle=event_title or market_title, yesSubTitle=m.get('yes_sub_title'), noSubTitle=m.get('no_sub_title'))
    if event_title:
        out['eventTitle'] = event_title
        out['marketTitle'] = event_title
    else:
        out['marketTitle'] = market_title
    if opp_ticker:
        out['oppTicker'] = opp_ticker
        out['oppContract'] = opp_contract
        out['oppAction'] = opp_action or 'BUY YES'
        if opp_price:
            out['oppPrice'] = opp_price
    return out

# ---------- 10. ESPN schedule / scores ----------
EP = {'nba': 'basketball/nba', 'nfl': 'football/nfl', 'nhl': 'hockey/nhl', 'mlb': 'baseball/mlb', 'cfb': 'football/college-football',
      'cbb': 'basketball/mens-college-basketball', 'cwbb': 'basketball/womens-college-basketball', 'wnba': 'basketball/wnba',
      'epl': 'soccer/eng.1', 'ucl': 'soccer/uefa.champions', 'uel': 'soccer/uefa.europa', 'uecl': 'soccer/uefa.europa.conf',
      'lal': 'soccer/esp.1', 'es2': 'soccer/esp.2', 'bun': 'soccer/ger.1', 'bl2': 'soccer/ger.2', 'sea': 'soccer/ita.1', 'itb': 'soccer/ita.2',
      'fl1': 'soccer/fra.1', 'fl2': 'soccer/fra.2', 'ere': 'soccer/ned.1', 'por': 'soccer/por.1', 'mex': 'soccer/mex.1',
      'bra': 'soccer/bra.1', 'arg': 'soccer/arg.1', 'mls': 'soccer/usa.1', 'unl': 'soccer/uefa.nations', 'uwcl': 'soccer/uefa.wchampions',
      'cdr': 'soccer/esp.copa_del_rey', 'fif': 'soccer/fifa.friendly', 'efl': 'soccer/eng.2', 'elc': 'soccer/eng.2',
      'efa': 'soccer/eng.fa', 'facup': 'soccer/eng.fa', 'lcup': 'soccer/eng.league_cup', 'tur': 'soccer/tur.1', 'sco': 'soccer/sco.1',
      'bel': 'soccer/bel.1', 'den': 'soccer/den.1', 'nor': 'soccer/nor.1', 'swe': 'soccer/swe.1', 'jap': 'soccer/jpn.1', 'aus': 'soccer/aus.1',
      'lib': 'soccer/conmebol.libertadores', 'sud': 'soccer/conmebol.sudamericana', 'cof': 'soccer/fra.coupe_de_france',
      'dfb': 'soccer/ger.dfb_pokal', 'itc': 'soccer/ita.coppa_italia', 'nwsl': 'soccer/usa.nwsl', 'spl': 'soccer/ksa.1',
      'euroleague': 'basketball/euroleague', 'euro': 'basketball/euroleague',
      'atp': 'tennis/atp', 'wta': 'tennis/wta', 'ufc': 'mma/ufc',
      'pga': 'golf/pga', 'golf': 'golf/pga', 'lpga': 'golf/lpga',
      'f1': 'racing/f1', 'nascar': 'racing/nascar-premier', 'indycar': 'racing/irl', 'indy': 'racing/irl',
      'cfl': 'football/cfl', 'conl': 'soccer/concacaf.nations'}
ESPN = {}
TZOFF = {'EST': -5, 'EDT': -4, 'CST': -6, 'CDT': -5, 'MST': -7, 'MDT': -6, 'PST': -8, 'PDT': -7, 'ET': -5, 'PT': -8}
def clean_name(n):
    x = re.sub(r'\s*\((?:[^)]*(?:Prelims|Main Card|Early Prelims|[A-Za-z]*weight)[^)]*)\)\s*', ' ', n or '', flags=re.I)
    x = re.sub(r'\s*\([A-Za-z]{1,3}\)\s*$', '', x)
    return re.sub(r'\s+', ' ', x).strip()
def espn(lg, date):
    k = (lg, date)
    if k not in ESPN:
        extra = '&groups=50&limit=400' if lg in ('cbb', 'cwbb') else ('&groups=80&limit=300' if lg == 'cfb' else '')
        d = pub(f"https://site.api.espn.com/apis/site/v2/sports/{EP[lg]}/scoreboard?dates={date.replace('-', '')}{extra}") if lg in EP else None
        ESPN[k] = (d or {}).get('events', [])
    return ESPN[k]
def flatten_espn(events):
    out = []
    for e in events or []:
        comps = e.get('competitions') or [c for g in e.get('groupings', []) for c in g.get('competitions', [])]
        for c in comps or []:
            out.append((e, c))
    return out
def iso_ts(raw):
    if not raw: return None
    try: return int(dt.datetime.fromisoformat(str(raw).replace('Z', '+00:00')).timestamp())
    except Exception: return None
def espn_ts(e, comp=None):
    c = comp or ((e.get('competitions') or [None])[0]) or {}
    detail = ((c.get('status') or e.get('status') or {}).get('type') or {}).get('shortDetail') or ''
    raw = c.get('date') or e.get('date')
    m = re.search(r'(?:(\d{1,2})/(\d{1,2})\s*[-–]\s*)?(\d{1,2}):(\d{2})\s*(AM|PM)\s*([A-Z]{2,3})', detail, re.I)
    fb = iso_ts(raw)
    if not m: return fb
    month = day = None
    if m.group(1):
        month, day = int(m.group(1)), int(m.group(2))
    elif raw:
        try:
            d0 = dt.datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
            month, day = d0.month, d0.day
        except Exception:
            pass
    if not month: return fb
    year = dt.datetime.fromtimestamp(fb or int(NOW), dt.timezone.utc).year
    hh = int(m.group(3)) % 12 + (12 if m.group(5).upper() == 'PM' else 0)
    off = TZOFF.get(m.group(6).upper())
    if off is None: return fb
    try: return int(dt.datetime(year, month, day, hh, int(m.group(4)), tzinfo=dt.timezone(dt.timedelta(hours=off))).timestamp())
    except Exception: return fb
def comp_blob(c):
    if 'team' in c:
        t = c['team']
        return norm(' '.join(t.get(k, '') for k in ('displayName', 'shortDisplayName', 'abbreviation', 'name', 'location')))
    a = c.get('athlete') or {}
    return norm(' '.join(a.get(k, '') for k in ('displayName', 'shortName', 'fullName', 'lastName')))
def name_hit(n, blob):
    nn = norm(clean_name(n)); words = nn.split()
    return bool(words) and (nn in blob or words[-1] in blob.split())
def vs_from_comp(cs, short=None):
    names = []
    for c in cs or []:
        if 'team' in c:
            t = c['team']; names.append(t.get('displayName') or t.get('shortDisplayName') or t.get('abbreviation') or '')
        else:
            a = c.get('athlete') or {}; names.append(a.get('displayName') or a.get('shortName') or '')
    names = [x for x in names if x]
    if len(names) >= 2: return names[0] + ' vs ' + names[1], names
    return ((short or '').replace(' @ ', ' vs ') or (names[0] if names else None)), names
def game_from_espn(e, comp):
    st = (comp.get('status') or e.get('status') or {}).get('type') or {}
    ts = espn_ts(e, comp)
    cs = comp.get('competitors') or []
    title, teams = vs_from_comp(cs, e.get('shortName') or e.get('name'))
    score = ''
    if st.get('state') != 'pre':
        bits = []
        for c in cs:
            ab = (c.get('team') or {}).get('abbreviation') or (c.get('athlete') or {}).get('shortName') or (c.get('athlete') or {}).get('displayName', '')
            bits.append(f"{ab} {c.get('score', '')}")
        score = ' – '.join(bits)
    recs = []
    for c in cs:
        if c.get('records') and 'team' in c:
            recs.append(f"{c['team'].get('abbreviation')} " + ', '.join(r.get('summary', '') for r in (c.get('records') or [])[:1]))
    return dict(name=title, start=pt(ts) if ts else None, state=st.get('state'), detail=st.get('shortDetail'), src='ESPN',
                score=score, teams=teams,
                venue=((comp.get('venue') or {}).get('fullName')),
                records=recs,
                url=next((l.get('href') for l in e.get('links') or [] if 'gamecast' in (l.get('rel') or []) or 'summary' in (l.get('rel') or [])), None)), ts
def locate(info, end, kal):
    """Game start/status: ESPN scoreboard first, then Kalshi contract wording, then market close time."""
    names = [clean_name(n) for n in (info.get('teams') or []) if n]
    if not names and info.get('fav'): names = [clean_name(info.get('fav'))]
    if not names and info.get('team'): names = [clean_name(info.get('team'))]
    cands = []
    if names and info['league'] in EP:
        d0 = info['date']
        try:
            base = dt.date.fromisoformat(d0)
            dates = [d0, (base - dt.timedelta(days=1)).isoformat(), (base + dt.timedelta(days=1)).isoformat()]
        except Exception:
            dates = [d0]
        for date in dates:
            for e, comp in flatten_espn(espn(info['league'], date)):
                cs = comp.get('competitors') or []
                blobs = [comp_blob(c) for c in cs]
                n_hit = sum(any(name_hit(n, b) for b in blobs) for n in names if n)
                if n_hit >= min(2, len(names)):
                    cands.append((n_hit, len({id(e)}), e, comp))
        if cands:
            cands.sort(key=lambda x: -x[0])
            if len(names) >= 2 or len({(e.get('id'), c.get('id')) for _, _, e, c in cands}) == 1:
                g, ts = game_from_espn(cands[0][2], cands[0][3])
                if ts or g.get('name'):
                    if not g.get('start'):
                        g['start'] = info['date']
                        g['src'] = 'ESPN (date only)'
                    return g, ts
    codes = [c_.lower() for c_ in info.get('codes') or [] if c_]
    if not names and len(codes) >= 2 and info['league'] in EP:
        d0 = info['date']
        try:
            base = dt.date.fromisoformat(d0)
            dates = [d0, (base - dt.timedelta(days=1)).isoformat(), (base + dt.timedelta(days=1)).isoformat()]
        except Exception:
            dates = [d0]
        for date in dates:
            for e, comp in flatten_espn(espn(info['league'], date)):
                ab = [((t.get('team') or {}).get('abbreviation') or '').lower() for t in comp.get('competitors') or []]
                if sum(1 for c_ in codes[:2] if any(a_ == c_ or a_.startswith(c_) or c_.startswith(a_) for a_ in ab if a_)) >= 2:
                    g, ts = game_from_espn(e, comp)
                    if ts or g.get('name'):
                        if not g.get('start'):
                            g['start'] = info['date']
                            g['src'] = 'ESPN (date only)'
                        return g, ts
    occ = (kal or {}).get('occ'); rule = (kal or {}).get('rule') or ''; src = 'market close time'
    rm_ = re.search(r'scheduled for (\w{3}) (\d{1,2}), (\d{4}) at (\d{1,2}):(\d\d) (AM|PM) E[SD]T', rule)
    if rm_:
        hh = int(rm_.group(4)) % 12 + (12 if rm_.group(6) == 'PM' else 0); off = -4 if 'EDT' in rule else -5
        ts = dt.datetime(int(rm_.group(3)), MON[rm_.group(1).upper()], int(rm_.group(2)), hh, int(rm_.group(5)), tzinfo=dt.timezone(dt.timedelta(hours=off))).timestamp(); src = 'Kalshi contract rules'
        return dict(name=None, start=pt(ts), src=src, state=None, detail='', score=''), ts
    if end:
        ts = ets(end)
        return dict(name=None, start=pt(ts), src=src, state=None, detail='', score=''), ts
    return dict(name=None, start=info['date'], src='market date only', state=None, detail='', score=''), None
# ---------- 14. Whale open positions in the window (loaded in step 1) ----------
ET = dt.timezone(dt.timedelta(hours=-5))
D_LO = (dt.datetime.fromtimestamp(NOW, ET) - dt.timedelta(days=1)).date(); D_HI = dt.datetime.fromtimestamp(WIN_END, ET).date()
SLUG_RE = re.compile(r'^[a-z0-9]{2,8}-[a-z0-9-]+-20\d\d-\d\d-\d\d')
def slug_date(slug):
    m_ = re.search(r'-(20\d\d-\d\d-\d\d)', slug or '')
    try: return dt.date.fromisoformat(m_.group(1)) if m_ else None
    except Exception: return None
def bet_kind(info, q):
    k = info.get('kind')
    if k == 'prop': return 'prop'
    if k in ('moneyline', 'teamwin', 'draw', 'map'): return 'moneyline'
    if k in ('spread', 'total'): return k
    if is_btts(q): return 'other'
    if re.search(r'(?i)spread|handicap', q): return 'spread'
    if re.search(r'(?i)o/u|over/under|total', q):
        return 'prop' if info.get('player') or (match_stat(q) and ':' in (q or '') and not re.search(r'(?i)^.+vs.+?:\s*(1st half |first half )?o/?u', q or '')) else 'total'
    if match_stat(q) and not re.search(r'(?i)^spread:|^will ', q or ''): return 'prop'
    return 'other'
KCACHE, LCACHE = {}, {}
def kal_for(info, side, avg, cp, key):
    if key not in KCACHE:
        try: KCACHE[key] = kalshi(dict(info=info, side=side, avg_entry=avg, price=cp or 0))
        except Exception as ex: KCACHE[key] = dict(status='none', why='Kalshi lookup failed')
    k = dict(KCACHE[key])
    if k.get('status') == 'ok' and avg:
        k['edge_vs_whales'] = round((avg - k['price']) * 100, 1)
        try:
            import wallet_flags as _wf
            sl = _wf.slip_cents(k['price'], avg)
            if sl is not None:
                k['slip'] = round(sl, 1)
            k['light'] = 'green' if (sl is not None and sl < 0) else ('yellow' if sl is not None and sl < 2 else ('red' if sl is not None else ('green' if k['edge_vs_whales'] >= 0 else ('yellow' if k['edge_vs_whales'] >= -5 else 'red'))))
        except Exception:
            k['light'] = 'green' if k['edge_vs_whales'] >= 0 else ('yellow' if k['edge_vs_whales'] >= -5 else 'red')
    return k
def loc_for(info, end, kal, key):
    if key not in LCACHE:
        try: LCACHE[key] = locate(info, end, kal)
        except Exception: LCACHE[key] = (dict(name=None, start=info.get('date', ''), src='market date only', state=None, detail='', score=''), None)
    return LCACHE[key]
TODAY_ET = dt.datetime.fromtimestamp(NOW, dt.timezone(dt.timedelta(hours=-5))).date()
def in_win2(g, ts, sd=None):
    if g.get('state') == 'post': return False
    if g.get('state') == 'in': return True
    if ts is None: return bool(sd and sd >= TODAY_ET)
    return NOW - 3 * 3600 <= ts <= WIN_END
def phase(g, ts):
    if g.get('state') == 'in': return 'live'
    if ts and ts <= NOW: return 'live'
    return 'upcoming'
# OrcaLayer lenses (Proven / Smart / Copyable scale / Niche specialist; skip flippers and tiny size).
try:
    import orca_lenses as _ol
    _ol.refresh()
    _OL_SKIP = {w for w in list(cappers) if _ol.skip(w)}
    for w, c in cappers.items():
        f = _ol.flags(w)
        c['orca'] = f
        if f.get('proven'):
            c['skill_badge'] = c.get('skill_badge') or True
    print('orca lenses skip %d flipper/tiny cappers of %d' % (len(_OL_SKIP), len(cappers)), flush=True)
except Exception as _e:
    print('orca lenses failed:', _e, flush=True)
    _OL_SKIP = set()
BETS, LEAN_BETS, two_sided, TSTAT = [], [], 0, {}
for w, ps in POS.items():
    if w in _OL_SKIP or (w or '').lower() in _OL_SKIP:
        continue
    c = cappers.get(w) or {}
    sides = collections.defaultdict(set)
    for p in ps: sides[p.get('condition_id')].add(p.get('side'))
    st = TSTAT.setdefault(w, dict(loaded=len(ps), bets=0, value=0, hedged=0, small=0))
    for p in ps:
        slug = p.get('slug') or ''; sd = slug_date(slug)
        if not SLUG_RE.match(slug) or not sd or not (D_LO <= sd <= D_HI) or p.get('closed'): continue
        cp = p.get('current_price')
        if cp is None or cp >= 0.99 or cp <= 0.01: continue
        if len(sides[p.get('condition_id')]) > 1: two_sided += 1; st['hedged'] += 1; continue
        cost = p.get('initial_value') or p.get('buy_cost') or 0
        if cost < LEAN_MIN: st['small'] += 1; continue
        try: info = parse(dict(slug=slug, question=p.get('question') or ''))
        except Exception: info = dict(league=slug.split('-')[0], codes=[], date=str(sd), tail='', kind='other', teams=[])
        side = 'yes' if p.get('side') == 'token1' else 'no'
        avg = p.get('avg_entry')
        key = (p.get('condition_id'), side)
        kal = kal_for(info, side, avg, cp, key)
        mrow = MK_ALL.get(str(p.get('market_id'))) or {}
        g, ts = loc_for(info, mrow.get('end_date'), kal, p.get('condition_id'))
        if not in_win2(g, ts, sd): continue
        row = dict(wallet=w, name=wname(w), rank=c.get('rank'), rankAll=c.get('rankAll'), rank30=c.get('rank30'), _info=info, lastTs=p.get('last_trade_ts'), wr=c.get('win_rate'), resolved=c.get('resolved_markets'), cpnl=round(c.get('total_pnl') or 0),
                         qualified=qualifies(c), golden=golden(c), skill=bool(c.get('skill_badge')),
                         q=p.get('question'), slug=slug, market_id=str(p.get('market_id')), cid=p.get('condition_id'), side=side,
                         label=info.get(side) or p.get('outcome'), outcome=p.get('outcome'), kind=bet_kind(info, p.get('question') or ''), league=info['league'].upper(),
                         shares=round(p.get('tokens') or 0, 1), avg=avg, now=cp, cost=round(cost), value=round(p.get('current_value') or 0), upnl=round(p.get('pnl') or 0), upct=p.get('pnl_pct'),
                         firstTs=p.get('first_trade_ts'), cons=(p.get('whale_consensus') or {}), top100=True, src='whale positions', kalshi=kal, game=g, startTs=int(ts) if ts else None, phase=phase(g, ts))
        LEAN_BETS.append(row)
        if cost < A.min: st['small'] += 1; continue
        st['bets'] += 1; st['value'] += p.get('current_value') or 0
        BETS.append(row)
# ---------- 15. Recent buys: qualified whales, game in window ----------
BUYS = []
for r in RAW_BUYS:
    sd = slug_date(r['slug'])
    if not sd or not (D_LO <= sd <= D_HI) or not r['side']: continue
    if (r['price'] or 0) > 0.95: continue
    if r['now'] is not None and (r['now'] >= 0.99 or r['now'] <= 0.01): continue  # market already decided
    if not qual_h(r['wallet'], r['wr'], r['wpnl']): continue
    oc = (r['pos'] or {}).get('other_side_cost') or 0; pc = (r['pos'] or {}).get('cost') or 0
    try: info = parse(dict(slug=r['slug'], question=r['q'] or ''))
    except Exception: info = dict(league=r['slug'].split('-')[0], codes=[], date=str(sd), tail='', kind='other', teams=[])
    kal = kal_for(info, r['side'], r['price'], r['now'], (r['condition_id'], r['side']))
    mrow = MK_ALL.get(str(r['market_id'])) or {}
    g, ts = loc_for(info, mrow.get('end_date'), kal, r['condition_id'])
    if not in_win2(g, ts, sd): continue
    c = cappers.get((r['wallet'] or '').lower())
    BUYS.append(dict(ts=r['ts'], wallet=r['wallet'], name=wname(r['wallet']), rankAll=(c or {}).get('rankAll'), rank30=(c or {}).get('rank30'), wr=r['wr'], wpnl=round(r['wpnl'] or 0), top100=bool(c), rank=(c or {}).get('rank'),
                     golden=gold_h(r['wallet'], r['wr'], r['wpnl']), q=r['q'], slug=r['slug'], market_id=r['market_id'], cid=r['condition_id'], side=r['side'],
                     label=info.get(r['side']) or r['side'].upper(), kind=bet_kind(info, r['q'] or ''), league=info['league'].upper(), price=r['price'], now=r['now'],
                     usd=r['usd'], shares=round(r['shares'] or 0, 1), posCost=round(pc), hedged=bool(pc and oc > 0.25 * pc), kalshi=kal, game=g, startTs=int(ts) if ts else None, phase=phase(g, ts)))
# evidence score (his site's 100-point evidence rubric, OrcaLayer + Kalshi price only)
def evidence(row, last_ts, others_60, others_any):
    age = NOW - (last_ts or 0)
    rec = 25 if age <= 3600 else 20 if age <= 3 * 3600 else 15 if age <= 6 * 3600 else 10 if age <= 86400 else 0
    hist_ = 20 if row.get('golden') else (15 if row.get('qualified', True) else 0)
    agree = 20 if others_60 else (10 if others_any else 0)
    k = row['kalshi']; kq = 20 if k.get('status') == 'ok' else 0
    kp = 10 if k.get('status') == 'ok' and k.get('edge_vs_whales') is not None and k['edge_vs_whales'] >= 0 else 0
    return dict(score=rec + hist_ + agree + kq + kp, parts={'Recency': rec, 'Capper record': hist_, 'Independent agreement': agree, 'Kalshi quote': kq, 'Kalshi price vs capper': kp})
for b in BUYS:
    same = [x for x in BUYS if x['cid'] == b['cid'] and x['side'] == b['side'] and (x['wallet'] or '').lower() != (b['wallet'] or '').lower()]
    b['agree60'] = len({x['wallet'] for x in same if abs(x['ts'] - b['ts']) <= 3600}); b['agreeAll'] = len({x['wallet'] for x in same})
    b['qualified'] = True; b.update(evidence(b, b['ts'], b['agree60'], b['agreeAll']))
for b in BETS:
    same = [x for x in BETS if x['cid'] == b['cid'] and x['side'] == b['side'] and x['wallet'] != b['wallet']]
    near = [x for x in same if x['firstTs'] and b['firstTs'] and abs(x['firstTs'] - b['firstTs']) <= 3600]
    lb = max([x['ts'] for x in BUYS if (x['wallet'] or '').lower() == b['wallet'] and x['cid'] == b['cid']] + [b['firstTs'] or 0])
    b['lastBuyTs'] = lb or None; b['agree60'] = len(near); b['agreeAll'] = len(same)
    b.update(evidence(b, lb, len(near), len(same)))
BETS.sort(key=lambda x: (0 if x['phase'] == 'live' else 1, x['startTs'] or 9e12, -x['cost']))
_g = collections.OrderedDict()
for b in sorted(BUYS, key=lambda x: x['ts']):
    k_ = ((b['wallet'] or '').lower(), b['cid'], b['side'])
    if k_ not in _g: _g[k_] = dict(b, fills=1, firstTs=b['ts'], cost_px=b['usd'] * (b['price'] or 0))
    else:
        g_ = _g[k_]; g_['fills'] += 1; g_['usd'] += b['usd']; g_['shares'] = round((g_['shares'] or 0) + (b['shares'] or 0), 1); g_['cost_px'] += b['usd'] * (b['price'] or 0)
        g_['ts'] = b['ts']; g_['posCost'] = b['posCost']; g_['hedged'] = b['hedged']; g_['now'] = b['now']
        g_['agree60'] = max(g_['agree60'], b['agree60']); g_['score'] = max(g_['score'], b['score']); g_['parts'] = b['parts'] if b['score'] >= g_['score'] else g_['parts']
for g_ in _g.values():
    g_['price'] = round(g_.pop('cost_px') / g_['usd'], 3) if g_['usd'] else g_['price']
BUYS = sorted(_g.values(), key=lambda x: -x['ts'])
_two = collections.defaultdict(set)
for b in BUYS: _two[((b['wallet'] or '').lower(), b['cid'])].add(b['side'])
for b in BUYS:
    if len(_two[((b['wallet'] or '').lower(), b['cid'])]) > 1: b['hedged'] = True; b['twoSided'] = True
def evkey(slug): m_ = re.match(r'(.+?-20\d\d-\d\d-\d\d)', slug or ''); return m_.group(1) if m_ else slug
_ev = {}
_cand = [(r_['game'], r_['startTs'], r_['slug']) for r_ in BETS + BUYS + LEAN_BETS if r_.get('startTs')]
for g_, t_, sl_ in sorted(_cand, key=lambda c_: 0 if c_[0].get('src') in ('ESPN', 'Kalshi contract rules') else 1):
    if 'same match' not in (g_.get('src') or ''): _ev.setdefault(evkey(sl_), (g_, t_))
for r_ in BETS + BUYS + LEAN_BETS:
    ek = evkey(r_.get('slug'))
    if ek in _ev:
        g0, t0 = _ev[ek]
        weak = (not r_.get('startTs')) or (r_['game'].get('src') in ('market close time', 'market date only', None, ''))
        need_name = not (r_.get('game') or {}).get('name')
        if weak or (need_name and g0.get('name') and g0.get('src') in ('ESPN', 'Kalshi contract rules')):
            r_['game'] = dict(g0, src=(g0.get('src') or '') + ' (same match)')
            if t0: r_['startTs'] = t0
    r_['phase'] = phase(r_['game'], r_.get('startTs'))
# ---------- 16. Picks: group the whales' open $500+ positions by market side ----------
# Rank (Noel): price band first (65-84¢ best), then backing-whale quality (copyable WR/ROI), then net money / one-sided share, then whale count.
# Kalshi tabs (Top 20, Fun): a pick must have a verified Kalshi contract. Top 20 needs 2+ whales; Fun needs 1+.
# Polymarket tab: the same rules ($500+, 12h window, no hedgers) but NO Kalshi contract. Never duplicates a Kalshi-tab pick.
def score(s):
    n = len(s['backers']); wr = (sum(b['wr'] or 0 for b in s['backers']) / n) if n else 0
    parts = {
        'Consensus': max(0, min(25, 10 + 5 * (n - 2))),
        'Capper record': round(max(0, min(25, (wr - 50) / 15 * 25)), 1),
        'Money': round(max(0, min(15, math.log10(max(s['invested'], 1) / 1000) / 2 * 15)), 1),
        'One-sided': round(max(0, 15 * s['invested'] / (s['invested'] + s['opp_money']) - min(5, 2.5 * s['opp_qualified'])), 1),
        'Golden': 0 if not s['golden'] else (6 if s['golden'] == 1 else 10),
        'Fresh money': round(10 * min(1, s['fresh24'] / max(s['invested'], 1)), 1) if s['fresh24'] > s['fresh24_opp'] else 0,
    }
    s['parts'] = parts; s['score'] = round(sum(parts.values()))
grp = collections.defaultdict(list)
for b in BETS: grp[(b['cid'], b['side'])].append(b)
def oside(x): return 'no' if x == 'yes' else 'yes'
signals = []
for (cid, side), bs in grp.items():
    b0 = bs[0]; opp = grp.get((cid, oside(side)), [])
    inv = sum(b['cost'] for b in bs); oppm = sum(b['cost'] for b in opp)
    avg = sum(b['cost'] * (b['avg'] or 0) for b in bs) / inv if inv else None
    f24 = sum(FLOW[(b['wallet'], cid, side)][0] for b in bs); f24o = sum(FLOW[(b['wallet'], cid, oside(side))][0] for b in opp)
    backers = [dict(wallet=b['wallet'], name=b['name'], cost=b['cost'], avg=b['avg'], wr=b['wr'], resolved=b['resolved'], pnl=b['cpnl'], rank=b['rank'], rankAll=b.get('rankAll') or (cappers.get(b['wallet']) or {}).get('rankAll'), rank30=b.get('rank30'),
                    golden=b['golden'], skill=bool(b.get('skill') or (cappers.get(b['wallet']) or {}).get('skill_badge') or ((cappers.get(b['wallet']) or {}).get('orca') or {}).get('proven')), orca=(cappers.get(b['wallet']) or {}).get('orca') or {}, top100=True, first_ts=b['firstTs'], last_ts=b.get('lastTs'), trades=None,
                    buy24=round(FLOW[(b['wallet'], cid, side)][0]), sell24=round(FLOW[(b['wallet'], cid, side)][1]),
                    flow=('Buying more' if FLOW[(b['wallet'], cid, side)][0] > FLOW[(b['wallet'], cid, side)][1] else ('Trimming' if FLOW[(b['wallet'], cid, side)][1] > 0 else 'Holding'))) for b in sorted(bs, key=lambda x: (x.get('rank') or 999))]
    signals.append(dict(id=f"{cid}:{side}", market_id=b0['market_id'], condition_id=cid, question=b0['q'], slug=b0['slug'], side=side, label=b0['label'], info=b0['_info'],
        price=b0['now'], backers=backers, opposing=[dict(name=o['name'], wallet=o['wallet'], cost=o['cost'], avg=o['avg'], wr=o['wr'], qualified=True, golden=o['golden'], rank=o['rank'], rankAll=(cappers.get(o['wallet']) or {}).get('rankAll'), rank30=(cappers.get(o['wallet']) or {}).get('rank30')) for o in opp],
        invested=inv, avg_entry=avg, opp_money=oppm, opp_count=len(opp), opp_qualified=len(opp), golden=sum(b['golden'] for b in bs), net=inv - oppm,
        fresh24=round(f24), fresh24_opp=round(f24o), side_total_all=None, side_count_all=None, opp_total_all=None, opp_count_all=None, hedge_all=None,
        kalshi=b0['kalshi'], game=b0['game'], start_ts=b0['startTs'], risks=[]))
for s in signals:
    if s['kalshi'].get('status') == 'ok' and s['avg_entry']:
        s['kalshi'] = dict(s['kalshi'], edge_vs_whales=round((s['avg_entry'] - s['kalshi']['price']) * 100, 1)); e_ = s['kalshi']['edge_vs_whales']
        try:
            import wallet_flags as _wf
            sl = _wf.slip_cents(s['kalshi'].get('price'), s['avg_entry'])
            if sl is not None:
                s['kalshi']['slip'] = round(sl, 1)
            s['kalshi']['light'] = 'green' if sl is not None and sl < 0 else ('yellow' if sl is not None and sl < 2 else ('red' if sl is not None else ('green' if e_ >= 0 else ('yellow' if e_ >= -5 else 'red'))))
        except Exception:
            s['kalshi']['light'] = 'green' if e_ >= 0 else ('yellow' if e_ >= -5 else 'red')
    score(s)
def used_price(s):
    k = s['kalshi']
    if k.get('status') == 'ok' and k.get('price') is not None: return k['price']
    return s.get('price')
def price_band(px):
    if px is None: return 'mid'
    c = px * 100
    if c < 45: return 'longshot'
    if c >= 95: return 'glue'
    if 65 <= c <= 84: return 'best'
    return 'mid'
def is_started(s):
    g = s.get('game') or {}
    if g.get('state') in ('in', 'post'): return True
    ts = s.get('start_ts')
    if ts and ts <= NOW: return True
    return False
LIVE_SECS = int(3 * 3600)
def is_over(s):
    """Final only: ESPN post, or started more than ~3.5 hours ago without an in-play state."""
    g = s.get('game') or {}
    r = s.get('refresh') or {}
    if g.get('state') == 'post' or r.get('state') == 'post' or r.get('ended') or r.get('final'):
        return True
    if g.get('state') == 'in' or r.get('state') == 'in' or s.get('phase') == 'live':
        return False
    ts = s.get('start_ts') or s.get('startTs')
    if ts and ts <= NOW and (NOW - ts) > LIVE_SECS:
        return True
    return False
def one_share(s):
    tot = (s['invested'] or 0) + (s['opp_money'] or 0)
    return (s['invested'] / tot) if tot > 0 else 1.0
def over_cents(s):
    px, avg = used_price(s), s.get('avg_entry')
    if px is None or not avg: return None
    return round((px - avg) * 100, 1)
def pick_id(s):
    return hashlib.sha1(s['id'].encode()).hexdigest()[:6].upper()
def strength_of(s):
    n = len(s['backers']); share = s['one_sided_share']; band = s['price_band']; kind = (s.get('info') or {}).get('kind')
    # caps first: under 45, 95+, Split (share < 65%) never Go big
    if band == 'longshot' or band == 'glue' or share < 0.65:
        return 'Small'
    word = 'Go big' if (n >= 3 or (s['invested'] >= 10000 and (not s['opp_money'] or s['opp_money'] < s['invested'] * 0.15))) else ('Normal' if n >= 2 else 'Small')
    # spreads cap at Normal unless 3+ whales and share >= 65%
    if kind == 'spread' and not (n >= 3 and share >= 0.65) and word == 'Go big':
        word = 'Normal'
    return word
_TOP100_W = set()
try:
    import top_cappers as _tc_rank
    _TOP100_W = set(_tc_rank.pinned_wallets())
    _TOP100_W.update((c.get('wallet') or '').lower() for c in (_tc_rank.load_store().get('cappers') or []))
except Exception:
    _TOP100_W = set()

def annotate(s):

    s['used_price'] = used_price(s)
    s['price_band'] = price_band(s['used_price'])
    s['one_sided_share'] = one_share(s)
    s['split'] = s['one_sided_share'] < 0.65
    s['over_cents'] = over_cents(s)
    s['pricier'] = s['over_cents'] is not None and s['over_cents'] > 3
    s['too_pricier'] = s['over_cents'] is not None and s['over_cents'] > 5
    s['started'] = is_started(s)
    s['pick_id'] = pick_id(s)
    s['strength'] = strength_of(s)
    s['glue'] = s['price_band'] == 'glue'
def best_rank(s):
    return min((b.get('rankAll') or b.get('rank') or b.get('rank30') or 999) for b in s['backers']) if s['backers'] else 999
try:
    import capper_history as _ch_rank
    try:
        import whale_windows as _ww
        _ww_store = _ch_rank.load()
        _ww_known = {w for r in (_ww_store.get('picks') or {}).values() for w in (r.get('backers') or {})}
        _ww.refresh(list(cappers.keys()) + sorted(_ww_known))
        _ww_proven = [c['wallet'] for c in _ch_rank.summarize(_ww_store, None, None) if c.get('proven')]
        _ww.discover(list(cappers.keys()) + sorted(_ww_known), _ww_proven, {w: c.get('name') for w, c in cappers.items() if c.get('name')})
    except Exception as _e:
        print('whale_windows failed (using cached windows):', _e)
    try:
        import backfill as _bf
        _bf.refresh(list(_ww.load_tracked().get('wallets', {}).keys()) + sorted(_ww_known) + (_ct.promoted_wallets() if _ct else []))
    except Exception as _e:
        print('backfill failed (using cached records):', _e)
    try:
        import first_activity as _fa
        _fa.refresh(list(_ww.load_tracked().get('wallets', {}).keys()) + sorted(_ww_known) + list(cappers.keys()))
    except Exception as _e:
        print('first_activity failed (using cached ages):', _e)
    _QMAP = _ch_rank.quality_map(_ch_rank.load())
except Exception:
    _ch_rank = None
    _QMAP = {}
def backer_quality(s):
    if not _QMAP or not _ch_rank:
        return 0
    return _ch_rank.backer_quality(s.get('backers') or [], _QMAP, _lg(s))['quality']
def _lg(s):
    return ((s.get('info') or {}).get('league') or s.get('league') or '')
# Price band first, then backing-whale quality, then net money, one-sided share, whale count.
def rank_key(s):
    band = 0 if s.get('price_band') == 'best' else (1 if s.get('price_band') == 'mid' else 2)
    # Conviction (Noel, Nov 13): throwaway-size bets barely count toward net money / agreement; big bets are boosted.
    if _QMAP and _ch_rank:
        net = _ch_rank.conviction_net(s.get('backers') or [], s.get('opposing') or [], _QMAP, _lg(s))
        cnt = _ch_rank.conviction_count(s.get('backers') or [], _QMAP, _lg(s))
    else:
        net, cnt = (s.get('net') or 0), len(s['backers'])
    tier = _ch_rank.vet_tier(s.get('backers') or [], _QMAP, _lg(s)) if (_QMAP and _ch_rank) else 1
    s['vet_tier'] = tier
    proven_n = 0; lens_n = 0; top100_n = 0
    for b in (s.get('backers') or []):
        oc = b.get('orca') or (cappers.get((b.get('wallet') or '').lower()) or {}).get('orca') or {}
        if oc.get('proven') or b.get('skill'):
            proven_n += 1
        if oc.get('proven') or oc.get('smart') or oc.get('copyable') or oc.get('niche'):
            lens_n += 1
        bw = (b.get('wallet') or '').lower()
        if bw and bw in _TOP100_W:
            top100_n += 1
    s['orcaProven'] = proven_n
    s['consensus'] = proven_n >= 2
    s['orcaLens'] = lens_n
    s['top100Backers'] = top100_n
    # Vetting first (Noel, Nov 14): picks with a vetted 10+ sample backer, then vetted small sample, then unvetted.
    # Nov 24: 2+ Orca Proven cappers (consensus) and Copyable/Niche/Smart lenses bump the pick next.
    return (tier, band, -int(s['consensus']), -int(s.get('top100Backers') or 0), -lens_n, -backer_quality(s), -net, -(s.get('one_sided_share') or 0), -cnt, best_rank(s), -(s.get('score') or 0))
for s in signals: annotate(s)
signals.sort(key=rank_key)
ONK = [s for s in signals if s['kalshi'].get('status') == 'ok']
OFFK = [s for s in signals if s['kalshi'].get('status') != 'ok']
# market detail (crowd size: all wallets any size, total $ per side) for the pick candidates only
for s in ONK[:30]:
    d = orca('/api/v2/market/' + s['market_id'])
    if not d: continue
    sd, od = s['side'], oside(s['side'])
    s.update(side_count_all=d.get(f'{sd}_team_net_total_count'), side_total_all=round(d.get(f'{sd}_team_net_total_invested') or 0),
             opp_count_all=d.get(f'{od}_team_net_total_count'), opp_total_all=round(d.get(f'{od}_team_net_total_invested') or 0),
             hedge_all=round(((d.get('hedge') or {}).get('all') or {}).get('hedged_total') or 0))
    for key in (f'{sd}_team_net', f'{sd}_team', f'{od}_team_net', f'{od}_team'):
        for h in d.get(key) or []:
            w = (h.get('wallet') or '').lower()
            if w in cappers and h.get('name') and not cappers[w].get('name'): cappers[w]['name'] = h['name']
# Eligibility:
# Top 20: Kalshi ok, 2+ whales, not started, not under 45¢, not 95¢+, one-sided share >= 55%, not overpriced >3¢ vs whale avg entry.
# Glue (shown on Top 20 page, not singles): Kalshi ok, 2+ whales, 95¢+, not started.
# Fun: remaining Kalshi-ok, 1+, not started (includes under-45 as Small, Split <55%, Pricier, 1-whale, 95¢+ 1-whale as glue).
# Poly: Kalshi-free only, hide started; never duplicates a Kalshi-tab pick.
def is_prop_sig(s):
    info = s.get('info') or {}
    q = s.get('question') or ''
    if is_btts(q): return False
    return info.get('kind') == 'prop' or bet_kind(info, q) == 'prop'
def is_long_sig(s):
    px = s.get('used_price')
    if px is None or px < 0.10 or px > 0.20: return False
    if len(s.get('backers') or []) < 2: return False
    if is_over(s): return False
    if (s.get('one_sided_share') or 0) < 0.55: return False
    return True
PROPS, LONGSHOTS, _pl = [], [], set()
for s in signals:
    if is_over(s) or not s['backers']: continue
    if is_long_sig(s):
        LONGSHOTS.append(s); _pl.add(s['id'])
    if is_prop_sig(s):
        PROPS.append(s); _pl.add(s['id'])
PROPS.sort(key=rank_key); LONGSHOTS.sort(key=rank_key)
BIGGEST = [x for x in signals if x.get('backers') and not is_over(x)]
BIGGEST.sort(key=lambda x: (-max((b.get('cost') or 0) for b in x['backers']), -(x.get('invested') or 0)))
UPCOMING = [x for x in signals if x.get('backers') and not is_started(x) and x.get('start_ts') and NOW < x['start_ts'] <= NOW + 24 * 3600]
UPCOMING.sort(key=lambda x: (x.get('start_ts') or 10**12, -(x.get('invested') or 0)))
CONS, GLUE, FUN, _mk = [], [], [], set()
for s in ONK:
    if is_over(s) or not s['backers'] or s['market_id'] in _mk or s['id'] in _pl or is_prop_sig(s): continue
    n = len(s['backers']); band = s['price_band']; share = s['one_sided_share']
    if n >= A.wallets and band == 'glue':
        GLUE.append(s); _mk.add(s['market_id']); continue
    if n >= A.wallets and band not in ('longshot', 'glue') and share >= 0.55 and s.get('vet_tier', 2) < 2:  # Noel Nov 17: no price check (pricier stays a note only)
        CONS.append(s); _mk.add(s['market_id']); continue
for s in ONK:
    if is_over(s) or s in CONS or s in GLUE or s['market_id'] in _mk or not s['backers'] or s['id'] in _pl or is_prop_sig(s) or is_long_sig(s): continue
    FUN.append(s); _mk.add(s['market_id'])
# Unvetted picks never make Top 20 (no padding). Keep only the top 20 on the Top 20 list; overflow eligible picks still show on Fun.
if len(CONS) > 20:
    FUN = CONS[20:] + FUN
    CONS = CONS[:20]
# Polymarket-only tab: every unmatched pick that passed the shared rules, excluding started games.
# A pick with a verified Kalshi contract is NEVER placed here (ONK / CONS / FUN / GLUE only).
POLY, _pmk = [], set()
for s in OFFK:
    if is_over(s) or not s['backers']: continue
    if s['market_id'] in _mk or s['market_id'] in _pmk: continue  # already on a Kalshi tab, or weaker side of a poly market
    if s['id'] in _pl or is_prop_sig(s) or is_long_sig(s): continue  # Props / Longshots tabs own these
    POLY.append(s); _pmk.add(s['market_id'])
NOT_ON_KALSHI = OFFK
# names may have been learned from market detail: refresh
for r_ in BETS + BUYS: r_['name'] = wname(r_['wallet'])
for s in signals:
    for b in s['backers'] + s['opposing']: b['name'] = wname(b['wallet'])
# per-sport record for the backers of the top 3 picks (OrcaLayer backtest by league prefix; <= 9 calls)
SP = {}
for s in CONS[:3]:
    lg = s['info']['league']
    for b in s['backers'][:3]:
        d = orca(f"/api/v2/whale/{b['wallet']}/backtest", {'limit': 1000, 'slug_prefix': lg})
        sm = (d or {}).get('summary') or {}
        b['sport'] = dict(n=sm.get('resolved'), wr=sm.get('win_rate'), pnl=sm.get('total_pnl')) if sm.get('resolved') else None

# ---------- 11. History + results ----------
HP = os.path.join(HERE, 'history.json')
hist = json.load(open(HP)) if os.path.exists(HP) else {'scans': [], 'picks': {}}
cur_ids = set()
for s in CONS[:20] + GLUE[:12] + FUN[:20] + POLY[:20] + PROPS[:20] + LONGSHOTS[:20] + [x for x in BIGGEST[:30] if x['id'] not in {c['id'] for c in CONS[:20] + GLUE[:12] + FUN[:20] + POLY[:20] + PROPS[:20] + LONGSHOTS[:20]}] + [x for x in UPCOMING[:30] if x['id'] not in {c['id'] for c in CONS[:20] + GLUE[:12] + FUN[:20] + POLY[:20] + PROPS[:20] + LONGSHOTS[:20] + BIGGEST[:30]}]:
    cur_ids.add(s['id']); p = hist['picks'].get(s['id'])
    k = s['kalshi']
    if s in LONGSHOTS: tier = 'longshots'
    elif s in PROPS: tier = 'props'
    elif s in BIGGEST and s not in CONS and s not in GLUE and s not in FUN and s not in POLY and s not in UPCOMING: tier = 'biggest'
    elif s in UPCOMING and s not in CONS and s not in GLUE and s not in FUN and s not in POLY and s not in BIGGEST: tier = 'upcoming'
    elif s in POLY: tier = 'poly'
    elif s in FUN: tier = 'fun'
    elif s in GLUE: tier = 'glue'
    else: tier = 'top'
    ktxt = (f"{k['action']} {k['contract']} @ {round(k['price']*100)}¢" if k.get('status') == 'ok' else ('Polymarket only' if tier == 'poly' else 'No Kalshi match'))
    rec = dict(tier=tier, q=s['question'], label=s['label'], slug=s['slug'], market_id=s['market_id'], side=s['side'], score=s['score'], whales=len(s['backers']),
               invested=s['invested'], start=s['game']['start'], kalshi=ktxt,
               kprice=k.get('price'), last_seen=NOW)
    if p: p.update(rec); p['scans'] = p.get('scans', 1) + 1
    else: rec.update(first_seen=NOW, scans=1, first_score=s['score'], result=None); hist['picks'][s['id']] = rec
# grade picks not currently active via OrcaLayer market detail (closed + final price)
for pid, p in hist['picks'].items():
    if p.get('result') or pid in cur_ids: continue
    d = orca('/api/v2/market/' + p['market_id'])
    m = (d or {}).get('market') or {}
    if m.get('closed'):
        py = m.get('price_yes')
        if py is not None and py in (0, 1) or (py is not None and (py >= 0.99 or py <= 0.01)):
            won = (py >= 0.99) == (p['side'] == 'yes'); p['result'] = 'W' if won else 'L'; p['graded'] = NOW
hist['scans'].append(dict(ts=NOW, signals=len(CONS), fun=len(FUN), poly=len(POLY), glue=len(GLUE), props=len(PROPS), longshots=len(LONGSHOTS), biggest=len(BIGGEST), upcoming=len(UPCOMING), calls=CALLS['n'], cappers=len(cappers), bets=len(BETS), buys=len(BUYS), wallets=len(POS)))
hist['scans'] = hist['scans'][-50:]
json.dump(hist, open(HP, 'w'), indent=1)
# ---------- 12. Output ----------
def slim(s):
    k = s['kalshi']
    share = s.get('one_sided_share')
    return dict(id=s['id'], q=s['question'], label=s['label'], kind=s['info']['kind'], league=s['info']['league'].upper(), slug=s['slug'],
        score=s['score'], parts=s['parts'], price=round(s['price'], 3), avgEntry=round(s['avg_entry'], 3) if s['avg_entry'] else None,
        whales=len(s['backers']), invested=s['invested'], net=s['net'], oneSidedShare=round(share, 4) if share is not None else None,
        priceBand=s.get('price_band'), split=bool(s.get('split')), glue=bool(s.get('glue')), pricier=bool(s.get('pricier')),
        overCents=s.get('over_cents'), pickId=s.get('pick_id'), strength=s.get('strength'), started=bool(s.get('started')), consensus=bool(s.get('consensus')), orcaProven=s.get('orcaProven') or 0, orcaLens=s.get('orcaLens') or 0,
        totalBackers=(s['side_count_all'] or None), golden=s['golden'], oppMoney=s['opp_money'], oppCount=s['opp_count'], oppQualified=s['opp_qualified'],
        fresh24=s['fresh24'], fresh24Opp=s['fresh24_opp'], sideAll=s['side_total_all'], sideCountAll=s['side_count_all'], oppAll=s['opp_total_all'], oppCountAll=s['opp_count_all'],
        hedgeAll=s['hedge_all'], game=s['game'], startTs=int(s.get('start_ts') or 0),
        backers=[dict(name=b['name'], cost=b['cost'], avg=round(b['avg'], 3) if b['avg'] else None, wr=b['wr'], resolved=b['resolved'], pnl=round(b['pnl'] or 0), rank=b['rank'],
                      golden=b['golden'], skill=b['skill'], orca=b.get('orca') or {}, flow=b.get('flow'), buy24=b.get('buy24'), sell24=b.get('sell24'),
                      sport=b.get('sport'), wallet=b['wallet'], top100=b.get('top100'), rankAll=b.get('rankAll'), rank30=b.get('rank30'), firstTs=b.get('first_ts'), lastTs=b.get('last_ts'), trades=b.get('trades')) for b in s['backers'][:10]],
        opposing=[dict(name=o['name'], wallet=o['wallet'], cost=o['cost'], avg=round(o['avg'], 3) if o.get('avg') else None, wr=o.get('wr'), qualified=o['qualified'], golden=o['golden'], rank=o.get('rank'), rankAll=o.get('rankAll'), rank30=o.get('rank30')) for o in sorted(s['opposing'], key=lambda o: -o['cost'])[:6]],
        kalshi={kk: vv for kk, vv in k.items()}, risks=s.get('risks', []))
TRADERS = []
for w, c in cappers.items():
    st = TSTAT.get(w) or {}
    TRADERS.append(dict(wallet=w, name=wname(w), rank=c['rank'], rankAll=c.get('rankAll'), rank30=c.get('rank30'), pnl30=round(c['pnl30']) if c.get('pnl30') is not None else None, sportsPct=c.get('sports_pct'), pnl=round(c.get('total_pnl') or 0), wr=c.get('win_rate'), resolved=c.get('resolved_markets'),
                        wins=c.get('wins'), losses=c.get('losses'), pf=c.get('profit_factor'), mwr=c.get('market_win_rate'), avgEntry=c.get('avg_entry_price'), vol=round(c.get('total_volume') or 0),
                        lastTs=c.get('last_trade_ts'), skill=bool(c.get('skill_badge')), skillEdge=c.get('skill_edge_cents'), qualified=qualifies(c), golden=golden(c),
                        loaded=st.get('loaded'), bets=st.get('bets', 0), value=round(st.get('value', 0)), hedged=st.get('hedged', 0)))
def risks(s_):
    r = []
    if s_['opp_money'] > s_['invested']: r.append(f"More top-whale money against ({s_['opp_money']:,}) than for ({s_['invested']:,}).")
    if s_['opp_qualified']: r.append(f"{s_['opp_qualified']} top-100 whale(s) hold the other side.")
    if s_['kalshi'].get('status') != 'ok': r.append('No verified Kalshi contract: ' + (s_['kalshi'].get('why') or '') + '.')
    elif (s_['kalshi'].get('edge_vs_whales') or 0) < 0: r.append(f"Kalshi price is {abs(s_['kalshi']['edge_vs_whales'])}¢ above the whales' average entry.")
    if s_['fresh24_opp'] > s_['fresh24']: r.append('More fresh 24h money went to the other side.')
    if any((b.get('resolved') or 0) < 10 for b in s_['backers'] if b.get('resolved') is not None): r.append('At least one backer has fewer than 10 markets resolved all-time.')
    if s_.get('split'): r.append(f"Split: only {round((s_.get('one_sided_share') or 0)*100)}% of qualified-whale money is on this side.")
    if s_.get('pricier') and s_.get('over_cents') is not None: r.append(f"Pricier: current price is {s_['over_cents']}¢ above the whales' average entry.")
    if (s_.get('game') or {}).get('src') != 'ESPN': r.append('Start time not confirmed by ESPN (' + (s_.get('game') or {}).get('src', 'unknown') + ').')
    return r
for s_ in CONS + FUN + POLY + GLUE + PROPS + LONGSHOTS + BIGGEST + UPCOMING: s_['risks'] = risks(s_)
out = dict(scannedAt=pt(NOW), ts=NOW, secs=round(time.time() - T0), settings=dict(cappers=A.cappers, min=A.min, wallets=A.wallets, markets=A.markets, windowH=WIN_H),
    coverage=dict(tiers=TIER_STATS, cappers=len(cappers), qualified=sum(qualifies(c) for c in cappers.values()), golden=sum(golden(c) for c in cappers.values()),
                  marketsFound=found_markets, marketsInWindow=in_window, marketsScanned=min(30, len(ONK)), hedgedExcluded=two_sided, twoSidedExcluded=two_sided, lbAll=LB, lb30=LB, pool=POOL_STATS, notOnKalshi=len(NOT_ON_KALSHI), picksOnKalshi=len(ONK), sideGroups=len(signals),
                  walletsLoaded=len(POS), positionsLoaded=sum(len(v) for v in POS.values()), bets=len(BETS), buysRaw=len(RAW_BUYS), buys=len(BUYS),
                  orcaCalls=CALLS['n'], orcaErrors=CALLS['errors'][:10], kalshiSeries=len(KM), kalshiMatched=len(ONK),
                  espnLeagues=len({k[0] for k in ESPN})),
    signals=[slim(s) for s in CONS[:20]], totalSignals=len(CONS), fun=[slim(s) for s in FUN[:20]], totalFun=len(FUN),
    poly=[slim(s) for s in POLY[:20]], totalPoly=len(POLY), glue=[slim(s) for s in GLUE[:12]], totalGlue=len(GLUE),
    props=[slim(s) for s in PROPS[:20]], totalProps=len(PROPS), longshots=[slim(s) for s in LONGSHOTS[:20]], totalLongshots=len(LONGSHOTS),
    biggest=[slim(s) for s in BIGGEST[:30]], totalBiggest=len(BIGGEST),
    upcoming=[slim(s) for s in UPCOMING[:30]], totalUpcoming=len(UPCOMING),
    bets=BETS[:220], buys=BUYS[:160], traders=TRADERS,
    history=sorted([dict(id=k, **{kk: v[kk] for kk in ('tier', 'q', 'label', 'score', 'whales', 'invested', 'start', 'kalshi', 'kprice', 'first_seen', 'last_seen', 'scans', 'result', 'graded') if kk in v},
                         active=k in cur_ids) for k, v in hist['picks'].items()], key=lambda x: -x['last_seen'])[:80],
    scans=hist['scans'][-20:])
json.dump(out, open(os.path.join(HERE, 'page_data.json'), 'w'), separators=(',', ':'))
print(f"consensus={len(CONS)} fun={len(FUN)} poly={len(POLY)} glue={len(GLUE)} props={len(PROPS)} longshots={len(LONGSHOTS)} biggest={len(BIGGEST)} upcoming={len(UPCOMING)} all={len(signals)} groups={len(signals)} onKalshi={len(ONK)} offKalshi={len(OFFK)} cappers={len(cappers)} orca_calls={CALLS['n']} errors={len(CALLS['errors'])} secs={out['secs']} kalshi_ok={out['coverage']['kalshiMatched']}")
for s in CONS[:8] + GLUE[:2] + FUN[:3] + POLY[:3] + PROPS[:3] + LONGSHOTS[:3] + BIGGEST[:3]: print(len(s['backers']), s['net'], s.get('one_sided_share'), s.get('price_band'), s.get('strength'), s['question'], '|', s['label'], '|', s['invested'], '|', s['kalshi'].get('action'), s['kalshi'].get('contract'), s['kalshi'].get('price'), 'biggest' if s in BIGGEST and s not in CONS and s not in FUN and s not in POLY and s not in PROPS and s not in LONGSHOTS and s not in GLUE else ('longshot' if s in LONGSHOTS else ('prop' if s in PROPS else ('poly' if s in POLY else ('glue' if s in GLUE else ('fun' if s in FUN else 'top'))))))
# ---------- 13. Page embed (wallets kept for Polymarket profile links) ----------
for b_ in BETS: b_.pop('_info', None)
emb = json.loads(json.dumps(out))
try:
    import orca_lenses as _ol2
    if _ol2.state().get('ts'):
        pass
    else:
        _ol2.refresh()
    emb['orcaLenses'] = _ol2.payload()
except Exception as _e:
    print('orca lenses embed failed:', _e, flush=True)
def kslim(k): return {kk: k.get(kk) for kk in ('status', 'why', 'action', 'price', 'contract', 'ticker', 'edge_vs_whales', 'slip', 'light', 'rule', 'yesAsk', 'noAsk', 'marketTitle', 'eventTitle', 'oppTicker', 'oppContract', 'oppAction', 'oppPrice', 'yesSubTitle', 'noSubTitle') if k.get(kk) is not None}
for r_ in emb['bets'] + emb['buys']:
    r_['kalshi'] = kslim(r_['kalshi'])
    if r_['kalshi'].get('rule'): r_['kalshi']['rule'] = r_['kalshi']['rule'][:160]
    r_['game'] = {kk: vv for kk, vv in r_['game'].items() if vv not in (None, '', [])}
for r_ in emb['buys']:
    r_['kalshi'].pop('rule', None)
    for kk in ('market_id', 'slug', 'qualified'): r_.pop(kk, None)
for r_ in emb['bets']:
    for kk in ('market_id', 'slug', '_info'): r_.pop(kk, None)
import capper_history as _ch
_ch_store = _ch.update_store(emb, hist)
emb['capperHistory'] = _ch.page_payload(emb, hist, _ch_store)
# Floor / 36h open positions first so Golden Picks can use the full Kalshi-matched set (not just 9 recent buys).
try:
    import coming_up as _cu
    import floor_positions as _fp
    _fl_rows, _fl_ok = _fp.build_rows(emb.get('capperHistory') or {}, NOW)
except Exception as _e:
    print('floor positions failed:', _e)
    _cu = None
    _fp = None
    _fl_rows, _fl_ok = [], set()
try:
    import proven as _pv
    # Restrict Golden to the 36-hour window (live grace 3h, upcoming 36h).
    _golden_rows = []
    for _r in _fl_rows or []:
        _ts = _r.get('startTs')
        if _ts is None or (NOW - 3 * 3600 <= _ts <= NOW + 36 * 3600):
            _golden_rows.append(_r)
    emb['provenPicks'] = _pv.build(emb, _ch_store, window_rows=_golden_rows)
except Exception as _e:
    print('proven picks failed:', _e)
try:
    if _cu is None:
        import coming_up as _cu
    if _fp is None:
        import floor_positions as _fp
        _fl_rows, _fl_ok = _fp.build_rows(emb.get('capperHistory') or {}, NOW)
    # Noel Nov 17: every floor capper's open $500+ pre-game position (games up to 7 days out) is read straight from Polymarket and
    # matched to Kalshi with this file's own matcher; it replaces the scan-time LEAN_BETS rows for those cappers.
    _fl_w = set(_fp.floor_wallets(emb.get('capperHistory') or {}))
    _lean = [r_ for r_ in LEAN_BETS if (r_.get('wallet') or '').lower() not in _fl_ok] + _fl_rows
    CU_END = NOW + _fp.WINDOW_DAYS * 86400
    # Copy already-pulled 30d leaderboard PnL and last trade time onto history so the quality filter can use them.
    try:
        _hist = emb.get('capperHistory') or {}
        _by = {(c.get('wallet') or '').lower(): c for c in (_hist.get('cappers') or [])}
        for _w, _c in (cappers or {}).items():
            rec = _by.get((_w or '').lower())
            if not rec:
                continue
            if rec.get('pnl30') is None and _c.get('pnl30') is not None:
                rec['pnl30'] = _c.get('pnl30')
            ts = _c.get('last_trade_ts') or _c.get('lastTs')
            if ts and not rec.get('lastTs'):
                rec['lastTs'] = ts
    except Exception as _e:
        print('quality field attach failed:', _e)
    emb['comingUp'] = _cu.build(_lean, emb.get('capperHistory') or {}, NOW, CU_END, proven=emb.get('provenPicks'))

    emb['missing_picks'] = _fp.check_missing(_fl_rows, emb['comingUp'], NOW)
    emb['totalComingUp'] = len(emb['comingUp'])
    try:
        import top_cappers as _tc2
        emb['topCappers'] = _tc2.build(emb.get('capperHistory') or {}, emb.get('orcaLenses') or {}, emb.get('provenPicks') or {}, now=NOW)
    except Exception as _e:
        print('top cappers failed:', _e)
        emb['topCappers'] = {'updatedAt': '', 'count': 0, 'pinned': [], 'cappers': []}
    try:
        try:
            _prev_emb = json.load(open(os.path.join(HERE, 'page_embed.json')))
            _prev_fs = _prev_emb.get('sideFirstSeen') if isinstance(_prev_emb, dict) else None
        except Exception:
            _prev_fs = None
        emb['sideFirstSeen'] = _cu.stamp_first_seen(emb['comingUp'], _prev_fs, NOW)
    except Exception as _e:
        print('first-seen stamp failed:', _e)
    try:
        import hot_week as _hw
        emb['hotWeek'] = _hw.build(emb, NOW)
        _hot = _hw.hot_wallet_set(emb['hotWeek'])
        for _g in emb['comingUp']:
            for _m in _g.get('markets') or []:
                for _s in _m.get('sides') or []:
                    for _b in _s.get('backers') or []:
                        _b['hot'] = (_b.get('wallet') or '').lower() in _hot
    except Exception as _e:
        print('hot week failed:', _e)
        emb.setdefault('hotWeek', dict(ts=int(NOW), cappers=[], games=[]))
    emb['comingUpCappers'] = _cu.capper_count(emb['comingUp'])
    print('comingUp cards', emb['totalComingUp'], 'cappers', emb['comingUpCappers'], 'leanBets', len(LEAN_BETS), flush=True)

    try:
        from public_slate import write_from_data as write_public_slate
        write_public_slate(emb)
    except Exception as _e:
        print('public_slate skipped:', _e)
except Exception as _e:
    print('comingUp failed:', _e)
    emb.setdefault('comingUp', []); emb.setdefault('totalComingUp', 0)
try:
    import politics_econ as _pe
    emb['politicsEcon'] = _pe.build(emb.get('politicsEcon'), NOW, full=True, log=print)
except Exception as _e:
    print('politicsEcon failed, keeping previous:', _e)
    emb.setdefault('politicsEcon', dict(ts=int(NOW), cappers=[], picks=[]))
try:
    import kalshi_cappers as _kc
    _kc.attach(emb, NOW)
except Exception as _e:
    print('kalshiCappers failed:', _e, flush=True)
    emb.setdefault('kalshiCappers', {'cappers': [], 'coverage': {}, 'blocklist': ['Wiseandstrong']})
try:
    import bet_size as _bsz
    _bsz.annotate_payload(emb)

    try:
        import best_double as _bd
        emb["bestDouble"] = _bd.build_from_whale_payload(emb) or _bd.empty_state()
        try:
            print("double-grade count (display only, nothing hidden):", json.dumps(_bd.gate_summary_whale(emb)), flush=True)
        except Exception as _e:
            print("quality gate summary failed:", _e, flush=True)
    except Exception as _e:
        print("bestDouble failed:", _e, flush=True)
    try:
        import alerts as _al
        _al.build(emb, now=NOW, fetch=False, log=print)
    except Exception as _e:
        print("alerts failed:", _e, flush=True)
        emb.setdefault("alerts", {"updatedAt": "", "count": 0, "alerts": []})
except Exception as _e:
    print('bet size labels failed:', _e)
# Dec 3 display-only notes (Smart Money score, capper rings, screener finds, price check). Badges only.
import pw_notes as _pwn
_pwn.safe_annotate(emb, full_scan=True)
json.dump(emb, open(os.path.join(HERE, 'page_embed.json'), 'w'), separators=(',', ':'))
open(os.path.join(HERE, 'page_data_line.txt'), 'w').write('const DATA: ScanData = ' + json.dumps(emb, separators=(',', ':')) + ';')
print('embed bytes', len(json.dumps(emb, separators=(',', ':'))))
import subprocess; subprocess.run([sys.executable, os.path.join(HERE, 'compact.py')])
