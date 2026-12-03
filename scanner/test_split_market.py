"""Market-level split resolution (Noel, Dec 3 2026): bundles src/splits.ts with esbuild and runs it under node.

Cases: weaker side hidden on an 8+ quality lead, coin flip hides both, keyed by market id (not event),
unrelated markets of the same game untouched, game-card sides resolved the same way."""
import json, os, shutil, subprocess, tempfile, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
NODE = shutil.which("node")
ESB = next((p for p in [os.path.join(ROOT, "node_modules/.bin/esbuild"), "/tmp/ks-build/node_modules/.bin/esbuild", shutil.which("esbuild") or ""] if p and os.path.exists(p)), None)

SCRIPT = r"""
const m = require(process.argv[2]);
const Q = {a: 30, b: 12, c: 0, d: 0, e: 25, f: 20};
const q = (w) => Q[(w || '').toLowerCase()] || 0;
const W = (...ws) => ws.map((w) => ({wallet: w}));
const pick = (id, label, b, o, q) => ({id, q: q === undefined ? id : q, label, backers: W(...b), opposing: W(...o)});
const out = {};
// 1. Quality lead 30 vs 12 (18 pts): keep a, hide b. Same market id, both rows listed.
let r = m.resolvePickArrays([[pick('M1','Chiefs',['a'],['b']), pick('M1','Rams',['b'],['a'])]], q);
out.lead = r.arrays[0].map(p => p.label);
// 2. Coin flip 25 vs 20 (5 pts): hide both.
r = m.resolvePickArrays([[pick('M2','Chiefs',['e'],['f']), pick('M2','Rams',['f'],['e'])]], q);
out.coin = r.arrays[0].map(p => p.label);
// 3. Both sides non-elite (0 vs 0) = coin flip: hide both, across different tabs.
r = m.resolvePickArrays([[pick('M3','1win',['c','d'],['c2'])], [pick('M3','Navi',['c2'],['c','d'])]], q);
out.zero = r.arrays.map(a => a.map(p => p.label));
// 4. Only one row listed but opposing backers exist (the other side is not a row): still resolved.
r = m.resolvePickArrays([[pick('M4','Over',['a'],['d'])]], q);
out.oneRowLead = r.arrays[0].length;
r = m.resolvePickArrays([[pick('M5','Over',['d'],['a'])]], q);
out.oneRowWeak = r.arrays[0].length;
// 5. Keyed by market id: moneyline split does NOT hide a total on the same game (different id).
r = m.resolvePickArrays([[pick('ML','Chiefs',['e'],['f']), pick('TOT','UNDER',['c'],[])]], q);
out.otherMarket = r.arrays[0].map(p => p.label);
// 5b. Line-built pick (synthetic id, no slug) joins its raw row by question text.
r = m.resolvePickArrays([[{id:'0xabc', q:'Froglings vs Yellow Submarine', label:'Froglings', backers: W('f'), opposing: []}], [{id:'bet|Froglings vs Yellow Submarine|Yellow Submarine', q:'Froglings vs Yellow Submarine', label:'Yellow Submarine', backers: W('d'), opposing: []}]], q);
out.lineBuilt = r.arrays.map(a => a.length);
// 6. No opposing at all: untouched.
r = m.resolvePickArrays([[pick('M6','Yes',['c'],[])]], q);
out.noOpp = r.arrays[0].length;
// 7. Game-card sides.
const side = (...b) => ({backers: W(...b)});
out.cardLead = m.resolveMarketSides([side('a'), side('b')], q).map(s => s.backers[0].wallet);
out.cardCoin = m.resolveMarketSides([side('e'), side('f')], q).length;
const idx = m.buildRowIndex([{id:'X',q:'Dota',label:'Yellow Submarine',backers:W('d'),opposing:W('f')},{id:'X',q:'Dota',label:'Froglings',backers:W('f'),opposing:W('d')}]);
const ex = (sd) => m.rowsOpposing(idx, 'Dota', sd.label);
out.cardExtraHide = m.resolveMarketSides([{label:'Yellow Submarine', backers: W('d')}], q, ex).length;
out.cardExtraKeep = m.resolveMarketSides([{label:'Froglings', backers: W('f')}], q, ex).length;
out.cardNoRow = m.resolveMarketSides([{label:'Other', backers: W('d')}], q, ex).length;
out.cardSingle = m.resolveMarketSides([side('c'), {backers: []}], q).length;
console.log(JSON.stringify(out));
"""


@unittest.skipUnless(NODE and ESB, "node/esbuild not available")
class SplitMarket(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp()
        bundle = os.path.join(cls.tmp, "splits.cjs")
        subprocess.check_call([ESB, os.path.join(ROOT, "src/splits.ts"), "--bundle", "--format=cjs", "--outfile=" + bundle, "--log-level=error"])
        js = os.path.join(cls.tmp, "run.cjs")
        open(js, "w").write(SCRIPT)
        cls.out = json.loads(subprocess.check_output([NODE, js, bundle]).decode())

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_quality_lead_keeps_stronger_hides_weaker(self):
        self.assertEqual(self.out["lead"], ["Chiefs"])

    def test_coin_flip_hides_both(self):
        self.assertEqual(self.out["coin"], [])

    def test_zero_quality_both_sides_hidden_across_tabs(self):
        self.assertEqual(self.out["zero"], [[], []])

    def test_single_row_resolved_from_opposing(self):
        self.assertEqual(self.out["oneRowLead"], 1)
        self.assertEqual(self.out["oneRowWeak"], 0)

    def test_keyed_by_market_not_event(self):
        self.assertEqual(self.out["otherMarket"], ["UNDER"])

    def test_line_built_pick_joins_by_question(self):
        self.assertEqual(self.out["lineBuilt"], [1, 0])

    def test_uncontested_untouched(self):
        self.assertEqual(self.out["noOpp"], 1)

    def test_game_card_sides(self):
        self.assertEqual(self.out["cardLead"], ["a"])
        self.assertEqual(self.out["cardCoin"], 0)
        self.assertEqual(self.out["cardSingle"], 2)

    def test_game_card_uses_scanner_rows_for_missing_side(self):
        self.assertEqual(self.out["cardExtraHide"], 0)
        self.assertEqual(self.out["cardExtraKeep"], 1)
        self.assertEqual(self.out["cardNoRow"], 1)

    def test_app_wiring(self):
        src = open(os.path.join(ROOT, "src/app.tsx")).read()
        self.assertIn("resolvePickArrays(arrs, splitQ)", src)
        self.assertIn("resolveMarketSides(m.sides || [], splitQ, (sd: ComingSide) => rowsOpposing(SPLIT_ROWS, m.q, sd.label))", src)
        for k in ["signals", "fun", "poly", "glue", "props", "longshots", "biggest", "upcoming"]:
            self.assertIn('"%s"' % k, src.split("SPLIT_PICK_KEYS = [")[1].split("]")[0])


if __name__ == "__main__":
    unittest.main()
