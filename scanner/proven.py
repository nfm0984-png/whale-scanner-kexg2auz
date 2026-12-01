#!/usr/bin/env python3
"""Proven Picks (Noel, Nov 15): every open sports pick from ELITE cappers only.

Elite (computed fresh every scan/refresh from capper_history + 30-day backfill):
  12+ graded copyable $500+ picks (12-19 = small sample), copyable overall ROI >= +15%, Polymarket P&L positive over the past
  week, month and year (Hot), not Cooling (14-day form: 5+ picks with negative ROI), not losing on Noel's own
  copies once 3+ legs are graded, and not a near-certain-bet record (average entry on graded $500+ bets >= 90¢).
  A pick only appears if that capper also has sport-specific ROI >= +20% (+10% at 100+ graded total) over 10+ graded bets in THAT sport. Elites count from $300.
  Overall ROI >= +20% and overall win rate >= 60% are ranking bonuses, not exclusions (a capper at +15% overall
  who clears the sport bar, e.g. Siddhartha1, stays). There is no cap on how many cappers can be elite.
For each elite whale, all open sports positions on games in the next ~48h (Polymarket Data API, public) are listed with
teams, league, PT time (Gamma event), Kalshi action/price (scanner match, refreshed live from Kalshi), bet vs usual,
their record/ROI in that sport and 14-day form, and a verdict:
  GOOD    = bet >= $500 and >= 1x usual, sport bar cleared (10+ graded in that sport, ROI >= +20%), Kalshi price 45-92c
  CAUTION = small/throwaway bet (< $500 or < 0.5x usual) or no Kalshi market
  OK      = everything else
  Hidden (not listed, no caution card): a capper betting both sides of a market, and any game where elite
  cappers are on opposite sides (those games are also hidden from Top 20).
Written to proven_picks.json (repo root copy too, served by Pages) for the morning-picks routine.
"""
import json, os, sys, time, datetime as dt, urllib.request, urllib.parse, re
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import capper_history as ch
import wallet_flags as wf
import backfill as bf

PT = dt.timezone(dt.timedelta(hours=-8))
ELITE_MIN_N = 30          # big bets only (Noel, Nov 16); no 12-bet small-sample path
ELITE_FULL_N = 20
ELITE_MIN_ROI = 15.0
ELITE_ROI_BONUS = 20.0
ELITE_MIN_WR = 60.0
ELITE_MAX_AVG = 0.90
SPORT_BAR_N = 10
SPORT_BAR_ROI = 20.0
SPORT_BAR_ROI_VOL = 10.0      # loosened Nov 15: +10% sport ROI for cappers with 100+ graded bets total
SPORT_BAR_VOL_N = 100
ELITE_MIN_BET = 1000          # one $1,000 minimum for every pick on every tab (Noel, Nov 25); was $500
SPORT_GOOD_N = 30             # a pick can only be GOOD if the capper has 30+ graded in THAT sport

def sport_bar_roi(c):
    return SPORT_BAR_ROI_VOL if ((c or {}).get('n') or 0) >= SPORT_BAR_VOL_N else SPORT_BAR_ROI
HORIZON_H = 36  # Golden uses the 36-hour Kalshi-matched window
GOOD_LO, GOOD_HI = 0.45, 0.92
OUT = os.path.join(HERE, 'proven_picks.json')
OUT_ROOT = os.path.join(os.path.dirname(HERE), 'proven_picks.json')
LISTS = ('signals', 'fun', 'poly', 'glue', 'props', 'longshots', 'biggest', 'upcoming')

def _json(url, timeout=20):
    try:
        req = urllib.request.Request(url, headers={'User-Agent': 'whale-scanner/1.0', 'Accept': 'application/json'})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None

def pt(ts):
    return dt.datetime.fromtimestamp(int(ts), PT).strftime('%a %b %-d · %-I:%M %p PT')

def evkey(slug):
    m = re.search(r'(.+-20\d{2}-\d{2}-\d{2})', slug or '')
    return m.group(1) if m else (slug or '')

def _norm(s):
    return ' '.join((s or '').lower().split())

