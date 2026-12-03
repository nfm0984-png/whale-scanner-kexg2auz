// Market-level split resolution (Noel, Dec 3 2026). Pure functions, no DOM, so a node test can run them.
// Rule (unchanged, now applied everywhere): when two sides of ONE market both have backers, the side
// whose best elite capper leads by SPLIT_Q_MARGIN+ quality points stays and the weaker side is hidden;
// on a coin flip (no side leads by that much) both sides are hidden. Headcount and dollars never decide.
export const SPLIT_Q_MARGIN = 8;
export interface Wal { wallet?: string | null }
export type QFn = (wallet?: string | null) => number;

export function sideQ(rows: Wal[] | null | undefined, q: QFn): number {
  return (rows || []).reduce((m: number, r: Wal) => Math.max(m, q(r.wallet)), 0);
}
export function leads(own: Wal[], opp: Wal[], q: QFn): boolean {
  const a = sideQ(own, q), b = sideQ(opp, q);
  return a > 0 && a >= b + SPLIT_Q_MARGIN;
}
function union(...lists: (Wal[] | null | undefined)[]): Wal[] {
  const seen: Record<string, boolean> = {};
  const out: Wal[] = [];
  lists.forEach((l) => (l || []).forEach((r: Wal) => {
    const k = (r.wallet || "").toLowerCase();
    if (!k || seen[k]) return;
    seen[k] = true;
    out.push(r);
  }));
  return out;
}

// ---- pick rows (Pick: id = market id, label = the side, backers = this side, opposing = the other side) ----
export interface SplitPick { id: string; q?: string | null; label?: string | null; backers?: Wal[] | null; opposing?: Wal[] | null }
// One market = one question text. Scanner rows carry the market id, but picks rebuilt from capper lines get a
// synthetic id ("bet|q|label") and no slug, so the question text is the only key both kinds share.
export function marketKey(p: SplitPick): string {
  const q = (p.q || "").trim().toLowerCase();
  return q || p.id || "";
}
export interface SideIndex { [marketId: string]: { [label: string]: Wal[] } }

export function buildSideIndex(picks: SplitPick[]): SideIndex {
  const idx: SideIndex = {};
  picks.forEach((p: SplitPick) => {
    const k = p ? marketKey(p) : "";
    if (!k) return;
    const m = (idx[k] = idx[k] || {});
    const l = (p.label || "").trim().toLowerCase();
    m[l] = union(m[l], p.backers);
  });
  return idx;
}
// true = this row must be hidden (its side is the weaker one, or the market is a coin flip).
export function pickLosesSplit(p: SplitPick, idx: SideIndex, q: QFn): boolean {
  const l = (p.label || "").trim().toLowerCase();
  const sides = idx[marketKey(p)] || {};
  const own = union(sides[l], p.backers);
  const others: Wal[][] = [];
  Object.keys(sides).forEach((k: string) => { if (k !== l) others.push(sides[k]); });
  const opp = union(p.opposing, ...others);
  if (!opp.length || !own.length) return false;
  return !leads(own, opp, q);
}
export function resolvePickArrays<T extends SplitPick>(arrays: T[][], q: QFn): { arrays: T[][]; hidden: T[] } {
  const all: T[] = [];
  arrays.forEach((a) => (a || []).forEach((p) => all.push(p)));
  const idx = buildSideIndex(all);
  const hidden: T[] = [];
  const out = arrays.map((a) => (a || []).filter((p: T) => {
    if (pickLosesSplit(p, idx, q)) { hidden.push(p); return false; }
    return true;
  }));
  return { arrays: out, hidden };
}

// ---- game cards (ComingGame > markets > sides > backers) ----
export interface SplitSide { label?: string | null; backers?: Wal[] | null }
export interface SplitMarket<S extends SplitSide> { sides?: S[] | null }
export interface RowIndex { [marketKey: string]: { [label: string]: { backers: Wal[]; opposing: Wal[] } } }
export function buildRowIndex(picks: SplitPick[]): RowIndex {
  const idx: RowIndex = {};
  picks.forEach((p: SplitPick) => {
    const k = p ? marketKey(p) : "";
    if (!k) return;
    const m = (idx[k] = idx[k] || {});
    const l = (p.label || "").trim().toLowerCase();
    const e = (m[l] = m[l] || { backers: [], opposing: [] });
    e.backers = union(e.backers, p.backers);
    e.opposing = union(e.opposing, p.opposing);
  });
  return idx;
}
// Wallets on the other side of a card side, according to the scanner's pick rows for the same market question.
// Empty when the rows do not carry that side's label (then nothing is hidden: no guessing).
export function rowsOpposing(idx: RowIndex, question: string | null | undefined, label: string | null | undefined): { own: Wal[]; opp: Wal[] } {
  const k = (question || "").trim().toLowerCase();
  const sides = (k && idx[k]) || null;
  const l = (label || "").trim().toLowerCase();
  if (!sides || !sides[l]) return { own: [], opp: [] };
  const others: Wal[][] = [];
  Object.keys(sides).forEach((x: string) => { if (x !== l) others.push(sides[x].backers); });
  return { own: sides[l].backers, opp: union(sides[l].opposing, ...others) };
}
// Keep a side only if it has no opposition or clearly leads it (8+ quality points); otherwise drop it.
// Opposition = the other sides on the card plus (via extra) the other side's backers the card no longer lists.
export function resolveMarketSides<S extends SplitSide>(sides: S[], q: QFn, extra?: (s: S) => { own: Wal[]; opp: Wal[] }): S[] {
  const live = sides.filter((s: S) => (s.backers || []).length > 0);
  const winners = live.filter((s: S) => {
    const ex = extra ? extra(s) : { own: [], opp: [] };
    const opp = union(ex.opp, ...live.filter((o: S) => o !== s).map((o: S) => o.backers));
    if (!opp.length) return true;
    return leads(union(s.backers, ex.own), opp, q);
  });
  return sides.filter((s: S) => winners.indexOf(s) >= 0 || (s.backers || []).length === 0);
}
