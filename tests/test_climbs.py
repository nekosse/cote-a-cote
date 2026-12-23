"""python -m unittest discover tests"""
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pipeline"))
from detect import find_climbs, to_features  # noqa: E402
from network import load_network  # noqa: E402


def climbs(name):
    feats = to_features(find_climbs(load_network(os.path.join(HERE, "fixtures", name + ".osm.gz"))))
    return [f["properties"] for f in feats]


class Tours(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.climbs = climbs("tours_cher")

    def test_promenade_du_cher_est_plate(self):
        self.assertEqual([c for c in self.climbs if c["name"] == "Promenade du Cher"], [])

    def test_rue_de_larcay_non_exageree(self):
        # environ 14 m de denivele reel (relief IGN), affiches +51 m par l'ancien calcul
        self.assertEqual([c for c in self.climbs if c["name"] == "Rue de Larçay" and c["elev_gain_m"] > 18], [])

    def test_de_vraies_cotes_restent(self):
        self.assertGreater(len(self.climbs), 0)


class GrandColombier(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.climbs = climbs("grand_colombier")

    def test_montee_entiere(self):
        best = max((c for c in self.climbs if c["name"] == "Route du Grand Colombier"), key=lambda c: c["elev_gain_m"])
        self.assertGreater(best["elev_gain_m"], 900)
        self.assertGreater(best["length_m"], 11000)

    def test_chiffres_coherents_avec_le_profil(self):
        for c in self.climbs:
            z = np.array(c["profile"].split(","), float)
            self.assertAlmostEqual(c["avg_grade"], 100 * (z[-1] - z[0]) / c["length_m"], delta=0.2)
            self.assertGreaterEqual(c["elev_gain_m"] + 1, z[-1] - z[0])
            self.assertLess(c["elev_gain_m"], 1.5 * (z[-1] - z[0]) + 5)


class ProfilsSynthetiques(unittest.TestCase):
    """Une route droite, un point tous les 50 m, decrite par ses (longueur, pente %)."""

    def detect(self, *parts, structure=(), way=("tertiary", "Rue A")):
        x, z = [0.0], [100.0]
        for length, grade in parts:
            for _ in range(int(length / 50)):
                x.append(x[-1] + 50)
                z.append(z[-1] + 50 * grade / 100)
        ways = [(*way, "", "asphalt", False), ("tertiary", "Pont", "", "asphalt", True)]
        owner = np.array([1 if any(a <= v <= b for a, b in structure) else 0 for v in x])
        pts = np.column_stack([np.array(x) + 6e5, np.full(len(x), 6.7e6), z])
        return find_climbs({"ways": ways, "strokes": [(pts, owner)]})

    def test_partie_raide_d_une_montee_douce(self):
        found = self.detect((2000, 2.2), (600, 6), (300, 0))
        self.assertEqual(len(found), 1)
        self.assertGreaterEqual(found[0]["grade"], 3)

    def test_meme_cote_dans_les_deux_sens(self):
        up, down = self.detect((500, 0), (1000, 6), (500, 0)), self.detect((500, 0), (1000, -6), (500, 0))
        self.assertEqual((len(up), len(down)), (1, 1))
        self.assertAlmostEqual(up[0]["gain"], down[0]["gain"], delta=1)
        self.assertGreater(down[0]["ele"][-1], down[0]["ele"][0])

    def test_les_deux_flancs_d_une_colline_sont_separes(self):
        found = self.detect((800, 6), (800, -6))
        self.assertEqual(len(found), 2)
        for c in found:
            self.assertLess(c["gain"], 50)

    def test_sentier_sans_nom_garde_a_partir_de_50_m(self):
        small, big = ((500, 0), (500, 6), (500, 0)), ((500, 0), (1200, 6), (500, 0))
        self.assertEqual(self.detect(*small, way=("path", "")), [])
        self.assertEqual(len(self.detect(*small, way=("path", "Sentier du Lac"))), 1)
        self.assertEqual(len(self.detect(*small, way=("residential", ""))), 1)
        found = self.detect(*big, way=("track", ""))
        self.assertEqual(len(found), 1)
        self.assertEqual(to_features(found)[0]["tippecanoe"], {"minzoom": 11})

    def test_replat_court_ne_coupe_pas(self):
        self.assertEqual(len(self.detect((800, 6), (200, 0), (800, 6))), 1)

    def test_pont_au_dessus_d_un_ravin(self):
        self.assertEqual(self.detect((500, 0), (200, -15), (200, 15), (500, 0), structure=[(501, 899)]), [])


if __name__ == "__main__":
    unittest.main()