def _looks_team(s):
    t = _norm(s)
    if not t or t in ('yes', 'no', 'over', 'under', 'draw'):
        return False
    if t.startswith('over ') or t.startswith('under '):
        return False
    return True

def _names_clash(a, b):
    a, b = _norm(a), _norm(b)
    if not a or not b or not _looks_team(a) or not _looks_team(b):
        return False
    if a == b:
        return True
    if len(a) >= 4 and a in b:
        return True
    if len(b) >= 4 and b in a:
        return True
    return False

def best_sport_bar(c, sport=None):
    """A sport record clears the bar at 10+ graded and ROI >= +20% (+10% for cappers with 100+ graded bets)."""
    sports = c.get('sports') or {}
    items = [(sport, sports.get(sport) or {})] if sport else list(sports.items())
    best = None
    for name, sr in items:
        if not name or not sr:
            continue
        n = sr.get('n') or 0
        roi = sr.get('roi')
        if n >= SPORT_BAR_N and roi is not None and roi >= sport_bar_roi(c):
            cand = {'sport': name, 'w': sr.get('w') or 0, 'l': sr.get('l') or 0, 'n': n, 'roi': roi}
            if best is None or (cand['roi'], cand['n']) > (best['roi'], best['n']):
                best = cand
    return best

def sport_bars(c):
    out = []
    for name in (c.get('sports') or {}):
        b = best_sport_bar(c, name)
        if b:
            out.append(b)
    out.sort(key=lambda x: (-x['roi'], -x['n']))
    return out

ELITE_HOT_MIN_N = 10
ELITE_HOT_WR = 0.55

def elite_rank_score(c):
    """Quality, plus bonuses for overall +20% ROI and 60% win rate, plus best sport ROI."""
    q = float(c.get('quality') or 0)
    if (c.get('croi') or 0) >= ELITE_ROI_BONUS:
        q += 30
    if (c.get('cwr') or 0) >= ELITE_MIN_WR:
        q += 15
    sb = best_sport_bar(c)
    if sb:
        q += min(float(sb['roi']), 100) * 0.5
    return round(q, 2)

def elite_check(c):
    win = c.get('win') or {}
    def pos(k):
        v = (win.get(k) or {}).get('pnl')
        return v is not None and v > 0
    why = []
    big = c.get('big') or {}
    bn = big.get('n') if big.get('n') is not None else (c.get('cn') or 0)
    bw = big.get('w') if big.get('w') is not None else (c.get('cw') or 0)
    bl = big.get('l') if big.get('l') is not None else (c.get('cl') or 0)
    broi = big.get('roi') if big.get('roi') is not None else c.get('croi')
    if (bn or 0) < ELITE_MIN_N:
        why.append('only %d graded big bets' % (bn or 0))
    if (bw or 0) <= (bl or 0):
        why.append('not a winning big-bet record')
    if broi is None or broi < ELITE_MIN_ROI:
        why.append('big-bet ROI %s%% < +15%%' % (broi,))
    if not best_sport_bar(c):
        why.append('no sport with 10+ graded and +%d%% ROI' % sport_bar_roi(c))
    if not (pos('week') and pos('month') and pos('year')):
        why.append('not Hot (week/month/year P&L not all up)')
    if c.get('badge') == 'Cold':
        why.append('Cold')
    if c.get('formCooling'):
        why.append('Cooling (14d ROI negative)')
    # Elite model (Noel, Dec 1 2026): only hot cappers anchor. Cold form never counts.
    if c.get('formCold'):
        why.append('cold form (' + str(c['formCold']) + ')')
    l20 = c.get('last20') or {}
    if (l20.get('n') or 0) >= ELITE_HOT_MIN_N and (l20.get('w') or 0) < ELITE_HOT_WR * (l20.get('n') or 0):
        why.append('not hot (last 20 %d-%d, needs %d%%+)' % (l20.get('w') or 0, l20.get('l') or 0, round(ELITE_HOT_WR * 100)))
    cp = c.get('copies') or {}
    if (cp.get('n') or 0) >= 3 and (cp.get('l') or 0) > (cp.get('w') or 0):
        why.append('losing on your copies')
    avg = c.get('avgEntry')
    if avg is not None and avg >= ELITE_MAX_AVG:
        why.append('avg entry %d¢ is near-certain' % round(avg * 100))
    for r in ch.eligibility(c):
        if r not in why:
            why.append(r)
    if c.get('oneOff'):
        why.append('one-off (' + (c.get('oneOffWhy') or 'profit concentrated in a few bets') + ')')
    return not why, why

