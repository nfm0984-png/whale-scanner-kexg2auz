#!/usr/bin/env python3
"""Durable per-capper pick history.

Never wipes graded picks (HIT/MISSED/PUSH). scan.py and refresh.py append and
grade; a backfill can mine existing git page_embed.json + history.json.
"""
import json, os, time, datetime as dt, subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
PATH = os.path.join(HERE, 'capper_history.json')
MIN_SAMPLE = 5
MIN_QUALITY_SAMPLE = 10  # below this, whale quality is neutral (not boosted)
SHRINK_K = 10
LOW_EDGE_ROI = 2.0  # percent; near-zero or worse is demoted
HIGH_VOL_RISKED = 20000
PT = dt.timezone(dt.timedelta(hours=-8))

def pt(ts):
    return dt.datetime.fromtimestamp(int(ts), PT).strftime('%a %b %-d · %-I:%M %p PT')

def load():
    if not os.path.exists(PATH):
        return {'updatedTs': 0, 'updatedAt': '', 'minSample': MIN_SAMPLE, 'picks': {}}
    try:
        d = json.load(open(PATH))
    except Exception:
        return {'updatedTs': 0, 'updatedAt': '', 'minSample': MIN_SAMPLE, 'picks': {}}
    d.setdefault('picks', {})
    d.setdefault('minSample', MIN_SAMPLE)
    return d

def save(data):
    data['minSample'] = MIN_SAMPLE
    data['updatedTs'] = int(time.time())
    data['updatedAt'] = pt(data['updatedTs'])
    tmp = PATH + '.tmp'
    json.dump(data, open(tmp, 'w'), separators=(',', ':'))
    os.replace(tmp, PATH)

def _merge_backer(dst, b):
    w = (b.get('wallet') or '').lower()
    if not w:
        return
    cur = dst.setdefault(w, {'wallet': w})
    name = b.get('name')
    if name:
        cur['name'] = name
    for k in ('cost', 'avg', 'rankAll', 'rank', 'golden'):
        v = b.get(k)
        if v is not None and v != '':
            cur[k] = v

def ingest_pick(store, pid, meta, backers):
    if not pid:
        return
    rec = store['picks'].setdefault(pid, {'id': pid, 'backers': {}})
    rec.setdefault('backers', {})
    # Never overwrite a graded result with a blank/open state.
    locked = rec.get('result') in ('W', 'L', 'push')
    for k, v in (meta or {}).items():
        if v is None or v == '':
            continue
        if locked and k in ('result', 'graded') and rec.get('result') in ('W', 'L', 'push'):
            continue
        rec[k] = v
    for b in backers or []:
        if isinstance(b, dict):
            _merge_backer(rec['backers'], b)

def _kalshi_bits(k, p=None):
    k = k or {}
    p = p or {}
    return dict(
        kAct=k.get('action') or p.get('kAct'),
        kTicker=k.get('ticker') or p.get('kTicker'),
        kContract=k.get('contract') or p.get('kContract'),
        kprice=k.get('price') if k.get('price') is not None else (p.get('kprice') if p.get('kprice') is not None else p.get('kPrice')),
        kalshi=p.get('kalshi') if isinstance(p.get('kalshi'), str) else ((k.get('action') or '') + ' ' + (k.get('contract') or '')).strip(),
    )

def ingest_from_lists(store, lists, bets=None, hist=None):
    for p in lists or []:
        pid = p.get('id')
        if not pid:
            q, lab, side = p.get('q') or p.get('question'), p.get('label'), p.get('side')
            if p.get('cid') and side:
                pid = str(p.get('cid')) + ':' + side
            else:
                continue
        g = p.get('game') or {}
        k = p.get('kalshi') if isinstance(p.get('kalshi'), dict) else {}
        meta = dict(q=p.get('q') or p.get('question'), label=p.get('label'),
                    side=pid.split(':')[-1] if ':' in str(pid) else p.get('side'),
                    league=(p.get('league') or (p.get('info') or {}).get('league') or ''),
                    start=g.get('start') or p.get('start'), startTs=p.get('startTs') or p.get('start_ts'),
                    slug=p.get('slug'), kind=p.get('kind') or (p.get('info') or {}).get('kind'),
                    **_kalshi_bits(k, p))
        lg = (meta.get('league') or '')
        if lg:
            meta['league'] = str(lg).upper()
        r = ((p.get('refresh') or {}).get('final') if isinstance(p.get('refresh'), dict) else None) or p.get('result')
        if r in ('W', 'L', 'push'):
            meta['result'] = r
            meta['graded'] = (p.get('refresh') or {}).get('at') or p.get('graded')
        ingest_pick(store, pid, meta, p.get('backers') or [])
    for b in bets or []:
        cid = b.get('cid') or b.get('condition_id') or ''
        side = b.get('side') or ''
        if not cid or not side:
            continue
        pid = str(cid) + ':' + side
        g = b.get('game') or {}
        k = b.get('kalshi') if isinstance(b.get('kalshi'), dict) else {}
        meta = dict(q=b.get('q'), label=b.get('label'), side=side, league=(b.get('league') or '').upper(),
                    start=g.get('start') or b.get('start'), startTs=b.get('startTs'), kind=b.get('kind'),
                    **_kalshi_bits(k, b))
        ingest_pick(store, pid, meta, [dict(
            wallet=b.get('wallet'), name=b.get('name'),
            cost=b.get('cost') if b.get('cost') is not None else b.get('usd'),
            avg=b.get('avg') if b.get('avg') is not None else b.get('price'),
            rankAll=b.get('rankAll'), rank=b.get('rank'), golden=b.get('golden'))])
    if hist:
        hp = hist.get('picks') if isinstance(hist, dict) and 'picks' in hist else (hist if isinstance(hist, dict) else {})
        for pid, h in (hp or {}).items():
            meta = dict(q=h.get('q'), label=h.get('label'), side=h.get('side'), start=h.get('start'),
                        slug=h.get('slug'), tier=h.get('tier'), kalshi=h.get('kalshi'), kprice=h.get('kprice'))
            if h.get('result') in ('W', 'L', 'push'):
                meta['result'] = h['result']
                meta['graded'] = h.get('graded')
            ingest_pick(store, pid, meta, h.get('backers') or [])

def profit_of(cost, avg, result):
    try:
        cost = float(cost)
    except (TypeError, ValueError):
        return None
    if cost <= 0 or result not in ('W', 'L'):
        return None
    if result == 'L':
        return -cost
    try:
        avg = float(avg)
    except (TypeError, ValueError):
        return None
    if avg <= 0:
        return None
    return cost * (1 - avg) / avg

def is_copyable(rec):
    """Kalshi-matchable singles in copyable price bands (10–94¢). W/L only."""
    if not rec or rec.get('result') not in ('W', 'L'):
        return False
    px = rec.get('kprice')
    matched = bool(rec.get('kAct') and rec.get('kContract'))
    if not matched and px is not None and rec.get('kAct'):
        matched = True
    if not matched and isinstance(rec.get('kalshi'), str) and px is not None:
        k = rec['kalshi'].upper()
        if 'POLYMARKET ONLY' in k or 'NO KALSHI' in k or 'NO VERIFIED' in k:
            matched = False
        elif 'BUY' in k or 'YES' in k or 'NO' in k or '¢' in rec['kalshi']:
            matched = True
    if not matched or px is None:
        return False
    try:
        c = float(px) * 100
    except (TypeError, ValueError):
        return False
    return 10 <= c < 95

