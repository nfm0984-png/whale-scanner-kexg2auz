"""Split visibility for Ranked, Coming Up, and Golden Picks (elite model, Noel Dec 1 2026).

Splits are resolved by capper QUALITY, not headcount or dollars. A side's quality
is its best elite capper (on PROVEN.elite: proven, hot last 20, not cold). Cold
cappers never count. A side is shown only when it has an elite capper and beats
the other side's best by SPLIT_Q_MARGIN quality points; otherwise both sides
are hidden as a coin flip. Mirrors src/app.tsx sideQuality / qualityStance.
"""

SPLIT_Q_MARGIN = 8.0


def capper_q(row):
    """Quality of one row/backer: 0 unless elite; elite quality floored at 1."""
    if not (row or {}).get('elite'):
        return 0.0
    if (row or {}).get('formCold'):
        return 0.0
    try:
        q = float(row.get('quality') or 0)
    except (TypeError, ValueError):
        q = 0.0
    return max(q, 1.0)


def side_quality(rows):
    return max([capper_q(r) for r in rows or []] or [0.0])


def stance(own_q, opp_q):
    """'majority' (show this side) | 'hide' (coin flip or weaker side)."""
    own_q, opp_q = float(own_q or 0), float(opp_q or 0)
    if own_q > 0 and own_q >= opp_q + SPLIT_Q_MARGIN:
        return 'majority'
    return 'hide'


def is_coin_flip(a_q, b_q):
    return stance(a_q, b_q) == 'hide' and stance(b_q, a_q) == 'hide'


def badge(own_n, opp_n):
    return '%d–%d' % (int(own_n or 0), int(opp_n or 0))