def _ts(v):
    if v is None or v == '':
        return None
    if isinstance(v, (int, float)) and v > 10 ** 8:
        return int(v)
    if isinstance(v, str) and v.isdigit():
        return int(v)
    return _iso_ts(v) if isinstance(v, str) else None

def _iso_ts(s):
    if not s:
        return None
    try:
        s = s.replace(' ', 'T').replace('+00', '+00:00') if s.endswith('+00') else s.replace('Z', '+00:00')
        return int(dt.datetime.fromisoformat(s).timestamp())
    except Exception:
        return None


def _norm_w(w):
    return (w or "").strip().lower()


def _window_row_to_pick(row):
    """Convert a floor / coming-up lean bet into the fetch_open pick shape."""
    if not row:
        return None
    cid = row.get("cid") or row.get("condition_id") or ""
    side = (row.get("side") or "yes").lower()
    if side not in ("yes", "no"):
        side = "yes"
    slug = row.get("slug") or ""
    lg = row.get("league") or ""
    return {
        "pid": row.get("pid") or (str(cid) + ":" + side),
        "cid": cid,
        "side": side,
        "title": row.get("q") or row.get("title") or row.get("market") or "",
        "slug": slug,
        "eventSlug": row.get("eventSlug") or row.get("event_slug") or slug,
        "league": lg,
        "outcome": row.get("outcome") or row.get("label") or "",
        "opp": row.get("opp") or "",
        "avg": row.get("avg") or row.get("avgEntry") or 0,
        "now": row.get("now") or row.get("px"),
        "cost": float(row.get("cost") or row.get("usd") or 0),
        "endDate": row.get("endDate"),
        "lastTs": row.get("lastTs") or row.get("last_event_at"),
        "firstTs": row.get("firstTs") or row.get("first_entry_at"),
        "startTs": row.get("startTs"),
        "kalshi": row.get("kalshi") if isinstance(row.get("kalshi"), dict) else None,
        "src": "window",
    }


def _golden_targets(caps, elite_ok, pinned):
    """Elite + Proven + pinned sports cappers who feed Golden Picks."""
    pin = set(_norm_w(w) for w in (pinned or []))
    out = {}
    for c in caps or []:
        w = _norm_w(c.get("wallet"))
        if not w:
            continue
        is_elite = w in elite_ok
        is_pin = w in pin or c.get("pinned")
        is_proven = bool(c.get("proven") or c.get("trackedReason") == "Proven")
        if c.get("badge") == "Cooling" and not is_pin:
            continue
        if (c.get("mm") or c.get("oneOff")) and not is_pin:
            continue
        if is_elite or is_pin or is_proven:
            rec = dict(c)
            rec["wallet"] = w
            rec["_goldenSrc"] = "elite" if is_elite else ("pinned" if is_pin else "proven")
            out[w] = rec
    return out