def current_ids_from_embed(emb):
    ids = set()
    if not emb:
        return ids
    for k in ('signals', 'fun', 'poly', 'glue', 'props', 'longshots', 'biggest', 'upcoming'):
        for p in emb.get(k) or []:
            if p.get('id'):
                ids.add(p['id'])
    for b in (emb.get('bets') or []) + (emb.get('buys') or []):
        cid = b.get('cid') or b.get('condition_id') or ''
        side = b.get('side') or ''
        if cid and side:
            ids.add(str(cid) + ':' + side)
    return ids

def summarize(store, traders=None, current_ids=None, windows=None):
    current_ids = current_ids or set()
    if windows is None:
        windows = load_windows()
    caps = {}
    for pid, rec in (store.get('picks') or {}).items():
        backers = rec.get('backers') or {}
        if not backers:
            continue
        is_current = pid in current_ids
        graded = rec.get('result') in ('W', 'L', 'push')
        # Keep every graded pick forever. Only keep ungraded picks if they are still in this scan.
        if not graded and not is_current:
            continue
        for w, b in backers.items():
            c = caps.setdefault(w, {
                'wallet': w, 'name': b.get('name') or '', 'rankAll': b.get('rankAll'),
                'rank': b.get('rank'), 'golden': bool(b.get('golden')),
                'w': 0, 'l': 0, 'push': 0, 'open': 0, 'n': 0,
                'profit': 0.0, 'risked': 0.0, 'picks': [],
                'cw': 0, 'cl': 0, 'cprofit': 0.0, 'crisked': 0.0,
            })
            if b.get('name'):
                c['name'] = b['name']
            if b.get('rankAll') is not None:
                c['rankAll'] = b['rankAll']
            if b.get('rank') is not None:
                c['rank'] = b['rank']
            if b.get('golden'):
                c['golden'] = True
            result = rec.get('result') if rec.get('result') in ('W', 'L', 'push') else None
            cost = b.get('cost')
            avg = b.get('avg')
            pr = profit_of(cost, avg, result)
            if result == 'W':
                c['w'] += 1
                if cost:
                    c['risked'] += float(cost)
                if pr is not None:
                    c['profit'] += pr
            elif result == 'L':
                c['l'] += 1
                if cost:
                    c['risked'] += float(cost)
                if pr is not None:
                    c['profit'] += pr
            elif result == 'push':
                c['push'] += 1
            else:
                c['open'] += 1
            if is_copyable(rec) and result in ('W', 'L'):
                if result == 'W':
                    c['cw'] += 1
                else:
                    c['cl'] += 1
                if cost:
                    c['crisked'] += float(cost)
                if pr is not None:
                    c['cprofit'] += pr
            c['picks'].append(dict(
                id=pid, q=rec.get('q'), label=rec.get('label'), side=rec.get('side'),
                league=rec.get('league'), start=rec.get('start'), startTs=rec.get('startTs'),
                kind=rec.get('kind'), cost=cost, avg=avg, result=result,
                graded=rec.get('graded'), kAct=rec.get('kAct'), kContract=rec.get('kContract'),
                kprice=rec.get('kprice'), profit=round(pr, 2) if pr is not None else None,
                current=is_current,
            ))
    tmap = {((t.get('wallet') or '').lower()): t for t in (traders or [])}
    tracked = load_tracked_wallets()
    bfw = load_backfill()
    copies = load_copies()
    for w in bfw:
        if w not in caps and (bfw[w].get('n') or 0) > 0 and w in tracked:
            caps[w] = {'wallet': w, 'name': (tracked.get(w) or {}).get('name') or '', 'rankAll': None, 'rank': None, 'golden': False,
                       'w': 0, 'l': 0, 'push': 0, 'open': 0, 'n': 0, 'profit': 0.0, 'risked': 0.0, 'picks': [],
                       'cw': 0, 'cl': 0, 'cprofit': 0.0, 'crisked': 0.0}
    for w, tr in tracked.items():
        if w not in caps:  # tracked whale with no picks yet: show as Record building
            caps[w] = {'wallet': w, 'name': tr.get('name') or '', 'rankAll': None, 'rank': None, 'golden': False,
                       'w': 0, 'l': 0, 'push': 0, 'open': 0, 'n': 0, 'profit': 0.0, 'risked': 0.0, 'picks': [],
                       'cw': 0, 'cl': 0, 'cprofit': 0.0, 'crisked': 0.0}
    out = []
    for w, c in caps.items():
        t = tmap.get(w) or {}
        c['name'] = c['name'] or t.get('name') or ''
        if c.get('rankAll') is None:
            c['rankAll'] = t.get('rankAll') or t.get('rank')
        if c.get('rank') is None:
            c['rank'] = t.get('rank')
        c['golden'] = c.get('golden') or bool(t.get('golden'))
        c['pnl'] = t.get('pnl')
        c['wrAll'] = t.get('wr')
        c['n'] = c['w'] + c['l']
        c['wr'] = round(100.0 * c['w'] / c['n'], 1) if c['n'] else None
        c['roi'] = round(100.0 * c['profit'] / c['risked'], 1) if c['risked'] else None
        c['profit'] = round(c['profit'], 2)
        c['risked'] = round(c['risked'], 2)
        c['cn'] = c['cw'] + c['cl']
        c['cwr'] = round(100.0 * c['cw'] / c['cn'], 1) if c['cn'] else None
        c['croi'] = round(100.0 * c['cprofit'] / c['crisked'], 1) if c['crisked'] else None
        c['cprofit'] = round(c['cprofit'], 2)
        c['crisked'] = round(c['crisked'], 2)
        c['qualified'] = c['n'] >= MIN_SAMPLE
        c['picks'].sort(key=lambda p: (
            0 if not p.get('result') else 1,
            p.get('startTs') or 10 ** 12,
            -(p.get('graded') or 0),
        ))
        apply_conviction(c)
        apply_records(c, bfw.get(w), copies.get(w))
        attach_last20(c)
        attach_windows(c, windows)
        tr = tracked.get(w)
        if tr:
            c['tracked'] = True
            c['addedTs'] = tr.get('addedTs')
            c['trackedReason'] = tr.get('reason')
            c['isNew'] = bool(tr.get('addedTs') and time.time() - tr['addedTs'] <= NEW_DAYS * 86400)
        out.append(c)
    apply_quality(out)
    try:
        import wallet_flags as _wf
        _wf.attach(out, traders)
    except Exception as _e:
        print('wallet_flags failed:', _e, flush=True)
    def sort_key(c):
        return (0 if c.get('proven') else (2 if c.get('coldDemoted') else 1), -(c.get('quality') or 0), -(c.get('cn') or 0),
                -(c['wr'] or 0), -c['n'])
    def _old_sort_key(c):
        if c['qualified']:
            band = 0
        elif c['n'] > 0:
            band = 1
        else:
            band = 2
        return (band, -(c['wr'] or 0), -(c['roi'] if c['roi'] is not None else -9999), -c['n'], -c['profit'])
    out.sort(key=sort_key)
    # firstTs / big-bet record must be on the row before eligibility, proven.py, or the scan preload.
    attach_track_record(out)
    return out

