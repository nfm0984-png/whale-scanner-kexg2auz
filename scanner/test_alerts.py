import os, sys, time, unittest
HERE=os.path.dirname(os.path.abspath(__file__)); sys.path.insert(0, HERE)
import alerts as al

NOW = 1_700_000_000

def buy(**kw):
    row = {
        "ts": NOW - 1800, "wallet": "0x" + "a"*40, "name": "ace", "usd": 2500,
        "side": "yes", "label": "Arsenal", "q": "Arsenal vs Chelsea",
        "league": "EPL", "kind": "moneyline", "price": 0.52, "now": 0.55,
        "cid": "cid1", "fills": 1, "kalshi": {"status": "ok", "action": "BUY YES", "price": 0.54, "ticker": "KXEPLGAME-A"},
        "game": {"name": "Arsenal vs Chelsea"}, "startTs": NOW + 3600,
        "orca": {"proven": True},
    }
    row.update(kw)
    return row

class T(unittest.TestCase):
    def test_keeps_proven_1k_recent_with_kalshi(self):
        emb = {"buys": [buy()], "orcaLenses": {"proven": ["0x" + "a"*40], "smart": []}}
        rows = al.build_from_buys(emb, NOW)
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["kalshi"]["ok"])
        self.assertEqual(rows[0]["kalshi"]["price"], 0.54)
        self.assertEqual(rows[0]["usd"], 2500)
        self.assertIn("ago", rows[0]["fresh"])

    def test_drops_small_old_unqualified_hedged(self):
        proven = "0x" + "a"*40
        smart = "0x" + "b"*40
        emb = {"orcaLenses": {"proven": [proven], "smart": [smart]}, "buys": [
            buy(usd=400),
            buy(ts=NOW - 20 * 3600, cid="old"),
            buy(wallet="0x" + "c"*40, orca={}, golden=False, skill=False, cid="x"),
            buy(hedged=True, cid="h"),
        ]}
        self.assertEqual(al.build_from_buys(emb, NOW), [])

    def test_build_payload_display_only_shape(self):
        emb = {"buys": [buy()], "orcaLenses": {"proven": ["0x" + "a"*40], "smart": []}}
        p = al.build(emb, now=NOW, fetch=False, log=lambda *a, **k: None)
        self.assertEqual(p["count"], 1)
        self.assertEqual(emb["alerts"]["count"], 1)
        self.assertIn("Display only", p["rule"])

if __name__ == "__main__":
    unittest.main()
