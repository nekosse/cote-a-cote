"""Detection des cotes le long des traces de network.py.

Longueur, D+, pente et profil sont tous calcules sur le trace affiche, dans le
sens de la montee : une descente n'est jamais comptee comme du denivele.
"""
from collections import defaultdict

import numpy as np
from pyproj import Transformer
from scipy.ndimage import gaussian_filter1d
from scipy.spatial import cKDTree

from slope_map import DEFAULT_THRESHOLDS, UNNAMED_LABELS, _encode_surface, color_for_slope, slope_bin

STEP = 10.0  # m entre deux points du profil de travail
PARAMS = {
    "min_gain": 15.0,        # m
    "min_length": 150.0,     # m
    "min_grade": 0.03,
    # Lissage : une chaussee ne fait pas de bosses de 3 m sur 50 m, contrairement au
    # MNT lu a quelques metres pres sur un flanc raide (Rue de Larcay). Un sentier, si.
    "smooth_road": 30.0,     # m (ecart-type)
    "smooth_path": 15.0,
    "max_drop": 10.0,        # m redescendus avant de couper la cote...
    "max_drop_share": 0.10,  # ... ou cette part du denivele deja gravi
    "max_flat": 500.0,       # m sans nouveau point haut avant de couper
    "trim_grade": 0.02,      # les approches plus plates que ca sont rognees
    "gain_noise": 2.0,       # m : une ondulation plus petite ne compte pas dans le D+
    "min_gain_trail": 50.0,  # m, sentiers et pistes sans nom : sinon ils noient les routes en montagne
    "max_unrideable": 0.2,   # part du trace non cyclable au-dela de laquelle la cote ne l'est pas
    "max_trail_grade": 20.0,  # %, moyenne au-dela de laquelle un sentier n'est plus cyclable
    "parallel_dist": 19.0,   # m
    "parallel_share": 0.6,
}
PATHS = {"path", "track", "footway", "bridleway", "steps", "pedestrian"}
CORE = {"primary", "secondary", "tertiary", "residential", "unclassified", "living_street"}


TRAIL_MINZOOM = 11  # sentiers et pistes sans nom : visibles seulement en zoomant


def _rank(highway):
    h = highway.replace("_link", "")
    return 0 if h in CORE else 1 if h in ("cycleway", "service") else 2


def _split(d, z, p):
    """Decoupe un profil en montees candidates (indices bas, haut)."""
    out, lo, hi = [], 0, 0
    for k in range(1, len(z)):
        if z[k] > z[hi]:
            hi = k
        elif z[hi] - z[k] > max(p["max_drop"], p["max_drop_share"] * (z[hi] - z[lo])) or d[k] - d[hi] > p["max_flat"]:
            if hi > lo:
                out.append((lo, hi))
            lo = hi + int(np.argmin(z[hi:k + 1]))
            hi = lo + int(np.argmax(z[lo:k + 1]))
        if z[k] < z[lo]:
            lo = hi = k
    if hi > lo:
        out.append((lo, hi))
    return out


def _trim(d, z, lo, hi, p, grade):
    """Rogne les approches plates : garde la portion qui maximise
    denivele - grade x longueur, puis cherche dans ce qui reste."""
    todo, out = [(lo, hi)], []
    while todo:
        a, b = todo.pop()
        if b <= a or z[a:b + 1].max() - z[a:b + 1].min() < p["min_gain"]:
            continue
        s = z[a:b + 1] - grade * d[a:b + 1]
        low = np.minimum.accumulate(s)
        j = int(np.argmax(s - low))
        i = int(np.argmin(s[:j + 1]))
        if j <= i:
            continue
        i, j = a + i, a + j
        if grade < p["min_grade"] and z[j] - z[i] < p["min_grade"] * (d[j] - d[i]):
            # trop douce dans son ensemble : n'en garder que la partie assez raide
            out += _trim(d, z, i, j, p, p["min_grade"])
        else:
            out.append((i, j))
        todo += [(a, i), (j, b)]
    return out