def slim_for_page(cappers, updated_at=None):
    attach_track_record(cappers)
    return {'minSample': MIN_SAMPLE, 'updatedAt': updated_at or pt(int(time.time())), 'cappers': cappers}

def backfill_from_git(store, repo=None):
    repo = repo or os.path.dirname(HERE)
    try:
        log = subprocess.check_output(
            ['git', '-C', repo, 'log', '--format=%H', '--', 'scanner/page_embed.json'],
            text=True,
        ).strip().splitlines()
    except Exception:
        return store
    for c in log:
        try:
            raw = subprocess.check_output(['git', '-C', repo, 'show', f'{c}:scanner/page_embed.json'], stderr=subprocess.DEVNULL)
            d = json.loads(raw)
        except Exception:
            continue
        lists = []
        for k in ('signals', 'fun', 'poly', 'glue', 'props', 'longshots', 'biggest', 'upcoming'):
            lists.extend(d.get(k) or [])
        ingest_from_lists(store, lists, bets=(d.get('bets') or []) + (d.get('buys') or []))
    return store

def update_store(emb=None, hist=None, backfill=False):
    """Merge current embed + history into the durable file. Never drops graded rows."""
    store = load()
    if backfill:
        backfill_from_git(store)
    if emb is not None:
        lists = []
        for k in ('signals', 'fun', 'poly', 'glue', 'props', 'longshots', 'biggest', 'upcoming'):
            lists.extend(emb.get(k) or [])
        ingest_from_lists(store, lists, bets=(emb.get('bets') or []) + (emb.get('buys') or []), hist=hist)
    elif hist is not None:
        ingest_from_lists(store, [], bets=None, hist=hist)
    save(store)
    return store


def apply_quality(caps):
    """Set quality scores. n < 10 is neutral (0), never boosted. Low-edge high-volume is demoted."""
    qualified = [c for c in caps if c.get('cn', 0) >= MIN_QUALITY_SAMPLE and c.get('cwr') is not None]
    if qualified:
        prior_wr = sum(c['cwr'] for c in qualified) / len(qualified)
        roied = [c for c in qualified if c.get('croi') is not None]
        prior_roi = (sum(c['croi'] for c in roied) / len(roied)) if roied else 0.0
    else:
        prior_wr, prior_roi = 55.0, 0.0
    for c in caps:
        n = c.get('cn') or 0
        wr = c.get('cwr')
        roi = c.get('croi')
        # Recent form (Noel, Nov 15): the last 14 days count 2x in the quality score.
        qwr = c.get('qwr') if c.get('qwr') is not None else wr
        qroi = c.get('qroi') if c.get('qroi') is not None else roi
        c['priorWr'] = round(prior_wr, 1)
        c['priorRoi'] = round(prior_roi, 1)
        badge = c.get('badge')
        c['proven'] = False
        if n < MIN_QUALITY_SAMPLE or wr is None:
            c['quality'] = 0.0
            c['qQual'] = False
            c['demoted'] = False
            c['shrunkWr'] = None
            c['shrunkRoi'] = None
            c['hotBoost'] = 0.0
            if badge == 'Cold':
                c['quality'] = COLD_SMALL_PENALTY
                c['demoted'] = True
                c['coldDemoted'] = True
            elif badge == 'Cooling':
                c['quality'] = -COOLING_PENALTY
            elif badge == 'Hot' and n >= HOT_SMALL_MIN and (c.get('cw') or 0) > (c.get('cl') or 0) and roi is not None and roi > 0:
                c['hotBoost'] = HOT_SMALL_BOOST
                c['quality'] = HOT_SMALL_BOOST
            continue
        swr = (n * qwr + SHRINK_K * prior_wr) / (n + SHRINK_K)
        sroi = (n * qroi + SHRINK_K * prior_roi) / (n + SHRINK_K) if qroi is not None else prior_roi
        c['shrunkWr'] = round(swr, 1)
        c['shrunkRoi'] = round(sroi, 1)
        if roi is not None and roi <= LOW_EDGE_ROI:
            q = min(sroi, 0) - 30
            if (c.get('crisked') or 0) >= HIGH_VOL_RISKED or n >= 20:
                q -= 20
            c['quality'] = round(q, 2)
            c['qQual'] = True
            c['demoted'] = True
        else:
            c['quality'] = round((swr - prior_wr) + sroi, 2)
            c['qQual'] = True
            c['demoted'] = False
        # Period P&L rule (Noel, Nov 13): Cold (past month or past year negative, or all-time negative) is demoted;
        # Cooling (only past week negative) takes a small penalty.
        if badge == 'Cold':
            c['quality'] = round(min(c['quality'], 0) - COLD_PENALTY, 2)
            c['demoted'] = True
            c['coldDemoted'] = True
        elif badge == 'Cooling':
            c['quality'] = round(c['quality'] - COOLING_PENALTY, 2)
        win = c.get('win') or {}
        def pos(k):
            v = (win.get(k) or {}).get('pnl')
            return v is not None and v > 0
        def neg(k):
            v = (win.get(k) or {}).get('pnl')
            return v is not None and v < 0
        c['proven'] = bool(n >= MIN_QUALITY_SAMPLE and (c.get('cw') or 0) > (c.get('cl') or 0)
                           and roi is not None and roi > 0 and pos('month') and pos('all')
                           and not (neg('week') and neg('year')) and badge != 'Cold' and not c.get('demoted'))
        # Hot focus (Noel, Nov 13): all four P&L windows positive gets a strong boost.
        c['hotBoost'] = 0.0
        if badge == 'Hot' and not c.get('demoted'):
            if c['proven']:
                c['hotBoost'] = HOT_PROVEN_BOOST
            elif n >= MIN_QUALITY_SAMPLE and roi is not None and roi > 0:
                c['hotBoost'] = HOT_BOOST
            elif n >= HOT_SMALL_MIN and (c.get('cw') or 0) > (c.get('cl') or 0) and roi is not None and roi > 0:
                c['hotBoost'] = HOT_SMALL_BOOST
            c['quality'] = round(c['quality'] + c['hotBoost'], 2)
        if c.get('formCooling'):
            c['quality'] = round(c['quality'] - c.get('hotBoost', 0) - FORM_COOL_PENALTY, 2)
            c['hotBoost'] = 0.0
            c['proven'] = False
        # Elite model (Noel, Dec 1 2026): cold recent form is Cold, whatever the P&L windows say.
        why = form_cold_why(c)
        if why:
            c['quality'] = round(min(c['quality'], 0) - COLD_PENALTY, 2)
            c['hotBoost'] = 0.0
            c['proven'] = False
            c['demoted'] = True
            c['formCold'] = why
            if c.get('badge') != 'n/a':
                c['badge'] = 'Cold'
    for c in caps:
        if c.get('formCooling') and (c.get('cn') or 0) < MIN_QUALITY_SAMPLE:
            c['quality'] = round(min(c.get('quality') or 0, 0) - FORM_COOL_PENALTY, 2)
            c['hotBoost'] = 0.0
    return caps

