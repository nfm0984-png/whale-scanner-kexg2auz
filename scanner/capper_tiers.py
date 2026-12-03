#!/usr/bin/env python3
"""Rotating capper scan tiers (Noel, Dec 3 2026 9:29 AM PT: "can we do more").

Tier 1, every hourly scan
    Orca Proven lens + every capper that already clears the record floor (capper_history.eligibility == [])
    + screener-promoted cappers + wallets with a $5k+ sports BUY in the last 4h that are already in the
    leaderboard pool or roster (unknown big bettors are queued for the next sweep's grading instead).
Tier 2, every hourly scan + rotation
    The top sports whales the last discovery walk classified (same pool order and same >=50% sports rule as
    the old hourly walk; positions are fetched fresh every run). On top of that a rotating slice of 480 more
    pool wallets (leaderboards, Orca lenses and all-time ranks to ~3,700; ~4,500 wallets) is re-checked each run, so the whole pool is
    re-walked about every 10 hourly runs and newly active sports whales are picked up between sweeps. Demotion uses
    the scanner's existing rules every run: known-ineligible records are skipped and wallets under 50% sports
    (or with no open positions) are not loaded.
Tier 3, two sweeps a day (~7 AM and ~2 PM PT, 250 wallets each)
    OrcaLayer /business/screener (SPORTS) wallets not already covered are graded with the scanner's own
    record pipeline (90-day Polymarket backfill, windows, first trade, MM/one-off flags) and promoted only
    when capper_history.eligibility() returns [] (the unchanged record floor) and the capper is not Cold.
    Promoted cappers re-graded at every sweep; any that fail the floor or turn Cold are demoted. The sweep then runs the full leaderboard discovery walk
    (scan.py without --tiered) that rebuilds Tier 2.
Pick gates and scoring are untouched: tiers only decide whose open positions get loaded.
"""
import json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, 'capper_tiers.json')
T1_TARGET = 60
T2_CAP = 200   # keep every wallet the old top-200 walk chose (no coverage loss vs the hourly walk)
ROT_POOL = 480          # pool wallets re-checked per hourly run (24 position batches, ~10s); the pool cycles in ~10 runs
HOT_MIN_USD = 5000
HOT_MINUTES = 240
SWEEP_N = 250
MIN_RAW_CACHE = 500
RESCREEN_DAYS = 3        # a wallet graded and not promoted is not re-graded for 3 days
ROSTER_MAX_AGE = 36 * 3600   # older roster -> hourly scan falls back to the full discovery walk
LOG_KEEP = 60


def load():
    try:
        d = json.load(open(PATH))
    except Exception:
        d = {}
    for k, v in (('roster', []), ('pool', []), ('promoted', {}), ('demoted', {}), ('screened', {}), ('hotQueue', {}),
                 ('log', []), ('cursor', 0), ('sweeps', [])):
        d.setdefault(k, v)
    return d


def save(d):
    d['updatedTs'] = int(time.time())
    tmp = PATH + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(d, f, separators=(',', ':'))
    os.replace(tmp, PATH)


def roster_fresh(d=None):
    d = d or load()
    return bool(d.get('roster')) and time.time() - (d.get('walkTs') or 0) <= ROSTER_MAX_AGE


def promoted_wallets(d=None):
    d = d or load()
    return list((d.get('promoted') or {}).keys())


# ---------- Tier 1 extra: recent big sports bettors ----------
def hot_wallets(orca):
    """{wallet: usd} for $5k+ sports BUYs in the last 4h (1 OrcaLayer call)."""
    ra = orca('/api/v2/whale-alerts', {'minutes': HOT_MINUTES, 'min_usd': HOT_MIN_USD, 'limit': 500,
                                       'category': 'SPORTS', 'smart_only': 'false'})
    out = {}
    for a in (ra or {}).get('alerts') or []:
        tr, wh = a.get('trade') or {}, a.get('whale') or {}
        if (tr.get('action') or '').upper() != 'BUY':
            continue
        w = (wh.get('wallet') or '').lower()
        if w:
            out[w] = out.get(w, 0) + float(tr.get('usd_amount') or 0)
    return out