def _gain(z, noise):
    """D+ cumule en ignorant les ondulations plus petites que `noise`."""
    total, low, high = 0.0, z[0], z[0]
    for v in z:
        if v > high:
            high = v
        elif high - v > noise:
            total += high - low
            low = high = v
        if v < low:
            low = high = v
    return total + high - low


def _stroke_profile(points, owner, structure, is_path, p):
    keep = np.r_[True, np.hypot(*np.diff(points[:, :2], axis=0).T) > 0]
    points, owner = points[keep], owner[keep]
    if len(points) < 2:
        return None
    dist = np.r_[0, np.cumsum(np.hypot(*np.diff(points[:, :2], axis=0).T))]
    if dist[-1] < p["min_length"]:
        return None
    # pont / tunnel : l'altitude des noeuds est celle du terrain, pas de l'ouvrage -> ligne
    # droite entre les deux extremites
    on_structure = structure[owner]
    if on_structure.all():
        return None
    ok = ~on_structure
    d = np.linspace(0, dist[-1], max(2, int(dist[-1] / STEP) + 1))
    z = np.interp(d, dist[ok], points[ok, 2])
    at = np.minimum(np.searchsorted(dist, d), len(owner) - 1)
    path = is_path[owner][at]
    step = d[1] - d[0]
    smooth = {s: gaussian_filter1d(z, p[s] / step, mode="nearest", truncate=3) for s in ("smooth_road", "smooth_path")}
    return points, owner, dist, d, np.where(path, smooth["smooth_path"], smooth["smooth_road"])


def _describe(points, owner, dist, a, b, ways):
    """Nom, type, revetements, part non cyclable et geometrie de la portion [a, b] (m)."""
    inside = np.flatnonzero((dist > a + 0.5) & (dist < b - 0.5))
    xy = [[np.interp(v, dist, points[:, k]) for k in (0, 1)] for v in (a, b)]
    xy = np.vstack([xy[0], points[inside, :2], xy[1]])
    edge = np.r_[a, dist[inside], b]
    own = np.r_[owner[inside], owner[min(np.searchsorted(dist, b), len(owner) - 1)]]
    names, kinds, surfaces = defaultdict(float), defaultdict(float), defaultdict(float)
    unrideable = 0.0
    for w, length in zip(own, np.diff(edge)):
        highway, name, ref, surface, _, rideable = ways[w]
        unrideable += 0 if rideable else length
        kinds[highway] += length
        if name:
            names[name] += length
        elif ref:
            names[ref] += length
        if surface:
            surfaces[surface] += length
    kind = max(kinds, key=kinds.get)
    if names:
        name = max(names, key=names.get)
    else:
        name = UNNAMED_LABELS.get(kind, "Route")
        name += "" if name.endswith("sans nom") else " sans nom"
    trail = not names and kind in PATHS
    return name, kind, trail, _encode_surface(surfaces, b - a), unrideable / (b - a), xy


def _drop_parallel(climbs, p):
    """Chaussees separees, piste le long d'une route : ne garde qu'une cote par
    couloir, la route avant la piste, puis la plus grande."""
    if not climbs:
        return []
    climbs = sorted(climbs, key=lambda c: (_rank(c["kind"]), -c["gain"], -c["length"], c["xy"][0].tolist()))
    pts, own = [], []
    for i, c in enumerate(climbs):
        d = np.r_[0, np.cumsum(np.hypot(*np.diff(c["xy"], axis=0).T))]
        m = np.linspace(0, d[-1], max(2, int(d[-1] / 20) + 1))
        pts.append(np.column_stack([np.interp(m, d, c["xy"][:, 0]), np.interp(m, d, c["xy"][:, 1])]))
        own += [i] * len(m)
    own = np.array(own)
    first = np.searchsorted(own, np.arange(len(climbs) + 1))
    pairs = cKDTree(np.vstack(pts)).query_pairs(p["parallel_dist"], output_type="ndarray")
    pairs = pairs[own[pairs[:, 0]] != own[pairs[:, 1]]]
    pairs = np.vstack([pairs, pairs[:, ::-1]])
    pairs = pairs[np.argsort(pairs[:, 0], kind="stable")]
    row = np.searchsorted(pairs[:, 0], first)
    covered, kept = np.zeros(len(own), bool), []
    for i, c in enumerate(climbs):
        if covered[first[i]:first[i + 1]].mean() >= p["parallel_share"]:
            continue
        kept.append(c)
        covered[pairs[row[i]:row[i + 1], 1]] = True
    return kept