def quality_map(store=None, traders=None, current_ids=None):
    store = store or load()
    caps = summarize(store, traders, current_ids)
    return {c['wallet']: c for c in caps}

# ---- vetting (Noel, Nov 14): only winning, positive-ROI whales betting real size count toward any ranking ----
VET_MIN_N = 10
VET_SMALL_N = 5
VET_SMALL_WR = 60.0
VET_SMALL_ROI = 10.0
VET_MIN_BET = 500.0
VET_MIN_MULT = 0.5

def vet_verdict(rec, cost, league=None):
    """(counts, tier, why). tier 0 = vetted 10+ sample, 1 = vetted 5-9 clearly positive, 2 = does not count.
    Per-sport (Noel, Nov 15): with 5+ graded in the pick's sport and negative ROI there, the backer does not count."""
    rec = rec or {}
    try:
        cost = float(cost or 0)
    except (TypeError, ValueError):
        cost = 0.0
    n = rec.get('cn') or 0
    w, l = rec.get('cw') or 0, rec.get('cl') or 0
    roi, wr = rec.get('croi'), rec.get('cwr')
    why = ''
    if not rec or n == 0:
        why = 'ungraded'
    elif rec.get('badge') == 'Cold' or rec.get('coldDemoted'):
        why = 'cold'
    elif roi is None or roi <= 0:
        why = 'negative roi'
    elif w <= l:
        why = 'losing record'
    elif n < VET_SMALL_N:
        why = 'tiny sample'
    elif n < VET_MIN_N and not ((wr or 0) >= VET_SMALL_WR and roi >= VET_SMALL_ROI):
        why = 'small sample not clearly positive'
    elif n >= VET_MIN_N and rec.get('demoted'):
        why = 'low edge'
    if not why and league:
        sp = sport_of(league)
        sr = (rec.get('sports') or {}).get(sp)
        if sr and (sr.get('n') or 0) >= SPORT_MIN_N and sr.get('roi') is not None and sr['roi'] < 0:
            why = 'losing in ' + sp
    med = rec.get('medBet')
    bet = ''
    if conviction_of(rec, cost) == 'T':
        bet = 'throwaway'
    elif cost < VET_MIN_BET:
        bet = 'small bet'
    elif med and cost < VET_MIN_MULT * med:
        bet = 'small bet'
    if why or bet:
        return False, 2, why or bet
    return True, (0 if n >= VET_MIN_N else 1), ''

def vetted_backers(backers, qmap, league=None):
    out = []
    for b in backers or []:
        if not isinstance(b, dict):
            continue
        ok, _, _ = vet_verdict(qmap.get((b.get('wallet') or '').lower()), b.get('cost'), league)
        if ok:
            out.append(b)
    return out

def vet_tier(backers, qmap, league=None):
    t = 2
    for b in backers or []:
        if isinstance(b, dict):
            t = min(t, vet_verdict(qmap.get((b.get('wallet') or '').lower()), b.get('cost'), league)[1])
    return t

def backer_quality(backers, qmap, league=None):
    backers = vetted_backers(backers, qmap, league)
    tw = 0.0
    tq = 0.0
    w = l = 0
    r_num = 0.0
    r_den = 0.0
    for b in backers or []:
        wallet = ((b.get('wallet') if isinstance(b, dict) else None) or '').lower()
        rec = qmap.get(wallet) or {}
        cost = 0.0
        if isinstance(b, dict):
            try:
                cost = float(b.get('cost') or 0)
            except (TypeError, ValueError):
                cost = 0.0
        wt = (cost if cost > 0 else 1.0) * CONV_WEIGHT.get(conviction_of(rec, cost), 1.0)
        tw += wt
        tq += wt * float(rec.get('quality') or 0)
        w += rec.get('cw') or 0
        l += rec.get('cl') or 0
        if rec.get('croi') is not None and (rec.get('crisked') or 0) > 0:
            r_num += (rec['crisked'] if cost <= 0 else wt) * rec['croi']
            r_den += rec['crisked'] if cost <= 0 else wt
    return {
        'quality': round(tq / tw, 2) if tw else -999.0,
        'w': w, 'l': l,
        'roi': round(r_num / r_den, 1) if r_den else None,
    }


# ---- period P&L windows (Polymarket Data API v2, cached by whale_windows.py) ----
COLD_PENALTY = 40.0
COLD_SMALL_PENALTY = -10.0
COOLING_PENALTY = 5.0
HOT_PROVEN_BOOST = 40.0   # Hot + Proven: strongest
HOT_BOOST = 20.0          # Hot, 10+ copyable picks, positive ROI, not proven
HOT_SMALL_BOOST = 15.0    # Hot, fewer than 10 copyable picks but a winning record (e.g. MadridTime)
HOT_SMALL_MIN = 3
WINDOWS = ('week', 'month', 'year', 'all')

def load_windows():
    try:
        return (json.load(open(os.path.join(HERE, 'whale_windows.json'))) or {}).get('wallets') or {}
    except Exception:
        return {}

def badge_of(win):
    vals = {k: (win.get(k) or {}).get('pnl') for k in WINDOWS}
    if all(v is None for v in vals.values()):
        return 'n/a'
    if any(vals[k] is not None and vals[k] < 0 for k in ('month', 'year', 'all')):
        return 'Cold'
    if vals['week'] is not None and vals['week'] < 0:
        return 'Cooling'
    if all(v is not None and v > 0 for v in vals.values()):
        return 'Hot'
    return 'OK'

def attach_windows(c, windows):
    w = (windows or {}).get(c['wallet']) or {}
    win = {}
    for k in WINDOWS:
        r = w.get(k)
        if not r or r.get('pnl') is None:
            continue
        vol = r.get('vol')
        win[k] = {'pnl': round(r['pnl']), 'roi': round(100.0 * r['pnl'] / vol, 1) if vol else None}
    # our own graded record inside each window (graded time, falling back to start time)
    now = time.time()
    span = {'week': 7, 'month': 30, 'year': 365, 'all': 10 ** 6}
    for k in WINDOWS:
        ww = ll = 0
        for p in c['picks']:
            if p.get('result') not in ('W', 'L'):
                continue
            t = p.get('graded') or p.get('startTs') or 0
            try:
                t = float(t)
            except (TypeError, ValueError):
                t = 0
            if k != 'all' and (not t or now - t > span[k] * 86400):
                continue
            if p['result'] == 'W':
                ww += 1
            else:
                ll += 1
        if ww or ll:
            win.setdefault(k, {})['rec'] = [ww, ll]
    c['win'] = win
    c['winStale'] = w.get('stale') or []
    if w.get('name') and (not c.get('name') or str(c.get('name')).startswith('0x')):
        c['name'] = w['name']
    c['badge'] = badge_of(win)

# ---- conviction: big bets are the real ones ----
CONV_HIGH_X = 1.5  # loosened Nov 15 (was 2x): a big bet is 1.5x the capper's usual size
CONV_LOW_X = 0.25
CONV_WEIGHT = {'H': 1.5, 'N': 1.0, 'T': 0.1}

def _median(xs):
    xs = sorted(xs)
    if not xs:
        return None
    m = len(xs) // 2
    return xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2.0