def build(emb, store=None, write=True, window_rows=None):

    store = store or ch.load()
    caps = ch.summarize(store, (emb or {}).get('traders') or [], ch.current_ids_from_embed(emb or {}))
    elite, near = [], []
    for c in caps:
        ok, why = elite_check(c)
        if ok:
            elite.append(c)
        elif (c.get('cn') or 0) >= 10 and (c.get('croi') or 0) > 0 and (c.get('cw') or 0) > (c.get('cl') or 0):
            near.append({'wallet': c['wallet'], 'name': c.get('name'), 'why': why, 'rec': [c.get('cw'), c.get('cl')], 'roi': c.get('croi')})
    elite.sort(key=lambda c: -elite_rank_score(c))
    try:
        import top_cappers as _tc
        pinned = _tc.pinned_wallets()
    except Exception:
        pinned = []
    elite_ok = { (c.get('wallet') or '').lower() for c in elite }
    targets = _golden_targets(caps, elite_ok, pinned)
    # scanner picks by id (Kalshi match, game time, teams)
    by_pid = {}
    for k in LISTS:
        for p in (emb or {}).get(k) or []:
            if p.get('id'):
                by_pid.setdefault(p['id'], p)
    tlist = list(targets.values())
    with ThreadPoolExecutor(max_workers=6) as ex:
        opens = dict(zip([c['wallet'] for c in tlist], ex.map(lambda c: bf.fetch_open(c['wallet']), tlist)))
    # Merge the already-matched 36h floor / Coming Up position set (not just recent buys).
    for row in window_rows or []:
        w = _norm_w(row.get('wallet'))
        if not w or w not in targets:
            # still take pinned / proven / elite even if they slipped the map
            if w and w in {*(elite_ok), *[_norm_w(x) for x in pinned]}:
                pass
            else:
                continue
        pick = _window_row_to_pick(row)
        if not pick or (pick.get('cost') or 0) < 0:
            continue
        opens.setdefault(w, [])
        pids = {p.get('pid') for p in opens[w]}
        if pick['pid'] not in pids:
            opens[w].append(pick)
    now = time.time()
    today = dt.datetime.fromtimestamp(now, PT).date()
    horizon_end = now + HORIZON_H * 3600
    rows, ev_slugs = [], set()
    for c in tlist:
        ps = opens.get(c['wallet']) or []
        cids = {}
        for p in ps:
            cids.setdefault(p['cid'], set()).add(p['side'])
        for p in ps:
            ts = p.get('startTs')
            d = bf.slug_date(p['eventSlug'] or p['slug'])
            try:
                dd = dt.date.fromisoformat(d) if d else None
            except Exception:
                dd = None
            if ts:
                if ts < now - 3 * 3600 or ts > horizon_end:
                    continue
            elif dd is None or dd < today - dt.timedelta(days=1) or dd > today + dt.timedelta(hours=HORIZON_H // 24 + 1):
                continue
            p['_c'] = c
            p['hedged'] = len(cids.get(p['cid']) or ()) > 1
            rows.append(p)
            ev_slugs.add(p['eventSlug'] or p['slug'])
    with ThreadPoolExecutor(max_workers=8) as ex:
        evs = dict(zip(sorted(ev_slugs), ex.map(lambda s: _json('https://gamma-api.polymarket.com/events?slug=' + urllib.parse.quote(s)), sorted(ev_slugs))))
    ev_info = {}
    for s, r in evs.items():
        e = r[0] if isinstance(r, list) and r else {}
        ts = _iso_ts(e.get('startTime'))
        if not ts:
            for m in e.get('markets') or []:
                ts = _iso_ts(m.get('gameStartTime'))
                if ts:
                    break
        ev_info[s] = {'title': e.get('title') or '', 'ts': ts}
    # Kalshi: scanner match for this exact pick, else the last Kalshi match the scanner stored for it; refresh price live
    tick_need = {}
    for p in rows:
        sp = by_pid.get(p['pid'])
        rec = (store.get('picks') or {}).get(p['pid']) or {}
        k = (sp or {}).get('kalshi') if isinstance((sp or {}).get('kalshi'), dict) else {}
        if k.get('status') == 'ok' and k.get('ticker'):
            p['k'] = {'action': k.get('action'), 'price': k.get('price'), 'ticker': k.get('ticker'), 'contract': k.get('contract'), 'src': 'scanner'}
            for kk in ('yesAsk', 'noAsk', 'marketTitle', 'eventTitle', 'oppTicker', 'oppContract', 'oppAction', 'oppPrice'):
                if k.get(kk) is not None:
                    p['k'][kk] = k.get(kk)
        elif rec.get('kTicker') and rec.get('kAct'):
            p['k'] = {'action': rec.get('kAct'), 'price': rec.get('kprice'), 'ticker': rec.get('kTicker'), 'contract': rec.get('kContract'), 'src': 'last scan'}
        else:
            p['k'] = None
        if p['k']:
            tick_need[p['k']['ticker']] = None
    with ThreadPoolExecutor(max_workers=8) as ex:
        k_live = dict(zip(list(tick_need), ex.map(lambda t: _json('https://api.elections.kalshi.com/trade-api/v2/markets/' + t), list(tick_need))))
    hedge_events = set()
    for p in rows:
        if p.get('hedged'):
            hedge_events.add(evkey(p.get('eventSlug') or p.get('slug') or ''))
    out = []
    clean_removed = {'resolved': 0, 'noKalshi': 0, 'cooling': 0, 'stale': 0}
    for p in rows:
        c = p.pop('_c', None) or p.get('_c')
        if p.get('hedged'):
            continue
        ev = ev_info.get(p['eventSlug'] or p['slug']) or {}
        sp = by_pid.get(p['pid']) or {}
        ts = sp.get('startTs') or ev.get('ts')
        gstate = ((sp.get('game') or {}) if isinstance(sp.get('game'), dict) else {}).get('state') or ev.get('state')
        if ts and ts <= now:
            live = gstate == 'in' or (gstate != 'post' and (now - ts) <= int(3 * 3600))
            if not live:
                continue  # final
        if not ts and bf.slug_date(p['slug']) and dt.date.fromisoformat(bf.slug_date(p['slug'])) < today:
            continue
        k = p.get('k')
        if k:
            resp = k_live.get(k['ticker'])
            m = (resp.get('market') or {}) if isinstance(resp, dict) else {}
            if not isinstance(m, dict):
                m = {}
            if m:
                if m.get('status') not in ('active', 'open'):
                    k = None
                else:
                    f = 'yes_ask_dollars' if k['action'] == 'BUY YES' else 'no_ask_dollars'
                    try:
                        k['price'] = round(float(m.get(f)), 2)
                        k['live'] = True
                    except (TypeError, ValueError):
                        pass
                    try:
                        if m.get('yes_ask_dollars') is not None:
                            k['yesAsk'] = float(m.get('yes_ask_dollars'))
                        if m.get('no_ask_dollars') is not None:
                            k['noAsk'] = float(m.get('no_ask_dollars'))
                        if m.get('title') and not k.get('marketTitle'):
                            k['marketTitle'] = m.get('title')
                    except (TypeError, ValueError):
                        pass
        # guard: a Kalshi price far from Polymarket's current price means the contract is not the same bet
        try:
            if k and k.get('price') is not None and p.get('now') is not None and abs(float(k['price']) - float(p['now'])) > 0.15:
                k = None
        except (TypeError, ValueError):
            pass
        lg = p['league']
        sport = bf.sport_of(lg)
        srec = (c.get('sports') or {}).get(sport) or {'w': 0, 'l': 0, 'n': 0, 'roi': None}
        med = c.get('medBet')
        mult = round(p['cost'] / med, 2) if med else None
        # A pick only appears if this capper clears the sport bar in THIS sport.
        sport_bar_ok = (srec.get('n') or 0) >= SPORT_BAR_N and srec.get('roi') is not None and srec['roi'] >= sport_bar_roi(c)
        # Cross-sport Elite / Proven / Pinned opens stay on Golden as OK instead of being dropped.
        losing_sport = (srec.get('n') or 0) >= ch.SPORT_MIN_N and srec.get('roi') is not None and srec['roi'] < 0
        winning_sport = sport_bar_ok and srec['w'] > srec['l']
        cross_sport = not sport_bar_ok
        small = p['cost'] < ELITE_MIN_BET or (mult is not None and mult < 0.5) or ch.conviction_of(c, p['cost']) == 'T'
        kp = (k or {}).get('price')
        reasons = []
        if small:
            reasons.append('small bet' if p['cost'] >= ELITE_MIN_BET else 'small bet (under $%d)' % ELITE_MIN_BET)
        if losing_sport:
            reasons.append('losing in ' + sport)
        if not k or kp is None:
            reasons.append('no Kalshi market')
        if reasons:
            verdict = 'CAUTION'
        elif (mult is None or mult >= 1) and p['cost'] >= ELITE_MIN_BET and winning_sport and GOOD_LO <= kp <= GOOD_HI:
            if (srec.get('n') or 0) < SPORT_GOOD_N:
                verdict = 'OK'
                reasons.append('under 30 graded in ' + sport)
            else:
                verdict = 'GOOD'
        else:
            verdict = 'OK'
            if mult is not None and mult < 1:
                reasons.append('%.1fx usual (under 1x)' % mult)
            if cross_sport:
                reasons.append('cross-sport (OK)')
            elif not winning_sport:
                reasons.append('thin record in ' + sport)
            if kp is not None and not (GOOD_LO <= kp <= GOOD_HI):
                reasons.append('Kalshi %d¢ outside 45-92¢' % round(kp * 100))
        # Noel Nov 17 cleanup: resolved/finished, no-Kalshi, and Cooling cappers never show (stale pre-game buys no longer block).
        _px = [x for x in (kp, p.get('now')) if x is not None]
        if any(x < 0.03 or x > 0.97 for x in _px):
            clean_removed['resolved'] += 1
            continue
        if not k or kp is None:
            clean_removed['noKalshi'] += 1
            continue
        if c.get('badge') == 'Cooling':
            clean_removed['cooling'] += 1
            continue
        slip = wf.slip_cents(kp, p.get('avg'))
        # Noel Nov 17: no price check; slip above is a note only.
        first_ts = _ts(p.get('firstTs')) or _ts(p.get('lastTs'))
        stale = bool(first_ts and (now - first_ts) > wf.STALE_SECS)
        if stale:
            reasons.append('stale (buy older than 1 hour)')
        title = ev.get('title') or (sp.get('game') or {}).get('name') or p['title']
        out.append({
            'pid': p['pid'], 'wallet': c['wallet'], 'name': c.get('name') or '', 'league': lg, 'sport': sport,
            'game': title, 'market': p['title'], 'pick': p['outcome'], 'opp': p['opp'], 'slug': p['slug'],
            'startTs': ts, 'start': pt(ts) if ts else (bf.slug_date(p['slug']) or '') + ' (time TBD)',
            'cost': round(p['cost']), 'avg': p['avg'], 'now': p.get('now'), 'usual': med, 'mult': mult,
            'kalshi': k, 'sportRec': srec, 'f14': c.get('f14'), 'rec': [c.get('cw'), c.get('cl')], 'roi': c.get('croi'),
            'badge': c.get('badge'), 'quality': c.get('quality'), 'verdict': verdict, 'why': reasons, 'smallSample': False, 'cn': c.get('cn'),
            'pinned': bool(c.get('pinned') or c.get('_goldenSrc') == 'pinned'),
            'proven': bool(c.get('proven') or c.get('_goldenSrc') == 'proven'),
            'elite': bool(c.get('_goldenSrc') == 'elite' or (c.get('wallet') or '').lower() in elite_ok),
            'crossSport': bool(cross_sport),
            'inTop': p['pid'] in {x.get('id') for x in (emb or {}).get('signals') or []},
            'firstTs': first_ts, 'lastTs': _ts(p.get('lastTs')), 'stale': stale,
            'slip': None if slip is None else round(slip, 1),
        })
    order = {'GOOD': 0, 'OK': 1, 'CAUTION': 2}
    # one row per whale + market title + side (several fills/markets with the same title collapse to the biggest)
    best = {}
    for r in out:
        key = (r['wallet'], r['market'], r['pick'])
        if key not in best or r['cost'] > best[key]['cost']:
            best[key] = r
    out = list(best.values())
    # Elite model (Dec 1): splits resolved by capper quality (split_policy). Hedged events stay hidden.
    import split_policy as _sp
    split_events = set(k for k in hedge_events if k)
    by_ev = {}
    for r in out:
        by_ev.setdefault(evkey(r['slug']), []).append(r)
    hide_row = set()
    for ek, rs in by_ev.items():
        if ek in hedge_events:
            continue
        groups = {}
        for r in rs:
            key = ((r.get('market') or '').strip().lower(), (r.get('pick') or '').strip().lower())
            groups.setdefault(key, []).append(r)
        keys = list(groups)
        opp = {k: set() for k in keys}
        for i, k1 in enumerate(keys):
            a = groups[k1][0]
            for k2 in keys[i + 1:]:
                b = groups[k2][0]
                same_mkt = k1[0] == k2[0] and k1[1] != k2[1] and k1[1] and k2[1]
                clash = _names_clash(a.get('opp'), b.get('pick')) or _names_clash(b.get('opp'), a.get('pick'))
                if same_mkt or clash:
                    opp[k1].add(k2)
                    opp[k2].add(k1)
        seen = set()
        def _comp(start):
            stack = [start]
            outk = []
            while stack:
                x = stack.pop()
                if x in seen:
                    continue
                seen.add(x)
                outk.append(x)
                stack.extend(opp[x])
            return outk
        for k in keys:
            if k in seen:
                continue
            ck = _comp(k)
            if len(ck) < 2:
                continue
            camps = [(gk, groups[gk], len(groups[gk]), _sp.side_quality(groups[gk])) for gk in ck]
            # Elite model (Dec 1): the side with the clearly better elite capper wins; headcount/dollars don't.
            if len(camps) == 2:
                (k1, v1, n1, q1), (k2, v2, n2, q2) = camps
                if _sp.stance(q1, q2) == 'majority':
                    for r in v1:
                        r['splitNote'] = 'better capper'
                    for r in v2:
                        hide_row.add(id(r))
                elif _sp.stance(q2, q1) == 'majority':
                    for r in v2:
                        r['splitNote'] = 'better capper'
                    for r in v1:
                        hide_row.add(id(r))
                else:
                    split_events.add(ek)
                    for r in v1 + v2:
                        hide_row.add(id(r))
            else:
                split_events.add(ek)
                for _, vs, _, _ in camps:
                    for r in vs:
                        hide_row.add(id(r))
    out = [r for r in out if evkey(r['slug']) not in split_events and id(r) not in hide_row]
    # stale picks rank below fresh ones of the same verdict
    out.sort(key=lambda r: (order[r['verdict']], 1 if r.get('stale') else 0, r['startTs'] or 10 ** 12, -r['cost']))
    slip_hidden = sum(1 for p in rows if p.get('_slipHidden'))
    res = {
        'updatedTs': int(now), 'updatedAt': pt(now),
        'rule': 'Elite: 30+ graded BIG bets (stake >= max($500, 1.5x median)) over a 60+ day account, +15% big-bet ROI, Hot, and +20% ROI in the sport (+10% if 100+ graded). No 12-bet small-sample path. Fun/small bets are ignored. A pick is only GOOD if that capper has 30+ graded in that sport. Every pick needs $500+. Market makers/bots dropped. One-off jackpot records cannot be elite. Picks 2c+ worse than the whale entry (after Kalshi fee) are hidden. Buys older than 1 hour are tagged stale. True coin-flip splits hidden; lopsided majority sides (e.g. 3 vs 1) stay.',
        'filters': {'slipHidden': slip_hidden, 'stale': sum(1 for r in out if r.get('stale')), 'cleanup': clean_removed},
        'splitGames': sorted(split_events),
        'elite': [{'wallet': c['wallet'], 'name': c.get('name'), 'rec': [c.get('cw'), c.get('cl')], 'roi': c.get('croi'),
                   'wr': c.get('cwr'), 'quality': c.get('quality'), 'rankScore': elite_rank_score(c), 'avgEntry': c.get('avgEntry'),
                   'sports': sport_bars(c),
                   'f14': c.get('f14'), 'badge': c.get('badge'), 'usual': c.get('medBet'), 'cn': c.get('cn'), 'n': c.get('n'), 'smallSample': False, 'open': len(opens.get(c['wallet']) or [])} for c in elite],
        'nearMiss': near[:25],
        'picks': out,
        'counts': {v: sum(1 for r in out if r['verdict'] == v) for v in order},
    }
    if write:
        for pth in (OUT, OUT_ROOT):
            json.dump(res, open(pth, 'w'), separators=(',', ':'))
    print(f"proven picks: {len(elite)} elite cappers ({', '.join((c.get('name') or c['wallet'][:10]) for c in elite[:12])}), {len(out)} open picks, {res['counts']}, hidden {len(split_events)} coin-flip/hedged games, dropped {sum(1 for _ in hide_row)} minority/coin-flip rows, slip-hidden {slip_hidden}, stale {res['filters']['stale']}")
    return res

if __name__ == '__main__':
    emb = json.load(open(os.path.join(HERE, 'page_embed.json')))
    build(emb)