def find_climbs(network, params=None):
    p = {**PARAMS, **(params or {})}
    ways, found = network["ways"], []
    structure = np.array([w[4] for w in ways], bool)
    is_path = np.array([w[0] in PATHS for w in ways], bool)
    for points, owner in network["strokes"]:
        if np.ptp(points[:, 2]) < p["min_gain"]:
            continue
        prof = _stroke_profile(points, owner, structure, is_path, p)
        if prof is None:
            continue
        points, owner, dist, d, z = prof
        for reverse in (False, True):
            D, Z = (dist[-1] - d[::-1], z[::-1]) if reverse else (d, z)
            for lo, hi in _split(D, Z, p):
                for a, b in _trim(D, Z, lo, hi, p, p["trim_grade"]):
                    length, rise = D[b] - D[a], Z[b] - Z[a]
                    if rise < p["min_gain"] or length < p["min_length"] or rise / length < p["min_grade"]:
                        continue
                    s, e = (dist[-1] - D[b], dist[-1] - D[a]) if reverse else (D[a], D[b])
                    name, kind, trail, surface, unrideable, xy = _describe(points, owner, dist, max(s, 0), min(e, dist[-1]), ways)
                    n = int(np.clip(length / 100, 20, 60))
                    m = np.linspace(D[a], D[b], n)
                    ele = np.interp(m, D, Z)
                    grade = float(100 * rise / length)
                    bike = unrideable <= p["max_unrideable"] and not (kind in PATHS and grade > p["max_trail_grade"])
                    found.append({
                        "bike": bike,
                        "name": name, "kind": kind, "trail": trail, "surface": surface, "xy": xy[::-1] if reverse else xy,
                        "length": length, "gain": _gain(Z[a:b + 1], p["gain_noise"]), "grade": grade,
                        "ele": ele, "grades": 100 * np.abs(np.diff(ele)) / (m[1] - m[0]),
                    })
    return [c for c in _drop_parallel(found, p) if not c["trail"] or c["gain"] >= p["min_gain_trail"]]


def to_features(climbs, bounds=None):
    """GeoJSON au format attendu par le site. `bounds` (lon0, lat0, lon1, lat1) :
    ne garde que les cotes dont le PIED est dans la zone, pour qu'une cote a cheval
    sur deux zones ne sorte qu'une fois, entiere."""
    to_wgs = Transformer.from_crs(2154, 4326, always_xy=True)
    out = []
    for c in climbs:
        lon, lat = to_wgs.transform(c["xy"][:, 0], c["xy"][:, 1])
        if bounds and not (bounds[0] <= lon[0] < bounds[2] and bounds[1] <= lat[0] < bounds[3]):
            continue
        out.append({
            "type": "Feature",
            **({"tippecanoe": {"minzoom": TRAIL_MINZOOM}} if c["trail"] else {}),
            "properties": {
                "idx": len(out), "name": c["name"], "avg_grade": round(c["grade"], 1),
                "length_m": round(c["length"]), "elev_gain_m": round(c["gain"]), "surface": c["surface"],
                "bike": int(c["bike"]),
                "profile": ",".join(f"{v:.1f}" for v in c["ele"]),
                "profile_grades": ",".join(str(slope_bin(g, DEFAULT_THRESHOLDS)) for g in c["grades"]),
                "color": color_for_slope(round(c["grade"], 1), DEFAULT_THRESHOLDS),
                "bot": f"{lon[0]:.5f},{lat[0]:.5f}", "top": f"{lon[-1]:.5f},{lat[-1]:.5f}",
            },
            "geometry": {"type": "LineString",
                         "coordinates": [[round(a, 6), round(b, 6)] for a, b in zip(lon, lat)]},
        })
    return out