def _day(p):
    t = p.get('startTs')
    try:
        return dt.datetime.fromtimestamp(int(t), PT).strftime('%Y-%m-%d') if t else None
    except Exception:
        return None

def conviction_of(rec, cost, top3=False):
    med = (rec or {}).get('medBet')
    try:
        cost = float(cost or 0)
    except (TypeError, ValueError):
        cost = 0.0
    if not med or cost <= 0:
        return 'N'
    mx = (rec or {}).get('maxBet') or 0
    if cost >= CONV_HIGH_X * med or (top3 and cost >= med):
        return 'H'
    if cost <= CONV_LOW_X * med or (mx and cost <= 0.1 * mx):
        return 'T'
    return 'N'

def apply_conviction(c):
    costs = []
    for p in c['picks']:
        try:
            v = float(p.get('cost') or 0)
        except (TypeError, ValueError):
            v = 0
        if v > 0:
            costs.append(v)
    c['medBet'] = round(_median(costs), 2) if len(costs) >= 3 else None
    c['maxBet'] = round(max(costs), 2) if costs else None
    byday = {}
    for p in c['picks']:
        d = _day(p)
        if d and (p.get('cost') or 0) > 0:
            byday.setdefault(d, []).append(float(p['cost']))
    tops = {d: sorted(v, reverse=True)[:3] for d, v in byday.items()}
    buckets = {'H': [0, 0, 0.0, 0.0], 'N': [0, 0, 0.0, 0.0], 'T': [0, 0, 0.0, 0.0]}
    for p in c['picks']:
        cost = p.get('cost') or 0
        d = _day(p)
        top3 = bool(d and cost and len(byday.get(d, [])) >= 4 and float(cost) in tops.get(d, []))
        tag = conviction_of(c, cost, top3)
        p['conv'] = tag
        p['mult'] = round(float(cost) / c['medBet'], 1) if c['medBet'] and cost else None
        if p.get('result') in ('W', 'L'):
            b = buckets[tag]
            b[0 if p['result'] == 'W' else 1] += 1
            if p.get('profit') is not None:
                b[2] += p['profit']
            if cost:
                b[3] += float(cost)
    c['convRec'] = {k: {'w': v[0], 'l': v[1], 'roi': round(100.0 * v[2] / v[3], 1) if v[3] else None} for k, v in buckets.items()}

def conv_factor(wallet, cost, qmap):
    return CONV_WEIGHT.get(conviction_of(qmap.get((wallet or '').lower()) or {}, cost), 1.0)

def conviction_net(backers, opposing, qmap, league=None):
    """Net money with throwaway bets nearly ignored and high-conviction bets boosted."""
    def tot(xs):
        s = 0.0
        for b in xs or []:
            try:
                cost = float(b.get('cost') or 0)
            except (TypeError, ValueError):
                cost = 0.0
            s += cost * conv_factor(b.get('wallet'), cost, qmap)
        return s
    return tot(vetted_backers(backers, qmap, league)) - tot(opposing)

def conviction_count(backers, qmap, league=None):
    return len(vetted_backers(backers, qmap, league))

NEW_DAYS = 3

def load_tracked_wallets():
    try:
        return (json.load(open(os.path.join(HERE, 'tracked_cappers.json'))) or {}).get('wallets') or {}
    except Exception:
        return {}

# ---- backfill, recent form, per-sport records, copy tracking (Noel, Nov 15) ----
from backfill import sport_of, family_of, SPORT_FAMILIES, FAMILY_MIN_N, DAYS as BF_DAYS
FORM_DAYS = 14
FORM_WEIGHT = 2.0
FORM_MIN_N = 5
FORM_COOL_PENALTY = 15.0
SPORT_MIN_N = 5
COPIES_MIN_N = 3

def load_backfill():
    try:
        return (json.load(open(os.path.join(HERE, 'backfill.json'))) or {}).get('wallets') or {}
    except Exception:
        return {}

def load_copies():
    try:
        return (json.load(open(os.path.join(HERE, 'copies.json'))) or {}).get('wallets') or {}
    except Exception:
        return {}

def _pick_ts(p):
    t = p.get('graded') or p.get('startTs') or 0
    try:
        return float(t)
    except (TypeError, ValueError):
        return 0.0