# ---------- Tier 2 rotation: the rest of the leaderboard pool, a slice per hourly run ----------
def rotation_slice(d, skip):
    """Next ROT_POOL pool wallets (in the walk's pool order) that are not already in this scan. Returns rows in the
    same shape the walk uses (all-time rank kept, so rank fields match the old walk). Advances the cursor."""
    pool = d.get('pool') or []
    if not pool:
        return []
    cur = int(d.get('cursor') or 0) % len(pool)
    out, n = [], 0
    while n < len(pool) and len(out) < ROT_POOL:
        p = pool[(cur + n) % len(pool)]
        n += 1
        w = p[0]
        if w in skip:
            continue
        out.append(dict(rank=p[1], wallet=w, name=p[3] if len(p) > 3 else None, pnl_usd=None, volume_usd=None, trades=None,
                        resolved_markets=0, resolved_won=0, win_rate=None, src=p[2] or 'all-time'))
    d['cursor'] = (cur + n) % len(pool)
    d['lastRotation'] = dict(ts=int(time.time()), start=cur, size=len(out), pool=len(pool),
                             cycleRuns=-(-len(pool) // max(1, ROT_POOL)))
    return out


def _log(d, kind, **kw):
    d['log'] = ((d.get('log') or []) + [dict(ts=int(time.time()), kind=kind, **kw)])[-LOG_KEEP:]


# ---------- Tier 2 rebuild from the discovery walk (scan.py legacy mode) ----------
ROW_KEYS = ('rank', 'wallet', 'name', 'pnl_usd', 'volume_usd', 'trades', 'resolved_markets', 'resolved_won', 'win_rate',
            'profit_factor', 'skill_badge', 'skill_edge_cents', 'market_win_rate', 'last_trade_ts', 'avg_entry_price',
            'src', 'prio', 'ord')


def update_from_walk(chosen_rows, pool_rows, t1=None):
    """Save the walk's chosen rows (Proven first, then pool order) as the roster. Tier 2 = roster rows outside
    the Tier 1 core, capped at T2_CAP; Tier 1 rows are always kept."""
    d = load()
    if t1 is not None:
        d['t1'] = sorted(t1)
    t1s = set(d.get('t1') or [])
    roster, n2 = [], 0
    for r in chosen_rows:
        w = (r.get('wallet') or '').lower()
        if not w:
            continue
        if w not in t1s:
            if n2 >= T2_CAP:
                continue
            n2 += 1
        d['demoted'].pop(w, None)  # re-classified as a sports whale by the walk
        roster.append({k: r.get(k) for k in ROW_KEYS if r.get(k) is not None} | {'wallet': w})
    d['roster'] = roster
    d['tier2n'] = n2
    seen, pool = set(), []
    for r in pool_rows:
        w = (r.get('wallet') or '').lower()
        if w and w not in seen:
            seen.add(w)
            pool.append([w, r.get('rank') if r.get('src') == 'all-time' else None, r.get('src'), r.get('name')])
    d['pool'] = pool
    d['walkTs'] = int(time.time())
    d['cursor'] = 0
    _log(d, 'walk', roster=len(roster), tier2=n2, pool=len(d['pool']))
    save(d)
    print(f"tiers: roster saved, {len(roster)} rows ({n2} Tier 2), pool {len(d['pool'])}", flush=True)
    return d


# ---------- Tier 3 sweep ----------
def screener_rows(orca, slot):
    """250 sports wallets. AM sweep walks the all-time P&L list, PM sweep the ROI list; offsets advance
    each day so the two sweeps keep reaching new wallets (500+ different wallets a day)."""
    day = int(time.time() // 86400)
    sort = 'pnl' if slot == 'am' else 'roi'
    off = (day % 4) * SWEEP_N
    d = orca('/api/v2/business/screener', {'category': 'SPORTS', 'min_category_pct': 50, 'active_days': 30,
                                           'min_resolved': 30, 'sort': sort, 'limit': SWEEP_N, 'offset': off,
                                           'smart_only': 'false', 'exclude_farmers': 'true', 'exclude_bots': 'true'})
    return (d or {}).get('wallets') or [], dict(sort=sort, offset=off)


def grade(wallets):
    """Run the scanner's own record pipeline on these wallets and return {wallet: capper_row}.
    Same functions and thresholds the hourly scan uses; no shortcuts."""
    import backfill as bf, whale_windows as ww, first_activity as fa, wallet_flags as wf, capper_history as ch
    ws = list(dict.fromkeys(w.lower() for w in wallets if w))
    if not ws:
        return {}
    _snap_before()
    if len(_BEFORE.get('bfraw') or ()) < MIN_RAW_CACHE and not os.environ.get('TIERS_ALLOW_COLD_CACHE'):
        # Without the 90-day raw cache, backfill.aggregate() would rewrite backfill.json from the candidates alone.
        raise RuntimeError('backfill raw cache missing (%d wallets); sweep skipped to protect capper records' % len(_BEFORE.get('bfraw') or ()))
    bf.refresh(ws, budget_s=900)
    ww.refresh(ws)
    fa.refresh(ws, budget_s=300)
    wf.ensure(ws)
    base = ch.load_tracked_wallets
    extra = {w: {'wallet': w, 'name': ''} for w in ws}
    ch.load_tracked_wallets = lambda: {**extra, **base()}
    try:
        rows = ch.summarize(ch.load(), None, None)
    finally:
        ch.load_tracked_wallets = base
    want = set(ws)
    return {r['wallet']: r for r in rows if r.get('wallet') in want}


_BEFORE = {}
def _stores():
    import backfill as bf, whale_windows as ww, first_activity as fa, wallet_flags as wf
    return {'bfraw': (lambda: bf._load(bf.RAW), lambda d: bf._save(d, bf.RAW)),
            'ww': (ww.load, ww.save),
            'fa': (fa.load, lambda d: json.dump(d, open(fa.PATH, 'w'), separators=(',', ':'))),
            'wf': (wf.load_stats, wf.save_stats)}


def _snap_before():
    for k, (ld, _) in _stores().items():
        try:
            _BEFORE[k] = set((ld() or {}).get('wallets') or {})
        except Exception:
            _BEFORE[k] = None


def prune_new(keep):
    """Drop graded wallets that were new to the caches and were not promoted, so the committed record files
    (backfill.json, whale_windows.json, wallet_stats.json) do not grow by ~500 wallets a day."""
    import backfill as bf
    keep = set(keep)
    dropped = 0
    for k, (ld, sv) in _stores().items():
        before = _BEFORE.get(k)
        if before is None:
            continue
        d = ld() or {}
        wsd = d.get('wallets') or {}
        gone = [w for w in wsd if w not in before and w not in keep]
        for w in gone:
            wsd.pop(w, None)
        if gone:
            sv(d)
            dropped = max(dropped, len(gone))
        if k == 'bfraw':
            bf.aggregate(d)
    return dropped


def summary_of(c, why):
    b = c.get('big') or {}
    win = c.get('win') or {}
    return dict(name=c.get('name') or '', why=why, bigN=b.get('n'), bigRoi=b.get('roi'), bigProfit=b.get('profit'),
                n=c.get('n'), w=c.get('w'), l=c.get('l'), roi=c.get('roi'), f14roi=(c.get('f14') or {}).get('roi'),
                kShare=c.get('kShare'), ageDays=c.get('ageDays'), badge=c.get('badge'), quality=c.get('quality'),
                month=(win.get('month') or {}).get('pnl'), year=(win.get('year') or {}).get('pnl'), all=(win.get('all') or {}).get('pnl'))


def promo_why(ch, c):
    """Unchanged record floor (capper_history.eligibility) plus one stricter bar for the screener only:
    a Cold capper (month, year or all-time P&L negative) is not promoted, and a promoted capper that turns
    Cold is demoted."""
    why = list(ch.eligibility(c))
    if c.get('badge') == 'Cold':
        why.append('Cold (month, year or all-time P&L negative)')
    return why


def sweep(slot, orca):
    from orca import CALLS
    t0 = time.time()
    c0 = CALLS['n']
    d = load()
    rows, how = screener_rows(orca, slot)
    covered = {r['wallet'] for r in d['roster']} | set(d['promoted'])
    try:
        import capper_history as ch
        covered |= set(ch.load_tracked_wallets())
    except Exception:
        pass
    cands = [(r.get('wallet') or '').lower() for r in rows]
    recent = {w for w, r in (d.get('screened') or {}).items() if time.time() - (r.get('ts') or 0) < RESCREEN_DAYS * 86400}
    n_recent = sum(1 for w in cands if w in recent)
    cands = [w for w in cands if w and w not in covered and w not in recent]
    queued = [w for w in d['hotQueue'] if w not in covered and w not in cands]
    todo = cands + queued
    graded = grade(todo + list(d['promoted']))
    import capper_history as ch
    promoted, demoted, results = [], [], {}
    for w in todo:
        c = graded.get(w)
        if not c:
            results[w] = dict(why=['no graded record'])
            continue
        why = promo_why(ch, c)
        results[w] = summary_of(c, why)
        if not why:
            d['promoted'][w] = dict(ts=int(time.time()), src='hot' if w in d['hotQueue'] else 'screener-' + slot,
                                    **summary_of(c, []))
            d['demoted'].pop(w, None)
            promoted.append(w)
    for w in list(d['promoted']):
        if w in promoted:
            continue
        c = graded.get(w)
        if c is None:
            continue
        why = promo_why(ch, c)
        if why:
            d['demoted'][w] = dict(ts=int(time.time()), why=why, tier=1, **summary_of(c, why))
            d['promoted'].pop(w)
            demoted.append(w)
    for w in todo:
        d['screened'][w] = dict(ts=int(time.time()), eligible=not results[w].get('why'), why=(results[w].get('why') or [])[:4])
    # keep the screened log bounded (newest 3000)
    if len(d['screened']) > 3000:
        d['screened'] = dict(sorted(d['screened'].items(), key=lambda kv: -kv[1].get('ts', 0))[:3000])
    d['hotQueue'] = {}
    try:
        pruned = prune_new(list(d['promoted']))
    except Exception as e:
        pruned = 'failed: %s' % e
    rec = dict(ts=int(time.time()), slot=slot, screener=len(rows), how=how, new=len(cands), skippedRecent=n_recent, pruned=pruned, hotGraded=len(queued),
               graded=sum(1 for w in todo if w in graded), promoted=promoted, demoted=demoted,
               orcaCalls=CALLS['n'] - c0, secs=round(time.time() - t0))
    d['sweeps'] = (d['sweeps'] + [rec])[-20:]
    d['lastSweep'] = rec | {'results': {w: results[w] for w in todo if results[w].get('bigN') is not None}}
    _log(d, 'sweep', slot=slot, promoted=promoted, demoted=demoted)
    save(d)
    print(f"capper sweep {slot}: screener {len(rows)} ({how}), {len(cands)} new + {len(queued)} hot queued graded, "
          f"{len(promoted)} promoted, {len(demoted)} demoted, {CALLS['n'] - c0} OrcaLayer calls, {time.time() - t0:.0f}s", flush=True)
    for w in promoted:
        p = d['promoted'][w]
        print(f"  + {p.get('name') or w[:10]}: big {p.get('bigN')} bets ROI {p.get('bigRoi')}% profit ${p.get('bigProfit')}", flush=True)
    return rec


if __name__ == '__main__':
    sys.path.insert(0, HERE)
    from orca import orca
    cmd = sys.argv[1] if len(sys.argv) > 1 else ''
    if cmd == 'sweep':
        slot = sys.argv[2] if len(sys.argv) > 2 else ('am' if time.gmtime().tm_hour < 19 else 'pm')
        sweep(slot, orca)
    else:
        d = load()
        print(json.dumps(dict(roster=len(d['roster']), tier2=d.get('tier2n'), t1=len(d.get('t1') or []), pool=len(d['pool']), promoted=len(d['promoted']),
                              demoted=len(d['demoted']), walkTs=d.get('walkTs'), lastRotation=d.get('lastRotation'),
                              sweeps=d['sweeps'][-2:]), indent=1))
