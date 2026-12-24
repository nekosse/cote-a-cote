import os, sys, unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "pipeline"))
import build_pages as b


class Pages(unittest.TestCase):
    P = {"bike": 1, "named": True, "T": [6.0, 45.0], "ele": [1000, 1080, 1150], "length_m": 2100}

    def test_col_sur(self):
        self.assertTrue(b.sure(self.P, ("Col", 6.0, 45.0005, 1155)))
        self.assertFalse(b.sure(self.P, ("Col", 6.0, 45.001, 1155)))  # 111 m plus loin
        self.assertFalse(b.sure(self.P, ("Col", 6.0, 45.0, 1200)))  # 50 m plus haut
        self.assertFalse(b.sure(dict(self.P, bike=0), ("Col", 6.0, 45.0, 1155)))

    def test_pente_par_kilometre(self):
        g = b.km_grades(self.P)
        self.assertEqual([round(x[1]) for x in g], [1000, 2000])  # reste de 100 m ignore
        self.assertAlmostEqual(g[0][4], 80 / 1050 * 100, places=1)

    def test_temps_de_montee(self):
        self.assertTrue(95 < b.climb_time(18904, 7.4, 200) < 110)

    def test_adresses(self):
        self.assertEqual(b.slug("Col de l'Iseran"), "col-de-l-iseran")
        self.assertEqual(b.dist(18904).replace("\u202f", " "), "18,9 km")


if __name__ == "__main__":
    unittest.main()