def apply_records(c, bf=None, cp=None):
    """Recompute the graded record from scanner picks + 30-day Polymarket backfill.
    Inside the backfill window the backfill (all $500+ settled sports bets) replaces scanner picks for that whale,
    so nothing is counted twice; scanner picks older than the window still count."""
    now = time.time()
    use_bf = bool(bf and bf.get('full'))
    win_start = now - BF_DAYS * 86400
    f14 = now - FORM_DAYS * 86400
    T = {k: 0 for k in ('w', 'l', 'push', 'cw', 'cl')}
    F = {'risked': 0.0, 'profit': 0.0, 'crisked': 0.0, 'cprofit': 0.0}
    R = [0, 0, 0.0, 0.0]          # 14d w, l, risked, profit (all graded)
    Q = [0.0, 0.0, 0.0, 0.0]      # recency-weighted copyable: w, n, risked, profit
    E = [0.0, 0, 0]               # entry sum, n with a price, n at 90¢+ (all graded $500+)
    S = {}
    src = {'scanner': 0, 'backfill': 0}
    def add_entry(avg):
        if avg is None:
            return
        try:
            a = float(avg)
        except (TypeError, ValueError):
            return
        if a <= 0:
            return
        E[0] += a
        E[1] += 1
        if a >= 0.90:
            E[2] += 1
    def add(sp, ts, res, cost, prof, copyable, k=1):
        if res == 'push':
            T['push'] += k
            return
        if res not in ('W', 'L'):
            return
        T['w' if res == 'W' else 'l'] += k
        F['risked'] += cost
        F['profit'] += prof
        s = S.setdefault(sp, [0, 0, 0.0, 0.0])
        s[0 if res == 'W' else 1] += k
        s[2] += cost
        s[3] += prof
        if ts >= f14:
            R[0 if res == 'W' else 1] += k
            R[2] += cost
            R[3] += prof
    for p in c['picks']:
        res = p.get('result')
        if res not in ('W', 'L', 'push'):
            continue
        ts = _pick_ts(p)
        if use_bf and ts >= win_start:
            continue
        cost = float(p.get('cost') or 0)
        prof = float(p.get('profit') or 0)
        cop = is_copyable({'result': res, 'kAct': p.get('kAct'), 'kContract': p.get('kContract'), 'kprice': p.get('kprice')})
        add(sport_of(p.get('league')), ts, res, cost, prof, cop)
        if res in ('W', 'L'):
            add_entry(p.get('avg') if p.get('avg') is not None else p.get('kprice'))
        src['scanner'] += 1
        if cop and res in ('W', 'L'):
            T['cw' if res == 'W' else 'cl'] += 1
            F['crisked'] += cost
            F['cprofit'] += prof
            wt = FORM_WEIGHT if ts >= f14 else 1.0
            Q[0] += wt if res == 'W' else 0
            Q[1] += wt
            Q[2] += wt * cost
            Q[3] += wt * prof
    if use_bf:
        thirty = now - 30 * 86400
        for key, cell in (bf.get('cells') or {}).items():
            sp, day = key.rsplit('|', 1)
            ts = int(day) * 86400 + 43200
            if ts < thirty:
                continue  # 90d raw backfill; 14d/30d form and n stay on the last 30 days
            w_, l_, pu, rk, pf, cw_, cl_, crk, cpf = cell
            T['w'] += w_; T['l'] += l_; T['push'] += pu
            F['risked'] += rk; F['profit'] += pf
            s = S.setdefault(sp, [0, 0, 0.0, 0.0])
            s[0] += w_; s[1] += l_; s[2] += rk; s[3] += pf
            if ts >= f14:
                R[0] += w_; R[1] += l_; R[2] += rk; R[3] += pf
            T['cw'] += cw_; T['cl'] += cl_
            F['crisked'] += crk; F['cprofit'] += cpf
            wt = FORM_WEIGHT if ts >= f14 else 1.0
            Q[0] += wt * cw_; Q[1] += wt * (cw_ + cl_); Q[2] += wt * crk; Q[3] += wt * cpf
            src['backfill'] += w_ + l_
        if bf.get('nAll') and bf.get('avgAll') is not None:
            E[0] += float(bf['avgAll']) * int(bf['nAll'])
            E[1] += int(bf['nAll'])
            E[2] += int(bf.get('nNear') or 0)
    c.update(T)
    c['profit'], c['risked'] = round(F['profit'], 2), round(F['risked'], 2)
    c['cprofit'], c['crisked'] = round(F['cprofit'], 2), round(F['crisked'], 2)
    c['n'] = c['w'] + c['l']
    c['wr'] = round(100.0 * c['w'] / c['n'], 1) if c['n'] else None
    c['roi'] = round(100.0 * c['profit'] / c['risked'], 1) if c['risked'] else None
    c['cn'] = c['cw'] + c['cl']
    c['cwr'] = round(100.0 * c['cw'] / c['cn'], 1) if c['cn'] else None
    c['croi'] = round(100.0 * c['cprofit'] / c['crisked'], 1) if c['crisked'] else None
    c['qwr'] = round(100.0 * Q[0] / Q[1], 1) if Q[1] else None
    c['qroi'] = round(100.0 * Q[3] / Q[2], 1) if Q[2] else None
    c['qualified'] = c['n'] >= MIN_SAMPLE
    n14 = R[0] + R[1]
    c['f14'] = {'w': R[0], 'l': R[1], 'n': n14, 'roi': round(100.0 * R[3] / R[2], 1) if R[2] else None}
    c['formCooling'] = bool(n14 >= FORM_MIN_N and R[2] and R[3] < 0)
    c['sports'] = {sp: {'w': v[0], 'l': v[1], 'n': v[0] + v[1], 'roi': round(100.0 * v[3] / v[2], 1) if v[2] else None}
                   for sp, v in sorted(S.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))}
    fam = {}
    for sp, v in S.items():
        f = family_of(sp)
        t = fam.setdefault(f, [0, 0, 0.0, 0.0])
        t[0] += v[0]; t[1] += v[1]; t[2] += v[2]; t[3] += v[3]
    c['sportFamilies'] = {f: {'w': v[0], 'l': v[1], 'n': v[0] + v[1], 'roi': round(100.0 * v[3] / v[2], 1) if v[2] else None}
                          for f, v in sorted(fam.items(), key=lambda kv: -(kv[1][0] + kv[1][1]))}
    c['recSrc'] = src
    c['avgEntry'] = round(E[0] / E[1], 4) if E[1] else None
    c['avgN'] = int(E[1])
    c['nearCertN'] = int(E[2])
    if use_bf:
        c['bf'] = {'n': bf.get('n'), 'med': bf.get('med'), 'ts': bf.get('ts'), 'days': BF_DAYS,
                   'recent': bf.get('recent') or [], 'avgAll': bf.get('avgAll'), 'nNear': bf.get('nNear'), 'kShare': bf.get('kShare'), 'kN': bf.get('kN')}
        c['kShare'] = bf.get('kShare')
        if not c.get('medBet') and bf.get('med'):
            c['medBet'] = bf['med']
            c['maxBet'] = bf.get('max')
        if bf.get('big'):
            c['big'] = bf['big']
    if cp:
        c['copies'] = cp


LAST20_N = 20

FORM_COLD_MIN_N = 10   # last-20 sample needed before W<L counts as cold

SMALL_LOSS_HOT_WR = 0.55   # Noel Dec 1 8:17 AM: a winning last 20 (55%+) beats a small dollar loss
SMALL_LOSS_VOL_SHARE = 0.10  # "small" = loss under 10% of last-20 volume
SMALL_LOSS_USUAL_X = 2.0     # fallback when volume is unknown: loss under 2x their usual bet

def small_loss_ok(c):
    """True when last-20 is 55%+ and the last-20 dollar loss is small."""
    l20 = c.get('last20') or {}
    n = l20.get('n') or 0
    if not n or (l20.get('w') or 0) < SMALL_LOSS_HOT_WR * n:
        return False
    loss = -(l20.get('pnl') or 0)
    vol = l20.get('vol') or 0
    if vol > 0:
        return loss < SMALL_LOSS_VOL_SHARE * vol
    med = (c.get('bf') or {}).get('med') or 0
    return bool(med) and loss < SMALL_LOSS_USUAL_X * med

def form_cold_why(c):
    """Elite model (Dec 1): last 20 under .500 (10+ settled), last-20 P&L negative, or month P&L negative."""
    l20 = c.get('last20') or {}
    n = l20.get('n') or 0
    if n >= FORM_COLD_MIN_N and (l20.get('w') or 0) < (l20.get('l') or 0):
        return 'last 20 %d-%d' % (l20.get('w') or 0, l20.get('l') or 0)
    if n >= FORM_COLD_MIN_N and (l20.get('pnl') or 0) < 0 and not small_loss_ok(c):
        return 'last-20 P&L -$%s' % format(int(round(-l20['pnl'])), ',')
    m = ((c.get('win') or {}).get('month') or {}).get('pnl')
    if m is not None and m < 0:
        return 'month P&L negative'
    return ''

def attach_last20(c):
    """Store the most recent settled W/L results (up to 20) on the capper.
    dots are oldest-to-newest, left to right. Pushes are skipped.
    Prefers backfill recent ($500+ settled sports) and fills from scanner picks."""
    rows = []
    seen = set()
    bf = c.get('bf') or {}
    for row in (bf.get('recent') or []):
        if not isinstance(row, (list, tuple)) or len(row) < 5:
            continue
        res = row[4]
        if res not in ('W', 'L'):
            continue
        pid = str(row[0] or '')
        cost = row[2] if len(row) > 2 else 0
        avg = row[3] if len(row) > 3 else None
        ts = row[5] if len(row) > 5 else 0
        pr = profit_of(cost, avg, res)
        key = pid or ('bf', ts, res, cost)
        if key in seen:
            continue
        seen.add(key)
        rows.append((float(ts or 0), res, float(pr or 0), float(cost or 0)))
    for pck in c.get('picks') or []:
        res = pck.get('result')
        if res not in ('W', 'L'):
            continue
        pid = str(pck.get('id') or '')
        if pid and pid in seen:
            continue
        key = pid or ('sc', pck.get('startTs') or pck.get('graded'), res, pck.get('cost'))
        if key in seen:
            continue
        seen.add(key)
        pr = pck.get('profit')
        if pr is None:
            pr = profit_of(pck.get('cost'), pck.get('avg'), res)
        rows.append((float(_pick_ts(pck) or 0), res, float(pr or 0), float(pck.get('cost') or 0)))
    rows.sort(key=lambda r: r[0], reverse=True)
    rows = rows[:LAST20_N]
    rows.reverse()
    if not rows:
        c['last20'] = {'dots': '', 'w': 0, 'l': 0, 'n': 0, 'pnl': 0.0, 'vol': 0.0}
        return
    w = sum(1 for r in rows if r[1] == 'W')
    l = len(rows) - w
    c['last20'] = {
        'dots': ''.join(r[1] for r in rows),
        'w': w, 'l': l, 'n': w + l,
        'pnl': round(sum(r[2] for r in rows), 2),
        'vol': round(sum(r[3] for r in rows), 2),
    }

