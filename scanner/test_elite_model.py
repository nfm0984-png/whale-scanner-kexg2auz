#!/usr/bin/env python3
"""Elite capper model (Noel, Dec 1 2026). No network, no secrets."""
import os, sys, unittest
HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import capper_history as ch
import backfill as bf
import proven
import split_policy as sp


class FormCold(unittest.TestCase):
    def test_last20_under_500_is_cold(self):
        self.assertIn('8-12', ch.form_cold_why({'last20': {'w': 8, 'l': 12, 'n': 20, 'pnl': 500}}))
    def test_last20_pnl_negative_is_cold(self):
        self.assertTrue(ch.form_cold_why({'last20': {'w': 12, 'l': 8, 'n': 20, 'pnl': -69000}}))
    def test_month_negative_is_cold(self):
        self.assertTrue(ch.form_cold_why({'last20': {'w': 3, 'l': 1, 'n': 4, 'pnl': 10}, 'win': {'month': {'pnl': -5}}}))
    def test_hot_is_not_cold(self):
        self.assertEqual(ch.form_cold_why({'last20': {'w': 13, 'l': 7, 'n': 20, 'pnl': 9000}, 'win': {'month': {'pnl': 5}}}), '')
    def test_small_sample_not_cold(self):
        self.assertEqual(ch.form_cold_why({'last20': {'w': 2, 'l': 5, 'n': 7, 'pnl': -100}}), '')


class Esports(unittest.TestCase):
    def test_esports_family(self):
        self.assertIn('Esports', bf.SPORT_FAMILIES)
        self.assertEqual(bf.family_of('Esports'), 'Esports')
        self.assertEqual(bf.family_of('CS2'), 'Esports')
    def test_buckets_never_soccer(self):
        for b in ('Golf', 'Boxing', 'Racing', 'Darts'):
            self.assertEqual(bf.family_of(b), 'Other')
        self.assertEqual(bf.family_of('EPL'), 'Soccer')


class EliteCheck(unittest.TestCase):
    def test_cold_and_not_hot_block_elite(self):
        ok, why = proven.elite_check({'formCold': 'last 20 8-12', 'last20': {'w': 8, 'l': 12, 'n': 20}})
        self.assertFalse(ok)
        self.assertTrue(any('cold form' in w for w in why))
        self.assertTrue(any('not hot' in w for w in why))


class FlyQuestCase(unittest.TestCase):
    """Cold FlyQuest pile (spartachio 9-11, ForgeLabs 8-12, korsar999ion) vs one hot elite on 100 Thieves."""
    def test_quality_beats_headcount(self):
        fly = [{'name': 'spartachio', 'elite': False, 'quality': 30}, {'name': 'ForgeLabs', 'elite': True, 'formCold': 'last 20 8-12', 'quality': 70},
               {'name': 'korsar999ion', 'elite': False, 'quality': 10}]
        thieves = [{'name': 'jiaowobaba', 'elite': True, 'quality': 25}]
        self.assertEqual(sp.stance(sp.side_quality(thieves), sp.side_quality(fly)), 'majority')
        self.assertEqual(sp.stance(sp.side_quality(fly), sp.side_quality(thieves)), 'hide')


class Frontend(unittest.TestCase):
    def test_wired(self):
        src = open(os.path.join(ROOT, 'src', 'app.tsx')).read()
        self.assertNotIn('isLopsidedMajority(', src)
        self.assertIn('qualityMajority(p.backers || [], oppAll)', src)
        self.assertIn('"Esports", "Other"]', src)


if __name__ == '__main__':
    unittest.main()
