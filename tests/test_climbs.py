"""python -m unittest discover tests"""
import os
import sys
import unittest

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "pipeline"))
from detect import find_climbs, to_features  # noqa: E402
from network import _keep, _rideable, load_network, split_rideable  # noqa: E402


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

    def detect(self, *parts, structure=(), way=("tertiary", "Rue A"), rideable=True):
        x, z = [0.0], [100.0]
        for length, grade in parts:
            for _ in range(int(length / 50)):
                x.append(x[-1] + 50)
                z.append(z[-1] + 50 * grade / 100)
        ways = [(*way, "", "asphalt", False, rideable, 0.0), ("tertiary", "Pont", "", "asphalt", True, True, 0.0)]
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

    def test_sentier_sans_nom_garde_a_partir_de_30_m(self):
        small, big = ((500, 0), (400, 6), (500, 0)), ((500, 0), (700, 6), (500, 0))
        self.assertEqual(self.detect(*small, way=("path", "")), [])
        self.assertEqual(len(self.detect(*small, way=("path", "Sentier du Lac"))), 1)
        self.assertEqual(len(self.detect(*small, way=("residential", ""))), 1)
        found = self.detect(*big, way=("track", ""))
        self.assertEqual(len(found), 1)
        self.assertEqual(to_features(found)[0]["tippecanoe"], {"minzoom": 11})

    def test_cyclable_ou_non(self):
        path = ("path", "Sentier du Lac")
        bike = lambda *a, **k: [c["bike"] for c in self.detect(*a, **k)]  # noqa: E731
        self.assertEqual(bike((800, 8), way=path), [True])
        self.assertEqual(bike((800, 8), way=path, rideable=False), [False])  # gardee, mais classee non cyclable
        self.assertEqual(bike((800, 28), way=path), [False])
        self.assertEqual(bike((800, 28)), [True])  # une rue tres raide reste cyclable

    def test_balises_de_difficulte(self):
        for tags, expected in [
            ({"highway": "path"}, True), ({"highway": "path", "sac_scale": "alpine_hiking"}, False),
            ({"highway": "path", "sac_scale": "mountain_hiking"}, False),
            ({"highway": "path", "sac_scale": "mountain_hiking", "mtb:scale": "2-"}, True),
            ({"highway": "path", "mtb:scale": "4"}, False), ({"highway": "steps"}, False),
            ({"highway": "path", "trail_visibility": "bad"}, False),
            ({"highway": "path", "sac_scale": "alpine_hiking", "bicycle": "designated"}, True),
        ]:
            self.assertEqual(_rideable(tags), expected, tags)

    def test_route_prolongee_par_un_sentier(self):
        pts = np.column_stack([np.arange(0, 2050, 50.0), np.zeros(41), np.zeros(41)])
        rideable = np.array([True, False])
        cut = lambda owner: [len(p) for p, _ in split_rideable(pts, np.array(owner), rideable)]  # noqa: E731
        self.assertEqual(cut([0] * 21 + [1] * 20), [21, 21])  # coupe, le point de jonction est partage
        self.assertEqual(cut([0] * 19 + [1] * 2 + [0] * 20), [41])  # 100 m de sentier ne coupent pas
        self.assertEqual(cut([0] * 2 + [1] * 39), [41])

    def stairs(self, flights, per_m=3.0):
        """flights : (longueur, denivele OSM, escalier ?)"""
        x, z, owner = [0.0], [100.0], [1]
        for length, dz, is_stairs in flights:
            x.append(x[-1] + length)
            z.append(z[-1] + dz)
            owner.append(0 if is_stairs else 1)
        ways = [("steps", "Escalier A", "", "", False, False, per_m), ("footway", "", "", "", False, False, 0.0)]
        pts = np.column_stack([np.array(x) + 6e5, np.full(len(x), 6.7e6), z])
        return [c for c in find_climbs({"ways": ways, "strokes": [(pts, np.array(owner))]}) if c["kind"] == "steps"]

    def test_escalier_mesure_par_ses_marches(self):
        # 40 m a 3 marches/m = 120 marches = 19,8 m, alors que l'altitude OSM n'en voit que 9
        for sign in (1, -1):
            found = self.stairs([(50, 0, False), (40, 9 * sign, True), (50, 0, False)])
            self.assertEqual([(c["steps"], round(c["gain"], 1)) for c in found], [(120, 19.8)])
            self.assertGreater(found[0]["ele"][-1], found[0]["ele"][0])

    def test_escaliers_de_moins_de_15_m_ecartes(self):
        self.assertEqual(self.stairs([(25, 12, True)]), [])
        self.assertEqual(self.stairs([(40, 9, True)], per_m=0.0), [])

    def test_volees_successives_regroupees(self):
        near, far = [(20, 8, True), (10, 0, False), (20, 8, True)], [(20, 8, True), (80, 0, False), (20, 8, True)]
        self.assertEqual([c["steps"] for c in self.stairs(near)], [120])
        self.assertEqual(self.stairs(far), [])

    def test_sentier_avec_quelques_marches_n_est_pas_un_escalier(self):
        self.assertEqual(self.stairs([(15, 5, True), (28, 3, False)] * 5), [])

    def test_voies_a_pied(self):
        for tags, expected in [
            ({"highway": "footway"}, True), ({"highway": "steps"}, True), ({"highway": "path", "bicycle": "no"}, True),
            ({"highway": "footway", "footway": "sidewalk"}, False), ({"highway": "via_ferrata"}, False),
            ({"highway": "footway", "access": "private"}, False), ({"highway": "path", "foot": "no", "bicycle": "no"}, False),
            ({"highway": "primary", "bicycle": "no"}, False), ({"highway": "motorway"}, False),
        ]:
            self.assertEqual(_keep(tags), expected, tags)
            if expected:
                self.assertFalse(_rideable(tags), tags)

    def test_replat_court_ne_coupe_pas(self):
        self.assertEqual(len(self.detect((800, 6), (200, 0), (800, 6))), 1)

    def test_pont_au_dessus_d_un_ravin(self):
        self.assertEqual(self.detect((500, 0), (200, -15), (200, 15), (500, 0), structure=[(501, 899)]), [])


if __name__ == "__main__":
    unittest.main()