def proven_ok(c):
    """Upgraded quality filter for Proven Picks: vetted record (30-day backfill + scanner), not Cold,
    not Cooling on 14-day form (and 14d ROI not negative), and not negative on Noel's own copies once 3+ are graded."""
    if not c:
        return False, 'unknown'
    ok, tier, why = vet_verdict(c, 10 ** 9)
    if not ok:
        return False, why
    if c.get('formCooling'):
        return False, 'cooling (14d)'
    if (c.get('badge') == 'Cooling'):
        return False, 'cooling (past week P&L down)'
    cp = c.get('copies') or {}
    if (cp.get('n') or 0) >= COPIES_MIN_N and (cp.get('w') or 0) < (cp.get('l') or 0):
        return False, 'losing on your copies'
    return True, ''


SPORT_RECORDS_PATH = os.path.join(HERE, 'capper_sport_records.json')

def _family_row(sr):
    if not sr:
        return None
    n = sr.get('n') or ((sr.get('w') or 0) + (sr.get('l') or 0))
    return {'w': sr.get('w') or 0, 'l': sr.get('l') or 0, 'n': n, 'roi': sr.get('roi'), 'small': n < 10}

def best_at_family(fams, min_n=FAMILY_MIN_N):
    """Strongest family by record (win rate, then margin, then wins, then sample). None if no family has min_n settled bets."""
    best = None
    best_key = None
    for name, sr in (fams or {}).items():
        row = _family_row(sr)
        if not row or row['n'] < min_n:
            continue
        wr = row['w'] / row['n'] if row['n'] else 0
        key = (wr, row['w'] - row['l'], row['w'], row['n'])
        if best_key is None or key > best_key:
            best, best_key = name, key
    return best

def families_from_capper(c):
    """Prefer sportFamilies (exact risked/profit rollup). Else merge fine-grained sports into families with n-weighted ROI."""
    if c.get('sportFamilies'):
        return {k: _family_row(v) for k, v in c['sportFamilies'].items() if _family_row(v) and _family_row(v)['n']}
    acc = {}
    for sp, sr in (c.get('sports') or {}).items():
        f = family_of(sp)
        t = acc.setdefault(f, [0, 0, 0.0, 0])  # w, l, roi*n, n
        w, l, n = sr.get('w') or 0, sr.get('l') or 0, sr.get('n') or 0
        if not n:
            n = w + l
        t[0] += w; t[1] += l; t[3] += n
        if sr.get('roi') is not None and n:
            t[2] += float(sr['roi']) * n
    out = {}
    for f, t in acc.items():
        n = t[3] or (t[0] + t[1])
        if not n:
            continue
        out[f] = {'w': t[0], 'l': t[1], 'n': n, 'roi': round(t[2] / n, 1) if t[3] else None, 'small': n < 10}
    return out

def build_capper_sport_records(cappers, now=None, write=True):
    """Settled-trade family W-L for the Ranked tab. Never invents a sport the capper has no settled bets in."""
    ts = int(now or time.time())
    rows = {}
    for c in cappers or []:
        w = (c.get('wallet') or '').lower()
        if not w:
            continue
        fams = families_from_capper(c)
        if not fams:
            continue
        overall = None
        if c.get('n'):
            overall = {'w': c.get('w') or 0, 'l': c.get('l') or 0, 'n': c.get('n') or 0, 'roi': c.get('roi')}
        elif c.get('big') and (c['big'].get('n') or 0):
            b = c['big']
            overall = {'w': b.get('w') or 0, 'l': b.get('l') or 0, 'n': b.get('n') or 0, 'roi': b.get('roi')}
        rows[w] = {
            'wallet': c.get('wallet') or w,
            'name': c.get('name') or '',
            'overall': overall,
            'sports': fams,
            'bestAt': best_at_family(fams),
        }
    payload = {
        'updatedTs': ts,
        'updatedAt': pt(ts),
        'source': 'Settled public sports trades only (scanner history + $500+ backfill). Records are never invented. Sample under 10 is flagged small; Best at and sport-weighted ranking need 5+ settled bets in that sport.',
        'sports': list(SPORT_FAMILIES),
        'minBestAt': FAMILY_MIN_N,
        'cappers': rows,
    }
    if write:
        json.dump(payload, open(SPORT_RECORDS_PATH, 'w'), separators=(',', ':'))
    return payload

def page_payload(emb=None, hist=None, store=None):
    store = store or load()
    traders = (emb or {}).get('traders') or []
    out = slim_for_page(summarize(store, traders, current_ids_from_embed(emb)), store.get('updatedAt'))
    try:
        td = json.load(open(os.path.join(HERE, 'tracked_cappers.json')))
    except Exception:
        td = {}
    byw = {c['wallet']: c for c in out['cappers']}
    def info(x):
        c = byw.get(x['wallet']) or {}
        return {'wallet': x['wallet'], 'name': c.get('name') or x.get('name') or '', 'reason': x.get('reason'), 'badge': c.get('badge'),
                'month': ((c.get('win') or {}).get('month') or {}).get('pnl')}
    out['newThisScan'] = [info(x) for x in (td.get('lastNew') or [])]
    out['newRecent'] = [info(r) for r in sorted((td.get('wallets') or {}).values(), key=lambda r: -(r.get('addedTs') or 0))
                        if r.get('addedTs') and time.time() - r['addedTs'] <= NEW_DAYS * 86400]
    out['trackedCount'] = len(td.get('wallets') or {})
    lgs = {str(r.get('league') or '').upper() for r in (store.get('picks') or {}).values() if r.get('league')}
    for k in ('signals', 'fun', 'poly', 'glue', 'props', 'longshots', 'biggest', 'upcoming'):
        for p in (emb or {}).get(k) or []:
            if p.get('league'):
                lgs.add(str(p['league']).upper())
    out['sportMap'] = {lg: sport_of(lg) for lg in sorted(lgs)}
    out['sportFamilyMap'] = {lg: family_of(lg) for lg in sorted(lgs)}
    recs = build_capper_sport_records(out['cappers'])
    out['capperSportRecords'] = recs
    try:
        cp = json.load(open(os.path.join(HERE, 'copies.json')))
        out['copiesInfo'] = {k: cp.get(k) for k in ('updatedTs', 'tickets', 'ticketsMatched', 'legs', 'legsMatched')}
    except Exception:
        pass
    out['backfillDays'] = BF_DAYS
    return out

if __name__ == '__main__':
    emb_path = os.path.join(HERE, 'page_embed.json')
    hp = os.path.join(HERE, 'history.json')
    emb = json.load(open(emb_path)) if os.path.exists(emb_path) else {}
    hist = json.load(open(hp)) if os.path.exists(hp) else {}
    store = update_store(emb, hist, backfill=True)
    n_p = len(store['picks'])
    caps = summarize(store, emb.get('traders') or [], current_ids_from_embed(emb))
    graded = sum(1 for c in caps if c['n'] > 0)
    qual = sum(1 for c in caps if c['qualified'])
    print(f"capper_history: {n_p} pick rows, {len(caps)} cappers, {graded} with graded records, {qual} with {MIN_SAMPLE}+ graded")
    for c in caps[:8]:
        print(f"  {c['name'] or c['wallet'][:10]:20} {c['w']}-{c['l']} wr={c['wr']} n={c['n']} profit={c['profit']} roi={c['roi']} open={c['open']} qual={c['qualified']}")


# ---- Pick eligibility (Noel, Nov 15–16) ----
# A capper's picks only count (elite, Hot, All Picks, Coming Up, combos) when ALL of these hold.
# The Cappers tab still lists everyone. ROI never qualifies a capper on its own: the track-record
# floor must be met first, and qualification uses the BIG-BET record (bets >= max($500, 1.5x median)),
# not overall win totals that include small "fun" bets.
ELIG_LT_ROI = 5.0       # kept as a secondary all-time Polymarket check when present
ELIG_KSHARE = 0.50      # share of last-30-day $500+ bets in Kalshi-listed leagues
ELIG_MAX_AVG = 0.90     # average entry on graded $500+ bets must be under 90c
ELIG_MIN_AGE_DAYS = 60
ELIG_MIN_BIG_N = 30
ELIG_MIN_BIG_ROI = 5.0
ELIG_MIN_BIG_PROFIT = 10000.0   # highest of $2k/$5k/$10k that still leaves a workable pool
STREAK_MONTH_SHARE = 0.50
STREAK_YEAR_EQ = 0.90
STREAK_THIN_AGE_DAYS = 180      # 6 months; only applied when the big-bet record is still thin

def long_term_ok(c):
    """Year still has to be profitable when we have the Polymarket window. All-time ROI is no longer
    enough to qualify — big-bet ROI in eligibility() is the track-record floor."""
    w = (c or {}).get('win') or {}
    y = (w.get('year') or {}).get('pnl')
    if y is None:
        return True
    return y > 0

def _big(c):
    return (c or {}).get('big') or {}

def age_days(c, now=None):
    ts = (c or {}).get('firstTs')
    if not ts:
        return None
    import time as _t
    now = now or _t.time()
    try:
        return (float(now) - float(ts)) / 86400.0
    except (TypeError, ValueError):
        return None

def recent_streak(c, now=None):
    """Cut a short-history heater: month P&L > 50% of all-time, or year ~ all-time on a <6 month
    account, but only when the capper does not already have a 30+ big-bet / 60-day record.
    This catches new wallets whose week/month/year/all boxes are the same number, without dropping
    established volume cappers (LeonDk, Stiff-Desktop, lonmi2511) whose whole Polymarket life is
    still inside the last year so month/all can look high after a good month."""
    win = (c or {}).get('win') or {}
    allp = (win.get('all') or {}).get('pnl')
    month = (win.get('month') or {}).get('pnl')
    year = (win.get('year') or {}).get('pnl')
    if not allp or allp <= 0:
        return False
    age = age_days(c, now)
    bn = _big(c).get('n') or 0
    # 30+ graded big bets is enough of a record even on a younger account (ax2026:
    # 135 big bets / +21% ROI in 30 days is not a short-history heater).
    thin = bn < ELIG_MIN_BIG_N or age is None
    month_heavy = month is not None and month > STREAK_MONTH_SHARE * allp
    year_eq = year is not None and year >= STREAK_YEAR_EQ * allp
    if thin and month_heavy:
        return True
    if thin and year_eq and (age is None or age < STREAK_THIN_AGE_DAYS):
        return True
    return False

def eligibility(c, now=None):
    """Reasons a capper's picks are excluded ([] = eligible)."""
    why = []
    f = (c or {}).get('f14') or {}
    if not f.get('n') or f.get('roi') is None or f['roi'] <= 0:
        why.append('14d not green')
    if not (c.get('n') or 0) or c.get('roi') is None or c['roi'] <= 0:
        why.append('30d not green')
    if not long_term_ok(c):
        why.append('year down')
    ks = c.get('kShare')
    if ks is None or ks < ELIG_KSHARE:
        why.append('mostly non-Kalshi' if ks is not None else 'Kalshi share unknown')
    avg = c.get('avgEntry')
    if avg is not None and avg >= ELIG_MAX_AVG:
        why.append('90c+ favorites')
    if c.get('mm'):
        why.append('market maker / bot')
    if c.get('oneOff'):
        why.append('one-off (' + (c.get('oneOffWhy') or 'profit concentrated in a few bets') + ')')
    age = age_days(c, now)
    b = _big(c)
    bn = b.get('n') or 0
    broi = b.get('roi')
    bprofit = b.get('profit')
    established = (
        bn >= ELIG_MIN_BIG_N
        and broi is not None and broi >= ELIG_MIN_BIG_ROI
        and bprofit is not None and bprofit >= ELIG_MIN_BIG_PROFIT
    )
    if age is None and not established:
        why.append('account age unknown')
    elif age is not None and age < ELIG_MIN_AGE_DAYS and not established:
        why.append('account younger than 60 days')
    if bn < ELIG_MIN_BIG_N:
        why.append('under 30 graded big bets')
    if bprofit is None or bprofit <= 0:
        why.append('big-bet profit not positive')
    if broi is None or broi < ELIG_MIN_BIG_ROI:
        why.append('big-bet ROI under +5%')
    if bprofit is not None and bprofit < ELIG_MIN_BIG_PROFIT:
        why.append('big-bet profit under $10k')
    if recent_streak(c, now):
        why.append('recent-streak P&L (month or year is most of all-time, short history)')
    return why


def load_first_activity():
    path = os.path.join(HERE, 'first_activity.json')
    try:
        d = json.load(open(path))
        return d.get('wallets') or d
    except Exception:
        return {}

def attach_track_record(caps, now=None):
    """Copy first-trade timestamps and 90-day big-bet records onto capper rows."""
    now = now or time.time()
    first = load_first_activity()
    bf_w = {}
    try:
        import backfill as _bf
        bf_w = ((_bf.load() or {}).get('wallets')) or {}
    except Exception:
        bf_w = {}
    for c in caps or []:
        w = (c.get('wallet') or '').lower()
        ts = (first.get(w) or {}).get('firstTs') or c.get('firstTs')
        if ts:
            c['firstTs'] = int(ts)
            c['ageDays'] = round((now - float(ts)) / 86400.0, 1)
        # Always prefer the compact backfill big-bet record (90-day source of truth).
        if (bf_w.get(w) or {}).get('big'):
            c['big'] = bf_w[w]['big']
    return caps
